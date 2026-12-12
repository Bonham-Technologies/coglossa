"""Checking a translation made elsewhere (CGL-145): the chunk's passages are the pairs' own
translations, one per pair, and they go straight to the score stage, the same judge,
back-translation, scorer and exact checks a passage Coglossa translated gets. No translator or
reviewer is called, so there are no candidates: the agreement signal is absent and `meaning` is
weighted over the signals that are present."""

from collections.abc import Mapping, Sequence

from coglossa.schema import (
    Agreement,
    Block,
    DocumentProfile,
    Guide,
    ReconciledSpan,
    Reliability,
    Segment,
)
from coglossa.scoring.client import Scorer
from coglossa.stages.chunk import ChunkOutcome, StageHook, build_outcome
from coglossa.stages.context import StageContext
from coglossa.stages.reconcile import ReconcileResult
from coglossa.stages.score import score_chunk
from coglossa.stages.translate import ChunkInput

ELSEWHERE = "elsewhere"  # a passage's chosen_from: its translation was made outside Coglossa


def given_translations(blocks: Sequence[Block], segments: Sequence[Segment]) -> dict[str, str]:
    """Each segment's translation made elsewhere, by segment id; empty for a document that
    Coglossa translates. A pair's block is one segment (segment_document). A block left as
    written (a translation tool's unit that already has a translation, CGL-195) is not checked:
    its passage shows that translation (`ChunkKeep.texts`)."""
    by_block = {b.id: b.provenance.translation for b in blocks if b.provenance.keep is None}
    return {s.id: t for s in segments if (t := by_block.get(s.block_id)) is not None}


async def check_chunk(
    ctx: StageContext,
    scorer: Scorer | None,
    profile: DocumentProfile,
    guide: Guide,
    ci: ChunkInput,
    given: Mapping[str, str],
    *,
    tier: Reliability,
    diverse: bool,
    on_stage: StageHook | None = None,
) -> ChunkOutcome:
    # nothing to translate or reconcile: those steps are done as soon as they start
    if on_stage is not None:
        await on_stage("translate")
        await on_stage("reconcile")
    reconciled = ReconcileResult(
        spans=[
            ReconciledSpan(
                start=s.id,
                end=s.id,
                text=given.get(s.id, ""),
                agreement=Agreement.UNKNOWN,
                chosen_from=ELSEWHERE,
            )
            for s in ci.segments
        ],
        engine_error=None,
        errors=[],
    )
    scored = await score_chunk(
        ctx, scorer, profile, guide, ci, [], reconciled, tier=tier, diverse=diverse
    )
    return build_outcome(ci, [], reconciled, scored, [])
