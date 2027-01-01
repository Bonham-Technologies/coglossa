"""A file's versions (CGL-244), as the database has them: the earlier version a run compares its
file with, and what the run's carry stage decided. The decision itself is `coglossa.versions`.
Functions take an AsyncSession and never commit."""

import uuid
from collections.abc import Sequence

from sqlalchemy import delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from coglossa.schema import CarriedPassage, RevisionSource, RunState, Segment
from coglossa.schema.views import ReviewAction, VersionComparison
from coglossa.segment.sentences import split_sentences
from coglossa.store import outputs, repeats, runs
from coglossa.store.models import (
    Document,
    GuideVersion,
    RevisionRow,
    Run,
    SpanRow,
    StageResult,
)
from coglossa.store.review import Approval, approvals, run_span_ids
from coglossa.versions import CarryPlan, Check, EarlierPassage, EarlierVersion

STAGE = "carry"  # its output has the counts and the removed list; runs.CARRIED the passages


def number(doc: Document) -> int:
    return doc.version or 1


async def lock(s: AsyncSession, doc: Document) -> bool:
    """CGL-293: locks what removing `doc` changes: its runs and those of the version before it,
    then the set (lock order: runs, then the project, as in runs.delete_project). False: a run of
    `doc` was added before the set was locked. That run is not locked, and its worker may hold it
    while it waits for the set, so deleting it now could deadlock."""
    both = [d for d in (doc.id, doc.replaces_id) if d is not None]
    locked = set(
        await s.scalars(
            select(Run.id).where(Run.document_id.in_(both)).order_by(Run.id).with_for_update()
        )
    )
    await runs.lock_project(s, doc.project_id)
    return locked.issuperset(await s.scalars(select(Run.id).where(Run.document_id == doc.id)))


async def remove(s: AsyncSession, doc: Document) -> None:
    """CGL-293: deletes a file's newest version, locked with `lock`, and by cascade its runs,
    their passages and the reviews of them. The version before it is the file's newest again, in
    every language of the two, so the set's repeated originals are compared with it instead."""
    document_id, project_id = doc.id, doc.project_id
    both = [document_id, doc.replaces_id]
    languages = set(
        await s.scalars(select(Run.target_lang).where(Run.document_id.in_(both)).distinct())
    )
    removed = list(await s.scalars(select(Run.id).where(Run.document_id == document_id)))
    await _hand_over_drafts(s, removed)
    await s.execute(delete(Document).where(Document.id == document_id))
    for target_lang in sorted(languages):
        await repeats.refresh_set(s, project_id, target_lang)


async def _hand_over_drafts(s: AsyncSession, removed: Sequence[uuid.UUID]) -> None:
    """A guide draft counts as the set's only while the run it came from is there
    (runs.usable_guide_version). One that another file was translated with becomes that file's, so
    the set keeps the guide it uses; any other goes out of use with the version it was drafted
    from. Approved guide versions stay in use, and keep the id of a run that is gone."""
    users = await s.execute(
        select(Run.guide_version_id, Run.id)
        .join(GuideVersion, GuideVersion.id == Run.guide_version_id)
        .where(
            GuideVersion.source_run_id.in_(removed),
            GuideVersion.status == runs.DRAFT,
            Run.id.not_in(removed),
            Run.state.not_in(runs.UNUSABLE_DRAFT_STATES),
        )
        .order_by(Run.created_at.desc(), Run.id.desc())
    )
    for version_id, run_id in dict(users.all()).items():  # the oldest run comes last, and stays
        await s.execute(
            update(GuideVersion).where(GuideVersion.id == version_id).values(source_run_id=run_id)
        )


async def _finished_run(s: AsyncSession, document_id: uuid.UUID, target_lang: str) -> Run | None:
    """The document's newest finished run in the language. One whose consistency check is running
    again still counts: its passages and a person's checks of them are all there."""
    found = await s.scalars(
        select(Run)
        .where(
            Run.document_id == document_id,
            Run.state.in_(runs.FINISHED_STATES)
            | ((Run.state == RunState.SWEEPING.value) & Run.finished_at.is_not(None)),
        )
        .order_by(Run.created_at.desc(), Run.id.desc())
    )
    wanted = runs.language_key(target_lang)
    return next((r for r in found if runs.language_key(r.target_lang) == wanted), None)


async def earlier_version(s: AsyncSession, run: Run) -> EarlierVersion | None:
    """The version `run`'s file replaces, as its newest finished run in the same language left
    it. None: a first version, or nothing finished in this language to keep anything from."""
    doc = await runs.get_document(s, run.document_id)
    if doc.replaces_id is None:
        return None
    before = await runs.get_document(s, doc.replaces_id)
    source = await _finished_run(s, before.id, run.target_lang)
    if source is None:
        return None
    blocks, segments = await runs.load_source(s, before.id)
    stored = await outputs.load_spans(s, source.id)
    approved = await approvals(s, source.id)
    scored = await _scored_texts(s, source.id)
    version = number(before)
    passages = []
    for n, span in enumerate(stored.spans, start=1):
        row_id = stored.row_ids[span.id]
        approval, origin = approved.get(row_id), span.carried_from
        passages.append(
            EarlierPassage(
                span_id=str(row_id),
                number=n,
                span=span,
                check=_check(approval, version) if approval is not None else None,
                scores_version=origin.origin_version if origin is not None else version,
                scored_before_edit=(origin is not None and origin.scored_before_edit)
                or (approval is not None and approval.text != scored.get(row_id)),
            )
        )
    return EarlierVersion(
        version, str(source.id), passages, _as_corrected(passages, segments), blocks
    )


def _as_corrected(
    passages: Sequence[EarlierPassage], segments: Sequence[Segment]
) -> Sequence[Segment]:
    """CGL-286: the earlier version's originals as people corrected them, so a passage is kept
    only when the new file says what the correction says. A corrected one is cut into sentences
    as a file's text is, in the place of the ones that were read; their ids are their own, and
    with no place in a block's text they have none of its formatting. The passages' spans are
    pointed at them; the earlier run's stored segments stay as they were."""
    corrected = {p.span.start: p.span for p in passages if p.span.corrected_source is not None}
    if not corrected:
        return segments
    found: list[Segment] = []
    until: str | None = None  # the last segment of the corrected passage being replaced
    for segment in segments:
        span = corrected.get(segment.id) if until is None else None
        if span is not None:
            until = span.end
            text = span.corrected_source or ""
            own = [
                Segment(
                    id=f"{segment.id}.{n}",
                    block_id=segment.block_id,
                    start=0,
                    end=0,
                    text=text[a:b],
                )
                for n, (a, b) in enumerate(split_sentences(text), start=1)
            ]
            span.start, span.end = own[0].id, own[-1].id
            found += own
        elif until is None:
            found.append(segment)
        if segment.id == until:
            until = None
    return found


def _check(approval: Approval, version: int) -> Check:
    """The check, and the version it was made in. A passage that was itself kept from an
    earlier version, and not checked again since, passes on the check it came with."""
    if approval.action is ReviewAction.CARRY_OVER:
        version = outputs.carried_origin(approval.payload).checked_version
    return Check(approval.text, version, event=approval.event_id)


async def _scored_texts(s: AsyncSession, run_id: uuid.UUID) -> dict[uuid.UUID, str]:
    """The text each passage's scores belong to: the reviewed text, the correction that replaced
    it, or the text kept from an earlier version; never a sweep's or a person's change."""
    rows = await s.execute(
        select(RevisionRow.span_id, RevisionRow.after)
        .where(
            RevisionRow.span_id.in_(run_span_ids(run_id)),
            RevisionRow.source.not_in((RevisionSource.USER.value, RevisionSource.SWEEP.value)),
        )
        .order_by(RevisionRow.id)
    )
    return dict(rows.all())  # the last one of each passage


async def store_carried(s: AsyncSession, run_id: uuid.UUID, plan: CarryPlan) -> None:
    """The kept passages, in a stage row of their own (CGL-271): the run's page and its status
    read the carry stage's counts without them."""
    row = await runs.begin_stage(s, run_id, runs.CARRIED)
    runs.finish_stage(row, plan.model_dump(mode="json", include={"carried"}))


async def carry_plan(s: AsyncSession, run_id: uuid.UUID) -> CarryPlan | None:
    """What the run's carry stage decided, with the kept passages. None: nothing earlier to keep
    anything from, or not decided yet."""
    decided = await runs.get_stage(s, run_id, STAGE)
    plan = CarryPlan.load(decided.output if decided is not None else None)
    if plan is None:
        return None
    kept = await runs.get_stage(s, run_id, runs.CARRIED)
    if kept is None:  # a run compared before CGL-271: the plan has them itself
        return plan
    return CarryPlan.model_validate({**plan.model_dump(), **(kept.output or {})})


async def carried_in_chunk(
    s: AsyncSession, run_id: uuid.UUID, chunk_id: str
) -> tuple[CarriedPassage, ...]:
    """The passages the run keeps in this chunk; the rest of the plan is not read."""
    in_chunk = func.coalesce(
        StageResult.output["carried"][chunk_id],
        StageResult.output["plan"]["carried"][chunk_id],  # compared before CGL-271
    )
    found = await s.scalar(
        select(in_chunk).where(
            StageResult.run_id == run_id,
            StageResult.stage.in_((STAGE, runs.CARRIED)),
            in_chunk.is_not(None),
        )
    )
    return tuple(CarriedPassage.model_validate(p) for p in found or ())


async def comparison(
    s: AsyncSession, run_id: uuid.UUID, rows: Sequence[StageResult]
) -> VersionComparison | None:
    """What became of the earlier version's passages and how many of this one's were kept, given
    the run's stage `rows`; None for a run that was compared with no earlier version."""
    output = next((r.output for r in rows if r.stage == STAGE), None)
    plan = CarryPlan.load(output)
    if plan is None:
        return None
    translated, carried = (
        await s.execute(
            select(
                func.count().filter(SpanRow.kept.is_(None), SpanRow.carried_version.is_(None)),
                func.count().filter(SpanRow.carried_version.is_not(None)),
            ).where(SpanRow.run_id == run_id)
        )
    ).one()
    return VersionComparison(
        from_version=plan.from_version,
        carried=carried,
        translated=translated,
        sent_back_for_guide=plan.sent_back_for_guide,
        removed_total=plan.removed_total,
        removed=plan.removed,
    )
