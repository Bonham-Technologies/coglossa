"""Translators that answer in plain text (CGL-91).

Dedicated translation models take a fixed one-line prompt and answer with the translation
only. Such a translator gets one segment per call, or with `segments_per_call` a few
consecutive segments, one per line, and must answer with as many lines. An answer of another
shape is never mapped back by guesswork: a group is asked again one segment at a time, and a
segment whose answer is still the wrong shape fails that translator for the chunk, as an
invalid JSON answer does. The model sees no guide, context or formatting markers; the reviewer
and the sweep still apply the guide.

Each call holds only its own segments, so a plain translator's context window does not limit
the chunk size of the other roles (segment.chunking); a group is kept small enough for it."""

import asyncio
import json
from collections.abc import Sequence

from coglossa.config import ModelConfig, TranslatorConfig
from coglossa.languages import base_code, language_name
from coglossa.llm.agent import UNUSABLE_OUTPUT, StructuredOutputError, extract_json
from coglossa.llm.types import OVERSIZE_ERRORS
from coglossa.schema import Candidate, DocumentProfile, Segment
from coglossa.segment.text_metrics import estimate_tokens
from coglossa.stages.context import StageContext

OUTPUT_RATIO = 1.5  # an answer may be this much longer than its source, as in chunking
RESERVE_TOKENS = 128  # the chat template and a margin, per call


def plain_vars(source_lang: str, target_lang: str, text: str) -> dict[str, object]:
    """What a plain translator's template sees: the languages as labels ("Hausa (ha)"), as
    names ("Hausa"), as bare codes as configured ("zh-Hans", CGL-161) and as the language
    subtag alone ("zh"), and the text to translate."""
    return {
        "source_lang": source_lang,
        "target_lang": target_lang,
        "source_language": language_name(source_lang),
        "target_language": language_name(target_lang),
        "source_code": source_lang,
        "target_code": target_lang,
        "source_base_code": base_code(source_lang),
        "target_base_code": base_code(target_lang),
        "text": text,
    }


def _lines(text: str) -> list[str]:
    return [line.strip() for line in text.splitlines() if line.strip()]


def _is_json(text: str) -> bool:
    try:
        return isinstance(json.loads(extract_json(text)), dict | list)
    except ValueError:
        return False


def check_plain_answer(sources: Sequence[str], answer: str) -> list[str]:
    """What is wrong with the shape of a plain translator's answer to `sources` (one segment,
    or a group sent one per line), in plain words; [] when it maps back line by line."""
    if not answer.strip():
        return ["the answer is empty"]
    if _is_json(answer) and not any(_is_json(s) for s in sources):
        return ["it answered in JSON instead of plain text"]
    # a group maps back line by line, so it needs exactly one line per segment
    expected = len(sources) if len(sources) > 1 else len(_lines(sources[0]))
    got = len(_lines(answer))
    if got != expected and (len(sources) > 1 or got > expected):
        what = "sentence" if len(sources) == 1 else "segments, one per line"
        return [
            f"it answered with {got} {'line' if got == 1 else 'lines'} for {expected} {what}, "
            "so it probably added an explanation or notes, or joined or split lines"
        ]
    return []


def group_room(model: ModelConfig, overhead: int, output_limit: int | None) -> int:
    """The most tokens of source text one call may hold: it, its prompt and an answer
    OUTPUT_RATIO times as long fit the context window, and that answer fits the output limit."""
    room = int((model.context_window - overhead - RESERVE_TOKENS) / (1 + OUTPUT_RATIO))
    if output_limit is not None:
        room = min(room, int(output_limit / OUTPUT_RATIO))
    return room


def plain_groups(
    segments: Sequence[Segment], *, size: int, room: int, bytes_per_token: float
) -> list[list[Segment]]:
    """Consecutive segments, at most `size` and `room` tokens per group. A segment with a line
    break of its own (any that `str.splitlines` splits at, such as U+2028), or no text at all,
    always goes alone, since a group is split back by lines."""
    groups: list[list[Segment]] = []
    current: list[Segment] = []
    tokens = 0
    for s in segments:
        alone = len(_lines(s.text)) != 1
        t = estimate_tokens(s.text, bytes_per_token)
        if current and (alone or len(current) >= size or tokens + t > room):
            groups.append(current)
            current, tokens = [], 0
        current.append(s)
        tokens += t
        if alone:
            groups.append(current)
            current, tokens = [], 0
    if current:
        groups.append(current)
    return groups


async def translate_plain(
    ctx: StageContext,
    profile: DocumentProfile,
    chunk_id: str,
    segments: Sequence[Segment],
    t: TranslatorConfig,
) -> list[Candidate]:
    """One plain translator renders a chunk's segments: one candidate per segment."""
    model = ctx.cfg.models[t.model]
    limit = ctx.cfg.output_limit(t)
    empty = ctx.runner.prompts.render(
        t.prompt, **plain_vars(profile.source_lang, profile.target_lang, "")
    )
    room = group_room(model, estimate_tokens(empty.text, model.bytes_per_token), limit)
    groups = plain_groups(
        segments, size=t.segments_per_call or 1, room=room, bytes_per_token=model.bytes_per_token
    )
    results = await asyncio.gather(
        *(_group(ctx, profile, t, g, limit) for g in groups), return_exceptions=True
    )
    texts: list[str] = []
    for result in results:
        if isinstance(result, BaseException):
            raise result
        texts.extend(result)
    served = model.name or t.model
    return [
        Candidate(
            chunk_id=chunk_id,
            translator=t.name,
            model=served,
            start=s.id,
            end=s.id,
            text=text,
            notes="",
        )
        for s, text in zip(segments, texts, strict=True)
    ]


async def _group(
    ctx: StageContext,
    profile: DocumentProfile,
    t: TranslatorConfig,
    group: list[Segment],
    limit: int | None,
) -> list[str]:
    if len(group) > 1:
        sources = [s.text.strip() for s in group]
        try:
            answer = await _ask(ctx, profile, t, sources, limit)
        except UNUSABLE_OUTPUT:
            pass  # the wrong shape, or too long: ask again one segment at a time
        else:
            return _lines(answer)
    return [await _one(ctx, profile, t, s, limit) for s in group]


async def _one(
    ctx: StageContext,
    profile: DocumentProfile,
    t: TranslatorConfig,
    segment: Segment,
    limit: int | None,
) -> str:
    if not segment.text.strip():
        return ""  # nothing to translate: no call, which no answer could pass
    try:
        return await _ask(ctx, profile, t, [segment.text.strip()], limit)
    except OVERSIZE_ERRORS as e:
        # Splitting the chunk cannot help a single segment, and the other translators have
        # their answers: this translator fails for the chunk instead.
        raise StructuredOutputError(
            f"translator:{t.name}: segment {segment.id} is too long for model '{t.model}': {e}"
        ) from e


async def _ask(
    ctx: StageContext,
    profile: DocumentProfile,
    t: TranslatorConfig,
    sources: list[str],
    limit: int | None,
) -> str:
    return await ctx.runner.run_plain(
        role=f"translator:{t.name}",
        model_key=t.model,
        prompt_id=t.prompt,
        prompt_vars=plain_vars(profile.source_lang, profile.target_lang, "\n".join(sources)),
        validate=lambda answer: check_plain_answer(sources, answer),
        max_output_tokens=limit,
    )
