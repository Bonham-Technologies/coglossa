"""CGL-113 across a set: when a file finishes its passages are compared with the set's finished
files in its language, and "Use this version everywhere" gives every passage with the same
original one translation, as reviewers' edits, and clears the flags."""

import uuid

import pytest
from sqlalchemy import select

from coglossa import review, service
from coglossa.schema import (
    Flag,
    FlagCode,
    FlagStatus,
    InlineMark,
    MarkKind,
    RevisionSource,
    RunState,
    SpanFormatting,
)
from coglossa.store import repeats, runs
from coglossa.store.models import FlagRow, ReviewEvent, RevisionRow, SpanScoreRow
from coglossa.testing.seed import seed_formatting, seed_run

REPEAT = FlagCode.INCONSISTENT_REPEAT


async def _finish(db, run_id):
    """What the worker does when a file finishes (worker.execute._sweep_and_finish)."""
    async with db.session() as s, s.begin():
        run = await runs.get_run(s, run_id, lock=True)
        run.state = RunState.COMPLETE
        await repeats.refresh(s, run)


async def _set_text(db, span_id, text):
    """A translation as the engine left it, for a file that is not open for review."""
    async with db.session() as s, s.begin():
        s.add(RevisionRow(span_id=span_id, source="engine", before=None, after=text, reason="t"))


async def _repeats(db, run_id, span_id):
    detail = await review.span_detail(db, run_id, span_id)
    return [f for f in detail.flags if f.code is REPEAT]


async def _two_files(db, second="Chapter 1"):
    a = await seed_run(db, filename="a.txt")
    b = await seed_run(db, filename="b.txt")
    await review.edit_span(db, b.run_id, b.span_ids[0], second)
    await _finish(db, b.run_id)
    return a, b


async def test_a_file_that_finishes_flags_its_passages_and_those_of_finished_files(db):
    a, b = await _two_files(db)
    [mine] = await _repeats(db, b.run_id, b.span_ids[0])
    [theirs] = await _repeats(db, a.run_id, a.span_ids[0])
    assert mine.status is FlagStatus.OPEN
    assert mine.explanation == (
        "The same original is translated differently elsewhere: “Chapter One” (passage 1 of a.txt)."
    )
    assert mine.evidence == {
        "source": "Chapitre un",
        "others": [
            {
                "text": "Chapter One",
                "count": 1,
                "places": [
                    {
                        "number": 1,
                        "span_id": str(a.span_ids[0]),
                        "run_id": str(a.run_id),
                        "file": "a.txt",
                    }
                ],
            }
        ],
    }
    assert "“Chapter 1” (passage 1 of b.txt)" in theirs.explanation
    # finishing again changes nothing: the same flags stay, never a second one
    await _finish(db, a.run_id)
    assert await _repeats(db, b.run_id, b.span_ids[0]) == [mine]
    # the other passages agree, and the scores stay as they were
    for seeded in (a, b):
        for span_id in seeded.span_ids[1:]:
            assert await _repeats(db, seeded.run_id, span_id) == []
    async with db.session() as s:
        rows = await s.execute(
            select(SpanScoreRow.span_id, SpanScoreRow.meaning).where(
                SpanScoreRow.span_id.in_(a.span_ids)
            )
        )
        # a mapping, not a list: without ORDER BY the rows come back in any order (CGL-154)
        scores = dict(rows.all())
        assert [scores[span_id] for span_id in a.span_ids] == [92.0, 55.0, None]


async def test_only_finished_files_in_the_same_language_are_compared(db):
    a = await seed_run(db, filename="a.txt")
    late = await seed_run(db, filename="late.txt", state=RunState.TRANSLATING)
    other = await seed_run(db, filename="de.txt", target_lang="de")
    await _set_text(db, late.span_ids[0], "Chapter 1")
    await _set_text(db, other.span_ids[0], "Kapitel eins")
    await _finish(db, a.run_id)
    assert await _repeats(db, a.run_id, a.span_ids[0]) == []
    assert await _repeats(db, late.run_id, late.span_ids[0]) == []
    # the later file finishes: the earlier one's passage now conflicts and is flagged too
    await _finish(db, late.run_id)
    assert len(await _repeats(db, a.run_id, a.span_ids[0])) == 1
    assert len(await _repeats(db, late.run_id, late.span_ids[0])) == 1
    assert await _repeats(db, other.run_id, other.span_ids[0]) == []


async def test_a_conflict_that_is_gone_loses_its_open_flag_and_a_decided_one_stays(db):
    a, b = await _two_files(db)
    [flag] = await _repeats(db, a.run_id, a.span_ids[0])
    await review.set_flag_status(db, a.run_id, flag.id, FlagStatus.DISMISSED, reason="both fine")
    # another file adds a third version: the open flag's evidence follows, the dismissed one stays
    c = await seed_run(db, filename="c.txt")
    await review.edit_span(db, c.run_id, c.span_ids[0], "Chapter I")
    await _finish(db, c.run_id)
    [kept] = await _repeats(db, a.run_id, a.span_ids[0])
    assert (kept.id, kept.status) == (flag.id, FlagStatus.DISMISSED)
    [updated] = await _repeats(db, b.run_id, b.span_ids[0])
    assert [o["text"] for o in updated.evidence["others"]] == ["Chapter One", "Chapter I"]
    # the conflict is gone once every file reads the same: the open flags go
    await review.edit_span(db, b.run_id, b.span_ids[0], "Chapter One")
    await review.edit_span(db, c.run_id, c.span_ids[0], "Chapter One")
    await _finish(db, c.run_id)
    assert await _repeats(db, b.run_id, b.span_ids[0]) == []
    assert await _repeats(db, c.run_id, c.span_ids[0]) == []
    assert len(await _repeats(db, a.run_id, a.span_ids[0])) == 1  # dismissed, kept


async def test_use_this_version_everywhere_edits_each_other_passage_and_clears_the_flags(db):
    a, b = await _two_files(db, second="Chapter 1.")
    c = await seed_run(db, filename="c.txt")
    await review.edit_span(db, c.run_id, c.span_ids[0], "Chapter one")
    await _finish(db, c.run_id)
    used = await review.use_everywhere(db, a.run_id, a.span_ids[0], base="Chapter One", user="ana")
    assert (used.changed, used.files) == (2, 2)
    assert used.span.text == "Chapter One"
    assert [f for f in used.span.flags if f.code is REPEAT] == []
    # each passage keeps its own final punctuation, and the change is a reviewer's edit
    b1 = await review.span_detail(db, b.run_id, b.span_ids[0])
    assert b1.text == "Chapter One." and b1.edited
    last = b1.revisions[-1]
    assert (last.source, last.before, last.reason) == (
        RevisionSource.USER,
        "Chapter 1.",
        "used the translation of passage 1 of a.txt",
    )
    assert (await review.span_detail(db, c.run_id, c.span_ids[0])).text == "Chapter One"
    for seeded in (a, b, c):
        assert await _repeats(db, seeded.run_id, seeded.span_ids[0]) == []
    async with db.session() as s:
        events = list(
            await s.scalars(
                select(ReviewEvent).where(ReviewEvent.run_id == b.run_id).order_by(ReviewEvent.id)
            )
        )
    assert [(e.action, e.payload["user"], e.payload["after"]) for e in events][-1] == (
        "edit",
        "ana",
        "Chapter One.",
    )
    # nothing left to change: the action says so and writes nothing
    again = await review.use_everywhere(db, a.run_id, a.span_ids[0])
    assert (again.changed, again.files) == (0, 0)


async def test_use_everywhere_flags_a_formatted_passage_it_changes(db):
    """CGL-169: a passage that had formatting and takes another passage's translation is plain
    in the downloads now, so it says so; the passage whose version was used keeps its own."""
    a, b = await _two_files(db, second="Chapter 1.")
    formatting = SpanFormatting(
        text="Chapter 1.", marks=[InlineMark(start=0, end=7, kind=MarkKind.ITALIC)]
    )
    await seed_formatting(db, b.span_ids[0], formatting)
    await seed_formatting(db, a.span_ids[0], formatting.model_copy(update={"text": "Chapter One"}))
    used = await review.use_everywhere(db, a.run_id, a.span_ids[0])
    assert used.changed == 1
    assert [f for f in used.span.flags if f.code is FlagCode.FORMATTING_LOST] == []
    b1 = await review.span_detail(db, b.run_id, b.span_ids[0])
    assert b1.text == "Chapter One."
    lost = [f for f in b1.flags if f.code is FlagCode.FORMATTING_LOST]
    assert [f.status for f in lost] == [FlagStatus.OPEN]


async def test_use_everywhere_within_one_file_names_the_passage_only(db):
    a = await seed_run(db, filename="a.txt")
    # the first and last passages of one file share an original
    async with db.session() as s, s.begin():
        from coglossa.store.models import SegmentRow

        row = await s.scalar(
            select(SegmentRow).where(
                SegmentRow.document_id == a.document_id, SegmentRow.segment_id == "s4"
            )
        )
        row.text = "Chapitre un"
    await _finish(db, a.run_id)
    assert len(await _repeats(db, a.run_id, a.span_ids[2])) == 1
    used = await review.use_everywhere(db, a.run_id, a.span_ids[2])
    assert (used.changed, used.files) == (1, 1)
    first = await review.span_detail(db, a.run_id, a.span_ids[0])
    assert first.text == "End" and first.revisions[-1].reason == "used the translation of passage 3"
    assert await _repeats(db, a.run_id, a.span_ids[0]) == []


async def test_use_everywhere_is_refused_on_a_stale_base_or_an_unfinished_run(db):
    a, _ = await _two_files(db)
    with pytest.raises(service.PassageChangedError):
        await review.use_everywhere(db, a.run_id, a.span_ids[0], base="Chapter Two")
    busy = await seed_run(db, filename="busy.txt", state=RunState.SWEEPING)
    with pytest.raises(service.InvalidRunStateError):
        await review.use_everywhere(db, busy.run_id, busy.span_ids[0])
    with pytest.raises(runs.NotFoundError):
        await review.use_everywhere(db, a.run_id, uuid.uuid4())
    async with db.session() as s:
        flags = await s.scalars(select(FlagRow).where(FlagRow.code == REPEAT.value))
        assert len(list(flags)) == 2  # nothing was changed


async def test_a_passage_left_as_written_changes_nothing(db):
    a, b = await _two_files(db)
    async with db.session() as s, s.begin():
        from coglossa.store.models import SpanRow

        row = await s.get(SpanRow, a.span_ids[0])
        row.kept = "code"
    used = await review.use_everywhere(db, a.run_id, a.span_ids[0])
    assert (used.changed, used.files) == (0, 0)
    # the refresh that follows no longer compares it, so the other file's flag clears
    assert await _repeats(db, b.run_id, b.span_ids[0]) == []


async def test_a_flag_decided_while_another_file_finishes_is_left_as_decided(db):
    # a file finishing locks only its own run, so a person can dismiss a flag of another file
    # between the check reading the flags and writing them: the decision stands
    a, b = await _two_files(db)
    [flag] = await _repeats(db, a.run_id, a.span_ids[0])
    async with db.session() as s, s.begin():
        stale = await repeats.load(s, await repeats.members(s, await runs.get_run(s, b.run_id)))
        await review.set_flag_status(db, a.run_id, flag.id, FlagStatus.DISMISSED, reason="fine")
        # the check, having read the flag open, finds the conflict gone (an edit since, CGL-153)
        await repeats.sync_flag(s, a.span_ids[0], None, stale.flags[a.span_ids[0]])
    [kept] = await _repeats(db, a.run_id, a.span_ids[0])
    assert (kept.id, kept.status) == (flag.id, FlagStatus.DISMISSED)
    # and an open flag's evidence is not rewritten onto a decided one either
    wanted = Flag(code=REPEAT, explanation="changed", evidence={"source": "x", "others": []})
    async with db.session() as s, s.begin():
        stale = await repeats.load(s, await repeats.members(s, await runs.get_run(s, b.run_id)))
        [row] = stale.flags[b.span_ids[0]]
        await review.set_flag_status(db, b.run_id, row.id, FlagStatus.ACCEPTED)
        await repeats.sync_flag(s, b.span_ids[0], wanted, [row])
    [accepted] = await _repeats(db, b.run_id, b.span_ids[0])
    assert accepted.status is FlagStatus.ACCEPTED and accepted.explanation != "changed"


# CGL-153: a reviewer's change of a passage brings the set's flags up to date at once


async def _others(db, run_id, span_id):
    [flag] = await _repeats(db, run_id, span_id)
    return [o["text"] for o in flag.evidence["others"]]


async def test_an_edit_that_adds_a_version_flags_the_passages_and_updates_the_evidence(db):
    a = await seed_run(db, filename="a.txt")
    b = await seed_run(db, filename="b.txt")
    c = await seed_run(db, filename="c.txt")
    for seeded in (a, b, c):
        await _finish(db, seeded.run_id)
    assert await _repeats(db, a.run_id, a.span_ids[0]) == []  # every file reads the same
    # an edit makes a second version: the passages are flagged without another file finishing
    await review.edit_span(db, b.run_id, b.span_ids[0], "Chapter 1")
    assert await _others(db, a.run_id, a.span_ids[0]) == ["Chapter 1"]
    assert await _others(db, b.run_id, b.span_ids[0]) == ["Chapter One"]
    # a third version: the others' evidence follows
    await review.edit_span(db, c.run_id, c.span_ids[0], "Chapter I")
    assert await _others(db, a.run_id, a.span_ids[0]) == ["Chapter 1", "Chapter I"]
    assert await _others(db, b.run_id, b.span_ids[0]) == ["Chapter One", "Chapter I"]


async def test_an_edit_or_a_translators_version_that_makes_them_match_clears_the_open_flags(db):
    a, b = await _two_files(db)
    c = await seed_run(db, filename="c.txt")
    await review.edit_span(db, c.run_id, c.span_ids[0], "Chapter I")
    await _finish(db, c.run_id)
    [decided] = await _repeats(db, c.run_id, c.span_ids[0])
    await review.set_flag_status(db, c.run_id, decided.id, FlagStatus.DISMISSED, reason="fine")
    # b's edit leaves two versions: a's evidence loses b's, and c's dismissed flag stays
    await review.edit_span(db, b.run_id, b.span_ids[0], "Chapter One")
    assert await _others(db, a.run_id, a.span_ids[0]) == ["Chapter I"]
    assert await _others(db, b.run_id, b.span_ids[0]) == ["Chapter I"]
    # c takes the contextual translator's version, "Chapter One": every version matches
    used = await review.use_candidate(db, c.run_id, c.span_ids[0], "contextual")
    assert used.text == "Chapter One"
    assert await _repeats(db, a.run_id, a.span_ids[0]) == []
    assert await _repeats(db, b.run_id, b.span_ids[0]) == []
    [kept] = [f for f in used.flags if f.code is REPEAT]  # the person's decision stands
    assert (kept.id, kept.status, kept.explanation) == (
        decided.id,
        FlagStatus.DISMISSED,
        decided.explanation,
    )


async def test_an_xliff_upload_that_makes_them_match_clears_the_open_flags(db):
    from coglossa.export.xliff import read_xliff
    from tests.test_review_xliff import _download, _edit

    a, b = await _two_files(db)
    edited = _edit(await _download(db, b.run_id), p1="Chapter One")
    result = await review.import_xliff(db, b.run_id, read_xliff(edited))
    assert result.changed == 1
    assert await _repeats(db, a.run_id, a.span_ids[0]) == []
    assert await _repeats(db, b.run_id, b.span_ids[0]) == []


async def _superseded(db):
    """a.txt's first run, flagged against b.txt, then a newer finished run of a.txt that agrees
    with b.txt."""
    old, b = await _two_files(db)
    newer = await seed_run(db, filename="a.txt")
    async with db.session() as s, s.begin():
        run = await runs.get_run(s, newer.run_id)
        run.document_id = old.document_id  # a second run of the same file
    await review.edit_span(db, newer.run_id, newer.span_ids[0], "Chapter 1")
    await _finish(db, newer.run_id)
    assert await _repeats(db, b.run_id, b.span_ids[0]) == []
    return old, newer, b


async def test_a_superseded_run_neither_joins_the_comparison_nor_changes_other_files_flags(db):
    old, newer, b = await _superseded(db)
    async with db.session() as s:
        assert await repeats.members(s, await runs.get_run(s, old.run_id)) == []
        found = await repeats.members(s, await runs.get_run(s, newer.run_id))
        assert [m.run_id for m in found] == [newer.run_id, b.run_id]
    # a re-sweep of the old run finishes, or a person edits it: b.txt's passage stays unflagged
    await _finish(db, old.run_id)
    await review.edit_span(db, old.run_id, old.span_ids[0], "Chapter one")
    assert await _repeats(db, b.run_id, b.span_ids[0]) == []
    assert await _repeats(db, newer.run_id, newer.span_ids[0]) == []
    # nor can its version be used across the set: nothing is changed
    with pytest.raises(service.InvalidRunStateError, match="newer translation"):
        await review.use_everywhere(db, old.run_id, old.span_ids[0])
    assert (await review.span_detail(db, b.run_id, b.span_ids[0])).text == "Chapter 1"
