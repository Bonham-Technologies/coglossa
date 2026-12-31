"""One passage translated again after a person corrected its original (CGL-286): every
translator, the reviewer, the checks and the sweep, as for a chunk, but for that passage alone.
Its corrected original stands as a single sentence, so the answer is one passage whatever the
model that misread it had found; the passages around it are the context a neighbouring chunk's
would be."""

import logging
from collections.abc import Sequence
from dataclasses import dataclass, field

from coglossa.config import CORRECTION_ALTERNATIVE
from coglossa.memory import MemoryExample
from coglossa.schema import (
    Candidate,
    Chunk,
    DocumentProfile,
    Guide,
    Reliability,
    Segment,
    Span,
)
from coglossa.scoring.client import Scorer
from coglossa.stages.chunk import ChunkOutcome, process_chunk
from coglossa.stages.context import StageContext, StageError
from coglossa.stages.sweep import SpanChange, run_sweep, span_sources
from coglossa.stages.translate import CONTEXT_CHARS, ChunkInput

log = logging.getLogger("coglossa.worker")

EARLIER_NOTE = "The translation this passage had before its original was corrected."


@dataclass(frozen=True)
class CorrectedPassage:
    outcome: ChunkOutcome  # one span, from `start` to `start`
    changes: list[SpanChange] = field(default_factory=list)  # what the sweep changed in it
    cleared: list[str] = field(default_factory=list)


def corrected_input(
    spans: Sequence[Span],
    segments: Sequence[Segment],
    at: int,
    text: str,
    *,
    source_lang: str = "",
    memory: tuple[MemoryExample, ...] = (),
) -> ChunkInput:
    """What the translators see for the passage at place `at` of `spans`: its original as `text`,
    between the originals of its neighbours as they stand now, their own corrections included,
    but never text left as written (CGL-111)."""
    span = spans[at]
    sources = span_sources(list(spans), list(segments), source_lang)
    before = [t for sp, t in zip(spans[:at], sources[:at], strict=True) if sp.kept is None]
    after = [t for sp, t in zip(spans[at + 1 :], sources[at + 1 :], strict=True) if sp.kept is None]
    block = next(s.block_id for s in segments if s.id == span.start)
    return ChunkInput(
        chunk=Chunk(id=span.chunk_id, segment_ids=[span.start]),
        segments=[Segment(id=span.start, block_id=block, start=0, end=len(text), text=text)],
        context_before="\n".join(before)[-CONTEXT_CHARS:],
        context_after="\n".join(after)[:CONTEXT_CHARS],
        memory=memory,
    )


async def translate_corrected(
    ctx: StageContext,
    scorer: Scorer | None,
    profile: DocumentProfile,
    guide: Guide,
    ci: ChunkInput,
    *,
    tier: Reliability,
    diverse: bool,
    enforce: Guide | None,
) -> CorrectedPassage:
    """`enforce`: the guide the run's sweep holds passages to; None: the run has no sweep.
    StageError when the models gave no translation."""
    outcome = await process_chunk(ctx, scorer, profile, guide, ci, tier=tier, diverse=diverse)
    if outcome.engine_error or len(outcome.spans) != 1 or not outcome.spans[0].text.strip():
        reasons = "; ".join(e.message for e in outcome.errors)
        raise StageError(f"the passage could not be translated again: {reasons or 'no text'}")
    for error in outcome.errors:
        log.warning("translating a corrected passage: %s", error.message)
    if enforce is None:
        return CorrectedPassage(outcome)
    swept = await run_sweep(ctx, profile, enforce, outcome.spans, ci.segments)
    for error in swept.errors:
        log.warning("sweeping a corrected passage: %s", error.message)
    return CorrectedPassage(outcome, swept.changes, swept.cleared)


def earlier_text(span_chunk: str, start: str, end: str, text: str) -> Candidate:
    """The translation the passage had, kept as a version a person can pick again."""
    return Candidate(
        chunk_id=span_chunk,
        translator=CORRECTION_ALTERNATIVE,
        model="",
        start=start,
        end=end,
        text=text,
        notes=EARLIER_NOTE,
    )
