"""Repeated originals across a set (CGL-113): when a file finishes, its passages are compared with
those of the set's other finished files in the same language (each file's newest translation),
and the flags of every one of those files are brought up to date: a passage whose original
another passage shares with a different translation is flagged, one whose conflict is gone loses
its open flag. A flag a person accepted or dismissed is left as it is. Files still translating
are compared when they finish. A reviewer's change of a passage (an edit, a translator's version,
an XLIFF upload) brings them up to date too (CGL-153). Only a file's newest run takes part: a
superseded run changes nothing. Functions take an AsyncSession and never commit."""

import uuid
from collections import defaultdict
from dataclasses import dataclass

from sqlalchemy import delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from coglossa.schema import Flag, FlagCode, FlagStatus
from coglossa.stages.repeats import Passage, repeat_flags
from coglossa.store import corrections, runs
from coglossa.store.models import Document, FlagRow, RevisionRow, Run, SegmentRow, SpanRow
from coglossa.store.review import segment_range

CODE = FlagCode.INCONSISTENT_REPEAT.value


@dataclass(frozen=True)
class Member:
    run_id: uuid.UUID
    document_id: uuid.UUID
    filename: str


async def members(s: AsyncSession, run: Run) -> list[Member]:
    """For every file of `run`'s set, its newest run in `run`'s language when that run is
    finished: the files a person sees in the set and can review. None when `run` is not one of
    them (its file has a newer run, or it is not finished): a superseded run neither joins the
    comparison nor changes other files' flags (CGL-153). Nor does a file with a newer version
    (CGL-244): its passages are the new version's too. In file-name order."""
    doc = await runs.get_document(s, run.document_id)
    found = await _finished(s, doc.project_id, run.target_lang)
    return found if any(m.run_id == run.id for m in found) else []


async def _finished(s: AsyncSession, project_id: uuid.UUID, target_lang: str) -> list[Member]:
    newest = (
        select(
            Run.id,
            Run.state,
            Run.document_id,
            func.row_number()
            .over(partition_by=Run.document_id, order_by=(Run.created_at.desc(), Run.id.desc()))
            .label("rank"),
        )
        .join(Document, Document.id == Run.document_id)
        .where(
            Document.project_id == project_id,
            Run.target_lang == target_lang,
            Document.id.not_in(runs.replaced_documents()),
        )
        .subquery()
    )
    rows = await s.execute(
        select(newest.c.id, newest.c.document_id, Document.filename)
        .join(Document, Document.id == newest.c.document_id)
        .where(newest.c.rank == 1, newest.c.state.in_(runs.FINISHED_STATES))
    )
    found = [Member(*row) for row in rows]
    # by file name, so the versions a flag lists keep their order whichever file finished last
    return sorted(found, key=lambda m: (m.filename, str(m.run_id)))


@dataclass
class SetPassages:
    passages: list[Passage]  # translated passages; key: span row id
    span_ids: list[uuid.UUID]  # every passage of the members, the ones left as written too
    flags: dict[uuid.UUID, list[FlagRow]]  # this check's flags, by span row id


async def load(s: AsyncSession, found: list[Member]) -> SetPassages:
    run_ids = [m.run_id for m in found]
    by_run = {m.run_id: m for m in found}
    spans = (
        await s.execute(
            select(SpanRow.id, SpanRow.run_id, SpanRow.seg_start, SpanRow.seg_end, SpanRow.kept)
            .where(SpanRow.run_id.in_(run_ids))
            .order_by(SpanRow.run_id, SpanRow.chunk_ordinal, SpanRow.ordinal)
        )
    ).all()
    newest = (
        select(func.max(RevisionRow.id))
        .join(SpanRow, SpanRow.id == RevisionRow.span_id)
        .where(SpanRow.run_id.in_(run_ids))
        .group_by(RevisionRow.span_id)
    )
    texts = dict(
        (
            await s.execute(
                select(RevisionRow.span_id, RevisionRow.after).where(RevisionRow.id.in_(newest))
            )
        ).all()
    )
    segments: dict[uuid.UUID, dict[str, str]] = defaultdict(dict)
    for document_id, segment_id, text in await s.execute(
        select(SegmentRow.document_id, SegmentRow.segment_id, SegmentRow.text).where(
            SegmentRow.document_id.in_({m.document_id for m in found})
        )
    ):
        segments[document_id][segment_id] = text
    corrected = await corrections.applied(s, run_ids)  # CGL-286
    flags: dict[uuid.UUID, list[FlagRow]] = defaultdict(list)
    for flag in await s.scalars(
        select(FlagRow)
        .join(SpanRow, SpanRow.id == FlagRow.span_id)
        .where(SpanRow.run_id.in_(run_ids), FlagRow.code == CODE)
        .order_by(FlagRow.id)
    ):
        flags[flag.span_id].append(flag)
    # a pair of two files that may not match says nothing about how its original is translated
    # (CGL-285)
    unlikely = set(
        await s.scalars(
            select(FlagRow.span_id)
            .join(SpanRow, SpanRow.id == FlagRow.span_id)
            .where(SpanRow.run_id.in_(run_ids), FlagRow.code == FlagCode.PAIR_MAY_NOT_MATCH.value)
        )
    )
    passages: list[Passage] = []
    numbers: dict[uuid.UUID, int] = defaultdict(int)
    order = {m.run_id: n for n, m in enumerate(found)}
    for span_id, run_id, start, end, kept in sorted(spans, key=lambda row: order[row[1]]):
        numbers[run_id] += 1
        member = by_run[run_id]
        if kept is not None or span_id in unlikely:
            continue
        source = segments[member.document_id]
        passages.append(
            Passage(
                key=span_id,
                source=corrected.get(span_id)
                or " ".join(source[i] for i in segment_range(start, end) if i in source),
                text=texts[span_id],
                place={"number": numbers[run_id], "span_id": str(span_id), "run_id": str(run_id)},
                origin=run_id,
                file=member.filename,
            )
        )
    return SetPassages(passages, [row[0] for row in spans], flags)


async def refresh(s: AsyncSession, run: Run) -> SetPassages:
    """Brings the flags of `run`'s set up to date. The project row is locked first, so two files
    finishing together do not both add a flag; callers hold their runs' locks already (lock
    order: runs, then the project, as in runs.delete_project)."""
    doc = await runs.get_document(s, run.document_id)
    await runs.lock_project(s, doc.project_id)
    return await _sync(s, await members(s, run))  # nothing for a superseded run


async def refresh_set(s: AsyncSession, project_id: uuid.UUID, target_lang: str) -> None:
    """`refresh` in one language with no run to start from: a file, or a version of one
    (CGL-293), left the set, whose row the caller has locked."""
    await _sync(s, await _finished(s, project_id, target_lang))


async def _sync(s: AsyncSession, compared: list[Member]) -> SetPassages:
    found = await load(s, compared)
    wanted = repeat_flags(found.passages)
    for span_id in found.span_ids:
        await sync_flag(s, span_id, wanted.get(span_id), found.flags.get(span_id, []))
    await s.flush()
    return found


async def sync_flag(
    s: AsyncSession,
    span_id: uuid.UUID,
    wanted: Flag | None,
    rows: list[FlagRow],
    code: str = CODE,
) -> None:
    """Brings a passage's flag of `code` to `wanted` (None: no flag), given its `rows` of that
    code; also for the subtitle length check (CGL-148, store/subtitles.py)."""
    if any(row.status != FlagStatus.OPEN.value for row in rows):
        return  # a person decided about this passage's flag
    # A file finishing locks only its own run, so a person may decide about another file's flag
    # after `rows` were read: every write is limited to a flag that is still open.
    still_open = FlagRow.status == FlagStatus.OPEN.value
    if wanted is None:
        if rows:
            await s.execute(
                delete(FlagRow).where(FlagRow.id.in_([row.id for row in rows]), still_open)
            )
        return
    evidence = wanted.model_dump(mode="json")["evidence"]
    if not rows:
        s.add(
            FlagRow(
                span_id=span_id,
                code=code,
                explanation=wanted.explanation,
                evidence=evidence,
                status=FlagStatus.OPEN.value,
            )
        )
        return
    row = rows[0]  # one at most: the project lock keeps two refreshes apart
    if (row.explanation, row.evidence) != (wanted.explanation, evidence):
        await s.execute(
            update(FlagRow)
            .where(FlagRow.id == row.id, still_open)
            .values(explanation=wanted.explanation, evidence=evidence)
        )
