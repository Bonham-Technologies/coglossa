"""The review view (spec §8.4): pages of spans with filters, one span's full detail, and (Task
11 of the M4a plan) the review actions. Spans are addressed by their row id; `number` is the
reading-order position the report calls p<number>."""

import uuid
from collections.abc import Sequence
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from coglossa import service
from coglossa.catalog import guide_view
from coglossa.export.xliff import XliffFile, text_digest
from coglossa.export.xliff import passages as xliff_passages
from coglossa.ingest.pairs import made_elsewhere
from coglossa.schema import (
    Agreement,
    BlockKind,
    Candidate,
    DocumentProfile,
    Entity,
    FlagCode,
    FlagStatus,
    GlossaryEntry,
    Guide,
    JudgeError,
    KeepReason,
    Reliability,
    RevisionSource,
    RunState,
    SpanFormatting,
    SpanScore,
)
from coglossa.schema.guide import tidy_forms
from coglossa.schema.translation import ELSEWHERE
from coglossa.schema.views import (
    FoundFile,
    FoundPassage,
    GuideView,
    OriginalCorrection,
    RefusedPassage,
    ReviewAction,
    ReviewFlag,
    ReviewSpan,
    RevisionEntry,
    SetFound,
    SpanDetail,
    SpanPage,
    UsedEverywhere,
    XliffImport,
)
from coglossa.scoring.aggregate import terminology_explanation
from coglossa.scoring.rules import guide_check, term_in
from coglossa.stages.repeats import compared, normalise, same_ending_as
from coglossa.store import corrections, outputs, repeats, runs, subtitles
from coglossa.store import memory as memory_store
from coglossa.store import review as review_store
from coglossa.store.db import Database
from coglossa.store.models import CandidateRow, FlagRow, GuideVersion, Run, SpanRow
from coglossa.store.review import (
    MAX_SEARCH,
    SOURCE_JOIN,
    SpanFilter,
    SpanRecord,
    segment_number,
    segment_range,
)
from coglossa.text import clean_text, entry_key

MAX_PAGE = 500


def _flag(row: FlagRow) -> ReviewFlag:
    return ReviewFlag(
        id=row.id,
        code=FlagCode(row.code),
        explanation=row.explanation,
        evidence=dict(row.evidence),
        status=FlagStatus(row.status),
        dismiss_reason=row.dismiss_reason,
    )


async def _review_spans(
    s: AsyncSession, document_id: uuid.UUID, records: Sequence[SpanRecord]
) -> list[ReviewSpan]:
    ids = [r.span.id for r in records]
    flags = await review_store.flags_of(s, ids)
    texts = await review_store.latest_texts(s, ids)
    edited = await review_store.edited_spans(s, ids)
    origins = await outputs.carried_origins(s, records[0].span.run_id, ids) if records else {}
    corrected = await corrections.applied(s, {r.span.run_id for r in records}, ids)
    wanted = {seg for r in records for seg in segment_range(r.span.seg_start, r.span.seg_end)}
    sources = await review_store.segment_texts(s, document_id, wanted)
    starts = {r.span.seg_start for r in records}
    kinds = await review_store.named_kind_segments(s, document_id, starts)
    spans = []
    for record in records:
        span, score = record.span, record.score
        segment_ids = segment_range(span.seg_start, span.seg_end)
        spans.append(
            ReviewSpan(
                id=str(span.id),
                number=record.number,
                chunk_id=span.chunk_id,
                start=span.seg_start,
                end=span.seg_end,
                source=corrected.get(span.id)
                or SOURCE_JOIN.join(sources[i] for i in segment_ids if i in sources),
                text=texts[span.id],
                agreement=Agreement(span.agreement),
                score=SpanScore(
                    signals=dict(score.signals),
                    meaning=score.meaning,
                    style=score.style,
                    reliability=Reliability(score.reliability),
                ),
                flags=[_flag(f) for f in flags.get(span.id, [])],
                edited=span.id in edited,
                formatted_text=SpanFormatting.model_validate(span.formatting).text
                if span.formatting is not None
                else None,
                kept=KeepReason(span.kept) if span.kept is not None else None,
                carried_from=origins.get(span.id),
                picture_description=kinds.get(span.seg_start) is BlockKind.ALT_TEXT,
                chart_text=kinds.get(span.seg_start) is BlockKind.CHART_TEXT,
                diagram_text=kinds.get(span.seg_start) is BlockKind.DIAGRAM_TEXT,
                comment=kinds.get(span.seg_start) is BlockKind.COMMENT,
                original_corrected=span.id in corrected,
            )
        )
    return spans


async def span_page(
    db: Database,
    run_id: uuid.UUID,
    filt: SpanFilter | None = None,
    *,
    offset: int = 0,
    limit: int = 100,
) -> SpanPage:
    if offset < 0 or not 1 <= limit <= MAX_PAGE:
        raise service.InvalidRequestError(f"offset must be ≥ 0 and limit between 1 and {MAX_PAGE}")
    filt = filt or SpanFilter()
    _check_search(filt)
    async with db.session() as s:
        run = await runs.get_run(s, run_id)
        total, records = await review_store.span_records(
            s, run_id, filt, offset=offset, limit=limit
        )
        spans = await _review_spans(s, run.document_id, records)
    return SpanPage(total=total, offset=offset, limit=limit, spans=spans)


def _check_search(filt: SpanFilter) -> None:
    if filt.text is not None and len(filt.text) > MAX_SEARCH:
        raise service.InvalidRequestError(f"a search is at most {MAX_SEARCH} characters")
    try:
        review_store.check_storable(filt.text)
    except review_store.InvalidSearchError as e:
        raise service.InvalidRequestError(str(e)) from None


async def find_in_set(db: Database, run_id: uuid.UUID, filt: SpanFilter) -> SetFound:
    """CGL-151: the files of the run's set in its language (each file's newest finished run, as
    the set shows them) with passages `filt` matches: how many, and the first of them. A run that
    is not one of those files (still translating, or superseded) is searched on its own. Files
    with no match are left out; a filter with no search finds nothing."""
    _check_search(filt)
    async with db.session() as s:
        run = await runs.get_run(s, run_id)
        found = await repeats.members(s, run)
        if not found:
            doc = await runs.get_document(s, run.document_id)
            found = [repeats.Member(run.id, run.document_id, doc.filename)]
        counts = await review_store.found_in(s, [m.run_id for m in found], filt)
    return SetFound(
        files=[
            FoundFile(
                run_id=str(m.run_id),
                document_id=str(m.document_id),
                filename=m.filename,
                count=counts[m.run_id][0],
                passages=[FoundPassage.model_validate(p) for p in counts[m.run_id][1]],
            )
            for m in found
            if m.run_id in counts
        ]
    )


def _overlaps(candidate: CandidateRow, span: SpanRow) -> bool:
    return segment_number(candidate.seg_start) <= segment_number(span.seg_end) and segment_number(
        candidate.seg_end
    ) >= segment_number(span.seg_start)


async def _versions(
    s: AsyncSession, run_id: uuid.UUID, span: SpanRow, *, again: bool
) -> list[CandidateRow]:
    """The translators' versions over the passage's text. `again`: it follows a corrected
    original (CGL-286), so one that also covers a neighbour translates what was misread and is
    left out."""
    return [
        c
        for c in await review_store.chunk_candidates(s, run_id, span.chunk_id)
        if (outputs.covers(span, c.seg_start, c.seg_end) if again else _overlaps(c, span))
    ]


async def _detail(s: AsyncSession, run_id: uuid.UUID, span_id: uuid.UUID) -> SpanDetail:
    run = await runs.get_run(s, run_id)
    record = await review_store.span_record(s, run_id, span_id)
    (base,) = await _review_spans(s, run.document_id, [record])
    span = record.span
    correction = await corrections.newest(s, run_id, span_id)
    waiting = None
    if correction is not None and not correction.applied:
        busy = span_id in await corrections.translating(s, [run_id])
        waiting = OriginalCorrection(
            state="translating" if busy else "failed", text=correction.after
        )
    candidates = [
        Candidate(
            chunk_id=c.chunk_id,
            translator=c.translator,
            model=c.model,
            start=c.seg_start,
            end=c.seg_end,
            text=c.text,
            notes=c.notes,
        )
        for c in await _versions(s, run_id, span, again=await _again(s, run_id, span_id))
    ]
    revisions = [
        RevisionEntry(
            source=RevisionSource(r.source),
            before=r.before,
            after=r.after,
            reason=r.reason,
            created_at=r.created_at,
        )
        for r in await review_store.revisions_of(s, span_id)
    ]
    return SpanDetail(
        **base.model_dump(),
        chosen_from=span.chosen_from,
        rationale=span.rationale,
        issues=list(span.issues),
        judge_errors=[JudgeError.model_validate(e) for e in span.judge_errors]
        if span.judge_errors is not None
        else None,
        back_translation=span.back_translation,
        candidates=candidates,
        revisions=revisions,
        approved_before=await _approved_before(s, run, base.source) if base.kept is None else None,
        can_correct_original=RunState(run.state) in _REVIEWABLE
        and await _can_correct(s, run, span),
        original_as_read=await _as_read(s, run, span) if base.original_corrected else None,
        correction=waiting,
    )


async def _again(s: AsyncSession, run_id: uuid.UUID, span_id: uuid.UUID) -> bool:
    return bool(await corrections.translated_again(s, run_id, [span_id]))


async def _approved_before(s: AsyncSession, run: Run, source: str) -> str | None:
    """CGL-92: what the set's memory says this passage's original was approved as."""
    if run.profile is None:
        return None
    doc = await runs.get_document(s, run.document_id)
    source_lang = DocumentProfile.model_validate(run.profile).source_lang
    return await memory_store.approved_before(
        s, doc.project_id, source_lang, run.target_lang, source
    )


async def span_detail(db: Database, run_id: uuid.UUID, span_id: uuid.UUID) -> SpanDetail:
    async with db.session() as s:
        return await _detail(s, run_id, span_id)


_REVIEWABLE = (RunState.COMPLETE, RunState.COMPLETE_WITH_ERRORS)


async def _writable(s: AsyncSession, run_id: uuid.UUID) -> Run:
    """The run, locked: review actions change only a complete run, whose report and exports
    show them, and never while its sweep (a re-sweep) runs."""
    run = await runs.get_run(s, run_id, lock=True)
    state = RunState(run.state)
    if state is RunState.SWEEPING:
        raise service.InvalidRunStateError(
            f"run {run_id} is running its consistency sweep; try again when it finishes"
        )
    if state not in _REVIEWABLE:
        raise service.InvalidRunStateError(
            f"run {run_id} is {state}; review actions are available once the run is complete"
        )
    return run


async def _free(s: AsyncSession, run_id: uuid.UUID, span_id: uuid.UUID) -> None:
    """Refuses a change to a passage being translated again from a corrected original
    (CGL-286): it would be about a text that is on its way out."""
    if span_id in await corrections.translating(s, [run_id]):
        raise service.BeingTranslatedError()


async def _follow_correction(s: AsyncSession, run_id: uuid.UUID, span_id: uuid.UUID) -> bool:
    """CGL-286: when translating the passage again from its corrected original failed, a person's
    own translation, choice or acceptance is the one that follows it, so the correction is in
    force from now on. False: there is none waiting for that."""
    correction = await corrections.newest(s, run_id, span_id)
    if correction is None or correction.applied:
        return False
    await corrections.apply(s, span_id, correction)
    return True


def _payload(user: str | None, **data: Any) -> dict[str, Any]:
    return {"user": user, **data}


_EMPTY = "the translation must not be empty"


async def _current_text(s: AsyncSession, span_id: uuid.UUID) -> str:
    return (await review_store.latest_texts(s, [span_id]))[span_id]


def _refuse_if_changed(changed: bool, current: str, text: str) -> None:
    """`changed`: someone else changed the passage since the person started from it. Then the
    change is refused rather than silently replacing theirs (CGL-36), unless it would change
    nothing."""
    if changed and text != current:
        raise service.PassageChangedError(current)


def _check_base(base: str | None, current: str, text: str) -> None:
    """`base`, when given, is the text the reviewer started from, exactly as the API sent it."""
    _refuse_if_changed(base is not None and base != current, current, text)


async def _record_edit(
    s: AsyncSession,
    run_id: uuid.UUID,
    span_id: uuid.UUID,
    *,
    before: str,
    after: str,
    reason: str,
    user: str | None,
) -> None:
    """A person's new text for a passage: a user revision and an edit in the feedback log."""
    await review_store.add_revision(s, span_id, before=before, after=after, reason=reason)
    await review_store.add_event(
        s,
        run_id,
        span_id,
        ReviewAction.EDIT,
        _payload(user, before=before, after=after, reason=reason),
    )


async def edit_span(
    db: Database,
    run_id: uuid.UUID,
    span_id: uuid.UUID,
    text: str,
    *,
    reason: str | None = None,
    base: str | None = None,
    user: str | None = None,
) -> SpanDetail:
    text = clean_text(text)
    if not text.strip():
        raise service.InvalidRequestError(_EMPTY)
    async with db.session() as s, s.begin():
        run = await _writable(s, run_id)
        await review_store.span_record(s, run_id, span_id)
        await _free(s, run_id, span_id)
        current = await _current_text(s, span_id)
        _check_base(base, current, text)
        if text != current:
            await _follow_correction(s, run_id, span_id)
            note = clean_text(reason or "").strip() or "edited by a reviewer"
            await _record_edit(
                s, run_id, span_id, before=current, after=text, reason=note, user=user
            )
            await review_store.refresh_formatting(s, [span_id])  # CGL-169
            await subtitles.refresh(s, run)  # CGL-148
            await repeats.refresh(s, run)
        return await _detail(s, run_id, span_id)


def _tiles(pieces: list[CandidateRow], span: SpanRow) -> bool:
    if pieces[0].seg_start != span.seg_start or pieces[-1].seg_end != span.seg_end:
        return False
    return all(
        segment_number(nxt.seg_start) == segment_number(prev.seg_end) + 1
        for prev, nxt in zip(pieces, pieces[1:], strict=False)
    )


async def use_candidate(
    db: Database,
    run_id: uuid.UUID,
    span_id: uuid.UUID,
    translator: str,
    *,
    base: str | None = None,
    user: str | None = None,
) -> SpanDetail:
    async with db.session() as s, s.begin():
        run = await _writable(s, run_id)
        span = (await review_store.span_record(s, run_id, span_id)).span
        await _free(s, run_id, span_id)
        offered = await _versions(s, run_id, span, again=await _again(s, run_id, span_id))
        pieces = sorted(
            (c for c in offered if c.translator == translator),
            key=lambda c: segment_number(c.seg_start),
        )
        if not pieces:
            raise service.InvalidRequestError(f"no '{translator}' candidate covers this passage")
        if not _tiles(pieces, span):
            raise service.ConflictError(
                f"the '{translator}' candidate's passage boundaries differ from this passage "
                f"({span.seg_start}–{span.seg_end}); copy its text and edit instead"
            )
        text = " ".join(clean_text(p.text).strip() for p in pieces)
        if not text.strip():
            raise service.InvalidRequestError(_EMPTY)
        current = await _current_text(s, span_id)
        _check_base(base, current, text)
        followed = await _follow_correction(s, run_id, span_id)
        if text != current:
            await review_store.add_revision(
                s, span_id, before=current, after=text, reason=f"used the {translator} candidate"
            )
            await review_store.refresh_formatting(s, [span_id])  # CGL-169
        if text != current or followed:
            await subtitles.refresh(s, run)  # CGL-148
            await repeats.refresh(s, run)
        await review_store.add_event(
            s,
            run_id,
            span_id,
            ReviewAction.USE_CANDIDATE,
            _payload(user, translator=translator, before=current, after=text),
        )
        return await _detail(s, run_id, span_id)


async def accept_span(
    db: Database, run_id: uuid.UUID, span_id: uuid.UUID, *, user: str | None = None
) -> SpanDetail:
    async with db.session() as s, s.begin():
        run = await _writable(s, run_id)
        await review_store.span_record(s, run_id, span_id)
        await _free(s, run_id, span_id)
        if await _follow_correction(s, run_id, span_id):
            await subtitles.refresh(s, run)  # CGL-148
            await repeats.refresh(s, run)  # CGL-113
        accepted = await review_store.set_open_flags(s, span_id, FlagStatus.ACCEPTED)
        # the text accepted, so a checked-only memory (CGL-89) need not date it by the clock
        text = await _current_text(s, span_id)
        await review_store.add_event(
            s, run_id, span_id, ReviewAction.ACCEPT, _payload(user, flags=accepted, text=text)
        )
        return await _detail(s, run_id, span_id)


_NOT_READ = (
    "only an original that was read from a picture or heard in a recording, and translated here, "
    "can be corrected"
)


async def _can_correct(s: AsyncSession, run: Run, span: SpanRow) -> bool:
    """CGL-286: whether a person can correct the passage's original: a model read it, so it may
    be misread, and its translation was made here, so it can be made again."""
    if span.kept is not None or span.chosen_from == ELSEWHERE:
        return False
    doc = await runs.get_document(s, run.document_id)
    return not made_elsewhere(doc.format) and await corrections.read_by_model(
        s, doc.id, segment_range(span.seg_start, span.seg_end)
    )


def _spaced(text: str) -> str:
    return " ".join(text.split())


async def correct_original(
    db: Database,
    queue: service.JobQueue,
    run_id: uuid.UUID,
    span_id: uuid.UUID,
    text: str,
    *,
    base: str | None = None,
    user: str | None = None,
) -> SpanDetail:
    """CGL-286: a person writes what the picture or the recording really says, and the passage is
    translated again from that. The correction is recorded apart from the text as it was read,
    which stays as it is, and takes effect with the new translation (store.corrections); until
    then the passage can't be changed. The same correction sent again after a failure, or while
    one waits, only queues the work again. `base`: the original the person started from."""
    text = clean_text(text).strip()
    if not text:
        raise service.InvalidRequestError("the original must not be empty")
    async with db.session() as s, s.begin():
        run = await _writable(s, run_id)
        span = (await review_store.span_record(s, run_id, span_id)).span
        if not await _can_correct(s, run, span):
            raise service.InvalidRequestError(_NOT_READ)
        last = await corrections.newest(s, run_id, span_id)
        waiting = last if last is not None and not last.applied else None
        same = waiting is not None and waiting.after == text
        if not same:
            await _free(s, run_id, span_id)
            current = await _span_source(s, run, span_id)
            _check_base(base, current, text)
            if waiting is None and text == current.strip():
                raise service.InvalidRequestError("the original already says this")
            as_read = _spaced(text) == _spaced(await _as_read(s, run, span))
            await review_store.add_event(
                s,
                run_id,
                span_id,
                ReviewAction.CORRECT_ORIGINAL,
                corrections.payload(user, before=current, after=text, as_read=as_read),
            )
            await corrections.ask_again(s, span_id)
        if span_id not in await corrections.translating(s, [run_id]):
            await runs.begin_stage(s, run_id, runs.CORRECT, str(span_id))
        detail = await _detail(s, run_id, span_id)
    await service.queue_correction(queue, run_id, span_id)
    return detail


async def use_everywhere(
    db: Database,
    run_id: uuid.UUID,
    span_id: uuid.UUID,
    *,
    base: str | None = None,
    user: str | None = None,
) -> UsedEverywhere:
    """CGL-113 "Use this version everywhere": every passage of the run's set whose original is the
    same as this passage's but whose translation differs gets this passage's translation, each
    keeping its own spacing and final punctuation, as a reviewer's edit (a revision and an edit
    event on its own run); then the set's repeat flags are brought up to date, which clears them.
    The set is the run's file and the other files' newest finished runs in its language."""
    async with db.session() as s, s.begin():
        run = await runs.get_run(s, run_id)
        # lock order: the set's runs, then the project (runs.delete_project)
        wanted = [m.run_id for m in await repeats.members(s, run)]
        locked = set(
            await s.scalars(
                select(Run.id).where(Run.id.in_(wanted)).order_by(Run.id).with_for_update()
            )
        )
        run = await _writable(s, run_id)
        record = await review_store.span_record(s, run_id, span_id)
        current = await _current_text(s, span_id)
        if base is not None and base != current:
            raise service.PassageChangedError(current)
        doc = await runs.get_document(s, run.document_id)
        await runs.lock_project(s, doc.project_id)
        # a file that began a recheck before its lock was taken is left out
        found = [m for m in await repeats.members(s, run) if m.run_id in locked]
        if all(m.run_id != run_id for m in found):  # a superseded run changes no file (CGL-153)
            raise service.InvalidRunStateError(SUPERSEDED)
        loaded = await repeats.load(s, found)
        await _free(s, run_id, span_id)
        busy = await corrections.translating(s, [m.run_id for m in found])  # CGL-286: left alone
        mine = next((p for p in loaded.passages if p.key == span_id), None)  # None: left as written
        same = [
            p
            for p in loaded.passages
            if mine is not None
            and compared(mine)
            and p.key != span_id
            and p.key not in busy
            and compared(p)
            and normalise(p.source) == normalise(mine.source)
            and normalise(p.text) != normalise(current)
        ]
        where = f"passage {record.number}"
        for p in same:
            after = same_ending_as(current, p.text)
            note = "used the translation of " + (
                where if p.origin == run_id else f"{where} of {doc.filename}"
            )
            await review_store.add_revision(s, p.key, before=p.text, after=after, reason=note)
            await review_store.add_event(
                s,
                p.origin,
                p.key,
                ReviewAction.EDIT,
                _payload(user, before=p.text, after=after, reason=note),
            )
        await review_store.refresh_formatting(s, [p.key for p in same])  # CGL-169
        for origin in dict.fromkeys(p.origin for p in same):  # CGL-148: each file changed
            await subtitles.refresh(s, await runs.get_run(s, origin))
        await repeats.refresh(s, run)
        return UsedEverywhere(
            span=await _detail(s, run_id, span_id),
            changed=len(same),
            files=len({p.origin for p in same}),
        )


SUPERSEDED = (
    "This file has a newer translation. Open it to use this version in every passage with the "
    "same original."
)

_FLAG_ACTIONS = {
    FlagStatus.ACCEPTED: ReviewAction.ACCEPT_FLAG,
    FlagStatus.DISMISSED: ReviewAction.DISMISS_FLAG,
    FlagStatus.OPEN: ReviewAction.REOPEN_FLAG,
}


async def set_flag_status(
    db: Database,
    run_id: uuid.UUID,
    flag_id: int,
    status: FlagStatus,
    *,
    reason: str | None = None,
    user: str | None = None,
) -> SpanDetail:
    if status not in _FLAG_ACTIONS:
        raise service.InvalidRequestError(
            "only the sweep resolves flags; use accepted, dismissed or open"
        )
    reason = clean_text(reason or "").strip() or None
    if status is FlagStatus.DISMISSED and reason is None:
        raise service.InvalidRequestError("dismissing a flag needs a reason")
    async with db.session() as s, s.begin():
        await _writable(s, run_id)
        flag = await review_store.get_flag(s, run_id, flag_id)
        await _free(s, run_id, flag.span_id)
        before = flag.status
        flag.status = status.value
        flag.dismiss_reason = reason if status is FlagStatus.DISMISSED else None
        await review_store.add_event(
            s,
            run_id,
            flag.span_id,
            _FLAG_ACTIONS[status],
            _payload(user, flag=flag_id, code=flag.code, before=before, reason=reason),
        )
        return await _detail(s, run_id, flag.span_id)


def _trimmed[E: GlossaryEntry | Entity](entry: E, key: str) -> E:
    """The entry with control characters cleaned from every text field, and its key attribute
    (`term` or `name`) and its rendering trimmed."""
    cleaned: dict[str, Any] = {
        name: clean_text(value) for name, value in entry if isinstance(value, str)
    }
    for name in ("forms", "source_forms", "avoid"):  # CGL-109, CGL-147
        if hasattr(entry, name):
            cleaned[name] = tidy_forms([clean_text(f) for f in getattr(entry, name)])
    cleaned[key], cleaned["rendering"] = cleaned[key].strip(), cleaned["rendering"].strip()
    return entry.model_copy(update=cleaned)


def _with_entry[E: GlossaryEntry | Entity](entries: list[E], entry: E, key: str) -> list[E]:
    """`entries` with `entry` replacing the one of the same key (case-insensitive), or appended."""
    wanted = entry_key(getattr(entry, key))
    if any(entry_key(getattr(e, key)) == wanted for e in entries):
        return [entry if entry_key(getattr(e, key)) == wanted else e for e in entries]
    return [*entries, entry]


async def add_guide_entry(
    db: Database,
    run_id: uuid.UUID,
    span_id: uuid.UUID,
    entry: GlossaryEntry | Entity,
    *,
    user: str | None = None,
) -> GuideView:
    """Spec §8.4 "add to guide": the entry joins the project's guide as a new approved
    version. The run keeps the version it was translated with; re-running the sweep applies
    new locked entries to it."""
    glossary = isinstance(entry, GlossaryEntry)
    key = "term" if glossary else "name"
    entry = _trimmed(entry, key)
    if not getattr(entry, key) or not entry.rendering:
        raise service.InvalidRequestError("a guide entry needs a term or name and a rendering")
    async with db.session() as s, s.begin():
        run = await _writable(s, run_id)
        await review_store.span_record(s, run_id, span_id)
        project_id, current = await _set_guide(s, run)
        if isinstance(entry, GlossaryEntry):
            guide = current.model_copy(
                update={"glossary": _with_entry(current.glossary, entry, "term")}
            )
        else:
            guide = current.model_copy(
                update={"entities": _with_entry(current.entities, entry, "name")}
            )
        service.check_avoid(guide)
        row = await _add_version(s, run, project_id, guide)
        kind = "glossary" if glossary else "entity"
        await review_store.add_event(
            s,
            run_id,
            span_id,
            ReviewAction.ADD_TO_GUIDE,
            _payload(user, kind=kind, entry=entry.model_dump(mode="json"), version=row.version),
        )
        return guide_view(row)


async def _set_guide(s: AsyncSession, run: Run) -> tuple[uuid.UUID, Guide]:
    """The run's set guide as it is now, with the project locked for a new version of it."""
    doc = await runs.get_document(s, run.document_id)
    await runs.lock_project(s, doc.project_id)
    base = await runs.prior_guide(s, doc.project_id, run.target_lang)
    if base is None:
        raise service.InvalidRunStateError(
            "the project has no guide yet; wait for the run to build one"
        )
    return doc.project_id, Guide.model_validate(base.content)


async def _add_version(
    s: AsyncSession, run: Run, project_id: uuid.UUID, guide: Guide
) -> GuideVersion:
    return await runs.add_guide_version(
        s,
        project_id,
        guide,
        target_lang=run.target_lang,
        status=runs.APPROVED,
        author=runs.USER,
        source_run_id=run.id,
    )


def _accept_form[E: GlossaryEntry | Entity](
    entries: list[E], key: str, word: str, form: str
) -> list[E] | None:
    """`entries` with `form` among the forms of the entry for `word`; None without one."""
    wanted = entry_key(word)
    if not any(entry_key(getattr(e, key)) == wanted for e in entries):
        return None
    return [
        e.model_copy(update={"forms": tidy_forms([*e.forms, form])})
        if entry_key(getattr(e, key)) == wanted
        else e
        for e in entries
    ]


async def accept_form(
    db: Database,
    run_id: uuid.UUID,
    flag_id: int,
    term: str,
    form: str,
    *,
    user: str | None = None,
) -> SpanDetail:
    """CGL-109 "This form is fine": a reviewer dismisses a terminology flag because the passage
    uses an accepted form of the rendering. The form joins the entry for `term` (a term or a
    name the flag names) in a new approved version of the set guide, as "add to guide" does; the
    same flag on other passages clears when the set is rechecked (the sweep). A flag that also
    names another locked entry the passage still does not follow stays open, naming only the
    entries still not followed."""
    form = clean_text(form).strip()
    if not form:
        raise service.InvalidRequestError("name the form the passage uses")
    async with db.session() as s, s.begin():
        run = await _writable(s, run_id)
        flag = await review_store.get_flag(s, run_id, flag_id)
        await _free(s, run_id, flag.span_id)
        open_flag = flag.status == FlagStatus.OPEN.value
        if flag.code != FlagCode.TERMINOLOGY_VIOLATION.value or not open_flag:
            raise service.InvalidRequestError("only an open terminology flag takes a form")
        named = [
            v
            for v in (flag.evidence or {}).get("violations", [])
            if isinstance(v, dict) and entry_key(str(v.get("term", ""))) == entry_key(term)
        ]
        if not named:
            raise service.InvalidRequestError(f"this flag is not about “{term}”")
        text = await _current_text(s, flag.span_id)
        if not term_in(form, text):
            raise service.InvalidRequestError(f"the passage does not use “{form}”")
        project_id, current = await _set_guide(s, run)
        if named[0].get("kind") == "entity":
            entities = _accept_form(current.entities, "name", term, form)
            guide = None if entities is None else current.model_copy(update={"entities": entities})
        else:
            glossary = _accept_form(current.glossary, "term", term, form)
            guide = None if glossary is None else current.model_copy(update={"glossary": glossary})
        if guide is None:
            raise service.InvalidRequestError(f"the translation guide no longer has “{term}”")
        service.check_avoid(guide)
        version = None
        if guide != current:
            version = (await _add_version(s, run, project_id, guide)).version
        accepted = {"term": term, "form": form, "version": version}
        _, violations = guide_check(await _span_source(s, run, flag.span_id), text, guide)
        if still := [v for v in violations if v.locked]:
            # another locked entry is still not followed: the flag stays open, naming it alone
            flag.evidence = {
                **(flag.evidence or {}),
                "violations": [v.as_evidence() for v in still],
            }
            flag.explanation = terminology_explanation(still)
            await review_store.add_event(
                s,
                run_id,
                flag.span_id,
                ReviewAction.ADD_TO_GUIDE,
                _payload(user, kind="form", flag=flag_id, form=accepted),
            )
            return await _detail(s, run_id, flag.span_id)
        reason = f"This form is fine: “{form}”"
        flag.status, flag.dismiss_reason = FlagStatus.DISMISSED.value, reason
        await review_store.add_event(
            s,
            run_id,
            flag.span_id,
            ReviewAction.DISMISS_FLAG,
            _payload(
                user,
                flag=flag_id,
                code=flag.code,
                before=FlagStatus.OPEN.value,
                reason=reason,
                form=accepted,
            ),
        )
        return await _detail(s, run_id, flag.span_id)


async def _span_source(s: AsyncSession, run: Run, span_id: uuid.UUID) -> str:
    """The source text a span translates: the original a person corrected (CGL-286), or its
    segments joined as the scorer and sweep join them."""
    span = await s.get(SpanRow, span_id)
    assert span is not None  # the flag's span
    corrected = await corrections.applied(s, [run.id], [span_id])
    return corrected.get(span_id) or await _as_read(s, run, span)


async def _as_read(s: AsyncSession, run: Run, span: SpanRow) -> str:
    """The original as the file was read, whatever a person corrected."""
    segment_ids = segment_range(span.seg_start, span.seg_end)
    sources = await review_store.segment_texts(s, run.document_id, segment_ids)
    return SOURCE_JOIN.join(sources[i] for i in segment_ids if i in sources)


async def approved_texts(db: Database, run_id: uuid.UUID) -> dict[str, str]:
    """CGL-89: the passages a person accepted or edited, by report span id (p1, p2, …), with
    the text the person approved (`review_store.approved_texts`)."""
    async with db.session() as s:
        order = await review_store.reading_order(s, run_id)
        approved = await review_store.approved_texts(s, run_id)
    return {f"p{n}": approved[row] for n, row in enumerate(order, start=1) if row in approved}


XLIFF_REASON = "edited in a translation tool (XLIFF file)"


async def import_xliff(
    db: Database, run_id: uuid.UUID, file: XliffFile, *, user: str | None = None
) -> XliffImport:
    """CGL-90: take back an XLIFF file made by `coglossa.export.xliff` and edited in a CAT tool.
    Each unit whose text differs from the passage's becomes a user revision and an edit by
    `user`, as an edit in the review view does; a unit left as it is, or left untranslated,
    writes nothing. A unit whose passage someone changed in Coglossa since the download (its
    marker no longer matches the text) is refused as CGL-36 refuses a stale edit, and listed
    with the text it has now, as is a changed passage Coglossa leaves as written (CGL-175); the
    others are still saved. A file for another run, or with
    passages this run doesn't have, is refused whole before anything is written."""
    if file.run_id != str(run_id):
        raise service.InvalidRequestError(
            "This file was downloaded from a different translation. Upload it on the "
            "translation it came from."
        )
    async with db.session() as s, s.begin():
        run = await _writable(s, run_id)
        order = await review_store.reading_order(s, run_id)
        rows = {f"p{n}": (n, row) for n, row in enumerate(order, start=1)}
        unknown = [u.span_id for u in file.units if u.span_id not in rows]
        if unknown:
            raise service.InvalidRequestError(
                f"This file has {xliff_passages(unknown)}, which this translation doesn't have. "
                "Upload the file you downloaded for this translation, without adding or "
                "renaming passages."
            )
        current_texts = await review_store.latest_texts(s, [rows[u.span_id][1] for u in file.units])
        kept = set(
            await s.scalars(
                select(SpanRow.id).where(
                    SpanRow.id.in_([rows[u.span_id][1] for u in file.units]),
                    SpanRow.kept.is_not(None),
                )
            )
        )
        busy = await corrections.translating(s, [run_id])
        changed = unchanged = 0
        edited: list[uuid.UUID] = []
        refused: list[RefusedPassage] = []
        for unit in file.units:
            number, span_id = rows[unit.span_id]
            current = current_texts[span_id]
            text = clean_text(unit.text) if unit.text is not None else ""
            if not text.strip() or text == clean_text(current) or text_digest(text) == unit.base:
                # as it is now or as exported (less what XML can't hold), or not translated: a
                # unit the file left alone keeps an edit made in Coglossa since the download
                unchanged += 1
                continue
            # CGL-175: left as written, so a tool's edit is not taken back; CGL-286: about to be
            # replaced by the translation of its corrected original
            if span_id in kept or span_id in busy:
                refused.append(
                    RefusedPassage(
                        span_id=str(span_id),
                        number=number,
                        code="kept_as_written" if span_id in kept else "being_translated",
                        text=text,
                        current_text=current,
                    )
                )
                continue
            try:
                _refuse_if_changed(text_digest(current) != unit.base, current, text)
            except service.PassageChangedError as e:
                refused.append(
                    RefusedPassage(
                        span_id=str(span_id),
                        number=number,
                        text=text,
                        current_text=e.current_text,
                    )
                )
                continue
            # it translates the original the file showed, so it puts no correction in force whose
            # own translation failed (CGL-286): the passage still offers to try that again
            await _record_edit(
                s, run_id, span_id, before=current, after=text, reason=XLIFF_REASON, user=user
            )
            edited.append(span_id)
            changed += 1
        if changed:
            await review_store.refresh_formatting(s, edited)  # CGL-169
            await subtitles.refresh(s, run)  # CGL-148
            await repeats.refresh(s, run)
    return XliffImport(changed=changed, unchanged=unchanged, refused=refused)
