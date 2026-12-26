"""Per-chunk pipeline (spec §4.1, §7.2): translate → reconcile → score. When a model reports
that the chunk is too large (context overflow or truncated output), the chunk is split in two
and each half is processed on its own. A single sentence that is still too large becomes an
engine_error passage instead of failing the run.

Translators and the reviewer write the chunk's inline-formatting markers (CGL-108); right after
review the markers come out of every candidate and passage, so scoring and everything stored
read plain text, and each passage keeps the formatting its markers carried, or a flag when they
came back missing or broken."""

import asyncio
import dataclasses
import itertools
from collections.abc import Awaitable, Callable, Mapping

from pydantic import BaseModel, Field

from coglossa.llm.types import OVERSIZE_ERRORS
from coglossa.schema import (
    Agreement,
    Candidate,
    CarriedPassage,
    Chunk,
    DocumentProfile,
    GlossaryEntry,
    Guide,
    ReconciledSpan,
    Reliability,
    Revision,
    RunError,
    Segment,
    Span,
    SpanFormatting,
)
from coglossa.schema.translation import CARRIED, ELSEWHERE
from coglossa.scoring.client import Scorer
from coglossa.segment.markup import Unmarked, formatting_flag, strip_markers, unmark
from coglossa.stages.context import StageContext
from coglossa.stages.ocr import picture_flag
from coglossa.stages.reconcile import ReconcileResult, reconcile_chunk
from coglossa.stages.refine import refine_spans
from coglossa.stages.score import (
    ChunkScores,
    competing_candidates,
    initial_flags,
    score_chunk,
    unscored,
)
from coglossa.stages.transcribe import transcribed_flag
from coglossa.stages.translate import CONTEXT_CHARS, ChunkInput, translate_chunk

StageHook = Callable[[str], Awaitable[None]]


class ChunkOutcome(BaseModel):
    """Everything one chunk produced. Span ids are chunk-local ("c3.1", "c3.2", …); the
    report renumbers them p1, p2, … in reading order. proposed_terms has one list per span."""

    chunk_id: str
    candidates: list[Candidate] = Field(default_factory=list)
    spans: list[Span] = Field(default_factory=list)
    proposed_terms: list[list[GlossaryEntry]] = Field(default_factory=list)
    errors: list[RunError] = Field(default_factory=list)
    engine_error: bool = False
    # CGL-159: the refine step's kept corrections, by chunk-local span id. Left out of dumps
    # when there are none, so a chunk's stored result is what it was without refine.
    revisions: list[Revision] = Field(default_factory=list, exclude_if=lambda v: not v)
    # CGL-244: for each passage kept from an earlier version, by its first segment, the review
    # event of the check it was kept for. Only for saving the chunk: never in a dump.
    check_events: dict[str, int] = Field(default_factory=dict, exclude=True)


async def process_chunk(
    ctx: StageContext,
    scorer: Scorer | None,
    profile: DocumentProfile,
    guide: Guide,
    ci: ChunkInput,
    *,
    tier: Reliability,
    diverse: bool,
    on_stage: StageHook | None = None,
) -> ChunkOutcome:
    """The chunk's passages, refined when the pipeline profile turns refine on (CGL-159)."""
    outcome = await _process(
        ctx, scorer, profile, guide, ci, tier=tier, diverse=diverse, on_stage=on_stage
    )
    if not ctx.cfg.profiles.refines(profile.pipeline_profile):
        return outcome
    refined = await refine_spans(
        ctx,
        scorer,
        profile,
        guide,
        ci,
        outcome.spans,
        outcome.candidates,
        tier=tier,
        diverse=diverse,
    )
    return outcome.model_copy(
        update={
            "spans": refined.spans,
            "candidates": outcome.candidates + refined.alternatives,
            "revisions": outcome.revisions + refined.revisions,
            "errors": outcome.errors + refined.errors,
        }
    )


async def _process(
    ctx: StageContext,
    scorer: Scorer | None,
    profile: DocumentProfile,
    guide: Guide,
    ci: ChunkInput,
    *,
    tier: Reliability,
    diverse: bool,
    on_stage: StageHook | None = None,
) -> ChunkOutcome:
    if settled := settled_segments(ci):
        outcome = ChunkOutcome(chunk_id=ci.chunk.id)
        if len(settled) < len(ci.segments):
            outcome = await _process(
                ctx,
                scorer,
                profile,
                guide,
                translated_part(ci),
                tier=tier,
                diverse=diverse,
                on_stage=on_stage,
            )
        return with_kept(ci, outcome)
    try:
        return await _attempt(
            ctx, scorer, profile, guide, ci, tier=tier, diverse=diverse, on_stage=on_stage
        )
    except OVERSIZE_ERRORS as e:
        if len(ci.segments) < 2:
            return _too_large(ci, str(e))
        parts = await asyncio.gather(
            *(
                _process(
                    ctx, scorer, profile, guide, half, tier=tier, diverse=diverse, on_stage=on_stage
                )
                for half in split_chunk_input(ci)
            )
        )
        return merge_outcomes(ci.chunk.id, list(parts))


async def _attempt(
    ctx: StageContext,
    scorer: Scorer | None,
    profile: DocumentProfile,
    guide: Guide,
    ci: ChunkInput,
    *,
    tier: Reliability,
    diverse: bool,
    on_stage: StageHook | None,
) -> ChunkOutcome:
    candidates, translate_errors = await translate_chunk(ctx, profile, guide, ci)
    if on_stage is not None:
        await on_stage("translate")
    reconciled = await reconcile_chunk(ctx, profile, guide, ci, candidates)
    if on_stage is not None:
        await on_stage("reconcile")
    candidates, _ = unmark_spans(ci, candidates)
    plain, formats = unmark_spans(ci, reconciled.spans)
    reconciled = dataclasses.replace(
        reconciled,
        spans=plain,
        engine_error=_plain(ci, reconciled.engine_error),
        errors=_plain_errors(ci, reconciled.errors),
    )
    translate_errors = _plain_errors(ci, translate_errors)
    scored = await score_chunk(
        ctx, scorer, profile, guide, ci, candidates, reconciled, tier=tier, diverse=diverse
    )
    return build_outcome(ci, candidates, reconciled, scored, translate_errors, formats)


def unmark_spans[S: (Candidate, ReconciledSpan)](
    ci: ChunkInput, spans: list[S]
) -> tuple[list[S], list[Unmarked]]:
    """The spans with their text plain, and what their markers carried (CGL-108)."""
    ids = [s.id for s in ci.segments]
    positions = {sid: i for i, sid in enumerate(ids)}
    found = [
        unmark(ci.markup, ids[positions[s.start] : positions[s.end] + 1], s.text) for s in spans
    ]
    plain = [
        s.model_copy(update={"text": u.text, **_plain_fields(ci, s)})
        for s, u in zip(spans, found, strict=True)
    ]
    return plain, found


def _plain(ci: ChunkInput, text: str | None) -> str | None:
    """`text` without markers when the chunk's prompts had them."""
    return strip_markers(text) if ci.markup.marked and text is not None else text


def _plain_fields(ci: ChunkInput, span: Candidate | ReconciledSpan) -> dict[str, object]:
    """The span's other text a model wrote, without markers: a translator's notes; the
    reviewer's rationale, issues and proposed terms. The review screen shows them as written."""
    if not ci.markup.marked:
        return {}
    if isinstance(span, Candidate):
        return {"notes": strip_markers(span.notes)}
    return {
        "rationale": strip_markers(span.rationale),
        "issues": [strip_markers(i) for i in span.issues],
        "proposed_terms": [
            t.model_copy(
                update={
                    "term": strip_markers(t.term),
                    "rendering": strip_markers(t.rendering),
                    "notes": strip_markers(t.notes),
                }
            )
            for t in span.proposed_terms
        ],
    }


def _plain_errors(ci: ChunkInput, errors: list[RunError]) -> list[RunError]:
    """Errors without markers: a failure's message can quote a model's reply."""
    if not ci.markup.marked:
        return errors
    return [e.model_copy(update={"message": strip_markers(e.message)}) for e in errors]


def build_outcome(
    ci: ChunkInput,
    candidates: list[Candidate],
    reconciled: ReconcileResult,
    scored: ChunkScores,
    translate_errors: list[RunError],
    formats: list[Unmarked] | None = None,
) -> ChunkOutcome:
    positions = {s.id: i for i, s in enumerate(ci.segments)}
    spans: list[Span] = []
    for j, rs in enumerate(reconciled.spans):
        competing = competing_candidates(candidates, rs.start, rs.end, positions)
        found = formats[j] if formats is not None else None
        lost = [formatting_flag()] if found is not None and found.lost else []
        covered = ci.segments[positions[rs.start] : positions[rs.end] + 1]
        pictured = [picture_flag()] if any(s.id in ci.pictured for s in covered) else []
        heard = [transcribed_flag()] if any(s.id in ci.heard for s in covered) else []
        spans.append(
            Span(
                id=f"{ci.chunk.id}.{j + 1}",
                chunk_id=ci.chunk.id,
                start=rs.start,
                end=rs.end,
                text=rs.text,
                agreement=rs.agreement,
                chosen_from=rs.chosen_from,
                rationale=rs.rationale,
                issues=rs.issues,
                score=scored.scores[j],
                flags=initial_flags(rs, engine_error=reconciled.engine_error, competing=competing)
                + scored.flags[j]
                + lost
                + pictured
                + heard,
                judge_errors=scored.judge_errors[j],
                back_translation=scored.back_translations[j],
                formatting=found.formatting if found is not None else None,
            )
        )
    return ChunkOutcome(
        chunk_id=ci.chunk.id,
        candidates=candidates,
        spans=spans,
        proposed_terms=[list(rs.proposed_terms) for rs in reconciled.spans],
        errors=translate_errors + reconciled.errors + scored.run_errors,
        engine_error=reconciled.engine_error is not None,
    )


KEPT_FROM = "original"  # a passage left as written comes from the original (CGL-111)


def settled_segments(ci: ChunkInput) -> set[str]:
    """The chunk's segments whose passage is known without a model: left as written (CGL-111),
    kept from an earlier version of the file (CGL-244), or paired with a translation that may
    not be its own (CGL-285)."""
    at = {s.id: k for k, s in enumerate(ci.segments)}
    settled = {s.id for s in ci.segments if s.id in ci.keep.kept}
    for p in ci.carried:
        if p.start in at:
            settled.update(s.id for s in ci.segments[at[p.start] : at[p.end] + 1])
    return settled | {s.id for s in ci.segments if s.id in ci.unlikely}


def translated_part(ci: ChunkInput) -> ChunkInput:
    """`ci` without the segments left as written (CGL-111) or kept from an earlier version
    (CGL-244): the models see the rest in one go, and no passage may join the text on both sides
    of such a part. The originals kept from an earlier version before and after the rest are its
    context, as a neighbouring chunk's are."""
    settled = settled_segments(ci)
    rest = [s for s in ci.segments if s.id not in settled]
    after_settled = frozenset(
        s.id
        for prev, s in itertools.pairwise(ci.segments)
        if prev.id in settled and s.id not in settled
    )
    before, after = ci.context_before, ci.context_after
    if ci.carried and rest:
        readable = [s for s in ci.segments if s.id not in ci.keep.kept]
        first, last = readable.index(rest[0]), readable.index(rest[-1])
        own_before = [before] if before else []
        own_after = [after] if after else []
        before = "\n".join([*own_before, *(s.text for s in readable[:first])])[-CONTEXT_CHARS:]
        after = "\n".join([*(s.text for s in readable[last + 1 :]), *own_after])[:CONTEXT_CHARS]
    return dataclasses.replace(
        ci,
        chunk=Chunk(id=ci.chunk.id, segment_ids=[s.id for s in rest]),
        segments=rest,
        context_before=before,
        context_after=after,
        gaps=ci.gaps | after_settled,
        carried=(),
        unlikely={},
    )


def kept_span(ci: ChunkInput, segment: Segment) -> Span:
    """A segment left as written (CGL-111): its passage is its own text, unscored and with no
    model call; it keeps the formatting it had. A translation tool's unit left as written with a
    translation (locked or final, CGL-195) shows that translation instead."""
    marks = ci.keep.marks.get(segment.id, [])
    shown = ci.keep.texts.get(segment.id)
    if shown is not None:
        marks = []
    text = segment.text if shown is None else shown
    return Span(
        id=f"{ci.chunk.id}.0",
        chunk_id=ci.chunk.id,
        start=segment.id,
        end=segment.id,
        text=text,
        agreement=Agreement.AGREE,
        chosen_from=KEPT_FROM,
        score=unscored(),
        formatting=SpanFormatting(text=text, marks=marks) if marks else None,
        kept=ci.keep.kept[segment.id],
    )


def carried_span(ci: ChunkInput, p: CarriedPassage) -> Span:
    """A passage kept from an earlier version of the file (CGL-244): the text a person checked
    there, with the scores, findings and flags it had, and no model call."""
    return Span(
        id=f"{ci.chunk.id}.0",
        chunk_id=ci.chunk.id,
        start=p.start,
        end=p.end,
        text=p.text,
        agreement=p.agreement,
        chosen_from=CARRIED,
        rationale=p.rationale,
        issues=p.issues,
        score=p.score,
        flags=p.flags,
        judge_errors=p.judge_errors,
        back_translation=p.back_translation,
        formatting=p.formatting,
        carried_from=p.origin,
    )


def unlikely_span(ci: ChunkInput, segment: Segment) -> Span:
    """A pair of two files whose sides may not belong together (CGL-285): shown with its flag,
    unscored and with no model call, as a score would say nothing about the translation. One read
    from a picture says that too, as a misreading may be why the two differ."""
    text, flag = ci.unlikely[segment.id]
    pictured = [picture_flag()] if segment.id in ci.pictured else []
    return Span(
        id=f"{ci.chunk.id}.0",
        chunk_id=ci.chunk.id,
        start=segment.id,
        end=segment.id,
        text=text,
        agreement=Agreement.UNKNOWN,
        chosen_from=ELSEWHERE,
        score=unscored(),
        flags=[flag, *pictured],
    )


def with_kept(ci: ChunkInput, outcome: ChunkOutcome) -> ChunkOutcome:
    """`outcome` of the translated part of `ci`, with the passages left as written, those kept
    from an earlier version and the pairs that may not match in reading order among its
    passages."""
    positions = {s.id: k for k, s in enumerate(ci.segments)}
    pairs = list(zip(outcome.spans, outcome.proposed_terms, strict=True))
    pairs += [(kept_span(ci, s), []) for s in ci.segments if s.id in ci.keep.kept]
    pairs += [(carried_span(ci, p), []) for p in ci.carried]
    pairs += [(unlikely_span(ci, s), []) for s in ci.segments if s.id in ci.unlikely]
    pairs.sort(key=lambda pair: positions[pair[0].start])
    return outcome.model_copy(
        update={
            "chunk_id": ci.chunk.id,
            "spans": [
                span.model_copy(update={"id": f"{ci.chunk.id}.{k + 1}"})
                for k, (span, _) in enumerate(pairs)
            ],
            "proposed_terms": [terms for _, terms in pairs],
            "check_events": {p.start: p.check_event for p in ci.carried},
        }
    )


def split_chunk_input(ci: ChunkInput) -> tuple[ChunkInput, ChunkInput]:
    mid = len(ci.segments) // 2
    first, second = ci.segments[:mid], ci.segments[mid:]
    first_text = "\n".join(s.text for s in first)
    second_text = "\n".join(s.text for s in second)

    def half(segments, before: str, after: str) -> ChunkInput:
        chunk = Chunk(id=ci.chunk.id, segment_ids=[s.id for s in segments])
        return ChunkInput(
            chunk=chunk,
            segments=segments,
            context_before=before,
            context_after=after,
            markup=ci.markup,
            keep=ci.keep,
            gaps=ci.gaps,
            pictured=ci.pictured,
            heard=ci.heard,
            memory=ci.memory,  # CGL-92: both halves keep the chunk's past translations
        )

    return (
        half(first, ci.context_before, second_text[:CONTEXT_CHARS]),
        half(second, first_text[-CONTEXT_CHARS:], ci.context_after),
    )


def merge_outcomes(chunk_id: str, parts: list[ChunkOutcome]) -> ChunkOutcome:
    spans = [s for p in parts for s in p.spans]
    return ChunkOutcome(
        chunk_id=chunk_id,
        candidates=[c for p in parts for c in p.candidates],
        spans=[s.model_copy(update={"id": f"{chunk_id}.{k + 1}"}) for k, s in enumerate(spans)],
        proposed_terms=[t for p in parts for t in p.proposed_terms],
        errors=[e for p in parts for e in p.errors],
        engine_error=any(p.engine_error for p in parts),
    )


def _too_large(ci: ChunkInput, message: str) -> ChunkOutcome:
    return engine_error_outcome(
        ci, f"too large for the configured models even as a single sentence: {message}"
    )


def engine_error_outcome(
    ci: ChunkInput,
    error: str,
    stage: str = "translate",
    given: Mapping[str, str] | None = None,
) -> ChunkOutcome:
    """Every segment becomes an empty engine_error passage, so a failed chunk is visible in
    the report instead of silently missing (spec §7.3); one left as written stays as it is, as do
    the passages kept from an earlier version of the file (CGL-244), and one with a translation
    made elsewhere (`given`, CGL-203) shows it, unscored."""
    given = given or {}
    settled = settled_segments(ci)
    spans: list[Span] = []
    for k, segment in enumerate(ci.segments):
        if segment.id in settled:
            continue
        made_elsewhere = segment.id in given
        rs = ReconciledSpan(
            start=segment.id,
            end=segment.id,
            text=given.get(segment.id, ""),
            agreement=Agreement.UNKNOWN,
            chosen_from=ELSEWHERE if made_elsewhere else "none",
        )
        spans.append(
            Span(
                id=f"{ci.chunk.id}.{k + 1}",
                chunk_id=ci.chunk.id,
                start=segment.id,
                end=segment.id,
                text=rs.text,
                agreement=Agreement.UNKNOWN,
                chosen_from=rs.chosen_from,
                score=unscored(),
                flags=initial_flags(rs, engine_error=error, competing=[]),
            )
        )
    failed = ChunkOutcome(
        chunk_id=ci.chunk.id,
        spans=spans,
        proposed_terms=[[] for _ in spans],
        errors=[RunError(stage=stage, chunk_id=ci.chunk.id, message=error)],
        engine_error=True,
    )
    return with_kept(ci, failed)
