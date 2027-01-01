"""CGL-151: find a word or phrase in a file's passages, or across its set, ignoring case and
accents. The search runs in the database: no step loads every passage."""

import time
import uuid
from contextlib import contextmanager

import pytest
from sqlalchemy import delete, event, insert, update
from sqlalchemy.exc import DBAPIError

from coglossa import review, service
from coglossa.schema import FlagCode, RunState
from coglossa.segment.segmenter import segment_id
from coglossa.store import review as review_store
from coglossa.store import search as text_search
from coglossa.store.models import RevisionRow, SegmentRow, SpanRow, SpanScoreRow
from coglossa.store.review import (
    MAX_SEARCH,
    PER_FILE,
    SOURCE_JOIN,
    InvalidSearchError,
    SpanFilter,
    search_needle,
)
from coglossa.testing.seed import seed_run


async def _found(db, run_id, text, **filters):
    page = await review.span_page(db, run_id, SpanFilter(text=text, **filters))
    return [s.number for s in page.spans]


async def _edit(db, seeded, index, text):
    await review.edit_span(db, seeded.run_id, seeded.span_ids[index], text)


@pytest.mark.parametrize(
    ("text", "numbers"),
    [
        ("chat", [2]),  # in the original
        ("RAINS", [2]),  # in the translation, whatever the case
        ("dort. il", [2]),  # across two sentences of one passage
        ("  chapter  ", [1]),  # spaces around it don't count
        ("nowhere", []),
        # the search is text, never a pattern: wildcards and backslashes match only themselves
        ("%", []),
        ("_", []),
        ("\\", []),
        ("c%t", []),
        (".*", []),
    ],
)
async def test_finds_text_in_the_original_or_the_translation(db, text, numbers):
    seeded = await seed_run(db)
    assert await _found(db, seeded.run_id, text) == numbers


async def test_ignores_accents_case_and_compatibility_forms(db):
    seeded = await seed_run(db)
    await _edit(db, seeded, 0, "ΟΔΌΣ Жук")
    await _edit(db, seeded, 2, "L'ÉCOLE est ﬁnie.")
    for text in ("ecole", "École", "ÉCOLÉ", "finie", "ﬁ"):
        assert await _found(db, seeded.run_id, text) == [3], text
    # Greek and Cyrillic fold their case too (a UTF-8 database with a non-C ctype)
    for text in ("οδος", "οδοσ", "ΟΔΟΣ", "ὁδός", "жук", "ЖУК"):
        assert await _found(db, seeded.run_id, text) == [1], text


async def test_finds_the_newest_translation_only(db):
    seeded = await seed_run(db)
    await _edit(db, seeded, 0, "Chapter 1")
    assert await _found(db, seeded.run_id, "Chapter One") == []
    assert await _found(db, seeded.run_id, "Chapter 1") == [1]


@pytest.mark.parametrize(
    ("text", "filters", "numbers"),
    [
        ("e", {}, [1, 2, 3]),
        ("e", {"flagged": True}, [2, 3]),
        ("e", {"flagged": False}, [1]),
        ("e", {"code": FlagCode.LOW_MEANING}, [2]),
        ("e", {"min_meaning": 60}, [1]),
        ("cat", {"flagged": False}, []),
    ],
)
async def test_combines_with_the_other_filters(db, text, filters, numbers):
    seeded = await seed_run(db)
    assert await _found(db, seeded.run_id, text, **filters) == numbers


@pytest.mark.parametrize("text", ["", "   ", "́", " ́ ̈ "])
async def test_a_search_with_nothing_to_find_is_no_search(db, text):
    seeded = await seed_run(db)
    assert search_needle(text) is None
    assert await _found(db, seeded.run_id, text) == [1, 2, 3]
    assert (await review.find_in_set(db, seeded.run_id, SpanFilter(text=text))).files == []


def test_search_needle():
    assert search_needle(None) is None
    assert search_needle("  Café  ") == "Café"
    assert search_needle("é") == "é"


async def test_a_search_too_long_is_refused(db):
    seeded = await seed_run(db)
    with pytest.raises(service.InvalidRequestError):
        await _found(db, seeded.run_id, "x" * (MAX_SEARCH + 1))
    with pytest.raises(service.InvalidRequestError):
        await review.find_in_set(db, seeded.run_id, SpanFilter(text="x" * (MAX_SEARCH + 1)))
    assert await _found(db, seeded.run_id, "x" * MAX_SEARCH) == []


@pytest.mark.parametrize("text", ["zz\x00secret", "zz\ud800secret", "\udfff"])
async def test_a_search_no_text_can_hold_is_refused(db, text):
    """NUL, and half of a surrogate pair, can't be stored as text: the search is refused before
    it reaches the database, without quoting it (CGL-151)."""
    seeded = await seed_run(db)
    with pytest.raises(InvalidSearchError) as raised:
        search_needle(text)
    assert "secret" not in str(raised.value)
    with pytest.raises(service.InvalidRequestError) as refused:
        await _found(db, seeded.run_id, text)
    assert "secret" not in str(refused.value)
    with pytest.raises(service.InvalidRequestError):
        await review.find_in_set(db, seeded.run_id, SpanFilter(text=text))


async def test_a_failed_search_keeps_the_search_out_of_its_error(db, monkeypatch):
    """A search statement that fails in the database (here: a pattern it can't read) is raised
    again as the same kind of error, without the statement, its parameters, the driver's message
    or the original error chained to it (CGL-151)."""
    seeded = await seed_run(db)
    monkeypatch.setattr(text_search, "_MARKS_SQL", "[")
    for search in (
        lambda: _found(db, seeded.run_id, "zzsecret"),
        lambda: review.find_in_set(db, seeded.run_id, SpanFilter(text="zzsecret")),
    ):
        with pytest.raises(DBAPIError) as raised:
            await search()
        error = raised.value
        assert "zzsecret" not in str(error)
        assert error.statement is None and error.params is None
        assert error.__suppress_context__ and error.__cause__ is None
        assert error.orig.sqlstate == "2201B"  # invalid regular expression: kept for the log
        assert "SQLSTATE 2201B" in str(error)
    # without a search the statement is the usual one, and so is its error
    assert await _found(db, seeded.run_id, None) == [1, 2, 3]


async def test_a_passage_left_as_written_is_found_once(db):
    seeded = await seed_run(db)
    async with db.session() as s, s.begin():
        await s.execute(
            update(SpanRow).where(SpanRow.id == seeded.span_ids[2]).values(kept="no_translate")
        )
    await _edit(db, seeded, 2, "Fin.")
    assert await _found(db, seeded.run_id, "fin") == [3]
    found = await review.find_in_set(db, seeded.run_id, SpanFilter(text="fin"))
    assert [(f.count, [p.number for p in f.passages]) for f in found.files] == [(1, [3])]


async def test_segments_out_of_step_with_their_ids_match_nothing(db):
    """The original is read by segment position; a segment whose id is not the one its position
    gives is left out, so the search finds no text rather than the wrong text."""
    seeded = await seed_run(db)
    async with db.session() as s, s.begin():
        await s.execute(
            update(SegmentRow)
            .where(SegmentRow.document_id == seeded.document_id, SegmentRow.segment_id == "s2")
            .values(segment_id="s9")
        )
    assert await _found(db, seeded.run_id, "dort") == []
    assert await _found(db, seeded.run_id, "pleut") == [2]  # s3 is still in step


def test_segment_ids():
    assert [segment_id(n) for n in (1, 2, 10)] == ["s1", "s2", "s10"]
    assert SOURCE_JOIN == " "


async def _second_file(db, filename, *, project="demo", target_lang="en", text="Chapter One"):
    seeded = await seed_run(db, project=project, filename=filename, target_lang=target_lang)
    if text != "Chapter One":
        await _edit(db, seeded, 0, text)
    return seeded


async def test_find_in_set_counts_each_file(db):
    a = await seed_run(db, filename="b.txt")
    b = await _second_file(db, "a.txt", text="The chat about cats")
    c = await _second_file(db, "c.txt")
    await _second_file(db, "other.txt", project="elsewhere")  # another set: never searched
    await _second_file(db, "german.txt", target_lang="de")  # another language
    found = await review.find_in_set(db, a.run_id, SpanFilter(text="CHAT"))
    assert [(f.filename, f.count) for f in found.files] == [
        ("a.txt", 2),
        ("b.txt", 1),
        ("c.txt", 1),
    ]
    first = found.files[0]
    assert (first.run_id, first.document_id) == (str(b.run_id), str(b.document_id))
    assert [(p.number, p.span_id, p.source, p.text) for p in first.passages] == [
        (1, str(b.span_ids[0]), "Chapitre un", "The chat about cats"),
        (2, str(b.span_ids[1]), "Le chat dort. Il pleut.", "The cat sleeps. It rains."),
    ]
    # files with nothing found are left out
    about = await review.find_in_set(db, c.run_id, SpanFilter(text="about"))
    assert [(f.filename, f.count) for f in about.files] == [("a.txt", 1)]
    # with the other filters, as the file's own list
    flagged = await review.find_in_set(db, c.run_id, SpanFilter(text="chat", min_meaning=60))
    assert [(f.filename, f.count) for f in flagged.files] == [("a.txt", 1)]


async def test_a_file_outside_the_set_view_searches_only_itself(db):
    """A run that is not its file's newest finished one (still translating, or superseded) is
    searched on its own."""
    await seed_run(db, filename="a.txt")
    b = await seed_run(db, filename="b.txt", state=RunState.TRANSLATING)
    found = await review.find_in_set(db, b.run_id, SpanFilter(text="chat"))
    assert [(f.filename, f.count) for f in found.files] == [("b.txt", 1)]


@contextmanager
def _statements(db):
    seen: list[tuple[str, int]] = []

    def hook(conn, cursor, statement, parameters, context, executemany):
        seen.append((statement, cursor.rowcount))

    event.listen(db.engine.sync_engine, "after_cursor_execute", hook)
    try:
        yield seen
    finally:
        event.remove(db.engine.sync_engine, "after_cursor_execute", hook)


async def _long_run(db, n):
    """A file of `n` passages; every seventh mentions a château."""
    seeded = await seed_run(db, filename="long.txt")
    async with db.session() as s, s.begin():
        await s.execute(delete(SpanRow).where(SpanRow.run_id == seeded.run_id))
        await s.execute(delete(SegmentRow).where(SegmentRow.document_id == seeded.document_id))
        await s.execute(
            insert(SegmentRow),
            [
                {
                    "document_id": seeded.document_id,
                    "ordinal": k,
                    "segment_id": segment_id(k + 1),
                    "block_id": f"b{k + 1}",
                    "start": 0,
                    "end": 10,
                    "text": f"Ligne {k + 1} du Château." if k % 7 == 0 else f"Ligne {k + 1}.",
                }
                for k in range(n)
            ],
        )
        ids = [uuid.uuid4() for _ in range(n)]
        await s.execute(
            insert(SpanRow),
            [
                {
                    "id": ids[k],
                    "run_id": seeded.run_id,
                    "chunk_id": "c1",
                    "chunk_ordinal": 0,
                    "ordinal": k,
                    "seg_start": segment_id(k + 1),
                    "seg_end": segment_id(k + 1),
                    "agreement": "agree",
                    "chosen_from": "literal",
                    "rationale": "",
                    "issues": [],
                    "proposed_terms": [],
                }
                for k in range(n)
            ],
        )
        await s.execute(
            insert(SpanScoreRow),
            [
                {"span_id": i, "signals": {}, "meaning": 90.0, "style": 90.0, "reliability": "B"}
                for i in ids
            ],
        )
        await s.execute(
            insert(RevisionRow),
            [
                {"span_id": i, "source": "engine", "after": f"Line {k + 1}.", "reason": "t"}
                for k, i in enumerate(ids)
            ],
        )
    return seeded


async def test_five_thousand_passages_are_searched_in_the_database(db):
    seeded = await _long_run(db, 5_000)
    expected = len(range(0, 5_000, 7))
    started = time.monotonic()
    with _statements(db) as seen:
        page = await review.span_page(db, seeded.run_id, SpanFilter(text="chateau"), limit=50)
    assert page.total == expected
    assert [s.number for s in page.spans] == [1 + 7 * k for k in range(50)]
    assert page.spans[1].source == "Ligne 8 du Château."
    # no statement brought back more rows than the page holds; the count came back as one row
    assert max(rows for _, rows in seen) <= 50
    [count] = [rows for sql, rows in seen if "count(" in sql and "strpos" in sql]
    assert count == 1

    with _statements(db) as seen:
        found = await review.find_in_set(db, seeded.run_id, SpanFilter(text="CHÂTEAU"))
    assert [(f.filename, f.count, len(f.passages)) for f in found.files] == [
        ("long.txt", expected, PER_FILE)
    ]
    assert found.files[0].passages[-1].number == 1 + 7 * (PER_FILE - 1)
    # one statement searches, and it answers with a row per file
    [rows] = [rows for sql, rows in seen if "strpos" in sql]
    assert rows == 1
    assert time.monotonic() - started < 10  # a generous bound: a full load takes far longer


async def test_found_in_rows_for_no_runs(db):
    async with db.session() as s:
        assert await review_store.found_in(s, [], SpanFilter(text="x")) == {}
