"""CGL-286 through the worker: a person corrects an original a model misread in a picture or a
recording, and that passage alone is translated again from it."""

import json
import uuid

import pytest
from sqlalchemy import func, select, update

from coglossa import review, review_summary, scorecard, service
from coglossa.config import CORRECTION_ALTERNATIVE
from coglossa.export.docx import bilingual_docx
from coglossa.export.html import render_html
from coglossa.export.subtitles import translated_subtitles
from coglossa.export.tmx import tmx_bytes
from coglossa.export.xliff import read_xliff, xliff_bytes
from coglossa.llm.types import TransientBackendError
from coglossa.schema import FlagCode, FlagStatus, GlossaryEntry, RevisionSource, RunState
from coglossa.stages.correct import EARLIER_NOTE
from coglossa.store import corrections, runs
from coglossa.store import review as review_store
from coglossa.store.models import (
    CandidateRow,
    LLMCall,
    ReviewEvent,
    SegmentRow,
    SpanRow,
    StageResult,
)
from coglossa.store.outputs import CORRECTED_REASON
from coglossa.store.review import SpanFilter
from coglossa.testing.audio import wav
from coglossa.testing.fake_scorer import FakeScorer
from coglossa.testing.pictures import BLUE, GREEN, PAGE_TEXTS, RED, solid
from coglossa.worker import execute
from tests.conftest import BASE_CONFIG
from tests.worker.conftest import drain, make_services, submit, tasks_sent, uid
from tests.worker.test_versions import lock, unzipped

MODELS = {
    **BASE_CONFIG["models"],
    **{k: {"backend": "fake", "context_window": 32768} for k in ("vision", "ears", "d")},
}
ROLES = {
    **BASE_CONFIG["roles"],
    "ocr": {"model": "vision"},
    "transcribe": {"model": "ears"},
}
CHECKED = {**ROLES, "judge": {"model": "d"}, "roundtrip": {"model": "d"}}
RIGHT = "Le rat dort sur le tapis."  # the page says so; PAGE_TEXTS[RED] is what was read
READ = PAGE_TEXTS[RED]
SWEEP_ON = {"sweep": {"short": True}}


def make(db, fake_backend, tmp_path, *, roles=ROLES, **cfg):
    return make_services(db, fake_backend, tmp_path, models=MODELS, roles=roles, **cfg)


async def upload(svc, data, name="page.png", *, project="scans", **opts):
    options = service.RunOptions(target_lang="en", source_lang="fr", **opts)
    run_id = await service.submit_bytes(
        svc.db, svc.storage, svc.queue, svc.cfg, svc.prompts, name, data, options, project=project
    )
    await drain(svc)
    async with svc.db.session() as s:
        assert (await runs.get_run(s, run_id)).state == RunState.COMPLETE
    return run_id


async def spans(db, run_id):
    return (await review.span_page(db, run_id)).spans


async def ids(db, run_id) -> list[uuid.UUID]:
    return [uid(p.id) for p in await spans(db, run_id)]


async def correct(svc, run_id, span_id, text=RIGHT, *, work=True, **kw):
    detail = await review.correct_original(svc.db, svc.queue, run_id, span_id, text, **kw)
    if work:
        await drain(svc)
        return await review.span_detail(svc.db, run_id, span_id)
    return detail


async def events(db, run_id, action="correct_original"):
    async with db.session() as s:
        rows = await s.scalars(
            select(ReviewEvent)
            .where(ReviewEvent.run_id == run_id, ReviewEvent.action == action)
            .order_by(ReviewEvent.id)
        )
        return [e.payload for e in rows]


async def stage_status(db, run_id, span_id) -> str | None:
    async with db.session() as s:
        row = await runs.get_stage(s, run_id, runs.CORRECT, str(span_id))
        return row.status if row is not None else None


def reading_flags(detail):
    return [f for f in detail.flags if f.code in corrections.READING_FLAGS]


def fail(fake_backend):
    """The next passage gets no translation from either translator."""
    fake_backend.script("translate", *[TransientBackendError("fake: timeout")] * 12)


async def failed_correction(svc, fake_backend, run_id, span_id, **kw):
    fail(fake_backend)
    detail = await correct(svc, run_id, span_id, **kw)
    fake_backend._scripts.clear()
    assert detail.correction is not None and detail.correction.state == "failed"
    return detail


# ---------------------------------------------------------------- the passage is translated again


async def test_a_misread_original_is_corrected_and_only_its_passage_translated_again(
    db, fake_backend, tmp_path
):
    svc = make(db, fake_backend, tmp_path, roles=CHECKED)
    run_id = await upload(svc, solid(BLUE))
    first, second = await ids(db, run_id)
    before = [p.text for p in await spans(db, run_id)]
    assert before == ["[en] Il pleut depuis ce matin.", "[en] Nous partirons demain."]
    start = await review.span_detail(db, run_id, first)
    assert start.can_correct_original and start.correction is None
    assert start.original_as_read is None and not start.original_corrected
    fake_backend.requests.clear()

    text = "Il neige depuis ce matin."
    asked = await correct(
        svc, run_id, first, f"  {text}\n", work=False, base=start.source, user="ana"
    )
    # nothing changes yet: the original and its translation change together
    assert asked.source == start.source and asked.text == start.text
    assert asked.correction.state == "translating" and asked.correction.text == text
    assert [f.status for f in reading_flags(asked)] == [FlagStatus.OPEN]
    assert [j.task for j in svc.queue.jobs] == [service.TASK_CORRECT_PASSAGE]
    await drain(svc)

    done = await review.span_detail(db, run_id, first)
    assert done.source == text and done.original_corrected
    assert done.original_as_read == "Il pleut depuis ce matin."
    assert done.text == f"[en] {text}" and done.correction is None
    assert done.revisions[-1].source is RevisionSource.CORRECTED
    assert done.revisions[-1].before == "[en] Il pleut depuis ce matin."
    assert done.revisions[-1].reason == CORRECTED_REASON
    # every translator, the reviewer and the configured checks, for this passage alone
    sent = [
        json.loads(r.messages[1].content.split("INPUT_JSON:", 1)[1]) for r in fake_backend.requests
    ]
    assert sorted(p["task"] for p in sent) == [
        "back_translate",
        "judge",
        "reconcile",
        "translate",
        "translate",
    ]
    asked_for = {p["translator"]: p for p in sent if p["task"] == "translate"}
    assert all([s["text"] for s in p["segments"]] == [text] for p in asked_for.values())
    assert asked_for["contextual"]["context_after"] == "Nous partirons demain."
    # its versions: the translators' new ones, and the text it had, to pick again
    by_name = {c.translator: c for c in done.candidates}
    assert set(by_name) == {"literal", "contextual", CORRECTION_ALTERNATIVE}
    assert by_name["literal"].text == f"[en] {text}"
    assert by_name[CORRECTION_ALTERNATIVE].text == "[en] Il pleut depuis ce matin."
    assert by_name[CORRECTION_ALTERNATIVE].notes == EARLIER_NOTE
    picked = await review.use_candidate(db, run_id, first, CORRECTION_ALTERNATIVE)
    assert picked.text == "[en] Il pleut depuis ce matin." and picked.source == text
    # the neighbour is as it was
    other = await review.span_detail(db, run_id, second)
    assert other.text == before[1] and len(other.revisions) == 1 and not other.original_corrected
    # who and when, apart from the text as it was read, which never changes
    assert await events(db, run_id) == [
        {
            "user": "ana",
            "before": "Il pleut depuis ce matin.",
            "after": text,
            "as_read": False,
            "applied": True,
        }
    ]
    async with db.session() as s:
        stored = list(await s.scalars(select(SegmentRow.text).order_by(SegmentRow.ordinal)))
        calls = await s.scalar(
            select(func.count()).where(LLMCall.run_id == run_id, LLMCall.chunk_id == str(first))
        )
    assert stored == ["Il pleut depuis ce matin.", "Nous partirons demain."]
    assert calls == 5


async def test_the_reading_flag_is_answered_and_the_review_summary_records_it(
    db, fake_backend, tmp_path
):
    svc = make(db, fake_backend, tmp_path)
    run_id = await upload(svc, solid(RED))
    (span_id,) = await ids(db, run_id)
    await review.edit_span(db, run_id, span_id, "A cat sleeps.", user="ana")
    done = await correct(svc, run_id, span_id, user="ben")
    [flag] = reading_flags(done)
    assert flag.code is FlagCode.READ_FROM_PICTURE and flag.status is FlagStatus.RESOLVED
    assert flag.evidence["resolved_by"] == "correction"
    summary = await review_summary.run_summary(db, run_id)
    assert summary.original_corrected == 1
    # the edit was of a translation of the misread original; nobody checked the new one yet
    assert (summary.edited, summary.checked) == (0, 0)
    [figures] = [f for f in summary.flags if f.code == "read_from_picture"]
    assert (figures.resolved, figures.open) == (1, 0)
    _, data = await review_summary.run_csv(db, run_id)
    header, row = data.decode("utf-8-sig").splitlines()
    assert header.endswith(",carried_over,original_corrected") and row.endswith(",no,yes")
    assert "Read from a picture of the page (fixed by correcting the original)" in row
    assert "ana; ben" in row
    # an edit of the new translation is measured from it
    await review.edit_span(db, run_id, span_id, f"[en] {RIGHT[:-1]}!", user="ana")
    summary = await review_summary.run_summary(db, run_id)
    assert (summary.edited, summary.checked, summary.edit_distance_total) == (1, 1, 1)
    assert (await scorecard.run_scorecard(db, run_id)).passages == 1


async def test_a_correction_of_other_sentences_leaves_the_neighbours_where_they_are(
    db, fake_backend, tmp_path
):
    svc = make(db, fake_backend, tmp_path)
    run_id = await upload(svc, solid(BLUE))
    first, second = await ids(db, run_id)
    text = "Il neige. Il vente. Il gèle."
    done = await correct(svc, run_id, first, text)
    assert done.source == text and done.text == f"[en] {text}"
    page = await spans(db, run_id)
    assert [uid(p.id) for p in page] == [first, second]
    assert [p.source for p in page] == [text, "Nous partirons demain."]
    report = await service.build_report(db, run_id)
    assert [s.text for s in report.spans] == [f"[en] {text}", "[en] Nous partirons demain."]
    assert [s.text for s in report.segments] == [
        "Il pleut depuis ce matin.",
        "Nous partirons demain.",
    ]


async def test_the_checks_run_again_for_the_passage(db, fake_backend, tmp_path):
    svc = make(db, fake_backend, tmp_path)
    run_id = await upload(svc, solid(BLUE))
    first, second = await ids(db, run_id)
    # a changed number and a lost link are found in the new translation, not only at first
    fake_backend.script(
        "reconcile",
        json.dumps(
            {
                "spans": [
                    {
                        "start": "s1",
                        "end": "s1",
                        "text": "It has rained since 9, see here.",
                        "agreement": "agree",
                        "chosen_from": "literal",
                        "rationale": "",
                        "issues": [],
                        "cultural_or_wordplay": False,
                        "proposed_terms": [],
                    }
                ]
            }
        ),
    )
    done = await correct(svc, run_id, first, "Il pleut depuis 7 h, voir https://a.example/x.")
    found = {f.code for f in done.flags if f.status is FlagStatus.OPEN}
    assert {FlagCode.NUMBER_MISMATCH, FlagCode.LITERAL_MISMATCH} <= found
    # untranslated: the answer is the original itself
    same = "La gare de Lyon ouvre demain matin à Paris."
    answer = {
        "start": "s1",
        "end": "s1",
        "text": same,
        "agreement": "agree",
        "chosen_from": "literal",
        "rationale": "",
        "issues": [],
        "cultural_or_wordplay": False,
        "proposed_terms": [],
    }
    fake_backend.script("reconcile", json.dumps({"spans": [answer]}))
    done = await correct(svc, run_id, first, same)
    codes = {f.code for f in done.flags if f.status is FlagStatus.OPEN}
    assert FlagCode.UNTRANSLATED in codes
    assert FlagCode.NUMBER_MISMATCH not in codes  # the earlier translation's flags are gone
    # corrected to what its neighbour says, but translated differently: a repeat
    answer["text"] = "We leave tomorrow."
    fake_backend.script("reconcile", json.dumps({"spans": [answer]}))
    done = await correct(svc, run_id, first, "Nous partirons demain.")
    assert FlagCode.INCONSISTENT_REPEAT in {f.code for f in done.flags}
    other = await review.span_detail(db, run_id, second)
    assert FlagCode.INCONSISTENT_REPEAT in {f.code for f in other.flags}


async def test_a_locked_guide_entry_holds_in_the_new_translation(db, fake_backend, tmp_path):
    svc = make(db, fake_backend, tmp_path, profiles=SWEEP_ON)
    run_id = await upload(svc, solid(RED))
    (span_id,) = await ids(db, run_id)
    await lock(svc, run_id, GlossaryEntry(term="rat", rendering="ratty", locked=True))
    done = await correct(svc, run_id, span_id)
    assert done.text == f"[en] {RIGHT} ratty"
    assert [r.source for r in done.revisions[1:]] == [
        RevisionSource.CORRECTED,
        RevisionSource.SWEEP,
    ]


async def test_with_a_scorer_the_new_translation_is_scored(db, fake_backend, tmp_path):
    svc = make(db, fake_backend, tmp_path, roles=CHECKED)
    svc.scorer = FakeScorer()
    run_id = await upload(svc, solid(RED))
    (span_id,) = await ids(db, run_id)
    done = await correct(svc, run_id, span_id, f"{RIGHT} MISTRANSLATED")
    assert done.judge_errors and done.back_translation == f"[fr] [en] {RIGHT} MISTRANSLATED"
    assert FlagCode.LOW_MEANING in {f.code for f in done.flags}


# ---------------------------------------------------------------- downloads


async def test_the_side_by_side_downloads_show_the_corrected_original_as_corrected(
    db, fake_backend, tmp_path
):
    svc = make(db, fake_backend, tmp_path)
    run_id = await upload(svc, solid(BLUE))
    first, _ = await ids(db, run_id)
    text = "Il neige depuis ce matin."
    await correct(svc, run_id, first, text, user="Ana Lopez")
    report = await service.build_report(db, run_id)
    marked = "Original corrected by a person"
    files = {
        "html": render_html(report),
        "docx": unzipped(bilingual_docx(report)),
        "tmx": tmx_bytes(report).decode(),
        "xliff": xliff_bytes(report, run_id=str(run_id), checked={}).decode(),
    }
    for name, content in files.items():
        assert content.count(marked) == 1, name
        assert text in content and "Il pleut depuis ce matin." not in content, name
        assert "Ana Lopez" not in content, name  # never who
        assert content.index(marked) < content.index(text) < content.index("Nous partirons"), name
    assert "<note>Original corrected by a person</note>\n      <tuv" in files["tmx"]
    assert '<note appliesTo="source">Original corrected by a person</note>' in files["xliff"]
    assert [u.text for u in read_xliff(files["xliff"].encode()).units] == [
        f"[en] {text}",
        "[en] Nous partirons demain.",
    ]


async def test_subtitles_of_a_recording_keep_their_times(db, fake_backend, tmp_path):
    svc = make(db, fake_backend, tmp_path)
    run_id = await upload(svc, wav(), "talk.wav")
    before = translated_subtitles(await service.build_report(db, run_id), b"", "srt").decode()
    first, *_ = await ids(db, run_id)
    detail = await review.span_detail(db, run_id, first)
    assert detail.can_correct_original
    done = await correct(svc, run_id, first, "Bonjour à toutes et à tous.")
    [flag] = reading_flags(done)
    assert flag.code is FlagCode.TRANSCRIBED_FROM_AUDIO and flag.status is FlagStatus.RESOLVED
    after = translated_subtitles(await service.build_report(db, run_id), b"", "srt").decode()
    assert [x for x in after.splitlines() if "-->" in x] == [
        x for x in before.splitlines() if "-->" in x
    ]
    assert "[en] Bonjour à toutes et à tous." in after
    # a corrected passage left without a translation shows the corrected original
    await review.edit_span(db, run_id, first, "x")
    report = await service.build_report(db, run_id)
    report.spans[0].text = ""
    srt = translated_subtitles(report, b"", "srt").decode()
    assert "Bonjour à toutes et à tous." in srt and "[en] Bonjour" not in srt


# ---------------------------------------------------------------- what can be corrected


async def test_only_text_a_model_read_can_be_corrected(db, fake_backend, tmp_path):
    svc = make(db, fake_backend, tmp_path)
    run_id = await submit(svc, tmp_path)
    await drain(svc)
    first, *_ = await ids(db, run_id)
    assert not (await review.span_detail(db, run_id, first)).can_correct_original
    with pytest.raises(service.InvalidRequestError, match="read from a picture"):
        await correct(svc, run_id, first)


async def test_what_a_correction_refuses(db, fake_backend, tmp_path):
    svc = make(db, fake_backend, tmp_path)
    run_id = await upload(svc, solid(RED))
    (span_id,) = await ids(db, run_id)
    with pytest.raises(service.InvalidRequestError, match="must not be empty"):
        await correct(svc, run_id, span_id, " \x00\n")
    with pytest.raises(service.InvalidRequestError, match="already says this"):
        await correct(svc, run_id, span_id, f" {READ} ")
    with pytest.raises(service.PassageChangedError) as changed:
        await correct(svc, run_id, span_id, base="Something older")
    assert changed.value.current_text == READ
    async with db.session() as s, s.begin():
        await s.execute(update(runs.Run).values(state=RunState.SWEEPING.value))
    with pytest.raises(service.InvalidRunStateError):
        await correct(svc, run_id, span_id)
    assert await events(db, run_id) == []


async def test_a_waiting_passage_cant_be_changed(db, fake_backend, tmp_path):
    svc = make(db, fake_backend, tmp_path)
    run_id = await upload(svc, solid(BLUE))
    first, second = await ids(db, run_id)
    report = await service.build_report(db, run_id)
    sheet = xliff_bytes(report, run_id=str(run_id), checked={})
    flag_id = (await review.span_detail(db, run_id, first)).flags[0].id
    waiting = await correct(svc, run_id, first, "Il neige.", work=False)
    busy = "being translated again"
    with pytest.raises(service.ConflictError, match=busy):
        await review.edit_span(db, run_id, first, "x")
    with pytest.raises(service.ConflictError, match=busy):
        await review.use_candidate(db, run_id, first, "literal")
    with pytest.raises(service.ConflictError, match=busy):
        await review.accept_span(db, run_id, first)
    with pytest.raises(service.ConflictError, match=busy):
        await review.use_everywhere(db, run_id, first)
    with pytest.raises(service.ConflictError, match=busy):
        await review.set_flag_status(db, run_id, flag_id, FlagStatus.ACCEPTED)
    with pytest.raises(service.ConflictError, match=busy):
        await correct(svc, run_id, first, "Il grêle.")
    file = read_xliff(sheet.decode().replace("[en] Il", "[en] It").encode())
    imported = await review.import_xliff(db, run_id, file)
    assert [r.code for r in imported.refused] == ["being_translated"]
    # the same correction sent again only queues the work again
    again = await correct(svc, run_id, first, "Il neige.", work=False)
    assert again.correction == waiting.correction and len(await events(db, run_id)) == 1
    await review.edit_span(db, run_id, second, "We leave.")  # another passage is free
    await drain(svc)
    assert (await review.span_detail(db, run_id, first)).text == "[en] Il neige."


async def test_use_everywhere_leaves_out_a_waiting_passage(db, fake_backend, tmp_path):
    svc = make(db, fake_backend, tmp_path)
    one = await upload(svc, solid(RED), "a.png")
    two = await upload(svc, solid(RED), "b.png")
    (a,), (b,) = await ids(db, one), await ids(db, two)
    await review.edit_span(db, one, a, "A cat sleeps on the rug.")
    await correct(svc, two, b, work=False)
    used = await review.use_everywhere(db, one, a)
    assert used.changed == 0
    assert (await review.span_detail(db, two, b)).text == f"[en] {READ}"


# ---------------------------------------------------------------- corrected again, or put back


async def test_a_second_correction_replaces_the_first_and_as_read_puts_the_flag_back(
    db, fake_backend, tmp_path
):
    svc = make(db, fake_backend, tmp_path)
    run_id = await upload(svc, solid(RED))
    (span_id,) = await ids(db, run_id)
    await correct(svc, run_id, span_id)
    done = await correct(svc, run_id, span_id, "Un rat dort.", base=RIGHT)
    assert done.source == "Un rat dort." and done.text == "[en] Un rat dort."
    assert done.original_as_read == READ
    assert [c.text for c in done.candidates if c.translator == CORRECTION_ALTERNATIVE] == [
        f"[en] {RIGHT}"
    ]
    back = await correct(svc, run_id, span_id, READ.replace(" ", "  "))
    assert not back.original_corrected and back.source == READ and back.original_as_read is None
    assert [f.status for f in reading_flags(back)] == [FlagStatus.OPEN]
    assert "resolved_by" not in reading_flags(back)[0].evidence
    assert [e["as_read"] for e in await events(db, run_id)] == [False, False, True]
    summary = await review_summary.run_summary(db, run_id)
    assert summary.original_corrected == 0
    assert "Original corrected" not in render_html(await service.build_report(db, run_id))


async def test_search_finds_the_corrected_original_and_not_the_misread_one(
    db, fake_backend, tmp_path
):
    svc = make(db, fake_backend, tmp_path)
    run_id = await upload(svc, solid(BLUE))
    first, _ = await ids(db, run_id)
    await correct(svc, run_id, first, "Il gèle à pierre fendre.")
    await review.edit_span(db, run_id, first, "It is freezing hard.")

    async def found(text):
        page = await review.span_page(db, run_id, SpanFilter(text=text))
        return [uid(p.id) for p in page.spans]

    assert await found("pierre fendre") == [first]
    assert await found("depuis ce matin") == []
    assert len(await found("partirons")) == 1


# ---------------------------------------------------------------- when it fails


async def test_a_failed_correction_keeps_the_passage_and_can_be_sent_again(
    db, fake_backend, tmp_path
):
    svc = make(db, fake_backend, tmp_path)
    run_id = await upload(svc, solid(RED))
    (span_id,) = await ids(db, run_id)
    failed = await failed_correction(svc, fake_backend, run_id, span_id)
    assert failed.source == READ and failed.text == f"[en] {READ}"
    assert failed.correction.text == RIGHT
    assert [f.status for f in reading_flags(failed)] == [FlagStatus.OPEN]
    progress = await service.run_progress(db, run_id)
    assert progress.state == RunState.COMPLETE  # no error of the run
    done = await correct(svc, run_id, span_id)
    assert done.source == RIGHT and done.text == f"[en] {RIGHT}"
    assert len(await events(db, run_id)) == 1


async def test_a_failed_correction_can_be_replaced_even_by_the_original_as_read(
    db, fake_backend, tmp_path
):
    svc = make(db, fake_backend, tmp_path)
    run_id = await upload(svc, solid(RED))
    (span_id,) = await ids(db, run_id)
    await failed_correction(svc, fake_backend, run_id, span_id)
    back = await correct(svc, run_id, span_id, READ)
    assert back.correction is None and back.source == READ and not back.original_corrected


@pytest.mark.parametrize("how", ["edit", "choose", "accept"])
async def test_after_a_failure_a_persons_own_translation_puts_the_correction_in_force(
    db, fake_backend, tmp_path, how
):
    svc = make(db, fake_backend, tmp_path)
    run_id = await upload(svc, solid(RED))
    (span_id,) = await ids(db, run_id)
    await failed_correction(svc, fake_backend, run_id, span_id)
    if how == "edit":
        done = await review.edit_span(db, run_id, span_id, "The rat sleeps.", user="ana")
        assert done.text == "The rat sleeps."
    elif how == "choose":
        await review.use_candidate(db, run_id, span_id, "literal", user="ana")
    else:
        await review.accept_span(db, run_id, span_id, user="ana")
    done = await review.span_detail(db, run_id, span_id)
    assert done.source == RIGHT and done.original_corrected and done.correction is None
    assert [f.status for f in reading_flags(done)] == [FlagStatus.RESOLVED]
    summary = await review_summary.run_summary(db, run_id)
    assert (summary.original_corrected, summary.checked) == (1, 1)


async def test_after_a_failure_a_translation_of_the_misread_original_leaves_the_correction(
    db, fake_backend, tmp_path
):
    svc = make(db, fake_backend, tmp_path)
    one = await upload(svc, solid(RED), "a.png")
    two = await upload(svc, solid(RED), "b.png")
    (first,), (second,) = await ids(db, one), await ids(db, two)
    await failed_correction(svc, fake_backend, one, first)
    await failed_correction(svc, fake_backend, two, second)
    # the file a translator worked in showed the original as it was read
    report = await service.build_report(db, one)
    sheet = xliff_bytes(report, run_id=str(one), checked={}).decode()
    assert READ in sheet and RIGHT not in sheet
    sheet = sheet.replace(f"[en] {READ}", "A cat sleeps on the rug.")
    assert (await review.import_xliff(db, one, read_xliff(sheet.encode()))).changed == 1
    # and so did the passage whose translation is used for the same original elsewhere
    assert (await review.use_everywhere(db, one, first)).changed == 1
    for run_id, span_id in ((one, first), (two, second)):
        done = await review.span_detail(db, run_id, span_id)
        assert (done.source, done.text) == (READ, "A cat sleeps on the rug.")
        assert done.correction is not None and done.correction.state == "failed"
        assert [f.status for f in reading_flags(done)] == [FlagStatus.OPEN]


async def test_an_unexpected_failure_or_a_failed_save_ends_as_failed(
    db, fake_backend, tmp_path, monkeypatch
):
    svc = make(db, fake_backend, tmp_path)
    run_id = await upload(svc, solid(RED))
    (span_id,) = await ids(db, run_id)

    async def broken(*args, **kwargs):
        raise RuntimeError("boom")

    with monkeypatch.context() as m:
        m.setattr(execute, "translate_corrected", broken)
        assert (await correct(svc, run_id, span_id)).correction.state == "failed"
    with monkeypatch.context() as m:
        m.setattr(execute.outputs, "save_corrected", broken)
        assert (await correct(svc, run_id, span_id)).correction.state == "failed"
    done = await correct(svc, run_id, span_id)
    assert done.source == RIGHT and len(done.revisions) == 2


async def test_a_run_whose_settings_cant_be_read_anymore_does_not_lock_the_passage(
    db, fake_backend, tmp_path
):
    svc = make(db, fake_backend, tmp_path)
    run_id = await upload(svc, solid(RED))
    (span_id,) = await ids(db, run_id)
    async with db.session() as s, s.begin():
        run = await runs.get_run(s, run_id)
        run.config_snapshot = {**run.config_snapshot, "retired_section": {"x": 1}}
    assert (await correct(svc, run_id, span_id)).correction.state == "failed"
    assert (await review.edit_span(db, run_id, span_id, "The rat sleeps.")).source == RIGHT


async def test_a_correction_whose_job_was_lost_can_be_sent_again(db, fake_backend, tmp_path):
    svc = make(db, fake_backend, tmp_path)
    run_id = await upload(svc, solid(RED))
    (span_id,) = await ids(db, run_id)
    await correct(svc, run_id, span_id, work=False)
    assert svc.queue.pop() is not None  # never done
    await drain(svc)
    waiting = await review.span_detail(db, run_id, span_id)
    assert waiting.correction.state == "translating"
    done = await correct(svc, run_id, span_id, waiting.correction.text, base=waiting.source)
    assert done.source == RIGHT and done.correction is None
    assert len(await events(db, run_id)) == 1


# ---------------------------------------------------------------- jobs, rechecks and retries


@pytest.mark.parametrize("changes", [1, 5])
async def test_a_guide_rule_locked_meanwhile_holds_in_the_new_translation(
    db, fake_backend, tmp_path, monkeypatch, changes
):
    """A recheck that starts and ends while the passage is translated sees the old one only."""
    svc = make(db, fake_backend, tmp_path, profiles=SWEEP_ON)
    run_id = await upload(svc, solid(RED))
    (span_id,) = await ids(db, run_id)
    await correct(svc, run_id, span_id, work=False)
    real = execute.translate_corrected
    enforced = []

    async def raced(*args, **kwargs):
        done = await real(*args, **kwargs)
        enforced.append([g.rendering for g in kwargs["enforce"].glossary if g.locked])
        if len(enforced) <= changes:
            entry = GlossaryEntry(term="rat", rendering=f"ratty{len(enforced)}", locked=True)
            await lock(svc, run_id, entry)
            await service.rerun_sweep(db, svc.queue, run_id)
            await execute.finish_run(svc, run_id)
        return done

    monkeypatch.setattr(execute, "translate_corrected", raced)
    await drain(svc)
    done = await review.span_detail(db, run_id, span_id)
    assert done.correction is None and done.source == RIGHT
    assert [r.source for r in done.revisions].count(RevisionSource.CORRECTED) == 1
    # as often as a sweep runs again for a guide that keeps changing
    assert enforced == [[], ["ratty1"], ["ratty2"]][: changes + 1]


async def test_a_late_second_job_changes_nothing(db, fake_backend, tmp_path):
    svc = make(db, fake_backend, tmp_path)
    run_id = await upload(svc, solid(RED))
    (span_id,) = await ids(db, run_id)
    done = await correct(svc, run_id, span_id)
    fake_backend.requests.clear()
    await execute.correct_passage(svc, run_id, span_id)
    assert tasks_sent(fake_backend) == []
    assert await review.span_detail(db, run_id, span_id) == done


async def test_two_jobs_at_once_save_one_translation(db, fake_backend, tmp_path, monkeypatch):
    svc = make(db, fake_backend, tmp_path)
    run_id = await upload(svc, solid(RED))
    (span_id,) = await ids(db, run_id)
    await correct(svc, run_id, span_id, work=False)
    real = execute.translate_corrected

    async def raced(*args, **kwargs):
        monkeypatch.setattr(execute, "translate_corrected", real)
        await execute.correct_passage(svc, run_id, span_id)  # the other delivery finishes first
        return await real(*args, **kwargs)

    monkeypatch.setattr(execute, "translate_corrected", raced)
    await drain(svc)
    done = await review.span_detail(db, run_id, span_id)
    assert [r.source for r in done.revisions] == [RevisionSource.ENGINE, RevisionSource.CORRECTED]
    assert len(done.candidates) == 3


async def test_a_correction_made_before_a_recheck_waits_for_it(db, fake_backend, tmp_path):
    svc = make(db, fake_backend, tmp_path, profiles=SWEEP_ON)
    run_id = await upload(svc, solid(RED))
    (span_id,) = await ids(db, run_id)
    await correct(svc, run_id, span_id, work=False)
    job = svc.queue.pop()
    assert job is not None and job.task == service.TASK_CORRECT_PASSAGE
    await service.rerun_sweep(db, svc.queue, run_id)
    fake_backend.requests.clear()
    await execute.run_job(svc, job.task, job.kwargs)  # the run is being swept: left alone
    assert "translate" not in tasks_sent(fake_backend)
    assert await stage_status(db, run_id, span_id) == runs.RUNNING
    await drain(svc)  # the recheck ends, queues it again, and it is translated
    done = await review.span_detail(db, run_id, span_id)
    assert done.source == RIGHT and done.text == f"[en] {RIGHT}"
    # another recheck reopens what the sweep resolved, never what the correction answered
    await service.rerun_sweep(db, svc.queue, run_id)
    await drain(svc)
    done = await review.span_detail(db, run_id, span_id)
    assert [f.status for f in reading_flags(done)] == [FlagStatus.RESOLVED]


async def test_a_save_after_a_recheck_replaces_the_text_the_passage_has_then(
    db, fake_backend, tmp_path, monkeypatch
):
    svc = make(db, fake_backend, tmp_path, profiles=SWEEP_ON)
    run_id = await upload(svc, solid(RED))
    (span_id,) = await ids(db, run_id)
    await correct(svc, run_id, span_id, work=False)
    real = execute.translate_corrected

    async def slow(*args, **kwargs):
        done = await real(*args, **kwargs)
        async with db.session() as s, s.begin():  # a recheck came and went meanwhile
            s.add(
                execute.outputs.RevisionRow(
                    span_id=span_id,
                    source=RevisionSource.SWEEP.value,
                    before=f"[en] {READ}",
                    after="[en] swept",
                    reason="recheck",
                )
            )
        return done

    monkeypatch.setattr(execute, "translate_corrected", slow)
    await drain(svc)
    done = await review.span_detail(db, run_id, span_id)
    assert done.revisions[-1].before == "[en] swept" and done.text == f"[en] {RIGHT}"


async def test_a_passage_translated_again_is_no_longer_a_persons_text(db, fake_backend, tmp_path):
    svc = make(db, fake_backend, tmp_path)
    run_id = await upload(svc, solid(RED))
    (span_id,) = await ids(db, run_id)

    async def edited():
        async with db.session() as s:
            stats = await review_store.review_stats(s, run_id)
        summary = await review_summary.run_summary(db, run_id)
        return (await spans(db, run_id))[0].edited, stats.edited_spans, summary.edited

    await review.edit_span(db, run_id, span_id, "A cat sleeps.")
    assert await edited() == (True, 1, 1)
    await correct(svc, run_id, span_id)
    assert await edited() == (False, 0, 0)
    await review.edit_span(db, run_id, span_id, "The rat sleeps.")
    assert await edited() == (True, 1, 1)


async def test_retrying_a_run_forgets_the_corrections_of_the_chunks_it_does_again(
    db, fake_backend, tmp_path
):
    svc = make(db, fake_backend, tmp_path)
    run_id = await upload(svc, solid(BLUE))
    first, second = await ids(db, run_id)
    await correct(svc, run_id, first)
    await correct(svc, run_id, second, "Nous restons.", work=False)
    late = svc.queue.pop()
    async with db.session() as s, s.begin():
        (await runs.get_run(s, run_id)).state = RunState.COMPLETE_WITH_ERRORS.value
        await s.execute(
            update(StageResult)
            .where(StageResult.run_id == run_id, StageResult.stage == "score")
            .values(error_count=1)
        )
    await service.retry_run(db, svc.queue, run_id)
    await execute.run_job(svc, late.task, late.kwargs)
    await drain(svc)
    assert [p.text for p in await spans(db, run_id)] == [
        "[en] Il pleut depuis ce matin.",
        "[en] Nous partirons demain.",
    ]
    assert await events(db, run_id) == []
    async with db.session() as s:
        stages = set(await s.scalars(select(StageResult.stage).where(StageResult.run_id == run_id)))
        assert (await runs.get_run(s, run_id)).state == RunState.COMPLETE
    assert runs.CORRECT not in stages


async def test_a_retry_of_the_chunk_forgets_its_corrections(db, fake_backend, tmp_path):
    svc = make(db, fake_backend, tmp_path)
    run_id = await upload(svc, solid(RED))
    (span_id,) = await ids(db, run_id)
    await failed_correction(svc, fake_backend, run_id, span_id)
    async with db.session() as s, s.begin():
        chunk_id = await s.scalar(select(SpanRow.chunk_id).where(SpanRow.id == span_id))
        await corrections.delete_jobs(s, run_id, [chunk_id])
        left = await s.scalars(select(StageResult.stage).where(StageResult.run_id == run_id))
    assert runs.CORRECT not in set(left)


async def test_a_job_of_an_unknown_correction_does_nothing(db, fake_backend, tmp_path):
    svc = make(db, fake_backend, tmp_path)
    run_id = await upload(svc, solid(RED))
    (span_id,) = await ids(db, run_id)
    await execute.correct_passage(svc, run_id, span_id)
    async with db.session() as s:
        assert await s.scalar(select(func.count()).select_from(CandidateRow)) == 2


# ---------------------------------------------------------------- a new version of the file


async def next_version(svc, run_id, data, name="page.png"):
    async with svc.db.session() as s:
        document_id = (await runs.get_run(s, run_id)).document_id
    ids = await service.submit_version(
        svc.db, svc.storage, svc.queue, svc.cfg, svc.prompts, document_id, name, data
    )
    await drain(svc)
    return ids[0]


async def _corrected_and_checked(svc, text):
    run_id = await upload(svc, solid(BLUE))
    p1, p2 = await ids(svc.db, run_id)
    await correct(svc, run_id, p1, text)
    await review.accept_span(svc.db, run_id, p1, user="ana")
    await review.accept_span(svc.db, run_id, p2, user="ana")
    return run_id


async def test_a_new_version_read_the_same_way_does_not_keep_a_corrected_passage(
    db, fake_backend, tmp_path
):
    svc = make(db, fake_backend, tmp_path)
    first = await _corrected_and_checked(svc, "Il neige depuis ce matin. Il gèle.")
    second = await next_version(svc, first, solid(BLUE))
    page = await spans(db, second)
    assert [p.source for p in page] == ["Il pleut depuis ce matin.", "Nous partirons demain."]
    assert [p.carried_from is not None for p in page] == [False, True]
    assert page[0].text == "[en] Il pleut depuis ce matin." and not page[0].original_corrected
    new = await review.span_detail(db, second, uid(page[0].id))
    assert [f.status for f in reading_flags(new)] == [FlagStatus.OPEN]


async def test_a_new_version_that_says_what_the_correction_says_keeps_the_passage(
    db, fake_backend, tmp_path, monkeypatch
):
    svc = make(db, fake_backend, tmp_path)
    text = "Il neige depuis ce matin. Il gèle."
    first = await _corrected_and_checked(svc, text)
    monkeypatch.setitem(PAGE_TEXTS, GREEN, f"{text}\n\nNous partirons demain.")
    second = await next_version(svc, first, solid(GREEN))
    page = await spans(db, second)
    assert [p.source for p in page] == [text, "Nous partirons demain."]
    assert all(p.carried_from is not None for p in page)
    kept = await review.span_detail(db, second, uid(page[0].id))
    # its own reading is still to be checked against the picture
    assert [f.status for f in reading_flags(kept)] == [FlagStatus.OPEN]
    assert not kept.original_corrected and kept.can_correct_original


async def test_a_carried_passage_corrected_is_carried_no_more(db, fake_backend, tmp_path):
    svc = make(db, fake_backend, tmp_path)
    first = await upload(svc, solid(RED))
    await review.accept_span(db, first, (await ids(db, first))[0], user="ana")
    second = await next_version(svc, first, solid(RED))
    (span_id,) = await ids(db, second)
    assert (await review.span_detail(db, second, span_id)).carried_from is not None
    await correct(svc, second, span_id)
    done = await review.span_detail(db, second, span_id)
    assert done.carried_from is None and done.source == RIGHT
    # its note to check the original was answered here, not in the version it came from
    summary = await review_summary.run_summary(db, second)
    assert summary.original_corrected == 1
    assert [(f.resolved, f.open) for f in summary.flags] == [(1, 0)]
