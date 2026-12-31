"""Data access for what chunks produce (spec §5: candidate, span, span_score, flag, revision)
and for the sweep's changes. A span's current text is its latest revision."""

import uuid
from collections import defaultdict
from collections.abc import Collection, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy import Select, delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from coglossa.schema import (
    Agreement,
    Candidate,
    CarriedFrom,
    Flag,
    FlagCode,
    FlagStatus,
    GlossaryEntry,
    JudgeError,
    KeepReason,
    Reliability,
    Revision,
    RevisionSource,
    Span,
    SpanFormatting,
    SpanScore,
)
from coglossa.schema.views import ReviewAction
from coglossa.stages.chunk import ChunkOutcome
from coglossa.stages.correct import CorrectedPassage, earlier_text
from coglossa.stages.sweep import SWEPT, SpanChange
from coglossa.store import corrections
from coglossa.store.models import (
    CandidateRow,
    FlagRow,
    ReviewEvent,
    RevisionRow,
    SpanRow,
    SpanScoreRow,
    utcnow,
)
from coglossa.store.review import segment_number


async def save_chunk_outcome(
    s: AsyncSession, run_id: uuid.UUID, chunk_ordinal: int, outcome: ChunkOutcome
) -> None:
    checked = await _who_checked(s, outcome.check_events.values())
    for c in outcome.candidates:
        s.add(
            CandidateRow(
                run_id=run_id,
                chunk_id=c.chunk_id,
                chunk_ordinal=chunk_ordinal,
                translator=c.translator,
                model=c.model,
                seg_start=c.start,
                seg_end=c.end,
                text=c.text,
                notes=c.notes,
            )
        )
    rows: list[SpanRow] = []
    for k, (span, terms) in enumerate(zip(outcome.spans, outcome.proposed_terms, strict=True)):
        row = SpanRow(
            id=uuid.uuid4(),
            run_id=run_id,
            chunk_id=outcome.chunk_id,
            chunk_ordinal=chunk_ordinal,
            ordinal=k,
            seg_start=span.start,
            seg_end=span.end,
            agreement=span.agreement.value,
            chosen_from=span.chosen_from,
            rationale=span.rationale,
            issues=list(span.issues),
            judge_errors=(
                [e.model_dump(mode="json") for e in span.judge_errors]
                if span.judge_errors is not None
                else None
            ),
            back_translation=span.back_translation,
            proposed_terms=[t.model_dump(mode="json") for t in terms],
            formatting=(
                span.formatting.model_dump(mode="json") if span.formatting is not None else None
            ),
            kept=span.kept.value if span.kept is not None else None,
            carried_version=(
                span.carried_from.origin_version if span.carried_from is not None else None
            ),
        )
        rows.append(row)
        s.add(row)
    # The span rows must exist before the rows that reference them (no relationship() orders it).
    await s.flush()
    refined: dict[str, list[Revision]] = defaultdict(list)
    for r in outcome.revisions:  # CGL-159: kept refine corrections, oldest first
        refined[r.span_id].append(r)
    now = utcnow()
    for row, span in zip(rows, outcome.spans, strict=True):
        s.add(
            SpanScoreRow(
                span_id=row.id,
                signals=dict(span.score.signals),
                meaning=span.score.meaning,
                style=span.score.style,
                reliability=span.score.reliability.value,
            )
        )
        for f in span.flags:
            s.add(
                FlagRow(
                    span_id=row.id,
                    code=f.code.value,
                    explanation=f.explanation,
                    evidence=f.model_dump(mode="json")["evidence"],
                    status=f.status.value,
                    dismiss_reason=f.dismiss_reason,
                    created_at=now,
                )
            )
        if span.carried_from is not None:
            who = checked.get(
                outcome.check_events[span.start], {"checked_by": None, "checked_at": None}
            )
            _add_carried(s, run_id, row.id, span.text, span.carried_from, who, now)
            continue
        corrections = refined[span.id]
        s.add(
            RevisionRow(
                span_id=row.id,
                source=RevisionSource.ENGINE.value,
                before=None,
                # the reviewed text stays the baseline; a refine correction is a revision on it
                after=corrections[0].before if corrections else span.text,
                reason="reconciled translation",
            )
        )
        # added in order, so they get higher ids: a span's latest revision is its newest
        for r in corrections:
            s.add(
                RevisionRow(
                    span_id=row.id,
                    source=r.source.value,
                    before=r.before,
                    after=r.after,
                    reason=r.reason,
                )
            )
    await s.flush()


async def _who_checked(
    s: AsyncSession, event_ids: Collection[int]
) -> dict[int, dict[str, str | None]]:
    """Who made each check and when, by its review event's id. One that itself kept a passage
    from an earlier version passes on what it says."""
    if not event_ids:
        return {}
    found: dict[int, dict[str, str | None]] = {}
    for event in await s.scalars(select(ReviewEvent).where(ReviewEvent.id.in_(event_ids))):
        if event.action == ReviewAction.CARRY_OVER.value:
            by, at = event.payload.get("checked_by"), event.payload.get("checked_at")
        else:
            by, at = event.payload.get("user"), event.at.isoformat()
        found[event.id] = {"checked_by": by, "checked_at": at}
    return found


def _add_carried(
    s: AsyncSession,
    run_id: uuid.UUID,
    span_id: uuid.UUID,
    text: str,
    origin: CarriedFrom,
    who: dict[str, str | None],
    now: datetime,
) -> None:
    """A passage kept from an earlier version of the file (CGL-244): its first revision says
    where it came from, and its event keeps it among the passages a person checked. The event
    names nobody as its `user`: nobody checked the passage in this run. `who` checked it in the
    earlier version, and when, is kept in the event alone: everyone in the set reads the rest
    (carried_origin), and who reviewed what is for administrators. The event has the time of
    the passage's copied flags, so later ones are told from them (review_summary)."""
    s.add(
        RevisionRow(
            span_id=span_id,
            source=RevisionSource.CARRIED.value,
            before=None,
            after=text,
            reason=f"carried over from version {origin.from_version}",
        )
    )
    s.add(
        ReviewEvent(
            run_id=run_id,
            span_id=span_id,
            action=ReviewAction.CARRY_OVER.value,
            payload={"after": text, **origin.model_dump(mode="json"), **who},
            at=now,
        )
    )


def carried_origin(payload: dict[str, Any]) -> CarriedFrom:
    """What a carry_over event says to everyone who sees the set: never who checked the passage
    or when."""
    return CarriedFrom.model_validate(
        {k: v for k, v in payload.items() if k in CarriedFrom.model_fields}
    )


async def carried_origins(
    s: AsyncSession, run_id: uuid.UUID, span_ids: Collection[uuid.UUID] | None = None
) -> dict[uuid.UUID, CarriedFrom]:
    """Where the run's passages kept from an earlier version came from (CGL-244), by span row
    id; `span_ids`: only those. Not one whose original was corrected since (CGL-286): what it
    was kept from says nothing about it any more."""
    query = select(ReviewEvent.span_id, ReviewEvent.payload).where(
        ReviewEvent.run_id == run_id, ReviewEvent.action == ReviewAction.CARRY_OVER.value
    )
    if span_ids is not None:
        query = query.where(ReviewEvent.span_id.in_(span_ids))
    again = await corrections.translated_again(s, run_id, span_ids)
    return {
        span_id: carried_origin(payload)
        for span_id, payload in (await s.execute(query)).all()
        if span_id not in again
    }


async def delete_chunk_outputs(s: AsyncSession, run_id: uuid.UUID, chunk_ids: list[str]) -> None:
    await s.execute(
        delete(CandidateRow).where(
            CandidateRow.run_id == run_id, CandidateRow.chunk_id.in_(chunk_ids)
        )
    )
    await s.execute(
        delete(SpanRow).where(SpanRow.run_id == run_id, SpanRow.chunk_id.in_(chunk_ids))
    )


@dataclass
class StoredSpans:
    spans: list[Span]  # reading order, ids p1..pN, text = latest revision
    row_ids: dict[str, uuid.UUID]  # report span id -> span row id
    proposed_terms: list[GlossaryEntry]  # reading order


# What `str.strip` takes off, so that the database calls the same texts blank as the download does
_SPACES = "".join(c for c in map(chr, range(0x3001)) if c.isspace())


def _run_spans(run_id: uuid.UUID) -> Select[tuple[uuid.UUID]]:
    return select(SpanRow.id).where(SpanRow.run_id == run_id)


def _latest(run_id: uuid.UUID) -> Select[tuple[uuid.UUID, str]]:
    """Each of a run's spans with its current text."""
    newest = (
        select(func.max(RevisionRow.id).label("id"))
        .where(RevisionRow.span_id.in_(_run_spans(run_id)))
        .group_by(RevisionRow.span_id)
        .subquery()
    )
    return select(RevisionRow.span_id, RevisionRow.after).join(
        newest, RevisionRow.id == newest.c.id
    )


async def holds_untranslated(s: AsyncSession, run_id: uuid.UUID) -> bool:
    """CGL-267: whether a passage of the run has no translation, so its file's own
    download keeps that paragraph's original words (CGL-273)."""
    blank = func.btrim(RevisionRow.after, _SPACES) == ""
    return await s.scalar(_latest(run_id).where(blank).limit(1)) is not None


async def load_spans(s: AsyncSession, run_id: uuid.UUID) -> StoredSpans:
    rows = list(
        await s.scalars(
            select(SpanRow)
            .where(SpanRow.run_id == run_id)
            .order_by(SpanRow.chunk_ordinal, SpanRow.ordinal)
        )
    )
    scores = {
        r.span_id: r
        for r in await s.scalars(
            select(SpanScoreRow).where(SpanScoreRow.span_id.in_(_run_spans(run_id)))
        )
    }
    flags: dict[uuid.UUID, list[FlagRow]] = defaultdict(list)
    for f in await s.scalars(
        select(FlagRow).where(FlagRow.span_id.in_(_run_spans(run_id))).order_by(FlagRow.id)
    ):
        flags[f.span_id].append(f)
    latest = {span_id: after for span_id, after in (await s.execute(_latest(run_id))).all()}
    origins = await carried_origins(s, run_id)
    corrected = await corrections.applied(s, [run_id])
    spans: list[Span] = []
    row_ids: dict[str, uuid.UUID] = {}
    proposed: list[GlossaryEntry] = []
    for n, row in enumerate(rows, start=1):
        score = scores[row.id]
        sid = f"p{n}"
        row_ids[sid] = row.id
        spans.append(
            Span(
                id=sid,
                chunk_id=row.chunk_id,
                start=row.seg_start,
                end=row.seg_end,
                text=latest[row.id],
                agreement=Agreement(row.agreement),
                chosen_from=row.chosen_from,
                rationale=row.rationale,
                issues=list(row.issues),
                score=SpanScore(
                    signals=dict(score.signals),
                    meaning=score.meaning,
                    style=score.style,
                    reliability=Reliability(score.reliability),
                ),
                flags=[
                    Flag(
                        code=FlagCode(f.code),
                        explanation=f.explanation,
                        evidence=dict(f.evidence),
                        status=FlagStatus(f.status),
                        dismiss_reason=f.dismiss_reason,
                    )
                    for f in flags[row.id]
                ],
                judge_errors=(
                    [JudgeError.model_validate(e) for e in row.judge_errors]
                    if row.judge_errors is not None
                    else None
                ),
                back_translation=row.back_translation,
                formatting=(
                    SpanFormatting.model_validate(row.formatting)
                    if row.formatting is not None
                    else None
                ),
                kept=KeepReason(row.kept) if row.kept is not None else None,
                carried_from=origins.get(row.id),
                corrected_source=corrected.get(row.id),
            )
        )
        proposed.extend(GlossaryEntry.model_validate(t) for t in row.proposed_terms)
    return StoredSpans(spans=spans, row_ids=row_ids, proposed_terms=proposed)


async def apply_sweep(
    s: AsyncSession,
    row_ids: dict[str, uuid.UUID],
    changes: list[SpanChange],
    cleared: Sequence[str] = (),
) -> None:
    """`cleared`: spans whose open terminology flags the guide now upholds without a change to
    their text (CGL-109); those flags are resolved too."""
    if cleared:
        await s.execute(
            update(FlagRow)
            .where(
                FlagRow.span_id.in_([row_ids[span_id] for span_id in cleared]),
                FlagRow.code == FlagCode.TERMINOLOGY_VIOLATION.value,
                FlagRow.status == FlagStatus.OPEN.value,
            )
            .values(status=FlagStatus.RESOLVED.value)
        )
    for c in changes:
        span_row = row_ids[c.span_id]
        s.add(
            RevisionRow(
                span_id=span_row,
                source=RevisionSource.SWEEP.value,
                before=c.before,
                after=c.after,
                reason=c.reason,
            )
        )
        await s.execute(
            update(FlagRow)
            .where(
                FlagRow.span_id == span_row,
                FlagRow.code.in_([code.value for code in c.resolved]),
                FlagRow.status == FlagStatus.OPEN.value,
            )
            .values(status=FlagStatus.RESOLVED.value)
        )
        for f in c.raised:
            s.add(
                FlagRow(
                    span_id=span_row,
                    code=f.code.value,
                    explanation=f.explanation,
                    evidence=f.model_dump(mode="json")["evidence"],
                    status=f.status.value,
                    dismiss_reason=f.dismiss_reason,
                )
            )
    await s.flush()


async def save_corrected(
    s: AsyncSession, row: SpanRow, correction: corrections.Correction, done: CorrectedPassage
) -> None:
    """The passage's new translation, made from its corrected original (CGL-286), over the one
    it has now, which stays in its history and among the versions to pick. The findings and flags
    of the misread original go, whatever a person had decided about them: only the flag that asked
    for a check of the reading stays, answered. The versions the translators made of the misread
    original go too, except one that also covers a neighbouring passage."""
    (span,), (terms,) = done.outcome.spans, done.outcome.proposed_terms
    before = await s.scalar(
        select(RevisionRow.after)
        .where(RevisionRow.span_id == row.id)
        .order_by(RevisionRow.id.desc())
        .limit(1)
    )
    fixes = done.outcome.revisions
    first = fixes[0].before if fixes and fixes[0].before is not None else span.text
    s.add(
        RevisionRow(
            span_id=row.id,
            source=RevisionSource.CORRECTED.value,
            before=before,
            after=first,
            reason=CORRECTED_REASON,
        )
    )
    await s.flush()
    for r in fixes:
        s.add(
            RevisionRow(
                span_id=row.id,
                source=r.source.value,
                before=r.before,
                after=r.after,
                reason=r.reason,
            )
        )
    await _replace_candidates(s, row, done.outcome.candidates, before or "")
    row.agreement = span.agreement.value
    row.chosen_from = span.chosen_from
    row.rationale = span.rationale
    row.issues = list(span.issues)
    row.judge_errors = (
        [e.model_dump(mode="json") for e in span.judge_errors]
        if span.judge_errors is not None
        else None
    )
    row.back_translation = span.back_translation
    row.proposed_terms = [t.model_dump(mode="json") for t in terms]
    row.formatting = None  # the corrected original is plain text
    score = await s.get_one(SpanScoreRow, row.id)
    score.signals = dict(span.score.signals)
    score.meaning, score.style = span.score.meaning, span.score.style
    score.reliability = span.score.reliability.value
    await s.execute(
        delete(FlagRow).where(
            FlagRow.span_id == row.id,
            FlagRow.code.not_in([code.value for code in corrections.READING_FLAGS]),
        )
    )
    for f in span.flags:
        s.add(
            FlagRow(
                span_id=row.id,
                code=f.code.value,
                explanation=f.explanation,
                evidence=f.model_dump(mode="json")["evidence"],
                status=f.status.value,
                dismiss_reason=f.dismiss_reason,
            )
        )
    await s.flush()
    await corrections.apply(s, row.id, correction)
    await apply_sweep(s, {span.id: row.id}, done.changes, done.cleared)


CORRECTED_REASON = "translated again after the original was corrected"


async def _replace_candidates(
    s: AsyncSession, row: SpanRow, candidates: Sequence[Candidate], before: str
) -> None:
    old = await s.scalars(
        select(CandidateRow).where(
            CandidateRow.run_id == row.run_id, CandidateRow.chunk_id == row.chunk_id
        )
    )
    for c in old:
        if covers(row, c.seg_start, c.seg_end):
            await s.delete(c)
    kept = (
        [earlier_text(row.chunk_id, row.seg_start, row.seg_end, before)] if before.strip() else []
    )
    for c in [*candidates, *kept]:
        s.add(
            CandidateRow(
                run_id=row.run_id,
                chunk_id=row.chunk_id,
                chunk_ordinal=row.chunk_ordinal,
                translator=c.translator,
                model=c.model,
                seg_start=row.seg_start,
                seg_end=row.seg_end,
                text=c.text,
                notes=c.notes,
            )
        )


def covers(row: SpanRow, start: str, end: str) -> bool:
    """Whether the segments from `start` to `end` are all the passage's own."""
    return segment_number(row.seg_start) <= segment_number(start) and segment_number(
        end
    ) <= segment_number(row.seg_end)


async def undo_sweep(s: AsyncSession, run_id: uuid.UUID) -> None:
    """Takes the sweep's changes back, reopening the flags it resolved; not one a corrected
    original answered (CGL-286)."""
    await s.execute(
        delete(RevisionRow).where(
            RevisionRow.span_id.in_(_run_spans(run_id)),
            RevisionRow.source == RevisionSource.SWEEP.value,
        )
    )
    await s.execute(
        delete(FlagRow).where(
            FlagRow.span_id.in_(_run_spans(run_id)),
            FlagRow.evidence.contains(SWEPT),
        )
    )
    await s.execute(
        update(FlagRow)
        .where(
            FlagRow.span_id.in_(_run_spans(run_id)),
            FlagRow.status == FlagStatus.RESOLVED.value,
            ~FlagRow.evidence.contains(corrections.RESOLVED_BY),
        )
        .values(status=FlagStatus.OPEN.value)
    )


async def load_candidates(s: AsyncSession, run_id: uuid.UUID) -> list[Candidate]:
    rows = await s.scalars(
        select(CandidateRow)
        .where(CandidateRow.run_id == run_id)
        .order_by(CandidateRow.chunk_ordinal, CandidateRow.id)
    )
    return [
        Candidate(
            chunk_id=r.chunk_id,
            translator=r.translator,
            model=r.model,
            start=r.seg_start,
            end=r.seg_end,
            text=r.text,
            notes=r.notes,
        )
        for r in rows
    ]


async def load_revisions(
    s: AsyncSession, run_id: uuid.UUID, ids_by_row: dict[uuid.UUID, str]
) -> list[Revision]:
    rows = await s.scalars(
        select(RevisionRow)
        .where(
            RevisionRow.span_id.in_(_run_spans(run_id)),
            RevisionRow.source != RevisionSource.ENGINE.value,
        )
        .order_by(RevisionRow.id)
    )
    return [
        Revision(
            span_id=ids_by_row[r.span_id],
            source=RevisionSource(r.source),
            before=r.before,
            after=r.after,
            reason=r.reason,
        )
        for r in rows
    ]
