"""Checking a translation made elsewhere (CGL-145): the chunk's passages are the pairs' own
translations, one per pair, and they go straight to the score stage, the same judge,
back-translation, scorer and exact checks a passage Coglossa translated gets. No translator or
reviewer is called, so there are no candidates: the agreement signal is absent and `meaning` is
weighted over the signals that are present.

A translation tool's XLIFF file (CGL-203) gives the translations its units already hold the same
way. Its units left as written (locked, final, not to translate) may share a chunk with them:
they keep their own passages, as in a chunk Coglossa translates, and no model sees them.
Chunking never puts a unit to translate in a chunk with a given translation
(`segment.chunking.chunk_segments`).

A pair matched from two files whose sides are not alike enough to belong together (CGL-285,
`ChunkInput.unlikely`) keeps its own passage too, with a flag and no score."""

from collections.abc import Mapping, Sequence

from coglossa.ingest.two_files import unlikely
from coglossa.schema import (
    Agreement,
    Block,
    Chunk,
    DocumentProfile,
    Flag,
    FlagCode,
    Guide,
    ReconciledSpan,
    Reliability,
    Segment,
)
from coglossa.schema.translation import ELSEWHERE
from coglossa.scoring.client import Scorer
from coglossa.stages.chunk import (
    ChunkOutcome,
    StageHook,
    build_outcome,
    settled_segments,
    translated_part,
    with_kept,
)
from coglossa.stages.context import StageContext
from coglossa.stages.reconcile import ReconcileResult
from coglossa.stages.score import score_chunk
from coglossa.stages.translate import ChunkInput

UNLIKELY_EXPLANATION = (
    "The original and this passage of the translation don't seem to say the same thing, so the "
    "meaning wasn't checked."
)


def given_translations(blocks: Sequence[Block], segments: Sequence[Segment]) -> dict[str, str]:
    """Each segment's translation made elsewhere, by segment id; empty for a document that
    Coglossa translates. A pair's block is one segment (segment_document). A block left as
    written (a translation tool's unit that already has a translation, CGL-195) is not checked:
    its passage shows that translation (`ChunkKeep.texts`)."""
    by_block = {b.id: b.provenance.translation for b in blocks if b.provenance.keep is None}
    return {s.id: t for s in segments if (t := by_block.get(s.block_id)) is not None}


def unlikely_pairs(
    blocks: Sequence[Block], segments: Sequence[Segment], floor: float
) -> dict[str, tuple[str, Flag]]:
    """The pairs of two files (CGL-285) less similar than `floor`: each one's translation and
    flag, by segment id. No model checks them."""
    found = {b.id: b.provenance for b in blocks if b.provenance.keep is None and unlikely(b, floor)}
    return {
        s.id: (
            p.translation or "",
            Flag(
                code=FlagCode.PAIR_MAY_NOT_MATCH,
                explanation=UNLIKELY_EXPLANATION,
                evidence={"similarity": p.similarity, "floor": floor},
            ),
        )
        for s in segments
        if (p := found.get(s.block_id)) is not None
    }


def holds_given(blocks: Sequence[Block]) -> bool:
    """Whether any block holds a translation made elsewhere to check (CGL-145, CGL-203)."""
    return any(b.provenance.keep is None and b.provenance.translation is not None for b in blocks)


def to_translate(
    chunks: Sequence[Chunk], segments: Sequence[Segment], blocks: Sequence[Block]
) -> list[Chunk]:
    """The chunks Coglossa translates: without those that hold a translation to check
    (CGL-203), which need no past translations as examples."""
    given = given_translations(blocks, segments)
    return [c for c in chunks if not any(i in given for i in c.segment_ids)]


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
    if settled_segments(ci):  # units left as written (CGL-203), pairs that may not match (CGL-285)
        rest = translated_part(ci)
        outcome = ChunkOutcome(chunk_id=ci.chunk.id)
        if rest.segments:
            outcome = await check_chunk(
                ctx,
                scorer,
                profile,
                guide,
                rest,
                given,
                tier=tier,
                diverse=diverse,
                on_stage=on_stage,
            )
        return with_kept(ci, outcome)
    missing = [s.id for s in ci.segments if s.id not in given]
    if missing:
        raise ValueError(f"no translation to check for {', '.join(missing)}")
    # nothing to translate or reconcile: those steps are done as soon as they start
    if on_stage is not None:
        await on_stage("translate")
        await on_stage("reconcile")
    reconciled = ReconcileResult(
        spans=[
            ReconciledSpan(
                start=s.id,
                end=s.id,
                text=given[s.id],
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
