"""CGL-285: checking a translation against its original when they are two files, from the upload
to the report, the review screen's data and the downloads."""

import io
import uuid
import zipfile

import docx
import pytest
from lxml import etree
from sqlalchemy import select

from coglossa import catalog, review, service
from coglossa.export.docx import bilingual_docx
from coglossa.export.docx_file import translated_docx
from coglossa.export.html import NOT_FOUND, NOT_IN_ORIGINAL, render_html
from coglossa.export.office import ExportError
from coglossa.export.rows import FLAG_TITLES, flag_wording
from coglossa.export.tmx import NO_CHECKED_PAIRS, NO_SURE_PAIRS, tmx_bytes
from coglossa.ingest.base import IngestError
from coglossa.ingest.pairs import ELSEWHERE_FORMATS, TWO_FILES_FORMAT, made_elsewhere
from coglossa.ingest.two_files import ARCHIVE_NAME, pack
from coglossa.schema import FlagCode, PairedBy, PairingCounts, RunState, RunStatus
from coglossa.scoring.aggregate import pairing_explanation
from coglossa.stages.elsewhere import ELSEWHERE
from coglossa.stages.pair_files import MAX_COMPARED_CHARS, NEEDS_SCORER, SCORER_DOWN
from coglossa.store import runs
from coglossa.store.models import Document, Run
from coglossa.testing.fake_scorer import FakeScorer
from tests.conftest import BASE_CONFIG
from tests.two_files import ENGLISH, FRENCH, MeaningScorer, word
from tests.worker.conftest import drain, make_services, submit, tasks_sent

LANGUAGES = {"source_lang": "fr", "target_lang": "en"}


@pytest.fixture
def checker(db, fake_backend, tmp_path):
    svc = make_services(
        db,
        fake_backend,
        tmp_path,
        models={
            **BASE_CONFIG["models"],
            "model-c": {"backend": "fake", "context_window": 32768},
            "model-d": {"backend": "fake", "context_window": 32768},
        },
        roles={
            **BASE_CONFIG["roles"],
            "judge": {"model": "model-d"},
            "roundtrip": {"model": "model-c"},
        },
    )
    svc.scorer = MeaningScorer()
    return svc


async def _project(svc, name="checks") -> uuid.UUID:
    async with svc.db.session() as s, s.begin():
        return (await runs.get_or_create_project(s, name)).id


async def _check(
    svc,
    original=FRENCH,
    translation=ENGLISH,
    names=("histoire.docx", "story.docx"),
    source="fr",
    target="en",
    project=None,
):
    ours, theirs = (
        text if isinstance(text, bytes) else word(*text) for text in (original, translation)
    )
    return await service.submit_two_files(
        svc.db,
        svc.storage,
        svc.queue,
        svc.cfg,
        svc.prompts,
        (names[0], ours),
        (names[1], theirs),
        project=project or await _project(svc),
        source_lang=source,
        target_lang=target,
    )


async def _done(svc, *args, **kwargs):
    run_id = await _check(svc, *args, **kwargs)
    await drain(svc)
    return run_id, await service.build_report(svc.db, run_id)


async def _run(svc, run_id) -> Run:
    async with svc.db.session() as s:
        return await runs.get_run(s, run_id)


async def _again(svc, document_id, **opts):
    run_id = await service.submit_existing(
        svc.db,
        svc.queue,
        svc.cfg,
        svc.prompts,
        document_id,
        service.RunOptions(**{"target_lang": "en", **opts}),
    )
    await drain(svc)
    return run_id


def weak(line, cosine):
    """A scorer to which `line` says only a little of what its original does."""
    k = ENGLISH.index(line)
    scorer = MeaningScorer()
    del scorer.directions[line]
    scorer.close[line] = (FRENCH[k], cosine)
    return scorer


async def test_two_files_make_one_run_of_pairs_and_no_translator_or_reviewer(checker, fake_backend):
    run_id, report = await _done(checker)
    assert report.status is RunStatus.COMPLETE
    roles = {c.role for c in report.llm_calls}
    assert not any(r.startswith("translator") or r == "reviewer" for r in roles), roles
    assert {"judge", "roundtrip"} <= roles
    assert not {"translate", "reconcile", "sweep"} & set(tasks_sent(fake_backend))
    assert report.candidates == [] and report.revisions == []
    assert report.document.format == TWO_FILES_FORMAT and report.translated_elsewhere
    assert report.document.source_path == "histoire.docx"
    assert [
        (b.text, s.text, s.chosen_from) for b, s in zip(report.blocks, report.spans, strict=True)
    ] == [(a, b, ELSEWHERE) for a, b in zip(FRENCH, ENGLISH, strict=True)]
    assert all(s.score.meaning is not None for s in report.spans)
    assert [b.provenance.similarity for b in report.blocks] == [1.0] * 6
    async with checker.db.session() as s:
        documents = list(await s.scalars(select(Document)))
        found = list(await s.scalars(select(Run)))
    assert len(documents) == len(found) == 1
    assert documents[0].storage_key.endswith(f"/{ARCHIVE_NAME}")
    stored = checker.storage.get(documents[0].storage_key)
    assert zipfile.ZipFile(io.BytesIO(stored)).namelist() == ["original", "translation"]


async def test_what_neither_file_shares_is_listed_and_never_scored(checker):
    translation = [*ENGLISH[:2], *ENGLISH[3:], "Translated by A. Person."]
    run_id, report = await _done(checker, translation=translation)
    assert [s.text for s in report.spans] == [*ENGLISH[:2], *ENGLISH[3:]]
    detail = await catalog.run_detail(checker.db, run_id)
    assert detail.pairing is not None
    assert detail.pairing.model_dump(mode="json") == {
        "paired_by": "meaning",
        "floor": 0.5,
        "pairs": 5,
        "below_floor": 0,
        "no_translation_found": 1,
        "not_in_the_original": 1,
    }
    found = await service.run_pairing(checker.db, run_id)
    assert [(u.number, u.text) for u in found.missing] == [(3, FRENCH[2])]
    assert [(u.number, u.text) for u in found.added] == [(6, "Translated by A. Person.")]
    assert report.pairing == found
    assert detail.notices[0].code is FlagCode.TRANSLATED_ELSEWHERE
    assert detail.notices == report.notices
    assert detail.notices[0].explanation.endswith(
        "1 original passage has no translation; 1 translated passage is not in the original."
    )
    html = render_html(report)
    assert f"<h2>{NOT_FOUND} (1)</h2>" in html and f"<h2>{NOT_IN_ORIGINAL} (1)</h2>" in html
    assert f'<li value="3" dir="auto" lang="fr">{FRENCH[2]}</li>' in html
    notices = "\n".join(
        p.text for p in docx.Document(io.BytesIO(bilingual_docx(report))).paragraphs
    )
    assert "1 original passage has no translation" in notices


async def test_the_page_says_how_many_passages_it_does_not_list(checker):
    _, report = await _done(checker, translation=word(*ENGLISH[:2], *ENGLISH[3:]))
    report.pairing.no_translation_found = 1_201
    html = render_html(report)
    assert f"<h2>{NOT_FOUND} (1,201)</h2>" in html and "<p>And 1,200 more.</p>" in html
    assert NOT_IN_ORIGINAL not in html


def test_the_notice_counts_in_plain_words():
    counts = PairingCounts(
        paired_by=PairedBy.MEANING,
        floor=0.5,
        pairs=9,
        below_floor=1,
        no_translation_found=1_200,
        not_in_the_original=2,
    )
    assert pairing_explanation(counts).endswith(
        " 1,200 original passages have no translation; 2 translated passages are not in the "
        "original; 1 pair may not match, so the meaning wasn't checked."
    )
    none = counts.model_copy(
        update={"below_floor": 2, "no_translation_found": 0, "not_in_the_original": 0}
    )
    assert pairing_explanation(none).endswith(
        " 2 pairs may not match, so the meaning wasn't checked."
    )


async def test_a_pair_that_may_not_match_is_flagged_and_not_checked(checker, fake_backend):
    checker.scorer = weak(ENGLISH[3], 0.4)
    run_id, report = await _done(checker)
    span = report.spans[3]
    assert span.text == ENGLISH[3] and report.blocks[3].provenance.similarity == 0.4
    [flag] = span.flags
    assert flag.code is FlagCode.PAIR_MAY_NOT_MATCH
    assert flag.evidence == {"similarity": 0.4, "floor": 0.5}
    assert FLAG_TITLES[flag.code] == "This may not be the matching passage"
    assert flag_wording(flag).startswith("This may not be the matching passage: ")
    assert span.score.meaning is None and set(span.score.signals.values()) == {None}
    assert span.back_translation is None and span.judge_errors is None
    others = [s for k, s in enumerate(report.spans) if k != 3]
    assert all(s.score.meaning is not None and s.flags == [] for s in others)
    # no model or scorer is asked about it
    asked = [i.hypothesis for call in checker.scorer.qe_calls for i in call]
    asked += [p.b for call in checker.scorer.similarity_calls for p in call]
    assert ENGLISH[0] in asked and ENGLISH[3] not in asked
    detail = await catalog.run_detail(checker.db, run_id)
    assert detail.pairing is not None and detail.pairing.below_floor == 1
    assert detail.stats.flags_by_code == {"pair_may_not_match": 1}
    assert "1 pair may not match" in detail.notices[0].explanation


async def test_the_floor_is_a_setting_and_the_run_keeps_the_one_it_had(checker):
    checker.scorer = weak(ENGLISH[3], 0.6)
    run_id, report = await _done(checker)
    assert report.spans[3].flags == []
    scoring = checker.cfg.scoring.model_copy(update={"alignment_floor": 0.7})
    before = checker.cfg
    checker.cfg = checker.cfg.model_copy(update={"scoring": scoring})
    again = await _again(checker, (await _run(checker, run_id)).document_id)
    stricter = await service.build_report(checker.db, again)
    assert [f.code for f in stricter.spans[3].flags] == [FlagCode.PAIR_MAY_NOT_MATCH]
    assert stricter.pairing is not None and stricter.pairing.floor == 0.7
    checker.cfg = before
    assert ENGLISH[3].encode() in tmx_bytes(await service.build_report(checker.db, run_id))
    assert ENGLISH[3].encode() not in tmx_bytes(await service.build_report(checker.db, again))


async def test_when_every_pair_may_not_match_the_notice_does_not_blame_the_scorer(checker):
    scorer = MeaningScorer()
    for a, b in zip(FRENCH, ENGLISH, strict=True):
        del scorer.directions[b]
        scorer.close[b] = (a, 0.4)
    checker.scorer = scorer
    run_id, report = await _done(checker)
    detail = await catalog.run_detail(checker.db, run_id)
    for notices in (report.notices, detail.notices):
        assert FlagCode.UNSCORED not in {n.code for n in notices}
    assert all(f.code is FlagCode.PAIR_MAY_NOT_MATCH for s in report.spans for f in s.flags)
    assert "judge" not in {c.role for c in report.llm_calls}
    with pytest.raises(ExportError) as e:
        tmx_bytes(report)
    assert str(e.value) == NO_SURE_PAIRS


async def test_the_unmatched_passages_outlive_the_runs(checker):
    first, _ = await _done(checker, translation=[*ENGLISH[:2], *ENGLISH[3:]])
    document_id = (await _run(checker, first)).document_id
    second = await _again(checker, document_id)
    calls = len(checker.scorer.embed_calls)

    async def delete(run_id):
        async with checker.db.session() as s, s.begin():
            await s.delete(await runs.get_run(s, run_id))

    await delete(first)
    third = await _again(checker, document_id)
    await delete(second)
    await delete(third)
    with pytest.raises(service.InvalidRequestError, match="choose the language of the original"):
        await _again(checker, document_id)
    last = await _again(checker, document_id, source_lang="fr")
    run = await _run(checker, last)
    assert (run.source_lang, run.target_lang, run.checkpoint) == ("fr", "en", False)
    found = await service.run_pairing(checker.db, last)
    assert [u.text for u in found.missing] == [FRENCH[2]] and found.pairs == 5
    assert found.paired_by is PairedBy.MEANING
    assert len(checker.scorer.embed_calls) == calls  # the files are matched once
    report = await service.build_report(checker.db, last)
    assert report.pairing == found and report.status is RunStatus.COMPLETE


async def test_without_a_scorer_the_same_layout_is_checked_and_says_how(checker):
    checker.scorer = None
    run_id, report = await _done(checker)
    assert [s.text for s in report.spans] == ENGLISH
    assert report.pairing is not None and report.pairing.paired_by is PairedBy.POSITION
    assert "by their place in the two files" in report.notices[0].explanation
    assert all(s.score.signals["judge"] is not None for s in report.spans)  # checked as any pair
    with pytest.raises(ExportError) as e:  # nothing says they belong together
        tmx_bytes(report)
    assert str(e.value) == NO_SURE_PAIRS


async def test_without_a_scorer_another_layout_is_refused(checker):
    checker.scorer = FakeScorer(supports_similarity=False)
    run_id = await _check(checker, translation=ENGLISH[:-1])
    await drain(checker)
    run = await _run(checker, run_id)
    assert run.state == RunState.FAILED and run.error == NEEDS_SCORER
    async with checker.db.session() as s:
        assert await runs.load_source(s, run.document_id) == ([], [])


async def test_an_outage_can_be_retried_and_stores_nothing(checker):
    working, checker.scorer = checker.scorer, FakeScorer(fail=True)
    run_id = await _check(checker)
    await drain(checker)
    run = await _run(checker, run_id)
    assert run.state == RunState.FAILED and run.error == SCORER_DOWN
    async with checker.db.session() as s:
        assert await runs.load_source(s, run.document_id) == ([], [])
    assert (await service.run_progress(checker.db, run_id)).retryable
    checker.scorer = working
    await service.retry_run(checker.db, checker.queue, run_id)
    await drain(checker)
    report = await service.build_report(checker.db, run_id)
    assert report.pairing is not None and report.pairing.paired_by is PairedBy.MEANING


async def test_a_translation_that_cannot_be_read_is_named(checker):
    run_id = await _check(checker, translation=b"broken", names=("un.docx", "une été.docx"))
    await drain(checker)
    run = await _run(checker, run_id)
    assert run.error == (
        "the translation couldn't be read: une été.docx is not a readable Word file"
    )
    assert not (await service.run_progress(checker.db, run_id)).retryable


@pytest.mark.parametrize(
    "kwargs,error,why",
    [
        ({"source": "en-GB"}, service.InvalidRequestError, "can't both be in en"),
        ({"translation": b""}, IngestError, "story.docx is empty"),
        ({"original": b""}, IngestError, "histoire.docx is empty"),
        ({"names": ("a.docx", "b.tmx")}, IngestError, "b.tmx holds an original and its"),
        ({"names": ("a.xlf", "b.docx")}, IngestError, "a.xlf already holds"),
        ({"names": ("a.docx", "b.mp3")}, IngestError, "b.mp3 is a recording"),
        ({"names": ("a.docx", "b.zip")}, IngestError, "unsupported file type '.zip'"),
        ({"names": ("a.png", "b.docx")}, IngestError, "a.png is a picture"),
        ({"names": ("", "b.docx")}, service.InvalidRequestError, "no file name"),
    ],
)
async def test_two_files_that_cannot_be_compared_are_refused_before_anything_is_stored(
    checker, kwargs, error, why
):
    project = await _project(checker)
    with pytest.raises(error, match=why):
        await _check(checker, project=project, **kwargs)
    async with checker.db.session() as s:
        assert await runs.set_languages(s, await runs.get_project(s, project)) == []


# Every rule for a translation made outside Coglossa holds for two files too


def test_both_kinds_of_document_are_made_elsewhere():
    assert all(made_elsewhere(f) for f in ELSEWHERE_FORMATS) and TWO_FILES_FORMAT in (
        ELSEWHERE_FORMATS
    )


async def test_it_is_in_its_own_language_only(checker, tmp_path):
    first = await submit(checker, tmp_path)
    await drain(checker)
    async with checker.db.session() as s:
        project = (
            await runs.get_document(s, (await runs.get_run(s, first)).document_id)
        ).project_id
    run_id, _ = await _done(checker, project=project)
    added = await service.add_language(
        checker.db,
        checker.queue,
        checker.cfg,
        checker.prompts,
        project,
        service.RunOptions(target_lang="de"),
    )
    assert [s.filename for s in await catalog.run_summaries(checker.db, added)] == ["story.txt"]
    with pytest.raises(service.InvalidRequestError, match="can only be checked again in en"):
        await _again(checker, (await _run(checker, run_id)).document_id, target_lang="de")


async def test_it_has_no_versions_no_recheck_and_no_same_file_download(checker):
    run_id, report = await _done(checker)
    document_id = (await _run(checker, run_id)).document_id
    with pytest.raises(service.InvalidRequestError, match="can't have versions"):
        await service.submit_version(
            checker.db,
            checker.storage,
            checker.queue,
            checker.cfg,
            checker.prompts,
            document_id,
            "histoire.docx",
            word(*FRENCH),
        )
    with pytest.raises(service.InvalidRunStateError) as e:
        await service.rerun_sweep(checker.db, checker.queue, run_id)
    assert str(e.value) == service.ELSEWHERE_NOT_SWEPT
    detail = await catalog.run_detail(checker.db, run_id)
    assert detail.run.translated_elsewhere and not detail.sweep_enabled
    with pytest.raises(ExportError):
        translated_docx(report, await service.original_file(checker.db, checker.storage, run_id))


async def test_it_takes_no_past_translations(checker):
    project = await _project(checker)
    _, report = await _done(checker, project=project)
    result = await catalog.import_memory(
        checker.db, project, tmx_bytes(report), "past.tmx", **LANGUAGES
    )
    assert result.added == 6
    run_id, _ = await _done(checker, project=project)
    async with checker.db.session() as s:
        stage = await runs.get_stage(s, run_id, "memory")
    assert stage is not None and stage.output is not None and stage.output["pair"] is None


async def test_a_pair_that_may_not_match_is_no_inconsistent_repeat(checker):
    checker.scorer = weak(ENGLISH[3], 0.4)
    again = "The town hall has closed."
    checker.scorer.same(FRENCH[3], again)
    _, report = await _done(checker, original=[*FRENCH, FRENCH[3]], translation=[*ENGLISH, again])
    assert report.blocks[3].text == report.blocks[6].text
    codes = [{f.code for f in s.flags} for s in report.spans]
    assert codes[3] == {FlagCode.PAIR_MAY_NOT_MATCH} and codes[6] == set()


# The translation memory


async def test_the_memory_holds_the_sure_pairs_and_comes_back_through_past_translations(checker):
    long, longer = "Un paragraphe trop long. " * 100, "A paragraph that is too long. " * 100
    checker.scorer = weak(ENGLISH[3], 0.4)
    checker.scorer.same(long[:MAX_COMPARED_CHARS], longer[:MAX_COMPARED_CHARS])
    run_id, report = await _done(
        checker,
        original=[*FRENCH, long.strip()],
        translation=[*ENGLISH, longer.strip()],
    )
    data = tmx_bytes(report)
    root = etree.fromstring(data, etree.XMLParser(resolve_entities=False, no_network=True))
    sure = [(a, b) for k, (a, b) in enumerate(zip(FRENCH, ENGLISH, strict=True)) if k != 3]
    held = [tuple(seg.text for seg in tu.iter("seg")) for tu in root.iter("tu")]
    assert held[:5] == sure and len(held) == 6
    project = await _project(checker, "another set")
    result = await catalog.import_memory(checker.db, project, data, "story.en.tmx", **LANGUAGES)
    # past translations are at most 2,000 characters a side
    assert (result.added, result.left_out) == (5, 1)


async def test_dismissing_the_flag_does_not_put_the_pair_in_the_memory(checker):
    checker.scorer = weak(ENGLISH[3], 0.4)
    run_id, _ = await _done(checker)
    page = await review.span_page(checker.db, run_id)
    await review.edit_span(checker.db, run_id, uuid.UUID(page.spans[3].id), "The mairie is shut.")
    report = await service.build_report(checker.db, run_id)
    approved = await review.approved_texts(checker.db, run_id)
    assert "The mairie is shut." in approved.values()
    assert b"The mairie is shut." not in tmx_bytes(report)
    with pytest.raises(ExportError) as e:
        tmx_bytes(report, approved=approved)
    assert str(e.value) == NO_CHECKED_PAIRS
    await review.edit_span(checker.db, run_id, uuid.UUID(page.spans[0].id), "Chapter 1")
    approved = await review.approved_texts(checker.db, run_id)
    data = tmx_bytes(await service.build_report(checker.db, run_id), approved=approved)
    assert b"Chapter 1" in data and b"mairie" not in data


async def test_only_a_run_of_two_files_has_a_pairing(checker, tmp_path):
    run_id = await submit(checker, tmp_path)
    await drain(checker)
    with pytest.raises(runs.NotFoundError, match="compares no two files"):
        await service.run_pairing(checker.db, run_id)
    assert (await catalog.run_detail(checker.db, run_id)).pairing is None
    report = await service.build_report(checker.db, run_id)
    assert report.pairing is None and "pairing" not in report.model_dump()


async def test_a_file_stored_in_pieces_is_refused(checker):
    run_id = await _check(checker)
    async with checker.db.session() as s:
        doc = await runs.get_document(s, (await runs.get_run(s, run_id)).document_id)
    checker.storage.put(doc.storage_key, pack(("a", b"x"), ("b", b"y"))[:-9])
    await drain(checker)
    assert "upload them again" in ((await _run(checker, run_id)).error or "")
