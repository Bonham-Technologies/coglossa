"""Data access for the review view (spec §8.4): statistics, span pages, flags, revisions and
the review_event feedback log (spec §6.5). Functions take an AsyncSession and never commit:
the caller owns the transaction."""

import re
import unicodedata
import uuid
from collections import defaultdict
from collections.abc import Collection, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any

from sqlalchemy import (
    ColumnElement,
    Integer,
    Select,
    String,
    and_,
    cast,
    exists,
    func,
    literal,
    literal_column,
    or_,
    select,
    tuple_,
    update,
)
from sqlalchemy import text as sql_text
from sqlalchemy.dialects.postgresql import aggregate_order_by
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from coglossa.schema import BlockKind, FlagCode, FlagStatus, RevisionSource, SpanFormatting
from coglossa.schema.views import ReviewAction, ReviewStats
from coglossa.segment.markup import formatting_flag
from coglossa.segment.segmenter import SEGMENT_PREFIX, segment_id
from coglossa.stages.sweep import SWEPT
from coglossa.store import corrections
from coglossa.store.models import (
    BlockRow,
    CandidateRow,
    FlagRow,
    ReviewEvent,
    RevisionRow,
    Run,
    SegmentRow,
    SpanRow,
    SpanScoreRow,
)
from coglossa.store.runs import NotFoundError

# A passage's original is its segments' texts joined by this, here, in the search and on screen.
SOURCE_JOIN = " "


def run_span_ids(run_id: uuid.UUID) -> Select[tuple[uuid.UUID]]:
    return select(SpanRow.id).where(SpanRow.run_id == run_id)


def _by_a_person() -> ColumnElement[bool]:
    """Whether a revision is a person's, and no translation from a corrected original has
    replaced its text since (CGL-286)."""
    later = aliased(RevisionRow)
    replaced = exists().where(
        later.span_id == RevisionRow.span_id,
        later.source == RevisionSource.CORRECTED.value,
        later.id > RevisionRow.id,
    )
    return and_(RevisionRow.source == RevisionSource.USER.value, ~replaced)


async def review_stats(s: AsyncSession, run_id: uuid.UUID) -> ReviewStats:
    spans = await s.scalar(select(func.count()).where(SpanRow.run_id == run_id))
    open_by_code = dict(
        (
            await s.execute(
                select(FlagRow.code, func.count())
                .where(
                    FlagRow.span_id.in_(run_span_ids(run_id)),
                    FlagRow.status == FlagStatus.OPEN.value,
                )
                .group_by(FlagRow.code)
            )
        ).all()
    )
    edited = await s.scalar(
        select(func.count(func.distinct(RevisionRow.span_id))).where(
            RevisionRow.span_id.in_(run_span_ids(run_id)), _by_a_person()
        )
    )
    return ReviewStats(
        spans=spans or 0,
        open_flags=sum(open_by_code.values()),
        flags_by_code=dict(sorted(open_by_code.items())),
        edited_spans=edited or 0,
        approved_spans=len(await approved_texts(s, run_id)),
    )


async def has_scores(s: AsyncSession, run_id: uuid.UUID) -> bool:
    """Whether any span has a meaning or style score (spec §6.2; the unscored notice)."""
    scored = exists().where(
        SpanScoreRow.span_id.in_(run_span_ids(run_id)),
        SpanScoreRow.meaning.is_not(None) | SpanScoreRow.style.is_not(None),
    )
    return bool(await s.scalar(select(scored)))


_SEGMENT_NUMBER = f"^{re.escape(SEGMENT_PREFIX)}([0-9]+)$"
_SEGMENT_ID = re.compile(_SEGMENT_NUMBER)


def segment_number(segment_id: str) -> int:
    """Segment ids are s1, s2, … in reading order (M1's segmenter)."""
    match = _SEGMENT_ID.match(segment_id)
    if match is None:
        raise ValueError(f"{segment_id!r} is not a segment id")
    return int(match.group(1))


def segment_range(start: str, end: str) -> list[str]:
    return [segment_id(n) for n in range(segment_number(start), segment_number(end) + 1)]


# CGL-151 search. Longest search, in characters.
MAX_SEARCH = 200
# Passages listed for each file of a set; the count covers them all.
PER_FILE = 20
# The combining accents a search ignores (Latin, Greek, Cyrillic diacritics): never the vowel
# signs of Indic or other scripts, which change the letter.
_MARKS = ((0x0300, 0x036F), (0x1AB0, 0x1AFF), (0x1DC0, 0x1DFF), (0x20D0, 0x20FF), (0xFE20, 0xFE2F))
_MARKS_SQL = "[" + "".join(f"\\u{a:04x}-\\u{b:04x}" for a, b in _MARKS) + "]"
_MARKS_RE = re.compile("[" + "".join(f"{chr(a)}-{chr(b)}" for a, b in _MARKS) + "]")


def _fold_text(text: str) -> str:
    """The Python side of _fold, used only to tell whether a search has anything to find."""
    return _MARKS_RE.sub("", unicodedata.normalize("NFKD", text)).lower().replace("ς", "σ")


# What a database text value cannot hold: NUL, and halves of a UTF-16 pair standing alone.
_UNSTORABLE = re.compile("[\x00\ud800-\udfff]")


class InvalidSearchError(ValueError):
    """A search holding a character no text can hold (_UNSTORABLE). The message never quotes it."""


def check_storable(text: str | None) -> None:
    if text is not None and _UNSTORABLE.search(text):
        raise InvalidSearchError(
            "a search can't hold a NUL character or half of a UTF-16 surrogate pair"
        )


def search_needle(text: str | None) -> str | None:
    """The search as typed, without the spaces around it; None when nothing is left to find once
    accents and spaces are set aside (no search at all). InvalidSearchError for a search no text
    can hold."""
    check_storable(text)
    if text is None or not _fold_text(text).strip():
        return None
    return text.strip()


def _fold(value: Any) -> ColumnElement[str]:
    """Compatibility forms decomposed (ﬁ: fi), accents dropped, then lower case (the database's
    ctype: a UTF-8 database with a non-C ctype folds every script, as the shipped image does),
    with Greek's final sigma as any other."""
    decomposed = func.normalize(value, literal_column("NFKD"))
    lower = func.lower(func.regexp_replace(decomposed, _MARKS_SQL, "", "g"))
    return func.translate(lower, "ς", "σ")


def _segment_number_sql(column: Any) -> ColumnElement[int]:
    """NULL for an id that is not a segment id, so nothing is read for it."""
    return cast(func.substring(column, _SEGMENT_NUMBER), Integer)


def source_text(run_ids: Collection[uuid.UUID]) -> ColumnElement[str]:
    """A span's original, correlated with SpanRow, for spans of `run_ids`: the one a person
    corrected (CGL-286), or its segments by position, joined by SOURCE_JOIN. A segment whose id is
    not the one its position gives is left out, so text out of step is never searched as another
    passage's."""
    first = _segment_number_sql(SpanRow.seg_start)
    last = _segment_number_sql(SpanRow.seg_end)
    joined = func.string_agg(
        SegmentRow.text, aggregate_order_by(literal(SOURCE_JOIN), SegmentRow.ordinal)
    )
    as_read = (
        select(joined)
        .where(
            Run.id == SpanRow.run_id,
            SegmentRow.document_id == Run.document_id,
            SegmentRow.ordinal.between(first - 1, last - 1),
            SegmentRow.segment_id == literal(SEGMENT_PREFIX) + cast(SegmentRow.ordinal + 1, String),
        )
        .scalar_subquery()
    )
    return func.coalesce(corrections.applied_text(run_ids), as_read)


def latest_text() -> ColumnElement[str]:
    """A span's current translation (its newest revision), correlated with SpanRow. An aggregate,
    not ORDER BY id DESC LIMIT 1, which the planner may answer by walking the whole revision table
    backwards for every passage."""
    newest = func.array_agg(aggregate_order_by(RevisionRow.after, RevisionRow.id.desc()))[1]
    return select(newest).where(RevisionRow.span_id == SpanRow.id).scalar_subquery()


def _contains(needle: str, run_ids: Collection[uuid.UUID]) -> ColumnElement[bool]:
    wanted = func.btrim(_fold(literal(needle)))
    return or_(
        func.strpos(_fold(source_text(run_ids)), wanted) > 0,
        func.strpos(_fold(latest_text()), wanted) > 0,
    )


@dataclass(frozen=True)
class SpanFilter:
    flagged: bool | None = None  # True: has an open flag; False: has none
    code: FlagCode | None = None  # has an open flag with this code
    min_meaning: float | None = None  # bounds are inclusive; null scores never match
    max_meaning: float | None = None
    min_style: float | None = None
    max_style: float | None = None
    text: str | None = None  # in the original or the translation, ignoring case and accents


def _has_open_flag(code: FlagCode | None = None) -> ColumnElement[bool]:
    condition = exists().where(
        FlagRow.span_id == SpanRow.id, FlagRow.status == FlagStatus.OPEN.value
    )
    if code is not None:
        condition = condition.where(FlagRow.code == code.value)
    return condition


def _conditions(f: SpanFilter, run_ids: Collection[uuid.UUID]) -> list[ColumnElement[bool]]:
    conditions: list[ColumnElement[bool]] = []
    if f.flagged is not None:
        conditions.append(_has_open_flag() if f.flagged else ~_has_open_flag())
    if f.code is not None:
        conditions.append(_has_open_flag(f.code))
    if f.min_meaning is not None:
        conditions.append(SpanScoreRow.meaning >= f.min_meaning)
    if f.max_meaning is not None:
        conditions.append(SpanScoreRow.meaning <= f.max_meaning)
    if f.min_style is not None:
        conditions.append(SpanScoreRow.style >= f.min_style)
    if f.max_style is not None:
        conditions.append(SpanScoreRow.style <= f.max_style)
    if (needle := search_needle(f.text)) is not None:
        conditions.append(_contains(needle, run_ids))
    return conditions


# The passage list's "To check": passages with an open flag (the web app asks for flagged=true).
TO_CHECK = SpanFilter(flagged=True)


def _matching(*columns: Any, filt: SpanFilter, run_ids: Collection[uuid.UUID]) -> Select[Any]:
    """`columns` over the spans of `run_ids` that `filt` matches. A span without a score row
    never matches, as in the passage list."""
    return (
        select(*columns)
        .select_from(SpanRow)
        .join(SpanScoreRow, SpanScoreRow.span_id == SpanRow.id)
        .where(SpanRow.run_id.in_(run_ids), *_conditions(filt, run_ids))
    )


class _HiddenDriverError(Exception):
    """Stands in for the driver's error of a failed search: its class and SQLSTATE only."""

    def __init__(self, error: BaseException) -> None:
        self.sqlstate = getattr(error, "sqlstate", None)
        super().__init__(f"{type(error).__name__} (SQLSTATE {self.sqlstate or 'unknown'})")


@contextmanager
def _search_kept_private(filt: SpanFilter) -> Iterator[None]:
    """CGL-151: what a person searches for stays out of the server log. A failed statement's
    error carries the statement, its bound parameters (the search) and the driver's message,
    which may quote a parameter too; a search's error is raised again as the same kind of error
    (so a lost connection still answers 503) with none of them and no chained original."""
    if search_needle(filt.text) is None:
        yield
        return
    try:
        yield
    except DBAPIError as e:
        hidden = type(e)(
            None,
            None,
            _HiddenDriverError(e.orig),
            connection_invalidated=e.connection_invalidated,
        )
        raise hidden from None


async def _without_jit(s: AsyncSession, filt: SpanFilter) -> None:
    """A search folds every passage's text through subqueries, which the planner prices high
    enough to compile the query first; compiling costs far more than the search on a file of
    thousands of passages. For this transaction only."""
    if search_needle(filt.text) is not None:
        await s.execute(sql_text("SET LOCAL jit = off"))


async def to_check_counts(s: AsyncSession, run_ids: Collection[uuid.UUID]) -> dict[uuid.UUID, int]:
    """How many passages each run still has to check, in one query (CGL-73); a run with none is
    left out."""
    if not run_ids:
        return {}
    rows = await s.execute(
        _matching(SpanRow.run_id, func.count(), filt=TO_CHECK, run_ids=run_ids).group_by(
            SpanRow.run_id
        )
    )
    return {run_id: count for run_id, count in rows.all()}


async def found_in(
    s: AsyncSession, run_ids: Collection[uuid.UUID], filt: SpanFilter
) -> dict[uuid.UUID, tuple[int, list[dict[str, Any]]]]:
    """CGL-151 across a set: for each run with a passage `filt` matches, how many match and the
    first PER_FILE of them (span_id, number, source, text), in one statement that answers a row
    per run. Nothing for a filter with no search."""
    if not run_ids or search_needle(filt.text) is None:
        return {}
    await _without_jit(s, filt)
    numbered = (
        select(
            SpanRow.id.label("span_id"),
            func.row_number()
            .over(partition_by=SpanRow.run_id, order_by=(SpanRow.chunk_ordinal, SpanRow.ordinal))
            .label("number"),
        )
        .where(SpanRow.run_id.in_(run_ids))
        .subquery()
    )
    matched = (
        _matching(
            SpanRow.run_id,
            SpanRow.id.label("span_id"),
            numbered.c.number,
            func.coalesce(source_text(run_ids), "").label("source"),
            latest_text().label("text"),
            func.row_number()
            .over(partition_by=SpanRow.run_id, order_by=numbered.c.number)
            .label("rank"),
            filt=filt,
            run_ids=run_ids,
        )
        .join(numbered, numbered.c.span_id == SpanRow.id)
        .subquery()
    )
    passage = func.jsonb_build_object(
        "span_id",
        matched.c.span_id,
        "number",
        matched.c.number,
        "source",
        matched.c.source,
        "text",
        matched.c.text,
    )
    with _search_kept_private(filt):
        rows = await s.execute(
            select(
                matched.c.run_id,
                func.count(),
                func.jsonb_agg(aggregate_order_by(passage, matched.c.number)).filter(
                    matched.c.rank <= PER_FILE
                ),
            ).group_by(matched.c.run_id)
        )
    return {run_id: (count, list(passages or [])) for run_id, count, passages in rows.all()}


@dataclass(frozen=True)
class SpanRecord:
    number: int  # 1-based position among all of the run's spans
    span: SpanRow
    score: SpanScoreRow


async def span_records(
    s: AsyncSession, run_id: uuid.UUID, filt: SpanFilter, *, offset: int, limit: int
) -> tuple[int, list[SpanRecord]]:
    conditions = _conditions(filt, [run_id])
    numbered = (
        select(
            SpanRow.id.label("span_id"),
            func.row_number()
            .over(order_by=(SpanRow.chunk_ordinal, SpanRow.ordinal))
            .label("number"),
        )
        .where(SpanRow.run_id == run_id)
        .subquery()
    )
    await _without_jit(s, filt)
    with _search_kept_private(filt):
        total = await s.scalar(_matching(func.count(), filt=filt, run_ids=[run_id]))
        rows = await s.execute(
            select(numbered.c.number, SpanRow, SpanScoreRow)
            .join(numbered, numbered.c.span_id == SpanRow.id)
            .join(SpanScoreRow, SpanScoreRow.span_id == SpanRow.id)
            .where(*conditions)
            .order_by(numbered.c.number)
            .offset(offset)
            .limit(limit)
        )
    return total or 0, [SpanRecord(number, span, score) for number, span, score in rows.all()]


async def span_record(s: AsyncSession, run_id: uuid.UUID, span_id: uuid.UUID) -> SpanRecord:
    row = (
        await s.execute(
            select(SpanRow, SpanScoreRow)
            .join(SpanScoreRow, SpanScoreRow.span_id == SpanRow.id)
            .where(SpanRow.id == span_id, SpanRow.run_id == run_id)
        )
    ).one_or_none()
    if row is None:
        raise NotFoundError(f"span {span_id} not found in run {run_id}")
    span, score = row
    number = await s.scalar(
        select(func.count()).where(
            SpanRow.run_id == run_id,
            tuple_(SpanRow.chunk_ordinal, SpanRow.ordinal) <= (span.chunk_ordinal, span.ordinal),
        )
    )
    return SpanRecord(number or 0, span, score)


async def flags_of(
    s: AsyncSession, span_ids: Sequence[uuid.UUID]
) -> dict[uuid.UUID, list[FlagRow]]:
    flags: dict[uuid.UUID, list[FlagRow]] = defaultdict(list)
    for flag in await s.scalars(
        select(FlagRow).where(FlagRow.span_id.in_(span_ids)).order_by(FlagRow.id)
    ):
        flags[flag.span_id].append(flag)
    return flags


async def latest_texts(s: AsyncSession, span_ids: Sequence[uuid.UUID]) -> dict[uuid.UUID, str]:
    newest = (
        select(func.max(RevisionRow.id))
        .where(RevisionRow.span_id.in_(span_ids))
        .group_by(RevisionRow.span_id)
    )
    rows = await s.execute(
        select(RevisionRow.span_id, RevisionRow.after).where(RevisionRow.id.in_(newest))
    )
    return dict(rows.all())


async def edited_spans(s: AsyncSession, span_ids: Sequence[uuid.UUID]) -> set[uuid.UUID]:
    rows = await s.scalars(
        select(RevisionRow.span_id)
        .where(RevisionRow.span_id.in_(span_ids), _by_a_person())
        .distinct()
    )
    return set(rows)


async def segment_texts(
    s: AsyncSession, document_id: uuid.UUID, segment_ids: Collection[str]
) -> dict[str, str]:
    rows = await s.execute(
        select(SegmentRow.segment_id, SegmentRow.text).where(
            SegmentRow.document_id == document_id, SegmentRow.segment_id.in_(list(segment_ids))
        )
    )
    return dict(rows.all())


# The kinds of block the review screen names (CGL-197, CGL-201, CGL-202)
NAMED_KINDS = (
    BlockKind.ALT_TEXT,
    BlockKind.CHART_TEXT,
    BlockKind.DIAGRAM_TEXT,
    BlockKind.COMMENT,
)


async def named_kind_segments(
    s: AsyncSession, document_id: uuid.UUID, segment_ids: Collection[str]
) -> dict[str, BlockKind]:
    """Those of `segment_ids` that are in a picture's alt text (CGL-197), a chart's or a
    diagram's text (CGL-201) or a comment (CGL-202), with the kind of their block, in one
    query."""
    if not segment_ids:
        return {}
    rows = await s.execute(
        select(SegmentRow.segment_id, BlockRow.kind)
        .join(
            BlockRow,
            (BlockRow.document_id == SegmentRow.document_id)
            & (BlockRow.block_id == SegmentRow.block_id),
        )
        .where(
            SegmentRow.document_id == document_id,
            SegmentRow.segment_id.in_(list(segment_ids)),
            BlockRow.kind.in_([k.value for k in NAMED_KINDS]),
        )
    )
    return {segment: BlockKind(kind) for segment, kind in rows.all()}


async def chunk_candidates(s: AsyncSession, run_id: uuid.UUID, chunk_id: str) -> list[CandidateRow]:
    rows = await s.scalars(
        select(CandidateRow)
        .where(CandidateRow.run_id == run_id, CandidateRow.chunk_id == chunk_id)
        .order_by(CandidateRow.id)
    )
    return list(rows)


async def revisions_of(s: AsyncSession, span_id: uuid.UUID) -> list[RevisionRow]:
    rows = await s.scalars(
        select(RevisionRow).where(RevisionRow.span_id == span_id).order_by(RevisionRow.id)
    )
    return list(rows)


async def add_revision(
    s: AsyncSession, span_id: uuid.UUID, *, before: str, after: str, reason: str
) -> None:
    s.add(
        RevisionRow(
            span_id=span_id,
            source=RevisionSource.USER.value,
            before=before,
            after=after,
            reason=reason,
        )
    )
    await s.flush()


EDITED = {"raised_by": "edit"}  # a formatting flag a person's change raised (CGL-169)


async def refresh_formatting(s: AsyncSession, span_ids: Collection[uuid.UUID]) -> None:
    """CGL-169: after a person changed these passages, each that has inline formatting (CGL-108)
    says whether the downloads keep it. Its formatting holds only while its text is exactly the
    text the marks were made for: a passage changed away from it gets the "formatting couldn't be
    kept" flag, once, as the sweep's rewrites do; one changed back to it loses every such flag,
    a person's decision on it included, since the flag no longer holds. A flag the sweep raised
    becomes the edit's, so undoing the sweep (a recheck) leaves it while the edit stands."""
    rows = (
        await s.execute(select(SpanRow.id, SpanRow.formatting).where(SpanRow.id.in_(span_ids)))
    ).all()
    formats = {i: SpanFormatting.model_validate(f) for i, f in rows if f is not None}
    if not formats:
        return
    texts = await latest_texts(s, list(formats))
    flags = await flags_of(s, list(formats))
    for span_id, formatting in formats.items():
        lost = [f for f in flags.get(span_id, []) if f.code == FlagCode.FORMATTING_LOST.value]
        if texts[span_id] == formatting.text:
            for row in lost:
                await s.delete(row)
        elif not lost:
            flag = formatting_flag()
            s.add(
                FlagRow(
                    span_id=span_id,
                    code=flag.code.value,
                    explanation=flag.explanation,
                    evidence=dict(EDITED),
                    status=FlagStatus.OPEN.value,
                )
            )
        else:
            for row in lost:
                if SWEPT.items() <= (row.evidence or {}).items():
                    row.evidence = {**row.evidence, **EDITED}
    await s.flush()


async def add_event(
    s: AsyncSession,
    run_id: uuid.UUID,
    span_id: uuid.UUID | None,
    action: ReviewAction,
    payload: dict[str, Any],
) -> None:
    s.add(ReviewEvent(run_id=run_id, span_id=span_id, action=action.value, payload=payload))
    await s.flush()


# CGL-89: the actions by which a person approves a passage's text. Accepting or dismissing one
# flag is a decision about that flag, not about the text, so it does not count; reopening one
# after the latest approval puts the passage back among those to check, so it withdraws it, as
# does correcting its original (CGL-286): what was approved translates another text.
# A passage kept from an earlier version of its file was approved there (CGL-244).
APPROVALS = (
    ReviewAction.ACCEPT,
    ReviewAction.EDIT,
    ReviewAction.USE_CANDIDATE,
    ReviewAction.CARRY_OVER,
)
_WITHDRAWS = (ReviewAction.REOPEN_FLAG, ReviewAction.CORRECT_ORIGINAL)


@dataclass(frozen=True)
class Approval:
    """A person's latest approval of a passage's text."""

    text: str
    action: ReviewAction
    payload: dict[str, Any]
    event_id: int


async def approved_texts(s: AsyncSession, run_id: uuid.UUID) -> dict[uuid.UUID, str]:
    """The text a person approved, by span row id (approvals)."""
    return {span_id: a.text for span_id, a in (await approvals(s, run_id)).items()}


async def approvals(s: AsyncSession, run_id: uuid.UUID) -> dict[uuid.UUID, Approval]:
    """The text a person approved, by span row id, for every span a person accepted, edited or
    chose a candidate for, and has neither reopened a flag on nor corrected the original of
    since. The latest such action counts:
    an edit or a choice approves the text it wrote (its event's `after`), as does keeping a
    passage checked in an earlier version of the file (CGL-244); an accept approves the
    text the passage had then (its event's `text`, or, for an accept recorded before accepts
    kept it, the latest revision written no later than the accept). A sweep re-run afterwards
    may have changed the passage since; that change was never approved, so it is not returned."""
    events = await s.scalars(
        select(ReviewEvent)
        .where(
            ReviewEvent.run_id == run_id,
            ReviewEvent.span_id.is_not(None),
            ReviewEvent.action.in_([a.value for a in (*APPROVALS, *_WITHDRAWS)]),
        )
        .order_by(ReviewEvent.id)
    )
    latest: dict[uuid.UUID, ReviewEvent] = {}
    for event in events:  # in the order they happened, per passage
        if event.action in _WITHDRAWS:
            latest.pop(event.span_id, None)
        else:
            latest[event.span_id] = event
    texts: dict[uuid.UUID, str] = {}
    undated: list[tuple[uuid.UUID, ReviewEvent]] = []
    for span_id, event in latest.items():
        if event.action != ReviewAction.ACCEPT.value:
            texts[span_id] = event.payload["after"]
        elif "text" in event.payload:
            texts[span_id] = event.payload["text"]
        else:
            undated.append((span_id, event))
    if undated:
        history: dict[uuid.UUID, list[RevisionRow]] = defaultdict(list)
        for revision in await s.scalars(
            select(RevisionRow)
            .where(RevisionRow.span_id.in_(run_span_ids(run_id)))
            .order_by(RevisionRow.id)
        ):
            history[revision.span_id].append(revision)
        for span_id, event in undated:
            seen = [r.after for r in history[span_id] if r.created_at <= event.at]
            if seen:
                texts[span_id] = seen[-1]
    return {
        span_id: Approval(
            text, ReviewAction(latest[span_id].action), latest[span_id].payload, latest[span_id].id
        )
        for span_id, text in texts.items()
    }


async def reading_order(s: AsyncSession, run_id: uuid.UUID) -> list[uuid.UUID]:
    """The run's span row ids in reading order, the order the report numbers p1, p2, …"""
    rows = await s.scalars(
        select(SpanRow.id)
        .where(SpanRow.run_id == run_id)
        .order_by(SpanRow.chunk_ordinal, SpanRow.ordinal)
    )
    return list(rows)


async def set_open_flags(s: AsyncSession, span_id: uuid.UUID, status: FlagStatus) -> list[int]:
    ids = await s.scalars(
        update(FlagRow)
        .where(FlagRow.span_id == span_id, FlagRow.status == FlagStatus.OPEN.value)
        .values(status=status.value)
        .returning(FlagRow.id)
    )
    return sorted(ids)


async def get_flag(s: AsyncSession, run_id: uuid.UUID, flag_id: int) -> FlagRow:
    flag = await s.scalar(
        select(FlagRow)
        .join(SpanRow, SpanRow.id == FlagRow.span_id)
        .where(FlagRow.id == flag_id, SpanRow.run_id == run_id)
    )
    if flag is None:
        raise NotFoundError(f"flag {flag_id} not found in run {run_id}")
    return flag
