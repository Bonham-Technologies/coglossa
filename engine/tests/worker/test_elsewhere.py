"""CGL-145: checking a translation made elsewhere, from the upload to the report, the review
screen's data and the downloads; CGL-203: the translations a translation tool's XLIFF file
already holds."""

import io
import uuid
from html import escape

import docx
import openpyxl
import pytest

from coglossa import catalog, review, review_summary, service
from coglossa.export.docx import bilingual_docx
from coglossa.export.html import render_html
from coglossa.export.tmx import tmx_bytes
from coglossa.export.xliff import xliff_bytes
from coglossa.export.xliff_file import translated_xliff
from coglossa.ingest.base import IngestError
from coglossa.ingest.pairs import PAIRS_FORMAT, PairsError
from coglossa.schema import FlagCode, KeepReason, Reliability, RunState, RunStatus
from coglossa.scoring.aggregate import ELSEWHERE_EXPLANATION, SOME_ELSEWHERE_EXPLANATION
from coglossa.stages.elsewhere import ELSEWHERE
from coglossa.store import runs
from coglossa.testing.fake_scorer import FakeScorer
from tests.conftest import BASE_CONFIG
from tests.worker.conftest import drain, make_services, submit, tasks_sent

PAIRS = "Il pleut.,It rains.\nLes 2 chats dorment.,The 3 cats sleep.\nVoir https://a.example.,See https://a.example.\n"


@pytest.fixture
def checker(db, fake_backend, tmp_path):
    models = {
        **BASE_CONFIG["models"],
        "model-c": {"backend": "fake", "context_window": 32768},
        "model-d": {"backend": "fake", "context_window": 32768},
    }
    svc = make_services(
        db,
        fake_backend,
        tmp_path,
        models=models,
        roles={
            **BASE_CONFIG["roles"],
            "judge": {"model": "model-d"},
            "roundtrip": {"model": "model-c"},
        },
    )
    svc.scorer = FakeScorer()
    return svc


async def _project(svc, name="checks") -> uuid.UUID:
    async with svc.db.session() as s, s.begin():
        return (await runs.get_or_create_project(s, name)).id


async def _check(svc, data=PAIRS, name="pairs.csv", source="fr", target="en", project=None):
    project = project or await _project(svc)
    return await service.submit_pairs(
        svc.db,
        svc.storage,
        svc.queue,
        svc.cfg,
        svc.prompts,
        name,
        data.encode("utf-8") if isinstance(data, str) else data,
        project=project,
        source_lang=source,
        target_lang=target,
    )


async def test_a_check_asks_no_translator_or_reviewer(checker, fake_backend):
    run_id = await _check(checker)
    await drain(checker)
    report = await service.build_report(checker.db, run_id)
    assert report.status is RunStatus.COMPLETE
    roles = {c.role for c in report.llm_calls}
    assert not any(r.startswith("translator") or r == "reviewer" for r in roles), roles
    assert {"judge", "roundtrip"} <= roles
    assert not {"translate", "reconcile", "sweep"} & set(tasks_sent(fake_backend))
    assert report.candidates == []
    assert report.revisions == []  # nothing changes the translation: the sweep never runs
    assert report.document.format == PAIRS_FORMAT
    assert [(s.text, s.chosen_from) for s in report.spans] == [
        ("It rains.", ELSEWHERE),
        ("The 3 cats sleep.", ELSEWHERE),
        ("See https://a.example.", ELSEWHERE),
    ]


async def test_every_pair_gets_the_signals_and_flags_and_the_report_says_where_it_was_made(
    checker,
):
    run_id = await _check(checker)
    await drain(checker)
    report = await service.build_report(checker.db, run_id)
    assert report.translated_elsewhere
    assert report.notices[0].code is FlagCode.TRANSLATED_ELSEWHERE
    assert report.notices[0].explanation == ELSEWHERE_EXPLANATION
    for span in report.spans:
        signals = span.score.signals
        assert signals["agreement"] is None
        assert all(signals[k] is not None for k in ("qe", "xsim", "roundtrip", "judge"))
        assert span.score.meaning is not None and span.back_translation is not None
    assert [f.code for f in report.spans[1].flags] == [FlagCode.NUMBER_MISMATCH]
    async with checker.db.session() as s:
        stages = {(r.stage, r.chunk_id): r for r in await runs.stage_rows(s, run_id)}
    assert stages[("sweep", "")].output == {"errors": [], "skipped": True}
    assert all(stages[(k, "c1")].status == runs.COMPLETE for k in ("translate", "reconcile"))


async def test_a_missing_signal_is_null_and_lowers_reliability(checker):
    checker.scorer = None
    run_id = await _check(checker)
    await drain(checker)
    report = await service.build_report(checker.db, run_id)
    tier = report.language_tier
    assert tier is not Reliability.UNSCORED
    for span in report.spans:
        assert span.score.signals["qe"] is None and span.score.signals["xsim"] is None
        assert span.score.reliability is not tier  # downgraded, as for a translated passage


async def test_the_review_screen_and_downloads_work_on_a_check(checker):
    run_id = await _check(checker)
    await drain(checker)
    detail = await catalog.run_detail(checker.db, run_id)
    assert detail.run.translated_elsewhere and detail.report_available
    assert detail.notices[0].code is FlagCode.TRANSLATED_ELSEWHERE
    assert not detail.sweep_enabled  # no recheck against the guide is offered
    page = await review.span_page(checker.db, run_id)
    assert [p.text for p in page.spans] == [
        "It rains.",
        "The 3 cats sleep.",
        "See https://a.example.",
    ]
    span_id = uuid.UUID(page.spans[1].id)
    shown = await review.span_detail(checker.db, run_id, span_id)
    assert shown.candidates == []  # so no other translator's version is offered
    with pytest.raises(service.InvalidRequestError, match="no 'literal' candidate"):
        await review.use_candidate(checker.db, run_id, span_id, "literal")
    await review.edit_span(checker.db, run_id, span_id, "The 2 cats sleep.")

    report = await service.build_report(checker.db, run_id)
    html = render_html(report)
    assert escape(ELSEWHERE_EXPLANATION) in html and "The 2 cats sleep." in html
    word = docx.Document(io.BytesIO(bilingual_docx(report)))
    cells = [c.text for t in word.tables for row in t.rows for c in row.cells]
    assert "Les 2 chats dorment." in cells and "The 2 cats sleep." in cells
    tmx = tmx_bytes(report).decode("utf-8")
    assert "<seg>Il pleut.</seg>" in tmx and "<seg>It rains.</seg>" in tmx
    assert b"The 2 cats sleep." in xliff_bytes(report, run_id=str(run_id), checked={})
    summary = await review_summary.run_summary(checker.db, run_id)
    assert summary.passages == 3 and summary.edited == 1
    _, csv = await review_summary.run_csv(checker.db, run_id)
    rows = csv.decode("utf-8-sig").splitlines()
    assert len(rows) == 4 and rows[2].startswith("pairs.csv,en,p2,A number doesn't match")


async def test_a_check_is_not_swept_even_where_the_profile_sweeps(db, fake_backend, tmp_path):
    # the short profile's sweep is off by default; turned on, a check must still skip it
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
        profiles={"sweep": {"short": True}},
    )
    svc.scorer = FakeScorer()
    run_id = await _check(svc)
    await drain(svc)
    report = await service.build_report(svc.db, run_id)
    assert report.status is RunStatus.COMPLETE and report.revisions == []
    assert "sweep" not in {c.role for c in report.llm_calls}
    assert "sweep" not in set(tasks_sent(fake_backend))
    async with svc.db.session() as s:
        stages = {(r.stage, r.chunk_id): r for r in await runs.stage_rows(s, run_id)}
    assert stages[("sweep", "")].output == {"errors": [], "skipped": True}


async def test_a_check_is_never_swept_or_given_another_language(checker):
    run_id = await _check(checker)
    await drain(checker)
    with pytest.raises(service.InvalidRunStateError) as e:
        await service.rerun_sweep(checker.db, checker.queue, run_id)
    assert str(e.value) == service.ELSEWHERE_NOT_SWEPT
    async with checker.db.session() as s:
        run = await runs.get_run(s, run_id)
        project_id = (await runs.get_document(s, run.document_id)).project_id
    with pytest.raises(service.InvalidRequestError, match="has no files to translate"):
        await service.add_language(
            checker.db,
            checker.queue,
            checker.cfg,
            checker.prompts,
            project_id,
            service.RunOptions(target_lang="de"),
        )


async def test_adding_a_language_leaves_the_checks_out(checker, tmp_path):
    first = await submit(checker, tmp_path)  # a file Coglossa translates, set "novel"
    await drain(checker)
    async with checker.db.session() as s:
        project_id = (
            await runs.get_document(s, (await runs.get_run(s, first)).document_id)
        ).project_id
    await _check(checker, project=project_id)
    await drain(checker)
    added = await service.add_language(
        checker.db,
        checker.queue,
        checker.cfg,
        checker.prompts,
        project_id,
        service.RunOptions(target_lang="de"),
    )
    summaries = await catalog.run_summaries(checker.db, added)
    assert [s.filename for s in summaries] == ["story.txt"]
    assert not summaries[0].translated_elsewhere


async def test_checking_again_keeps_the_files_languages(checker):
    run_id = await _check(checker, source="fr-FR", target="en")
    await drain(checker)
    async with checker.db.session() as s:
        doc_id = (await runs.get_run(s, run_id)).document_id
    with pytest.raises(service.InvalidRequestError, match="can only be checked again in en"):
        await service.submit_existing(
            checker.db,
            checker.queue,
            checker.cfg,
            checker.prompts,
            doc_id,
            service.RunOptions(target_lang="de"),
        )
    again = await service.submit_existing(
        checker.db,
        checker.queue,
        checker.cfg,
        checker.prompts,
        doc_id,
        service.RunOptions(target_lang="EN", checkpoint=True),
    )
    await drain(checker)
    async with checker.db.session() as s:
        run = await runs.get_run(s, again)
    assert (run.source_lang, run.target_lang, run.checkpoint, run.use_project_guide) == (
        "fr-FR",
        "en",
        False,
        True,
    )
    assert RunState(run.state) is RunState.COMPLETE
    report = await service.build_report(checker.db, again)
    assert report.translated_elsewhere and [s.text for s in report.spans][0] == "It rains."


async def test_pairs_left_out_are_a_notice(checker):
    run_id = await _check(checker, data=PAIRS + "Seul.,\n")
    await drain(checker)
    report = await service.build_report(checker.db, run_id)
    assert [n.code for n in report.notices] == [
        FlagCode.TRANSLATED_ELSEWHERE,
        FlagCode.UNREAD_CONTENT,
    ]
    assert report.notices[1].explanation.startswith("1 pair was left out")


async def test_a_tmx_and_an_excel_file_are_checked_too(checker, tmp_path):
    tmx = (
        '<tmx version="1.4"><header srclang="fr"/><body>'
        '<tu><tuv xml:lang="fr-FR"><seg>Il pleut.</seg></tuv>'
        '<tuv xml:lang="en-GB"><seg>It rains.</seg></tuv></tu></body></tmx>'
    )
    workbook = openpyxl.Workbook()
    workbook.active.append(["French", "English"])
    workbook.active.append(["Il pleut.", "It rains."])
    sheet = io.BytesIO()
    workbook.save(sheet)
    ids = [
        await _check(checker, data=tmx, name="memory.tmx"),
        await _check(checker, data=sheet.getvalue(), name="pairs.xlsx"),
    ]
    await drain(checker)
    for run_id in ids:
        report = await service.build_report(checker.db, run_id)
        assert [s.text for s in report.spans] == ["It rains."]


@pytest.mark.parametrize(
    ("data", "name", "source", "target", "message"),
    [
        ("Seul.,\n", "pairs.csv", "fr", "en", "pairs.csv has no pairs to check"),
        ("German,Spanish\nEins.,Uno.\n", "pairs.csv", "fr", "en", "the columns are headed"),
        ("a,b\n", "pairs.csv", "fr-fr", "FR_FR", "can't be in the same language"),
        ("a,b\n", "pairs.docx", "fr", "en", "pairs.docx is not a file of translations"),
    ],
)
async def test_a_file_that_cannot_be_checked_is_refused_and_nothing_is_stored(
    checker, data, name, source, target, message
):
    with pytest.raises(PairsError, match=message):
        await _check(checker, data=data, name=name, source=source, target=target)
    assert checker.queue.pop() is None
    assert await catalog.list_documents(checker.db, await _project(checker)) == []


@pytest.mark.parametrize(
    ("name", "data", "error"),
    [
        ("", b"a,b", service.InvalidRequestError),
        ("x" * 300 + ".csv", b"a,b", service.InvalidRequestError),
        ("pairs.csv", b"", IngestError),  # the file is empty
    ],
)
async def test_an_upload_without_a_name_or_content_is_refused(checker, name, data, error):
    with pytest.raises(error):
        await _check(checker, data=data, name=name)


async def test_runs_of_other_files_are_not_checks(checker, tmp_path):
    run_id = await submit(checker, tmp_path)
    await drain(checker)
    detail = await catalog.run_detail(checker.db, run_id)
    assert not detail.run.translated_elsewhere
    report = await service.build_report(checker.db, run_id)
    assert not report.translated_elsewhere
    assert FlagCode.TRANSLATED_ELSEWHERE not in [n.code for n in report.notices]


# CGL-203: the translations a translation tool's XLIFF file already holds are checked like a
# file of pairs, beside the units Coglossa translates and those left as written
XLF = (
    '<?xml version="1.0" encoding="UTF-8"?>\n'
    '<xliff version="1.2" xmlns="urn:oasis:names:tc:xliff:document:1.2">'
    '<file original="a" source-language="fr" target-language="en" datatype="plain"><body>\n'
    '<trans-unit id="1"><source>Il pleut.</source></trans-unit>\n'
    '<trans-unit id="2"><source>Le chat dort.</source><target>The cat sleeps.</target>'
    "</trans-unit>\n"
    '<trans-unit id="3"><source>Fin.</source><target state="final">The end.</target>'
    "</trans-unit>\n"
    '<trans-unit id="4"><source>Le chat dort.</source></trans-unit>\n'
    "</body></file></xliff>\n"
)
HELD = "<target>The cat sleeps.</target>"


async def _xliff_run(svc, tmp_path):
    run_id = await submit(svc, tmp_path, text=XLF, name="job.xlf")
    await drain(svc)
    return run_id


async def test_an_xliff_file_s_own_translations_are_checked_not_translated(
    checker, fake_backend, tmp_path
):
    run_id = await _xliff_run(checker, tmp_path)
    report = await service.build_report(checker.db, run_id)
    assert report.status is RunStatus.COMPLETE and not report.translated_elsewhere
    assert [(s.text, s.kept, s.chosen_from == ELSEWHERE) for s in report.spans] == [
        ("[en] Il pleut.", None, False),
        ("The cat sleeps.", None, True),
        ("The end.", KeepReason.FINAL, False),
        ("[en] Le chat dort.", None, False),
    ]
    held = report.spans[1]
    assert held.score.meaning is not None and held.back_translation is not None
    assert len(report.chunks) == 3  # checked and translated units never share a chunk
    for request, task in zip(fake_backend.requests, tasks_sent(fake_backend), strict=True):
        if "The cat sleeps" in "".join(m.content for m in request.messages):
            assert task in ("judge", "back_translate")
    some = [n.explanation for n in report.notices if n.code is FlagCode.TRANSLATED_ELSEWHERE]
    assert some == [SOME_ELSEWHERE_EXPLANATION]
    detail = await catalog.run_detail(checker.db, run_id)
    assert SOME_ELSEWHERE_EXPLANATION in [n.explanation for n in detail.notices]
    # the download fills in the new units and leaves the file's own translation as it was
    got = translated_xliff(report, XLF.encode()).decode()
    assert HELD in got and "<target>[en] Il pleut.</target>" in got
    assert got.count("<target>") == 3


async def test_a_person_s_edit_of_an_xliff_file_s_translation_reaches_the_download(
    checker, tmp_path
):
    run_id = await _xliff_run(checker, tmp_path)
    page = await review.span_page(checker.db, run_id)
    await review.edit_span(checker.db, run_id, uuid.UUID(page.spans[1].id), "The cat is asleep.")
    report = await service.build_report(checker.db, run_id)
    got = translated_xliff(report, XLF.encode()).decode()
    assert HELD not in got and "<target>The cat is asleep.</target>" in got


async def test_using_a_version_everywhere_rewrites_an_xliff_file_s_translation(checker, tmp_path):
    """CGL-113 on such a file: "Use this version everywhere" is a person's edit of every passage
    with the same original, a translation the file held included, so the download writes it."""
    run_id = await _xliff_run(checker, tmp_path)
    page = await review.span_page(checker.db, run_id)
    used = await review.use_everywhere(checker.db, run_id, uuid.UUID(page.spans[3].id))
    assert used.changed == 1
    report = await service.build_report(checker.db, run_id)
    assert report.spans[1].text == "[en] Le chat dort."
    got = translated_xliff(report, XLF.encode()).decode()
    assert HELD not in got and got.count("<target>[en] Le chat dort.</target>") == 2


async def test_an_xliff_file_with_no_translation_to_check_says_nothing_of_it(checker, tmp_path):
    xlf = XLF.replace(HELD, "").replace('<target state="final">The end.</target>', "")
    run_id = await submit(checker, tmp_path, text=xlf, name="job.xlf")
    await drain(checker)
    detail = await catalog.run_detail(checker.db, run_id)
    assert all(n.code is not FlagCode.TRANSLATED_ELSEWHERE for n in detail.notices)
    report = await service.build_report(checker.db, run_id)
    assert all(n.code is not FlagCode.TRANSLATED_ELSEWHERE for n in report.notices)
