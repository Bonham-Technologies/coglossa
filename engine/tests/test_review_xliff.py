"""CGL-90: taking back an XLIFF file edited in a CAT tool, as user revisions on the same run."""

import pytest
from lxml import etree
from sqlalchemy import select, update

from coglossa import review, service
from coglossa.export.xliff import XLIFF_NS, read_xliff, xliff_bytes
from coglossa.schema import FlagCode, FlagStatus, RevisionSource, RunState
from coglossa.store.models import ReviewEvent, RevisionRow, SpanRow
from coglossa.testing.seed import P2_BOLD, seed_formatting, seed_run

X = f"{{{XLIFF_NS}}}"


async def _download(db, run_id) -> bytes:
    report = await service.build_report(db, run_id)
    return xliff_bytes(report, run_id=str(run_id), checked=await review.approved_texts(db, run_id))


def _edit(data: bytes, **texts: str) -> bytes:
    """The file with these units' targets replaced, as a CAT tool would save it."""
    root = etree.fromstring(data)
    for span_id, text in texts.items():
        root.find(f".//{X}unit[@id='{span_id}']/{X}segment/{X}target").text = text
    return etree.tostring(root, xml_declaration=True, encoding="UTF-8")


async def _user_revisions(db, span_id):
    async with db.session() as s:
        rows = await s.scalars(
            select(RevisionRow)
            .where(RevisionRow.span_id == span_id, RevisionRow.source == RevisionSource.USER)
            .order_by(RevisionRow.id)
        )
        return [(r.before, r.after, r.reason) for r in rows]


async def _events(db, run_id):
    async with db.session() as s:
        rows = await s.scalars(
            select(ReviewEvent).where(ReviewEvent.run_id == run_id).order_by(ReviewEvent.id)
        )
        return [(e.action, e.span_id, e.payload) for e in rows]


async def test_each_changed_target_is_a_user_revision_by_the_uploader(db):
    seeded = await seed_run(db)
    p1, p2, p3 = seeded.span_ids
    edited = _edit(await _download(db, seeded.run_id), p2="The cat is asleep. It rains.")
    result = await review.import_xliff(db, seeded.run_id, read_xliff(edited), user="ana")
    assert (result.changed, result.unchanged, result.refused) == (1, 2, [])
    assert await _user_revisions(db, p2) == [
        ("The cat sleeps. It rains.", "The cat is asleep. It rains.", review.XLIFF_REASON)
    ]
    assert await _user_revisions(db, p1) == await _user_revisions(db, p3) == []
    assert await _events(db, seeded.run_id) == [
        (
            "edit",
            p2,
            {
                "user": "ana",
                "before": "The cat sleeps. It rains.",
                "after": "The cat is asleep. It rains.",
                "reason": review.XLIFF_REASON,
            },
        )
    ]
    detail = await review.span_detail(db, seeded.run_id, p2)
    assert detail.text == "The cat is asleep. It rains." and detail.edited


async def test_a_formatted_passage_changed_in_the_file_is_flagged_and_restoring_clears_it(db):
    """CGL-169: the change leaves the passage plain in the downloads, so it says so."""
    seeded = await seed_run(db)
    p2 = seeded.span_ids[1]
    await seed_formatting(db, p2)
    data = await _download(db, seeded.run_id)
    edited = _edit(data, p2="The cat is asleep. It rains.")
    await review.import_xliff(db, seeded.run_id, read_xliff(edited), user="ana")
    detail = await review.span_detail(db, seeded.run_id, p2)
    lost = [f for f in detail.flags if f.code is FlagCode.FORMATTING_LOST]
    assert [f.status for f in lost] == [FlagStatus.OPEN]
    back = _edit(await _download(db, seeded.run_id), p2=P2_BOLD.text)
    result = await review.import_xliff(db, seeded.run_id, read_xliff(back), user="ana")
    assert result.changed == 1
    detail = await review.span_detail(db, seeded.run_id, p2)
    assert [f for f in detail.flags if f.code is FlagCode.FORMATTING_LOST] == []


async def test_an_unchanged_or_untranslated_file_writes_nothing(db):
    seeded = await seed_run(db)
    data = await _download(db, seeded.run_id)
    result = await review.import_xliff(db, seeded.run_id, read_xliff(data), user="ana")
    assert (result.changed, result.unchanged, result.refused) == (0, 3, [])
    blank = _edit(data, p1="", p2="  ")
    result = await review.import_xliff(db, seeded.run_id, read_xliff(blank), user="ana")
    assert (result.changed, result.unchanged) == (0, 3)
    assert await _events(db, seeded.run_id) == []
    for span_id in seeded.span_ids:
        assert await _user_revisions(db, span_id) == []


async def test_a_passage_changed_since_the_download_is_refused_not_overwritten(db):
    # CGL-36: someone edits p1 in Coglossa after the translator downloaded the file
    seeded = await seed_run(db)
    p1, p2, _ = seeded.span_ids
    data = await _download(db, seeded.run_id)
    await review.edit_span(db, seeded.run_id, p1, "Chapter 1", user="li")
    edited = _edit(data, p1="Chapter I", p2="The cat naps. It rains.")
    result = await review.import_xliff(db, seeded.run_id, read_xliff(edited), user="ana")
    assert result.changed == 1 and result.unchanged == 1
    [refused] = result.refused
    assert refused.model_dump() == {
        "span_id": str(p1),
        "number": 1,
        "code": "passage_changed",
        "text": "Chapter I",
        "current_text": "Chapter 1",
    }
    assert (await review.span_detail(db, seeded.run_id, p1)).text == "Chapter 1"
    assert (await review.span_detail(db, seeded.run_id, p2)).text == "The cat naps. It rains."
    # the file says what the passages now say: nothing to refuse, nothing written
    same = _edit(edited, p1="Chapter 1")  # and p2 as already taken back
    again = await review.import_xliff(db, seeded.run_id, read_xliff(same), user="ana")
    assert (again.changed, again.refused) == (0, [])
    assert [p["user"] for _, _, p in await _events(db, seeded.run_id)] == ["li", "ana"]


async def test_a_passage_the_file_left_alone_keeps_a_change_made_since_the_download(db):
    # someone edits p1 in Coglossa after the download; the translator only touches p2
    seeded = await seed_run(db)
    p1, p2, _ = seeded.span_ids
    data = await _download(db, seeded.run_id)
    await review.edit_span(db, seeded.run_id, p1, "Chapter 1", user="li")
    edited = _edit(data, p2="The cat naps. It rains.")
    result = await review.import_xliff(db, seeded.run_id, read_xliff(edited), user="ana")
    assert (result.changed, result.unchanged, result.refused) == (1, 2, [])
    assert (await review.span_detail(db, seeded.run_id, p1)).text == "Chapter 1"
    assert (await review.span_detail(db, seeded.run_id, p2)).text == "The cat naps. It rains."


async def test_a_file_from_another_run_is_refused_in_plain_words(db):
    seeded = await seed_run(db)
    other = await seed_run(db, project="other")
    data = _edit(await _download(db, other.run_id), p1="Chapter I")
    with pytest.raises(service.InvalidRequestError, match="from a different translation"):
        await review.import_xliff(db, seeded.run_id, read_xliff(data), user="ana")
    assert await _events(db, seeded.run_id) == await _events(db, other.run_id) == []


async def test_unknown_units_are_refused_before_anything_is_written(db):
    seeded = await seed_run(db)
    root = etree.fromstring(_edit(await _download(db, seeded.run_id), p1="Chapter I"))
    root.find(f".//{X}unit[@id='p3']").set("id", "p9")
    data = etree.tostring(root)
    with pytest.raises(service.InvalidRequestError) as e:
        await review.import_xliff(db, seeded.run_id, read_xliff(data), user="ana")
    assert "passage 9, which this translation doesn't have" in str(e.value)
    assert await _events(db, seeded.run_id) == []


async def test_only_a_complete_run_takes_edits(db):
    seeded = await seed_run(db)
    data = await _download(db, seeded.run_id)
    unfinished = await seed_run(db, project="other", state=RunState.TRANSLATING)
    root = etree.fromstring(data)
    root.find(f"{X}file").set("id", str(unfinished.run_id))
    with pytest.raises(service.InvalidRunStateError, match="once the run is complete"):
        await review.import_xliff(db, unfinished.run_id, read_xliff(etree.tostring(root)))


async def test_a_change_to_a_passage_left_as_written_is_listed_as_not_saved(db):
    # CGL-175: a translation tool offers code for translation; an edit to it isn't taken back
    seeded = await seed_run(db)
    p1, p2, _ = seeded.span_ids
    async with db.session() as s, s.begin():
        await s.execute(update(SpanRow).where(SpanRow.id == p1).values(kept="code"))
    downloaded = await _download(db, seeded.run_id)
    units = etree.fromstring(downloaded).iter(f"{X}unit")
    assert {u.get("id"): u.get("translate") for u in units} == {"p1": "no", "p2": None, "p3": None}
    edited = _edit(downloaded, p1="Chapter I", p2="The cat naps. It rains.")
    result = await review.import_xliff(db, seeded.run_id, read_xliff(edited), user="ana")
    assert (result.changed, result.unchanged) == (1, 1)
    [refused] = result.refused
    assert refused.model_dump() == {
        "span_id": str(p1),
        "number": 1,
        "code": "kept_as_written",
        "text": "Chapter I",
        "current_text": "Chapter One",
    }
    assert await _user_revisions(db, p1) == []
    assert (await review.span_detail(db, seeded.run_id, p1)).text == "Chapter One"
    assert (await review.span_detail(db, seeded.run_id, p2)).text == "The cat naps. It rains."
    # a kept unit the file left as it was is no change at all
    again = await review.import_xliff(
        db, seeded.run_id, read_xliff(await _download(db, seeded.run_id)), user="ana"
    )
    assert (again.changed, again.refused) == (0, [])
