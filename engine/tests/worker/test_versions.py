"""CGL-244 through the worker: a new version of a file keeps the passages a person checked in the
earlier one, with no model call, and translates the rest."""

import asyncio
import io
import json
import uuid
import zipfile

import docx
import pytest
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from coglossa import catalog, review, review_summary, scorecard, service
from coglossa.export.docx import bilingual_docx, clean_docx
from coglossa.export.docx_file import translated_docx
from coglossa.export.html import render_html
from coglossa.schema import (
    CarriedFrom,
    FlagCode,
    FlagStatus,
    GlossaryEntry,
    Guide,
    PipelineProfile,
    RevisionSource,
    RunState,
)
from coglossa.storage import StorageError
from coglossa.store import outputs, runs, versions
from coglossa.store.models import (
    Document,
    ReviewEvent,
    Run,
    SpanRow,
    SpanScoreRow,
)
from coglossa.testing.fake_scorer import FakeScorer
from coglossa.testing.synthetic import MISTRANSLATED
from coglossa.worker import execute
from tests.ingest.docx_parts import add_inline
from tests.locks import wait_for_a_lock_wait
from tests.worker.conftest import drain, make_services, submit, tasks_sent, uid

FIRST = "Le chat dort.\n\nIl pleut.\n\nLe jour se lève."
SECOND = "Le chat dort.\n\nIl neige.\n\nLe jour se lève."
CAT = GlossaryEntry(term="chat", rendering="cat", locked=True)
MODELS = {k: {"backend": "fake", "context_window": 32768} for k in ("a", "b", "c", "d")}
ROLES = {
    "literal_translator": {"model": "a"},
    "contextual_translator": {"model": "b"},
    "reviewer": {"model": "a"},
    "profiler_guide": {"model": "b"},
    "judge": {"model": "d"},
    "roundtrip": {"model": "c"},
}


async def add_version(svc, run_id, text, name="story.txt"):
    """Uploads `text` as the next version of the run's file; its runs, not yet worked on."""
    async with svc.db.session() as s:
        document_id = (await runs.get_run(s, run_id)).document_id
    return await service.submit_version(
        svc.db, svc.storage, svc.queue, svc.cfg, svc.prompts, document_id, name, text.encode()
    )


async def new_version(svc, run_id, text, name="story.txt"):
    """The same, with the queue worked dry; the first run."""
    ids = await add_version(svc, run_id, text, name)
    await drain(svc)
    return ids[0]


async def passages(db, run_id):
    return (await review.span_page(db, run_id)).spans


async def accept(db, run_id, *numbers, user="ana"):
    spans = await passages(db, run_id)
    for n in numbers or [p.number for p in spans]:
        await review.accept_span(db, run_id, uid(spans[n - 1].id), user=user)


async def edit(db, run_id, number, text, user="ana"):
    spans = await passages(db, run_id)
    await review.edit_span(db, run_id, uid(spans[number - 1].id), text, user=user)


async def origins(db, run_id) -> list[CarriedFrom | None]:
    return [p.carried_from for p in await passages(db, run_id)]


def _open_flag(span_id):
    return outputs.FlagRow(
        span_id=span_id,
        code=FlagCode.LOW_MEANING.value,
        explanation="low",
        evidence={},
        status=FlagStatus.OPEN.value,
    )


async def checkers(db, run_id) -> list[str | None]:
    """Who the stored event of each kept passage credits with its latest check, in order."""
    async with db.session() as s:
        payloads = await s.scalars(
            select(ReviewEvent.payload)
            .join(SpanRow, SpanRow.id == ReviewEvent.span_id)
            .where(ReviewEvent.run_id == run_id, ReviewEvent.action == "carry_over")
            .order_by(SpanRow.chunk_ordinal, SpanRow.ordinal)
        )
        return [p["checked_by"] for p in payloads]


def unzipped(data: bytes) -> str:
    """The text of every part of a Word file."""
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        return "".join(z.read(name).decode("utf-8", "replace") for name in z.namelist())


async def scores(db, run_id):
    async with db.session() as s:
        rows = await s.execute(
            select(SpanRow, SpanScoreRow)
            .join(SpanScoreRow, SpanScoreRow.span_id == SpanRow.id)
            .where(SpanRow.run_id == run_id)
            .order_by(SpanRow.chunk_ordinal, SpanRow.ordinal)
        )
        return [
            (span.carried_version, dict(score.signals), score.meaning, score.style)
            for span, score in rows
        ]


async def lock(svc, run_id, *glossary):
    """A person saves the set's guide with these entries."""
    async with svc.db.session() as s:
        run = await runs.get_run(s, run_id)
        project_id = (await runs.get_document(s, run.document_id)).project_id
    view = await catalog.project_guide(svc.db, project_id)
    await catalog.save_project_guide(
        svc.db,
        project_id,
        view.guide.model_copy(update={"glossary": list(glossary)}),
        base_version=view.info.version,
    )


def sent(fake_backend) -> str:
    """Every segment and passage the models were asked about, as text."""
    payloads = [
        json.loads(r.messages[1].content.split("INPUT_JSON:", 1)[1]) for r in fake_backend.requests
    ]
    return json.dumps(
        [[p.get("segments"), p.get("spans"), p.get("translation")] for p in payloads],
        ensure_ascii=False,
    )


@pytest.fixture
def judged(db, fake_backend, tmp_path):
    """A worker that scores, judges, refines and sweeps every file."""
    svc = make_services(
        db,
        fake_backend,
        tmp_path,
        models=MODELS,
        roles=ROLES,
        profiles={"refine": {"short": True}, "sweep": {"short": True}},
    )
    svc.scorer = FakeScorer()
    return svc


async def test_an_unchanged_checked_passage_is_kept_with_its_scores_and_no_model_call(
    judged, db, fake_backend, tmp_path
):
    first = await submit(judged, tmp_path, text=FIRST)
    await drain(judged)
    await accept(db, first, 1)
    fake_backend.requests.clear()

    second = await new_version(judged, first, SECOND)

    detail = await catalog.run_detail(db, second)
    assert detail.run.state is RunState.COMPLETE
    after = await passages(db, second)
    assert [p.text for p in after] == [
        "[en] Le chat dort.",
        "[en] Il neige.",
        "[en] Le jour se lève.",
    ]
    asked = sent(fake_backend)
    assert "Le chat dort." not in asked
    # changed, new and unchecked passages run the full pipeline
    assert "Il neige." in asked and "Le jour se lève." in asked
    assert {"translate", "reconcile", "judge", "back_translate"} <= set(tasks_sent(fake_backend))
    old, new = await scores(db, first), await scores(db, second)
    assert new[0] == (1, *old[0][1:]) and new[0][2] is not None
    assert [row[0] for row in new] == [1, None, None]
    compared = detail.versions
    assert (compared.from_version, compared.carried, compared.translated) == (1, 1, 2)
    assert [(r.number, r.source) for r in compared.removed] == [(2, "Il pleut.")]
    assert (compared.removed_total, compared.sent_back_for_guide) == (1, 0)
    # a first version is compared with nothing
    assert (await catalog.run_detail(db, first)).versions is None


async def test_the_history_says_where_a_kept_passage_came_from(services, db, tmp_path):
    first = await submit(services, tmp_path, text=FIRST)
    await drain(services)
    await accept(db, first, 1)
    second = await new_version(services, first, SECOND)
    kept = (await passages(db, second))[0]
    detail = await review.span_detail(db, second, uid(kept.id))
    assert detail.chosen_from == "carried" and not detail.edited
    (revision,) = detail.revisions
    assert (revision.source, revision.before) == (RevisionSource.CARRIED, None)
    assert (revision.after, revision.reason) == (kept.text, "carried over from version 1")
    origin = kept.carried_from
    assert (origin.from_version, origin.origin_version, origin.checked_version) == (1, 1, 1)
    assert origin.from_run_id == str(first)
    # a report says so too, and one without versions reads as it always did
    report = await service.build_report(db, second)
    assert report.spans[0].carried_from == origin
    assert "carried_from" not in report.spans[1].model_dump()


async def test_who_checked_a_kept_passage_and_when_stays_in_its_stored_event(
    services, db, tmp_path, caplog
):
    """Set members and report readers see that a person checked it and in which version. Who and
    when are for administrators only, so nothing a run stores or serves but the event has them."""
    caplog.set_level("DEBUG")
    first = await submit(services, tmp_path, text=FIRST)
    await drain(services)
    await accept(db, first, 1, 2, user="zoe.checker")
    async with db.session() as s:
        checks = list(await s.scalars(select(ReviewEvent).where(ReviewEvent.run_id == first)))
    times = [e.at.isoformat()[:26] for e in checks]  # to the microsecond, without the zone
    second = await new_version(services, first, FIRST)
    third = await new_version(services, second, FIRST)  # and passed on once more

    for run_id in (second, third):
        async with db.session() as s:
            events = list(
                await s.scalars(
                    select(ReviewEvent).where(ReviewEvent.run_id == run_id).order_by(ReviewEvent.id)
                )
            )
            stages = [str(r.output) for r in await runs.stage_rows(s, run_id)]
        assert [e.payload["checked_by"] for e in events] == ["zoe.checker"] * 2
        assert [e.payload["checked_at"][:26] for e in events] == times

        report = await service.build_report(db, run_id)
        spans = (await passages(db, run_id))[:2]
        assert all(p.carried_from.checked_version == 1 for p in spans)
        served = [
            report.model_dump_json(),
            render_html(report),
            (await review.span_page(db, run_id)).model_dump_json(),
            *[(await review.span_detail(db, run_id, uid(p.id))).model_dump_json() for p in spans],
            (await catalog.run_detail(db, run_id)).model_dump_json(),
            (await scorecard.run_csv(db, run_id))[1].decode().replace("checked_by_model", ""),
            unzipped(bilingual_docx(report)),
            unzipped(clean_docx(report)),
            *stages,
            caplog.text,
        ]
        for text in served:
            assert "zoe" not in text and "checked_by" not in text and "checked_at" not in text
            assert not any(t in text or t.replace("T", " ") in text for t in times)


async def test_only_passages_a_person_checked_are_kept(services, db, tmp_path):
    """The owner's term 1, whatever a person did short of approving the text or since."""
    text = "Un chat.\n\nDeux chats.\n\nTrois chats.\n\nQuatre chats."
    first = await submit(services, tmp_path, text=text)
    await drain(services)
    spans = await passages(db, first)
    flags = {}
    async with db.session() as s, s.begin():
        for p in spans[1:3]:
            row = outputs.FlagRow(
                span_id=uid(p.id),
                code=FlagCode.LOW_MEANING.value,
                explanation="low",
                evidence={},
                status=FlagStatus.OPEN.value,
            )
            s.add(row)
            await s.flush()
            flags[p.number] = row.id
    await accept(db, first, 1, 3)
    # "It's fine" for one flag is a decision about the flag, not the text
    await review.set_flag_status(db, first, flags[2], FlagStatus.ACCEPTED, user="ana")
    # and reopening one puts an approved passage back among those to check
    await review.set_flag_status(db, first, flags[3], FlagStatus.OPEN, user="ana")

    second = await new_version(services, first, text)

    assert [o is not None for o in await origins(db, second)] == [True, False, False, False]
    compared = (await catalog.run_detail(db, second)).versions
    assert (compared.carried, compared.translated, compared.removed_total) == (1, 3, 0)


async def test_changed_final_punctuation_is_translated_again(services, db, fake_backend, tmp_path):
    """The owner's term 3."""
    first = await submit(services, tmp_path, text="Tu viens.\n\nIl  dort.")
    await drain(services)
    await accept(db, first)
    fake_backend.requests.clear()
    second = await new_version(services, first, "Tu viens ?\n\nIl dort.")
    assert [p.text for p in await passages(db, second)] == ["[en] Tu viens ?", "[en] Il  dort."]
    assert "Tu viens ?" in sent(fake_backend) and "dort" not in sent(fake_backend)


async def test_a_file_whose_passages_are_all_kept_asks_the_translators_nothing(
    judged, db, fake_backend, tmp_path
):
    first = await submit(judged, tmp_path, text=FIRST)
    await drain(judged)
    await accept(db, first)
    fake_backend.requests.clear()
    second = await new_version(judged, first, FIRST)
    detail = await catalog.run_detail(db, second)
    assert detail.run.state is RunState.COMPLETE
    assert (detail.versions.carried, detail.versions.translated) == (3, 0)
    assert set(tasks_sent(fake_backend)) <= {"profile", "guide", "guide_merge"}


async def test_an_edit_is_kept_and_its_scores_are_marked_as_from_before_it(judged, db, tmp_path):
    """The owner's term 4, in the plain case: edited in version 1 and kept in version 2."""
    first = await submit(judged, tmp_path, text=FIRST)
    await drain(judged)
    await edit(db, first, 1, "The cat is asleep.", user="ana")
    await accept(db, first, 3, user="ben")
    second = await new_version(judged, first, SECOND)
    edited, _, accepted = await passages(db, second)
    assert edited.text == "The cat is asleep."
    assert edited.carried_from.scored_before_edit
    assert not accepted.carried_from.scored_before_edit
    assert await checkers(db, second) == ["ana", "ben"]


async def test_the_latest_check_and_the_scores_keep_their_own_versions(judged, db, tmp_path):
    """The owner's term 4: a passage checked by ana in version 1 and edited by ben in version 2 is
    ben's in version 3, with version 1's scores; one nobody touched since stays ana's."""
    first = await submit(judged, tmp_path, text=FIRST)
    await drain(judged)
    await accept(db, first, user="ana")
    second = await new_version(judged, first, FIRST)
    await edit(db, second, 1, "The cat is asleep.", user="ben")
    third = await new_version(judged, second, FIRST)

    changed, untouched, _ = await passages(db, third)
    assert changed.text == "The cat is asleep."
    a, b = changed.carried_from, untouched.carried_from
    assert (a.from_version, a.checked_version) == (2, 2)
    assert (a.origin_version, a.scored_before_edit) == (1, True)
    assert (b.from_version, b.checked_version) == (2, 1)
    assert (b.origin_version, b.scored_before_edit) == (1, False)
    assert await checkers(db, third) == ["ben", "ana", "ana"]
    # and the review summary of the version he edited, for administrators, names him
    _, data = await review_summary.run_csv(db, second)
    assert "ben" in data.decode("utf-8-sig")
    assert await scores(db, third) == [(1, *row[1:]) for row in await scores(db, first)]
    # the marker lasts for as long as the scores do
    fourth = await new_version(judged, third, FIRST)
    again = (await origins(db, fourth))[0]
    assert (again.from_version, again.checked_version) == (3, 2)
    assert (await checkers(db, fourth))[0] == "ben"
    assert again.scored_before_edit


async def test_a_deleted_middle_version_leaves_what_the_next_one_says(services, db, tmp_path):
    first = await submit(services, tmp_path, text=FIRST)
    await drain(services)
    await accept(db, first)
    second = await new_version(services, first, FIRST)
    third = await new_version(services, second, FIRST)
    before = (await catalog.run_detail(db, third)).versions
    async with db.session() as s, s.begin():
        middle = (await runs.get_run(s, second)).document_id
        await s.execute(delete(Document).where(Document.id == middle))
    detail = await catalog.run_detail(db, third)
    assert detail.versions == before and before.from_version == 2
    assert [o.from_version for o in await origins(db, third)] == [2, 2, 2]
    files = await catalog.list_documents(db, uid(detail.run.project_id))
    assert sorted((d.version, d.replaces) for d in files) == [(1, None), (3, None)]


async def test_a_locked_entry_sends_a_checked_passage_back(services, db, tmp_path):
    """Criterion 4 and the owner's term 2, for a file whose profile runs no sweep. A newer draft
    of the set's guide counts, as it does for the sweep."""
    first = await submit(services, tmp_path, text=FIRST)
    await drain(services)
    await edit(db, first, 1, "The feline sleeps.")
    await accept(db, first, 3)
    await lock(services, first, CAT)
    second = await new_version(services, first, FIRST)
    assert [o is not None for o in await origins(db, second)] == [False, False, True]
    compared = (await catalog.run_detail(db, second)).versions
    assert (compared.carried, compared.translated, compared.sent_back_for_guide) == (1, 2, 1)


async def test_a_rendering_to_avoid_sends_a_checked_passage_back(services, db, tmp_path):
    first = await submit(services, tmp_path, text=FIRST)
    await drain(services)
    await edit(db, first, 1, "The kitty sleeps.")
    await lock(services, first, GlossaryEntry(term="chat", rendering="cat", avoid=["kitty"]))
    second = await new_version(services, first, FIRST)
    assert await origins(db, second) == [None, None, None]
    assert (await catalog.run_detail(db, second)).versions.sent_back_for_guide == 1


async def test_an_entry_locked_before_the_comparison_sends_back_instead_of_sweeping(
    judged, db, tmp_path, monkeypatch
):
    """The comparison reads the guide the sweep would enforce: the set's as it is then, not the
    run's own from before a person locked the entry."""
    first = await submit(judged, tmp_path, text=FIRST)
    await drain(judged)
    await edit(db, first, 1, "The feline sleeps.")
    real = execute._carry

    async def lock_then_compare(*args):
        await lock(judged, first, CAT)
        return await real(*args)

    monkeypatch.setattr(execute, "_carry", lock_then_compare)
    second = await new_version(judged, first, FIRST)
    async with db.session() as s:
        own = await runs.load_guide(s, (await runs.get_run(s, second)).guide_version_id)
    assert own.glossary == []
    assert (await origins(db, second))[0] is None
    assert (await catalog.run_detail(db, second)).versions.sent_back_for_guide == 1


async def test_an_entry_locked_while_the_new_version_translates_is_applied_to_kept_text(
    judged, db, tmp_path, monkeypatch
):
    """The owner's term 2: kept passages stay in the sweep."""
    first = await submit(judged, tmp_path, text=FIRST)
    await drain(judged)
    await edit(db, first, 1, "The feline sleeps.")
    real = execute._memory

    async def lock_after_the_comparison(*args):
        await lock(judged, first, CAT)
        return await real(*args)

    monkeypatch.setattr(execute, "_memory", lock_after_the_comparison)
    second = await new_version(judged, first, FIRST)
    kept = (await passages(db, second))[0]
    assert kept.text == "The feline sleeps. cat"
    detail = await review.span_detail(db, second, uid(kept.id))
    assert [r.source for r in detail.revisions] == [RevisionSource.CARRIED, RevisionSource.SWEEP]


async def test_a_recheck_applies_a_later_entry_to_kept_text_and_to_the_next_version(
    judged, db, tmp_path
):
    """The owner's term 2. The text ana approved now breaks the entry, and nobody approved the
    recheck's text, so the next version translates the passage again."""
    first = await submit(judged, tmp_path, text=FIRST)
    await drain(judged)
    await edit(db, first, 1, "The feline sleeps.", user="ana")
    second = await new_version(judged, first, FIRST)
    assert (await passages(db, second))[0].text == "The feline sleeps."
    await lock(judged, second, CAT)
    await service.rerun_sweep(db, judged.queue, second)
    await drain(judged)
    assert (await passages(db, second))[0].text == "The feline sleeps. cat"
    third = await new_version(judged, second, FIRST)
    assert (await origins(db, third))[0] is None
    assert (await passages(db, third))[0].text.startswith("[en] Le chat dort.")
    assert (await catalog.run_detail(db, third)).versions.sent_back_for_guide == 1


async def test_a_kept_passage_with_errors_is_not_corrected(judged, db, fake_backend, tmp_path):
    """Refine is on, and the kept passage has the judge's errors and an open score flag."""
    text = f"Il pleut {MISTRANSLATED}.\n\nLe chat dort."
    first = await submit(judged, tmp_path, text=text)
    await drain(judged)
    # the person chose the text as it was before the correction, errors and all
    async with db.session() as s, s.begin():
        row = await s.scalar(
            select(SpanRow).where(SpanRow.run_id == first).order_by(SpanRow.ordinal)
        )
        row.judge_errors = [
            {
                "category": "accuracy/mistranslation",
                "severity": "critical",
                "excerpt": MISTRANSLATED,
                "explanation": "wrong",
            }
        ]
        s.add(_open_flag(row.id))
    await edit(db, first, 1, f"It rains {MISTRANSLATED}.")
    fake_backend.requests.clear()
    second = await new_version(judged, first, text.replace("dort", "mange"))
    assert MISTRANSLATED not in sent(fake_backend)
    assert "refine" not in tasks_sent(fake_backend)
    kept = (await passages(db, second))[0]
    assert kept.text == f"It rains {MISTRANSLATED}."
    assert [f.code for f in kept.flags] == [FlagCode.LOW_MEANING]
    detail = await review.span_detail(db, second, uid(kept.id))
    assert [e.excerpt for e in detail.judge_errors] == [MISTRANSLATED]
    assert (await scores(db, second))[0] == (1, *(await scores(db, first))[0][1:])


def _paragraph(word: str) -> str:
    return " ".join(f"Le {word} numéro {n} dort." for n in range(24))


async def _flag_state(db, run_id):
    async with db.session() as s:
        rows = await s.execute(
            select(outputs.FlagRow, SpanRow.carried_version)
            .join(SpanRow, SpanRow.id == outputs.FlagRow.span_id)
            .where(SpanRow.run_id == run_id, SpanRow.carried_version.is_not(None))
            .order_by(outputs.FlagRow.id)
        )
        return [(f.span_id, f.code, f.status, f.evidence, f.dismiss_reason) for f, _ in rows]


@pytest.mark.parametrize("failing", ["with_kept_passages", "another"])
async def test_a_retry_keeps_the_same_passages_and_their_flags(
    db, fake_backend, tmp_path, monkeypatch, failing
):
    """Undoing the sweep for a retry neither reopens nor deletes a kept passage's flags, and a
    failed chunk shows its kept passages."""
    svc = make_services(
        db,
        fake_backend,
        tmp_path,
        chunking={"target_words": 100, "max_words": 200},
        profiles={"sweep": {"short": True}},
    )
    first = await submit(svc, tmp_path, text=f"{_paragraph('chat')}\n\n{_paragraph('chien')}")
    await drain(svc)
    async with db.session() as s, s.begin():
        rows = list(
            await s.scalars(
                select(SpanRow)
                .where(SpanRow.run_id == first)
                .order_by(SpanRow.chunk_ordinal, SpanRow.ordinal)
                .limit(2)
            )
        )
        for code, status, evidence in (
            (FlagCode.LOW_MEANING, FlagStatus.OPEN, {}),
            (FlagCode.STYLE_DRIFT, FlagStatus.DISMISSED, {"raised_by": "sweep"}),
            (FlagCode.NUMBER_MISMATCH, FlagStatus.RESOLVED, {}),
        ):
            s.add(
                outputs.FlagRow(
                    span_id=rows[0].id,
                    code=code.value,
                    explanation="x",
                    evidence=evidence,
                    status=status.value,
                )
            )
    await accept(db, first, 1, 2)
    (second,) = await add_version(svc, first, f"{_paragraph('chat')}\n\n{_paragraph('cheval')}")
    real, broken = execute.process_chunk, []

    async def flaky(ctx, *args, **kwargs):
        ci = next(a for a in args if hasattr(a, "carried"))
        if bool(ci.carried) is (failing == "with_kept_passages") and not broken:
            broken.append(ci.chunk.id)
            raise RuntimeError("bug")
        return await real(ctx, *args, **kwargs)

    monkeypatch.setattr(execute, "process_chunk", flaky)
    await drain(svc)
    detail = await catalog.run_detail(db, second)
    assert broken and detail.run.state is RunState.COMPLETE_WITH_ERRORS
    assert detail.versions.carried == 2  # a failed chunk shows them too
    before = await _flag_state(db, second)
    assert [(code, status) for _, code, status, _, _ in before] == [
        ("low_meaning", "accepted"),
        ("style_drift", "dismissed"),
    ]
    await service.retry_run(db, svc.queue, second)
    await drain(svc)
    detail = await catalog.run_detail(db, second)
    assert detail.run.state is RunState.COMPLETE and detail.versions.carried == 2
    after = await _flag_state(db, second)
    if failing == "another":
        assert after == before
    assert [row[1:] for row in after] == [row[1:] for row in before]
    texts = [p.text for p in await passages(db, second)]
    assert texts[:2] == [p.text for p in (await passages(db, first))[:2]]


async def test_a_carried_passage_of_several_originals_takes_its_place(
    services, db, fake_backend, tmp_path
):
    def reply(*spans):
        return json.dumps(
            {
                "spans": [
                    {
                        "start": a,
                        "end": b,
                        "text": text,
                        "agreement": "agree",
                        "chosen_from": "literal",
                        "rationale": "",
                        "issues": [],
                        "cultural_or_wordplay": False,
                        "proposed_terms": [],
                    }
                    for a, b, text in spans
                ]
            }
        )

    fake_backend.script("reconcile", reply(("s1", "s1", "One."), ("s2", "s3", "Two and three.")))
    first = await submit(services, tmp_path, text="Un. Deux. Trois.")
    await drain(services)
    await accept(db, first, 2)
    second = await new_version(services, first, "Zéro. Un nouveau. Deux. Trois. Quatre.")
    assert [(p.source, p.text) for p in await passages(db, second)] == [
        ("Zéro.", "[en] Zéro."),
        ("Un nouveau.", "[en] Un nouveau."),
        ("Deux. Trois.", "Two and three."),
        ("Quatre.", "[en] Quatre."),
    ]


async def test_formatting_is_kept_for_the_same_marks_and_flagged_when_it_is_dropped(
    services, db, tmp_path
):
    one = "<p>Le <b>chat</b> dort.</p><p>Il <b>pleut</b>.</p>"
    first = await submit(services, tmp_path, text=one, name="page.html")
    await drain(services)
    await accept(db, first)
    two = "<p>Le <b>chat</b> dort.</p><p>Il <i>pleut</i>.</p>"
    second = await new_version(services, first, two, "page.html")
    same, other = (await service.build_report(db, second)).spans
    assert same.carried_from and [m.kind.value for m in same.formatting.marks] == ["bold"]
    assert same.flags == []
    assert other.carried_from and other.formatting is None
    assert [(f.code, f.status) for f in other.flags] == [
        (FlagCode.FORMATTING_LOST, FlagStatus.OPEN)
    ]


async def test_a_language_with_no_finished_translation_keeps_nothing(services, db, tmp_path):
    first = await submit(services, tmp_path, text=FIRST)
    await drain(services)
    await accept(db, first)
    async with db.session() as s:
        document = await runs.get_document(s, (await runs.get_run(s, first)).document_id)
    await service.add_language(
        db,
        services.queue,
        services.cfg,
        services.prompts,
        document.project_id,
        service.RunOptions(target_lang="es"),
    )
    services.queue.jobs.clear()  # the Spanish run never gets to work
    english, spanish = await add_version(services, first, FIRST)
    await drain(services)
    assert (await catalog.run_detail(db, english)).versions.carried == 3
    detail = await catalog.run_detail(db, spanish)
    assert detail.run.target_lang == "es" and detail.run.state is RunState.COMPLETE
    assert detail.versions is None
    assert await origins(db, spanish) == [None, None, None]


async def test_an_earlier_version_being_rechecked_is_still_compared_with(services, db, tmp_path):
    first = await submit(services, tmp_path, text=FIRST)
    await drain(services)
    await accept(db, first)
    async with db.session() as s, s.begin():
        (await runs.get_run(s, first)).state = RunState.SWEEPING.value
    (second,) = await add_version(services, first, FIRST)
    async with db.session() as s:
        earlier = await versions.earlier_version(s, await runs.get_run(s, second))
    assert earlier.run_id == str(first) and earlier.version == 1


async def test_kept_passages_are_no_ones_work_in_the_review_figures(judged, db, tmp_path):
    """Their event names nobody as its user, their copied flags and errors were counted in the
    earlier version, and only a check in this version counts here."""
    text = f"Il pleut.\n\nLe chat dort {MISTRANSLATED}.\n\nLe jour se lève."
    first = await submit(judged, tmp_path, text=text)
    await drain(judged)
    async with db.session() as s, s.begin():
        row = await s.scalar(
            select(SpanRow).where(SpanRow.run_id == first).order_by(SpanRow.ordinal)
        )
        s.add(_open_flag(row.id))
    await accept(db, first, 1, 2, user="ana")
    second = await new_version(judged, first, text)
    async with db.session() as s:
        payloads = list(
            await s.scalars(select(ReviewEvent.payload).where(ReviewEvent.run_id == second))
        )
    assert len(payloads) == 2 and all("user" not in p for p in payloads)

    figures = await review_summary.run_summary(db, second)
    assert (figures.passages, figures.checked, figures.carried) == (3, 0, 2)
    assert figures.flags == [] and figures.edited == 0
    _, data = await review_summary.run_csv(db, second)
    header, *rows = [line.split(",") for line in data.decode("utf-8-sig").splitlines()]
    assert header[-2:] == ["carried_over", "original_corrected"]  # the newest column comes last
    assert [r[-2] for r in rows] == ["yes", "yes", "no"]
    assert "ana" not in data.decode("utf-8-sig")
    card = await scorecard.run_scorecard(db, second)
    assert (card.passages, card.judged, card.not_checked, card.carried) == (3, 1, 0, 2)

    await accept(db, second, 1, user="ben")
    figures = await review_summary.run_summary(db, second)
    assert (figures.checked, figures.carried) == (1, 1)
    # CGL-271: checked again here, so the flag that came with it is this version's work too
    assert [(f.code, f.raised, f.accepted) for f in figures.flags] == [("low_meaning", 1, 1)]


async def test_a_sets_figures_count_only_the_newest_version_of_each_file(judged, db, tmp_path):
    """CGL-271: the replaced version keeps its own figures, but adds nothing to the set's."""
    text = f"Il pleut.\n\nLe chat dort {MISTRANSLATED}."
    first = await submit(judged, tmp_path, text=text)
    await drain(judged)
    async with db.session() as s:
        document = await runs.get_document(s, (await runs.get_run(s, first)).document_id)
        row = await s.scalar(select(SpanRow).where(SpanRow.run_id == first))
        s.add(_open_flag(row.id))
        await s.commit()
    project_id = document.project_id
    before = await catalog.get_project(db, project_id)
    assert (before.files_ready, before.open_flags) == (1, 1)
    (second,) = await add_version(judged, first, "Le jour se lève.")
    waiting = await catalog.get_project(db, project_id)
    assert (waiting.files_ready, waiting.files_translating, waiting.open_flags) == (0, 1, 0)
    await drain(judged)

    info = await catalog.get_project(db, project_id)
    assert (info.files_ready, info.open_flags) == (1, 0) and info.documents == 2
    (figures,) = (await review_summary.set_summary(db, project_id)).languages
    assert (figures.run_ids, figures.passages) == ([str(second)], 1)
    _, data = await review_summary.set_csv(db, project_id)
    assert len(data.decode("utf-8-sig").splitlines()) == 2
    (card,) = (await scorecard.set_scorecard(db, project_id)).languages
    assert ([f.run_id for f in card.files], card.passages) == ([str(second)], 1)
    assert (await review_summary.run_summary(db, first)).passages == 2


async def test_the_run_page_reads_the_counts_without_the_kept_passages(services, db, tmp_path):
    """CGL-271: they are stored apart, and only the chunk that keeps them reads them."""
    first = await submit(services, tmp_path, text=FIRST)
    await drain(services)
    await accept(db, first)
    second = await new_version(services, first, SECOND)
    async with db.session() as s:
        rows = await runs.stage_rows(s, second)
        plan = await versions.carry_plan(s, second)
        chunk_ids = [c.id for c in await runs.load_chunks(s, second)]
    outputs_read = {r.stage: r.output for r in rows}
    assert outputs_read["carry"] and "[en]" not in json.dumps(outputs_read["carry"])
    assert runs.CARRIED not in outputs_read
    assert [p.text for c in chunk_ids for p in plan.carried.get(c, ())] == [
        "[en] Le chat dort.",
        "[en] Le jour se lève.",
    ]
    compared = (await catalog.run_detail(db, second)).versions
    assert (compared.carried, compared.translated, compared.removed_total) == (2, 1, 1)


async def test_a_plan_stored_with_its_passages_is_still_read(services, db, tmp_path):
    """A run that was compared before CGL-271 has them in the carry stage's own output."""
    first = await submit(services, tmp_path, text=FIRST)
    await drain(services)
    await accept(db, first)
    second = await new_version(services, first, FIRST)
    async with db.session() as s, s.begin():
        plan = await versions.carry_plan(s, second)
        (await runs.get_stage(s, second, "carry")).output = {"plan": plan.model_dump(mode="json")}
        await runs.delete_stages(s, second, stages=[runs.CARRIED])
    async with db.session() as s:
        assert await versions.carry_plan(s, second) == plan
        (chunk_id,) = plan.carried
        assert len(await versions.carried_in_chunk(s, second, chunk_id)) == 3


async def test_a_retry_of_the_earlier_version_while_it_is_read_fails_nothing(
    db, fake_backend, tmp_path, monkeypatch
):
    """CGL-271: a retry deletes the passages of the chunks it does again. The new version reads
    the earlier one as it was before that."""
    svc = make_services(db, fake_backend, tmp_path)
    first = await submit(svc, tmp_path, text=FIRST)
    await drain(svc)
    await accept(db, first)
    async with db.session() as s, s.begin():
        (await runs.get_run(s, first)).state = RunState.COMPLETE_WITH_ERRORS.value
        (await runs.get_stage(s, first, "score", "c1")).error_count = 1
    (second,) = await add_version(svc, first, FIRST)
    real, retried = AsyncSession.scalars, []

    async def then_retried(self, statement, *args, **kwargs):
        """The retry comes between load_spans' passages and their scores."""
        found = await real(self, statement, *args, **kwargs)
        if not retried and statement.get_final_froms() == [SpanRow.__table__]:
            retried.append(first)
            await service.retry_run(db, svc.queue, first)
        return found

    monkeypatch.setattr(AsyncSession, "scalars", then_retried)
    await drain(svc)
    assert len(retried) == 1
    detail = await catalog.run_detail(db, second)
    assert detail.run.state is RunState.COMPLETE and detail.versions.carried == 3


async def test_repeats_are_compared_in_the_new_version_only(services, db, fake_backend, tmp_path):
    """A replaced file leaves the comparison, and the flags a passage had there aren't copied: one
    already answered would keep the new version's own from being raised."""
    text = "Oui.\n\nLe chat dort.\n\nOui."
    first = await submit(services, tmp_path, text=text)
    await drain(services)
    await edit(db, first, 1, "Yes.")
    await edit(db, first, 3, "Yeah.")

    async def repeats(run_id):
        return [
            [f.status for f in p.flags if f.code is FlagCode.INCONSISTENT_REPEAT]
            for p in await passages(db, run_id)
        ]

    second = await new_version(services, first, text)
    kept = await passages(db, second)
    assert [p.text for p in kept] == ["Yes.", "[en] Le chat dort.", "Yeah."]
    assert await repeats(second) == [[FlagStatus.OPEN], [], [FlagStatus.OPEN]]
    explained = [f.explanation for p in kept for f in p.flags]
    assert all(e.count("passage") == 1 for e in explained)  # the other one here, none of v1's


async def test_kept_originals_get_no_past_translations(services, db, tmp_path):
    """Nor are they part of what the examples are chosen for."""
    first = await submit(services, tmp_path, text=FIRST)
    await drain(services)
    await accept(db, first, 1)
    (second,) = await add_version(services, first, FIRST)
    await drain(services)
    async with db.session() as s:
        plan = await versions.carry_plan(s, second)
        chunks = await runs.load_chunks(s, second)
    (left,) = plan.to_translate(chunks)
    assert len(left.segment_ids) == 2 and chunks[0].segment_ids[0] not in left.segment_ids


def _word(middle: str) -> bytes:
    """A Word file: a sentence with a bold word, `middle`, and a sentence with a page number."""
    d = docx.Document()
    first = d.add_paragraph("Le ")
    first.add_run("chat").bold = True
    first.add_run(" dort.")
    d.add_paragraph(middle)
    page = d.add_paragraph("Voir la page ")
    add_inline(page, '<w:fldSimple w:instr=" PAGE "><w:r><w:t>7</w:t></w:r></w:fldSimple>')
    out = io.BytesIO()
    d.save(out)
    return out.getvalue()


async def test_a_word_files_new_version_downloads_as_the_same_file(services, db, tmp_path):
    """With CGL-240: kept passages are written into the new file, formatting and all, and a
    paragraph left in the original language is named also when its passage was kept."""
    path = tmp_path / "story.docx"
    path.write_bytes(_word("Il pleut."))
    options = service.SubmitOptions(project="novel", target_lang="en", source_lang="fr")
    first = await service.submit_run(
        db, services.storage, services.queue, services.cfg, services.prompts, path, options
    )
    await drain(services)
    await accept(db, first, 1)
    await edit(db, first, 3, "See page 7.")
    async with db.session() as s:
        document_id = (await runs.get_run(s, first)).document_id
    data = _word("Il neige.")
    (second,) = await service.submit_version(
        db,
        services.storage,
        services.queue,
        services.cfg,
        services.prompts,
        document_id,
        "story-2.docx",
        data,
    )
    await drain(services)
    assert [o is not None for o in await origins(db, second)] == [True, False, True]

    report = await service.build_report(db, second)
    detail = await catalog.run_detail(db, second)
    assert (detail.versions.carried, detail.versions.translated) == (2, 1)
    for notices in (report.notices, detail.notices):
        (named,) = [n for n in notices if n.code is FlagCode.KEPT_IN_WORD_FILE]
        assert '"Voir la page 7"' in named.explanation
    original = await service.original_file(db, services.storage, second)
    assert original == data
    written = docx.Document(io.BytesIO(translated_docx(report, original)))
    texts = [p.text for p in written.paragraphs]
    assert texts[:2] == [report.spans[0].text, report.spans[1].text]
    assert "neige" in texts[1]
    assert texts[2].startswith("Voir la page ")  # not the kept "See page 7."
    kept = report.spans[0].formatting
    bold = [r.text for r in written.paragraphs[0].runs if r.bold]
    assert bold == [kept.text[m.start : m.end] for m in kept.marks] != []


async def test_a_version_uploaded_twice_at_once_is_added_once(services, db, tmp_path):
    first = await submit(services, tmp_path, text=FIRST, pipeline_profile=PipelineProfile.SHORT)
    await drain(services)
    done = await asyncio.gather(
        *(add_version(services, first, SECOND) for _ in range(2)), return_exceptions=True
    )
    assert sorted(type(d).__name__ for d in done) == ["ConflictError", "list"]


@pytest.mark.parametrize("meanwhile", ["checked_again", "deleted"])
async def test_a_kept_passage_stays_checked_whatever_happens_to_the_earlier_version_meanwhile(
    services, db, tmp_path, monkeypatch, meanwhile
):
    """Who checked a passage is looked up when it is stored, later than the choice to keep it: a
    check made since is not the one it was kept for, and one deleted since names nobody."""
    first = await submit(services, tmp_path, text=FIRST)
    await drain(services)
    await accept(db, first)
    real = execute.process_chunk

    async def after_a_change(*args, **kwargs):
        if meanwhile == "checked_again":
            await accept(db, first, user="ben")
        else:
            async with db.session() as s, s.begin():
                earlier = (await runs.get_run(s, first)).document_id
                await s.execute(delete(Document).where(Document.id == earlier))
        return await real(*args, **kwargs)

    monkeypatch.setattr(execute, "process_chunk", after_a_change)
    second = await new_version(services, first, FIRST)
    detail = await catalog.run_detail(db, second)
    assert detail.run.state is RunState.COMPLETE and detail.versions.carried == 3
    assert await checkers(db, second) == [None if meanwhile == "deleted" else "ana"] * 3
    assert [o.checked_version for o in await origins(db, second)] == [1, 1, 1]
    # still text a person checked, for the next version too
    monkeypatch.setattr(execute, "process_chunk", real)
    third = await new_version(services, second, FIRST)
    assert [o.checked_version for o in await origins(db, third)] == [1, 1, 1]


async def test_a_failure_to_store_a_kept_passage_names_nobody(
    services, db, tmp_path, monkeypatch, caplog
):
    """The error a person reads, and the log, say what failed without the values that were being
    stored (who checked a kept passage is one of them)."""
    first = await submit(services, tmp_path, text=FIRST)
    await drain(services)
    await accept(db, first, user="zoe.checker")
    real = outputs.save_chunk_outcome

    async def fails(s, *args, **kwargs):
        await real(s, *args, **kwargs)
        event = await s.scalar(select(ReviewEvent).where(ReviewEvent.action == "carry_over"))
        s.add(
            ReviewEvent(
                run_id=event.run_id, span_id=uuid.uuid4(), action="x", payload=event.payload
            )
        )
        await s.flush()  # no such passage: the database refuses the row

    monkeypatch.setattr(outputs, "save_chunk_outcome", fails)
    second = await new_version(services, first, FIRST)
    progress = (await service.run_progress(db, second)).model_dump_json()
    async with db.session() as s:
        errors = [r.error for r in await runs.stage_rows(s, second) if r.error]
    assert errors and "internal error: IntegrityError" in errors[0]
    for told in (progress, str(errors), caplog.text):
        assert "zoe" not in told and "checked_" not in told and "'after'" not in told


async def remove(svc, run_id):
    """Removes the version of a file this run translated."""
    async with svc.db.session() as s:
        document_id = (await runs.get_run(s, run_id)).document_id
    await service.remove_version(svc.db, svc.storage, document_id)


async def document_of(db, run_id) -> Document:
    async with db.session() as s:
        return await runs.get_document(s, (await runs.get_run(s, run_id)).document_id)


async def repeat_flags(db, run_id):
    """Each passage's repeated-original flags: their state, and the files and texts they name."""
    return [
        [
            (f.status, [(o["places"][0].get("file"), o["text"]) for o in f.evidence["others"]])
            for f in p.flags
            if f.code is FlagCode.INCONSISTENT_REPEAT
        ]
        for p in await passages(db, run_id)
    ]


async def test_a_wrong_version_is_removed_and_the_right_one_keeps_the_checks(
    services, db, tmp_path
):
    """CGL-293: version 1 checked, a wrong file added as version 2 and removed, the right one
    added. Without the removal, nothing of the wrong file matches and every check is lost."""
    first = await submit(services, tmp_path, text=FIRST)
    await drain(services)
    await accept(db, first)
    wrong = await new_version(services, first, "Une autre histoire.", name="other.txt")
    document = await document_of(db, wrong)
    folder = services.storage.root / document.storage_key
    assert folder.is_file()

    await remove(services, wrong)

    with pytest.raises(runs.NotFoundError):
        await catalog.run_detail(db, wrong)
    assert not folder.parent.exists()
    earlier = await document_of(db, first)
    assert (services.storage.root / earlier.storage_key).is_file()
    (listed,) = await catalog.list_documents(db, earlier.project_id)
    assert (listed.id, listed.version, listed.replaces) == (str(earlier.id), 1, None)
    with pytest.raises(runs.NotFoundError):
        await service.remove_version(db, services.storage, document.id)

    right = await new_version(services, first, SECOND)
    assert (await document_of(db, right)).version == 2
    assert [o and o.checked_version for o in await origins(db, right)] == [1, None, 1]


async def test_a_removed_version_leaves_the_sets_figures(judged, db, tmp_path):
    """CGL-293: the version before it counts again, as it did before the removed one came."""
    first = await submit(judged, tmp_path, text=f"Il pleut.\n\nLe chat dort {MISTRANSLATED}.")
    await drain(judged)
    async with db.session() as s, s.begin():
        row = await s.scalar(select(SpanRow).where(SpanRow.run_id == first))
        s.add(_open_flag(row.id))
    project_id = (await document_of(db, first)).project_id

    async def figures():
        info = await catalog.get_project(db, project_id)
        summary = await review_summary.set_summary(db, project_id)
        card = await scorecard.set_scorecard(db, project_id)
        _, rows = await review_summary.set_csv(db, project_id)
        counts = (info.documents, info.files_ready, info.files_translating, info.open_flags)
        return counts, summary, card, rows

    before = await figures()
    second = await new_version(judged, first, "Le jour se lève.")
    assert (await figures())[1] != before[1]
    await remove(judged, second)
    assert await figures() == before


async def test_a_versions_removal_is_refused_unless_it_is_the_newest_and_has_an_earlier_one(
    services, db, tmp_path
):
    """CGL-293"""
    first = await submit(services, tmp_path, text=FIRST)
    await drain(services)
    with pytest.raises(service.ConflictError, match="first version of story.txt"):
        await remove(services, first)
    second = await new_version(services, first, SECOND)
    third = await new_version(services, second, FIRST)
    with pytest.raises(service.ConflictError, match="first version of story.txt"):
        await remove(services, first)
    with pytest.raises(service.ConflictError, match="version 2 of story.txt has a later version"):
        await remove(services, second)
    assert len(await passages(db, second)) == 3
    for run_id in (third, second):  # one at a time, from the newest
        await remove(services, run_id)
    assert len(await passages(db, first)) == 3
    with pytest.raises(runs.NotFoundError):
        await service.remove_version(db, services.storage, uuid.uuid4())


@pytest.mark.parametrize("jobs_done", [0, 1, 2])
async def test_a_version_can_be_removed_while_it_is_being_translated(
    services, db, tmp_path, jobs_done
):
    """CGL-293: the jobs left in the queue find no run, and do nothing."""
    first = await submit(services, tmp_path, text=FIRST)
    await drain(services)
    await accept(db, first)
    (second,) = await add_version(services, first, SECOND)
    for _ in range(jobs_done):
        job = services.queue.pop()
        await execute.run_job(services, job.task, job.kwargs)
    await remove(services, second)
    await drain(services)
    assert (await catalog.run_detail(db, first)).run.state is RunState.COMPLETE
    third = await new_version(services, first, SECOND)
    assert (await catalog.run_detail(db, third)).versions.carried == 2


async def test_a_version_removed_in_the_middle_of_a_job_fails_nothing(
    services, db, tmp_path, monkeypatch
):
    """CGL-293: the chunk was translated, and its run is gone when it is saved."""
    first = await submit(services, tmp_path, text=FIRST)
    await drain(services)
    (second,) = await add_version(services, first, SECOND)
    real = execute.process_chunk

    async def then_removed(*args, **kwargs):
        done = await real(*args, **kwargs)
        await remove(services, second)
        return done

    monkeypatch.setattr(execute, "process_chunk", then_removed)
    await drain(services)
    async with db.session() as s:
        assert list(await s.scalars(select(SpanRow.run_id).distinct())) == [first]


async def test_a_version_removed_while_its_file_is_saved_cannot_deadlock(
    services, db, tmp_path, monkeypatch
):
    """CGL-293: saving what was read locks the document, then its run; the removal has the runs
    first. The worker takes its run first too, so one of them waits for the other."""
    first = await submit(services, tmp_path, text=FIRST)
    await drain(services)
    (second,) = await add_version(services, first, SECOND)
    real = runs.save_chunks
    removing = []

    async def once_the_removal_waits(s, run_id, chunks):
        removing.append(asyncio.create_task(remove(services, second)))
        await wait_for_a_lock_wait(db)
        await real(s, run_id, chunks)

    monkeypatch.setattr(runs, "save_chunks", once_the_removal_waits)
    await asyncio.wait_for(drain(services), timeout=20)
    (removal,) = removing
    await asyncio.wait_for(removal, timeout=20)
    with pytest.raises(runs.NotFoundError):
        await document_of(db, second)


async def test_repeats_are_compared_with_the_earlier_version_again(services, db, tmp_path):
    """CGL-293: in each language, in the other files and in the earlier version itself."""
    text = "Oui.\n\nLe chat dort."
    first = await submit(services, tmp_path, text=text)
    other = await submit(services, tmp_path, text=text, name="other.txt")
    await drain(services)
    project_id = (await document_of(db, first)).project_id
    await service.add_language(
        db,
        services.queue,
        services.cfg,
        services.prompts,
        project_id,
        service.RunOptions(target_lang="es"),
    )
    await drain(services)
    files = await catalog.list_documents(db, project_id)
    spanish = {d.filename: uid(r.id) for d in files for r in d.runs if r.target_lang == "es"}
    pairs = [(first, other), (spanish["story.txt"], spanish["other.txt"])]
    for earlier, _ in pairs:
        await edit(db, earlier, 1, "Yes.")
    before = [[await repeat_flags(db, r) for r in pair] for pair in pairs]
    for (_, theirs), (_, other_run) in zip(before, pairs, strict=True):
        assert theirs[0] == [(FlagStatus.OPEN, [("story.txt", "Yes.")])], other_run
    open_before = (await catalog.get_project(db, project_id)).open_flags

    second = await new_version(services, first, "Il neige.")  # no repeat of the other file
    for _, other_run in pairs:
        assert await repeat_flags(db, other_run) == [[], []]

    await remove(services, second)
    assert [[await repeat_flags(db, r) for r in pair] for pair in pairs] == before
    assert (await catalog.get_project(db, project_id)).open_flags == open_before


@pytest.mark.parametrize("user_state", ["complete", "failed"])
async def test_a_guide_drafted_in_a_removed_version_stays_with_a_file_that_uses_it(
    services, db, tmp_path, user_state
):
    """CGL-293: a file translated with that draft keeps it as the set's guide. A failed file's run
    is no reason to, so the draft before it is the set's again."""
    other = await submit(services, tmp_path, text=FIRST, name="other.txt")
    await drain(services)
    first = await submit(services, tmp_path, text=FIRST)
    await drain(services)
    second = await new_version(services, first, SECOND)
    project_id = (await document_of(db, first)).project_id
    async with db.session() as s, s.begin():
        before = await runs.prior_guide(s, project_id, "en")
        assert before.source_run_id == first
        assert (await runs.get_run(s, second)).guide_version_id == before.id
        drafted = await runs.add_guide_version(
            s,
            project_id,
            Guide(summary="Drafted in version 2.", style_guide="g"),
            target_lang="en",
            status=runs.DRAFT,
            author=runs.ENGINE,
            source_run_id=second,
        )
        for run_id in (second, other):
            (await runs.get_run(s, run_id)).guide_version_id = drafted.id
        (await runs.get_run(s, other)).state = user_state
    await remove(services, second)
    async with db.session() as s:
        guide = await runs.prior_guide(s, project_id, "en")
        assert guide.id == (drafted.id if user_state == "complete" else before.id)
        assert guide.source_run_id == (other if user_state == "complete" else first)


async def test_an_upload_and_a_removal_at_once_leave_one_or_the_other(services, db, tmp_path):
    """CGL-293: a new version added to the one being removed keeps it, or finds it gone."""
    first = await submit(services, tmp_path, text=FIRST)
    await drain(services)
    second = await new_version(services, first, SECOND)
    added, removed = await asyncio.gather(
        add_version(services, second, FIRST), remove(services, second), return_exceptions=True
    )
    project_id = (await document_of(db, first)).project_id
    files = len(await catalog.list_documents(db, project_id))
    if removed is None:
        assert isinstance(added, runs.NotFoundError) and files == 1
    else:
        assert isinstance(removed, service.ConflictError) and len(added) == 1 and files == 3


async def test_a_translation_started_just_before_a_removal_is_not_deleted_under_it(
    services, db, tmp_path
):
    """CGL-293: its worker may hold its run while it waits for the set, which the removal holds;
    the removal asks for another try instead of waiting for that run."""
    first = await submit(services, tmp_path, text=FIRST)
    await drain(services)
    second = await new_version(services, first, SECOND)
    document = await document_of(db, second)
    async with db.session() as s, s.begin():
        await runs.lock_project(s, document.project_id)
        removing = asyncio.create_task(remove(services, second))
        await wait_for_a_lock_wait(db)  # it has the runs, and waits for the set
        again = await runs.get_run(s, second)
        s.add(
            Run(
                document_id=document.id,
                target_lang="en",
                config_hash=again.config_hash,
                config_snapshot=again.config_snapshot,
                prompt_versions=again.prompt_versions,
            )
        )
    with pytest.raises(service.ConflictError, match="was just started; try again"):
        await asyncio.wait_for(removing, timeout=10)
    assert len(await passages(db, second)) == 3


async def test_translating_a_version_again_while_it_is_removed_finds_no_file(
    services, db, tmp_path
):
    """CGL-293: it read the file before the removal took the set."""
    first = await submit(services, tmp_path, text=FIRST)
    await drain(services)
    second = await new_version(services, first, SECOND)
    document = await document_of(db, second)
    async with db.session() as s, s.begin():
        assert await versions.lock(s, await runs.get_document(s, document.id))
        again = asyncio.create_task(
            service.submit_existing(
                db,
                services.queue,
                services.cfg,
                services.prompts,
                document.id,
                service.RunOptions(target_lang="en"),
            )
        )
        await wait_for_a_lock_wait(db)
        await versions.remove(s, await runs.get_document(s, document.id))
    with pytest.raises(runs.NotFoundError, match="document"):
        await asyncio.wait_for(again, timeout=10)
    assert services.queue.pop() is None


async def test_a_version_is_gone_when_its_files_cannot_be_deleted(
    services, db, tmp_path, monkeypatch, caplog
):
    """CGL-293: as for a deleted set (CGL-84), logged and left for doctor to list."""
    first = await submit(services, tmp_path, text=FIRST)
    await drain(services)
    second = await new_version(services, first, SECOND)
    document = await document_of(db, second)

    def cannot_delete(prefix):
        raise StorageError(f"cannot delete {prefix}: Permission denied")

    monkeypatch.setattr(services.storage, "delete_prefix", cannot_delete)
    await remove(services, second)
    (error,) = [r.getMessage() for r in caplog.records if r.levelname == "ERROR"]
    assert f"projects/{document.project_id}/documents/{document.id}/" in error
    assert "Permission denied" in error
    with pytest.raises(runs.NotFoundError):
        await document_of(db, second)
