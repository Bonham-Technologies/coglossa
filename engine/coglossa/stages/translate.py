"""Translate stage (spec §4.1, §4.3, §4.4): every translator renders every chunk, keyed by spans."""

import asyncio
from collections.abc import Mapping, Sequence
from collections.abc import Set as AbstractSet
from dataclasses import dataclass, field, replace
from itertools import pairwise
from typing import Protocol

from coglossa.config import TranslatorConfig
from coglossa.llm.agent import AGENT_FAILURES
from coglossa.llm.types import OVERSIZE_ERRORS
from coglossa.memory import MemoryExample
from coglossa.schema import (
    Block,
    Candidate,
    CarriedPassage,
    Chunk,
    DocumentProfile,
    Flag,
    Guide,
    RunError,
    Segment,
    TranslationOutput,
)
from coglossa.segment.keep import ChunkKeep, chunk_keep, kept_segment_ids
from coglossa.segment.markup import ChunkMarkup, chunk_markup
from coglossa.stages.context import StageContext
from coglossa.stages.guide import guide_slice
from coglossa.stages.plain import CONTEXT_CHARS, translate_plain


class _SpanLike(Protocol):
    start: str
    end: str


class _TextSpanLike(_SpanLike, Protocol):
    text: str


def check_coverage(
    spans: Sequence[_SpanLike], segment_ids: list[str], gaps: frozenset[str] = frozenset()
) -> list[str]:
    """Spans must cover segment_ids exactly once, in order, each a contiguous range. A segment
    in `gaps` follows text left as written that the model does not see (CGL-111): no span may
    run into it from the segment before."""
    pos = {sid: i for i, sid in enumerate(segment_ids)}
    expected = 0
    for k, span in enumerate(spans):
        if span.start not in pos or span.end not in pos:
            return [f"spans[{k}]: unknown segment id in {span.start}..{span.end}"]
        a, b = pos[span.start], pos[span.end]
        if b < a:
            return [f"spans[{k}]: end {span.end} is before start {span.start}"]
        if expected >= len(segment_ids):
            return [f"spans[{k}]: span {span.start}..{span.end} is after the last segment"]
        if a != expected:
            return [
                f"spans[{k}]: expected a span starting at {segment_ids[expected]}, got {span.start}"
            ]
        joined = next((i for i in segment_ids[a + 1 : b + 1] if i in gaps), None)
        if joined is not None:
            return [
                f"spans[{k}]: {span.start}..{span.end} joins text on both sides of a part that "
                f"is not translated; start a new span at {joined}"
            ]
        expected = b + 1
    if expected < len(segment_ids):
        return [f"segments {segment_ids[expected]}..{segment_ids[-1]} not covered by any span"]
    return []


# A model that types a plain " inside a JSON string under constrained decoding ends the string
# there, mid-sentence, usually right after the space before an opening quotation mark.
CUT_OFF = (
    "the text ends with a space, as if it was cut off; give the whole text, and write "
    'quotation marks as typographic marks (“ ” « »), never as the plain " character'
)


def looks_cut_off(text: str) -> bool:
    """Ends with a space, as a text cut off before a quotation mark does; a line break is fine."""
    return bool(text.strip()) and text[-1].isspace() and text[-1] not in "\n\r"


def check_cut_off(spans: Sequence[_TextSpanLike]) -> list[str]:
    return [f"spans[{k}]: {CUT_OFF}" for k, span in enumerate(spans) if looks_cut_off(span.text)]


def drop_repeated_spans[S: _TextSpanLike](spans: list[S], segment_ids: list[str]) -> list[S]:
    """Spans after full coverage that add nothing (blank, or an earlier span written again) go.

    A model sometimes writes its whole list twice, or a blank span past the last segment
    (CGL-21). If any span after the end says something new, all are kept for check_coverage to
    refuse: it may be a restart of a span that was cut off."""
    for k in range(1, len(spans)):
        if not check_coverage(spans[:k], segment_ids):
            head, tail = spans[:k], spans[k:]
            written = {(s.start, s.end, s.text) for s in head}
            if all(not s.text.strip() or (s.start, s.end, s.text) in written for s in tail):
                return head
            return spans
    return spans


@dataclass(frozen=True)
class ChunkInput:
    chunk: Chunk
    segments: list[Segment]
    context_before: str
    context_after: str
    markup: ChunkMarkup = field(default_factory=ChunkMarkup)  # inline formatting (CGL-108)
    keep: ChunkKeep = field(default_factory=ChunkKeep)  # text left as written (CGL-111)
    # segments right after kept text the models do not see; no span may join across it
    gaps: frozenset[str] = frozenset()
    # segments a model read from a picture of their page (CGL-160); their passages say so
    pictured: frozenset[str] = frozenset()
    # segments a speech model heard in a recording (CGL-198); their passages say so
    heard: frozenset[str] = frozenset()
    # past approved translations of the set given to the translators and the reviewer (CGL-92)
    memory: tuple[MemoryExample, ...] = ()
    # passages kept from an earlier version of the file (CGL-244): no model sees them
    carried: tuple[CarriedPassage, ...] = ()
    # segments whose translation, matched from another file, may not be theirs (CGL-285): that
    # translation and the flag that says so; no model sees them
    unlikely: Mapping[str, tuple[str, Flag]] = field(default_factory=dict)


def with_memory(payload: dict[str, object], ci: ChunkInput) -> dict[str, object]:
    """`payload` with the chunk's past translations, if it has any (CGL-92): without them the
    payload is exactly what it was before."""
    if not ci.memory:
        return payload
    return {**payload, "memory": [e.prompt_dump() for e in ci.memory]}


def memory_ids(ci: ChunkInput) -> list[str] | None:
    return [e.id for e in ci.memory] or None


def with_blocks(ci: ChunkInput, blocks: Mapping[str, Block]) -> ChunkInput:
    """`ci` with its segments' inline formatting, the text they keep as written and the ones
    read from a picture or heard in a recording."""
    pictured = frozenset(
        s.id
        for s in ci.segments
        if s.block_id in blocks and blocks[s.block_id].provenance.from_picture
    )
    heard = frozenset(
        s.id
        for s in ci.segments
        if s.block_id in blocks and blocks[s.block_id].provenance.from_audio
    )
    return replace(
        ci,
        markup=chunk_markup(ci.segments, blocks),
        keep=chunk_keep(ci.segments, blocks),
        pictured=pictured,
        heard=heard,
        gaps=ci.gaps | _separate_starts(ci.segments, blocks),
    )


def _separate_starts(segments: Sequence[Segment], blocks: Mapping[str, Block]) -> frozenset[str]:
    """The segments that start a `separate` block, or follow one: a string of a software string
    file (CGL-163) or a picture description (CGL-197) is translated on its own, so no passage may
    join it with the text before it. None in a document without such blocks."""

    def separate(block_id: str) -> bool:
        block = blocks.get(block_id)
        return block is not None and block.provenance.separate

    return frozenset(
        s.id
        for prev, s in pairwise(segments)
        if prev.block_id != s.block_id and (separate(prev.block_id) or separate(s.block_id))
    )


def build_chunk_inputs(
    chunks: list[Chunk],
    segments: list[Segment],
    blocks: Sequence[Block] = (),
    *,
    kept: AbstractSet[str] = frozenset(),
) -> list[ChunkInput]:
    """`blocks` give the segments their inline formatting and the text they keep as written;
    without them prompts are plain and every segment is translated. Text left as written (in
    `blocks`, or the segment ids in `kept`) is never a neighbour's context (CGL-111)."""
    by_id = {s.id: s for s in segments}
    by_block = {b.id: b for b in blocks}
    hidden = kept | kept_segment_ids(segments, blocks) if blocks else kept
    texts = ["\n".join(by_id[i].text for i in c.segment_ids if i not in hidden) for c in chunks]
    inputs = []
    for k, chunk in enumerate(chunks):
        own = [by_id[i] for i in chunk.segment_ids]
        ci = ChunkInput(
            chunk=chunk,
            segments=own,
            context_before=texts[k - 1][-CONTEXT_CHARS:] if k > 0 else "",
            context_after=texts[k + 1][:CONTEXT_CHARS] if k + 1 < len(texts) else "",
        )
        inputs.append(with_blocks(ci, by_block) if by_block else ci)
    return inputs


def takes_instructions(t: TranslatorConfig) -> bool:
    """Whether a translator is given the set's instructions (CGL-284): every one that answers in
    JSON but the literal one, which keeps to the source."""
    return not t.plain and t.prompt != "literal"


async def translate_with(
    ctx: StageContext,
    profile: DocumentProfile,
    guide: Guide,
    ci: ChunkInput,
    t: TranslatorConfig,
) -> list[Candidate]:
    """One translator renders one chunk (spec §4.3). The candidates' text keeps the markers
    the model wrote (CGL-108): the reviewer reads them, and `unmark_spans` takes them out.
    A translator with `output: plain` gets the text alone, without markers (CGL-91), and its
    template may use the guide's terms found in it (CGL-243)."""
    if t.plain:
        return await translate_plain(ctx, profile, guide, ci, t)
    segment_ids = [s.id for s in ci.segments]
    sliced = guide_slice(guide, "\n".join(s.text for s in ci.segments))
    literal = t.prompt == "literal"
    payload = {
        "task": "translate",
        "translator": t.name,
        "source_lang": profile.source_lang,
        "target_lang": profile.target_lang,
        "genre": profile.genre.value,
        "register": profile.tone_register,
        "guide": (
            {"glossary": sliced.prompt_dump()["glossary"]} if literal else sliced.prompt_dump()
        ),
        "context_before": "" if literal else ci.context_before,
        "context_after": "" if literal else ci.context_after,
        "segments": [{"id": s.id, "text": ci.markup.text(s)} for s in ci.segments],
    }
    out = await ctx.runner.run(
        role=f"translator:{t.name}",
        model_key=t.model,
        max_output_tokens=ctx.cfg.output_limit(t),
        prompt_id=t.prompt,
        prompt_vars={
            "source_lang": profile.source_lang,
            "target_lang": profile.target_lang,
            "genre": profile.genre.value,
            "register": profile.tone_register,
            **({"instructions": ctx.instructions} if takes_instructions(t) else {}),
        },
        payload=with_memory(payload, ci),
        memory_units=memory_ids(ci),
        output_type=TranslationOutput,
        normalize=lambda o: o.model_copy(
            update={"spans": drop_repeated_spans(o.spans, segment_ids)}
        ),
        validate=lambda o: check_coverage(o.spans, segment_ids, ci.gaps) + check_cut_off(o.spans),
    )
    served = ctx.cfg.models[t.model].name or t.model
    return [
        Candidate(
            chunk_id=ci.chunk.id,
            translator=t.name,
            model=served,
            start=sp.start,
            end=sp.end,
            text=sp.text,
            notes=sp.notes,
        )
        for sp in out.spans
    ]


async def translate_chunk(
    ctx: StageContext, profile: DocumentProfile, guide: Guide, ci: ChunkInput
) -> tuple[list[Candidate], list[RunError]]:
    translators = ctx.cfg.roles.translators()

    results = await asyncio.gather(
        *(translate_with(ctx, profile, guide, ci, t) for t in translators),
        return_exceptions=True,
    )
    oversize = next((r for r in results if isinstance(r, OVERSIZE_ERRORS)), None)
    if oversize is not None:
        raise oversize  # the caller splits the chunk (spec §7.2)
    candidates: list[Candidate] = []
    errors: list[RunError] = []
    for t, result in zip(translators, results, strict=True):
        if isinstance(result, list):
            candidates.extend(result)
        elif isinstance(result, AGENT_FAILURES):
            errors.append(
                RunError(
                    stage="translate",
                    chunk_id=ci.chunk.id,
                    role=f"translator:{t.name}",
                    message=str(result),
                )
            )
        else:
            raise result
    return candidates, errors
