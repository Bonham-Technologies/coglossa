"""Originals a person corrected (CGL-286). A model that reads a picture or hears a recording can
misread it; a person writes what it really says, and the passage is translated again from that.

The text as it was read never changes: a correction is a `correct_original` review event of its
own, with who made it, when, and the original before and after. It takes effect only together with
a translation that follows it: `applied` is set on the event (the only change ever made to one, in
the transaction that saves that translation) by the correction's own job, or, when that job
failed, by a person who then edits, chooses or accepts the translation. Every reader uses the
newest applied correction, so an original is never shown beside the translation of another one.

This module reads and writes those events and the job's stage row (runs.CORRECT, its chunk_id the
passage's row id). Functions take an AsyncSession and never commit."""

import uuid
from collections.abc import Collection
from dataclasses import dataclass
from typing import Any

from sqlalchemy import (
    CTE,
    Boolean,
    ColumnElement,
    Select,
    String,
    cast,
    delete,
    exists,
    literal,
    or_,
    select,
    update,
)
from sqlalchemy.dialects.postgresql import JSONB, distinct_on
from sqlalchemy.ext.asyncio import AsyncSession

from coglossa.schema import FlagCode, FlagStatus
from coglossa.schema.views import ReviewAction
from coglossa.store import runs
from coglossa.store.models import (
    BlockRow,
    FlagRow,
    ReviewEvent,
    SegmentRow,
    SpanRow,
    StageResult,
)

APPLIED = {"applied": True}
# The flags a correction answers, and what one it answered says: undoing the sweep reopens the
# flags the sweep resolved, never this one (outputs.undo_sweep).
READING_FLAGS = (FlagCode.READ_FROM_PICTURE, FlagCode.TRANSCRIBED_FROM_AUDIO)
RESOLVED_BY = {"resolved_by": "correction"}


@dataclass(frozen=True)
class Correction:
    event_id: int
    after: str
    as_read: bool  # the original was put back as it was read, so it counts as not corrected
    applied: bool


def payload(user: str | None, *, before: str, after: str, as_read: bool) -> dict[str, Any]:
    return {"user": user, "before": before, "after": after, "as_read": as_read, "applied": False}


def _correction(event: ReviewEvent) -> Correction:
    p = event.payload
    return Correction(event.id, p["after"], bool(p["as_read"]), bool(p["applied"]))


async def newest(s: AsyncSession, run_id: uuid.UUID, span_id: uuid.UUID) -> Correction | None:
    """The passage's latest correction, applied or not."""
    event = await s.scalar(
        select(ReviewEvent)
        .where(
            ReviewEvent.run_id == run_id,
            ReviewEvent.span_id == span_id,
            ReviewEvent.action == ReviewAction.CORRECT_ORIGINAL.value,
        )
        .order_by(ReviewEvent.id.desc())
        .limit(1)
    )
    return _correction(event) if event is not None else None


def _newest_applied(run_ids: Collection[uuid.UUID]) -> Select[tuple[uuid.UUID | None, str, bool]]:
    return (
        select(
            ReviewEvent.span_id,
            ReviewEvent.payload["after"].astext.label("text"),
            cast(ReviewEvent.payload["as_read"].astext, Boolean).label("as_read"),
        )
        .where(
            ReviewEvent.run_id.in_(run_ids),
            ReviewEvent.action == ReviewAction.CORRECT_ORIGINAL.value,
            ReviewEvent.payload.contains(APPLIED),
        )
        .ext(distinct_on(ReviewEvent.span_id))
        .order_by(ReviewEvent.span_id, ReviewEvent.id.desc())
    )


async def applied(
    s: AsyncSession, run_ids: Collection[uuid.UUID], span_ids: Collection[uuid.UUID] | None = None
) -> dict[uuid.UUID, str]:
    """The corrected original of each of the runs' passages that has one, by span row id;
    `span_ids`: only those. One put back as it was read is left out."""
    query = _newest_applied(run_ids)
    if span_ids is not None:
        query = query.where(ReviewEvent.span_id.in_(span_ids))
    return {
        span_id: text
        for span_id, text, as_read in (await s.execute(query)).all()
        if span_id is not None and not as_read
    }


def applied_text(run_ids: Collection[uuid.UUID]) -> ColumnElement[str]:
    """`applied` for a search, correlated with SpanRow: the corrected original, NULL without one.
    The runs' corrections are read once, however many passages the search looks at."""
    found: CTE = _newest_applied(run_ids).cte().prefix_with("MATERIALIZED")
    return (
        select(found.c.text)
        .where(found.c.span_id == SpanRow.id, found.c.as_read.is_(False))
        .correlate(SpanRow)
        .scalar_subquery()
    )


async def translated_again(
    s: AsyncSession, run_id: uuid.UUID, span_ids: Collection[uuid.UUID] | None = None
) -> set[uuid.UUID]:
    """The run's passages with an applied correction, those put back as they were read too."""
    query = _newest_applied([run_id])
    if span_ids is not None:
        query = query.where(ReviewEvent.span_id.in_(span_ids))
    return {row[0] for row in (await s.execute(query)).all() if row[0] is not None}


async def translating(s: AsyncSession, run_ids: Collection[uuid.UUID]) -> set[uuid.UUID]:
    """The runs' passages being translated again from a corrected original now."""
    rows = await s.scalars(
        select(StageResult.chunk_id).where(
            StageResult.run_id.in_(run_ids),
            StageResult.stage == runs.CORRECT,
            StageResult.status == runs.RUNNING,
        )
    )
    return {uuid.UUID(chunk_id) for chunk_id in rows}


async def delete_jobs(s: AsyncSession, run_id: uuid.UUID, chunk_ids: Collection[str]) -> None:
    """The stage rows of the corrected passages in these chunks, before a retry deletes the
    passages themselves (their events go with them)."""
    spans = select(cast(SpanRow.id, String)).where(
        SpanRow.run_id == run_id, SpanRow.chunk_id.in_(chunk_ids)
    )
    await s.execute(
        delete(StageResult).where(
            StageResult.run_id == run_id,
            StageResult.stage == runs.CORRECT,
            StageResult.chunk_id.in_(spans),
        )
    )


async def read_by_model(
    s: AsyncSession, document_id: uuid.UUID, segment_ids: Collection[str]
) -> bool:
    """Whether a model read any of these segments from a picture or heard them in a recording:
    the originals a person can correct."""
    return bool(
        await s.scalar(
            select(
                exists().where(
                    SegmentRow.document_id == document_id,
                    SegmentRow.segment_id.in_(segment_ids),
                    BlockRow.document_id == SegmentRow.document_id,
                    BlockRow.block_id == SegmentRow.block_id,
                    or_(
                        BlockRow.provenance.contains({"from_picture": True}),
                        BlockRow.provenance.contains({"from_audio": True}),
                    ),
                )
            )
        )
    )


async def ask_again(s: AsyncSession, span_id: uuid.UUID) -> None:
    """Opens the passage's reading flag until its translation follows the correction."""
    await _set_reading_flag(s, span_id, answered=False)


async def _set_reading_flag(s: AsyncSession, span_id: uuid.UUID, *, answered: bool) -> None:
    without = FlagRow.evidence.op("-")(literal("resolved_by", String))
    await s.execute(
        update(FlagRow)
        .where(FlagRow.span_id == span_id, FlagRow.code.in_([code.value for code in READING_FLAGS]))
        .values(
            status=(FlagStatus.RESOLVED if answered else FlagStatus.OPEN).value,
            dismiss_reason=None,
            evidence=without.op("||")(cast(RESOLVED_BY if answered else {}, JSONB)),
        )
    )
    await s.flush()


async def apply(s: AsyncSession, span_id: uuid.UUID, correction: Correction) -> None:
    """Puts `correction` in force: the caller saves the translation that follows it in this same
    transaction. The passage is no longer the one an earlier version of the file passed on
    (CGL-244), and the flag that asked for a check against the picture or the recording is
    answered; one put back as it was read asks again."""
    event = await s.get_one(ReviewEvent, correction.event_id)
    event.payload = {**event.payload, **APPLIED}
    await s.execute(update(SpanRow).where(SpanRow.id == span_id).values(carried_version=None))
    await _set_reading_flag(s, span_id, answered=not correction.as_read)
