"""Translators that answer in plain text (CGL-91).

Dedicated translation models take a fixed one-line prompt and answer with the translation
only. Such a translator gets one segment per call, or with `segments_per_call` a few
consecutive segments, one per line, and must answer with as many lines. An answer of another
shape is never mapped back by guesswork: a group is asked again one segment at a time, and a
segment whose answer is still the wrong shape fails that translator for the chunk, as an
invalid JSON answer does. The model sees no formatting markers. Its template may use the guide's
entries found in the sentences sent (`terms`), the text before them (`context_before`) and the
guide's style (`style`), CGL-243; the built-in `plain` and `translategemma` templates use none
of them, and the reviewer and the sweep still apply the guide. The literal seat gets terms alone,
as its JSON prompt does: no names, context or style.

Each call holds only its own segments, so a plain translator's context window does not limit
the chunk size of the other roles (segment.chunking); a group is kept small enough for it."""

import asyncio
import json
from collections.abc import Sequence
from typing import TYPE_CHECKING

from coglossa.config import ModelConfig, TranslatorConfig
from coglossa.languages import base_code, language_name
from coglossa.llm.agent import UNUSABLE_OUTPUT, StructuredOutputError, extract_json
from coglossa.llm.types import OVERSIZE_ERRORS
from coglossa.schema import Candidate, DocumentProfile, Entity, GlossaryEntry, Guide, Segment
from coglossa.scoring.rules import term_in
from coglossa.segment.text_metrics import estimate_tokens
from coglossa.stages.context import StageContext

if TYPE_CHECKING:
    from coglossa.stages.translate import ChunkInput

OUTPUT_RATIO = 1.5  # an answer may be this much longer than its source, as in chunking
RESERVE_TOKENS = 128  # the chat template and a margin, per call
CONTEXT_CHARS = 800  # the text before a passage a translator sees, at most
MAX_PLAIN_TERMS = 20  # guide entries a plain translator's template is given per call (CGL-243)
LITERAL_SEAT = "literal"  # the literal_translator's seat: terms alone, as its JSON prompt has

# What `terms` holds: one per guide entry found in the sentences sent.
Term = dict[str, object]


def plain_vars(
    source_lang: str,
    target_lang: str,
    text: str,
    *,
    terms: Sequence[Term] = (),
    context_before: str = "",
    style: str = "",
) -> dict[str, object]:
    """What a plain translator's template sees: the languages as labels ("Hausa (ha)"), as
    names ("Hausa"), as bare codes as configured ("zh-Hans", CGL-161) and as the language
    subtag alone ("zh"), and the text to translate; and (CGL-243) the guide's entries found in
    that text (`terms`: each a `source`, `target` and `locked`), the text before it and the
    guide's style. A template that uses none of them renders as before."""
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
        "terms": list(terms),
        "context_before": context_before,
        "style": style,
    }


def _one_line(text: str) -> str:
    return " ".join(text.split())


def _found(entry: GlossaryEntry | Entity, folded: str) -> list[str]:
    """The entry's source words (the term or name first) found in `folded`, on one line each. One
    inside another word is not found (CGL-292), as in the check for locked terms (`term_in`)."""
    words = (_one_line(w) for w in entry.source_words)
    # the plain search first: it is quick, and a guide can hold thousands of entries
    return [w for w in words if w.casefold() in folded and term_in(w, folded)]


def _entries(guide: Guide, names: bool) -> list[GlossaryEntry | Entity]:
    entries: list[GlossaryEntry | Entity] = [*guide.glossary, *(guide.entities if names else [])]
    return [e for e in entries if _one_line(e.rendering)]


def plain_terms(guide: Guide, text: str, *, names: bool = True) -> list[Term]:
    """The guide's entries found in `text` as words of it, which is stricter than what the JSON
    translators see (guide_slice): a small model writes every rendering it is given (CGL-292).
    Locked ones first, then in the guide's order (terms, then names), at most MAX_PLAIN_TERMS.
    `source` is the first of the entry's term and source forms found, so an inflected form the
    text uses is shown as written in the guide; an entry with no rendering is left out."""
    folded = text.casefold()
    found: list[Term] = []
    for entry in _entries(guide, names):
        words = _found(entry, folded)
        if words:
            found.append(
                {"source": words[0], "target": _one_line(entry.rendering), "locked": entry.locked}
            )
    found.sort(key=lambda t: not t["locked"])  # stable: the guide's order within each
    return found[:MAX_PLAIN_TERMS]


def _size(text: str) -> int:
    return len(text.encode("utf-8"))


def _widest_terms(guide: Guide, text: str, names: bool) -> list[list[Term]]:
    """For the room estimate: as many terms as a call in `text` can get, the longest source
    words found paired with the longest renderings, so no call's own terms are longer whichever
    of the two a template shows; once all locked, once none and twice mixed, so a template that
    writes more for one kind is covered too."""
    folded = text.casefold()
    sources: list[str] = []
    targets: list[str] = []
    for entry in _entries(guide, names):
        words = _found(entry, folded)
        if words:
            sources.append(max(words, key=_size))
            targets.append(_one_line(entry.rendering))
    sources = sorted(sources, key=_size, reverse=True)[:MAX_PLAIN_TERMS]
    targets = sorted(targets, key=_size, reverse=True)[:MAX_PLAIN_TERMS]
    n = len(sources)
    patterns = [[True] * n, [False] * n, [k == 0 for k in range(n)], [k != 0 for k in range(n)]]
    pairs = list(zip(sources, targets, strict=True))
    return [
        [{"source": s, "target": t, "locked": lk} for (s, t), lk in zip(pairs, locked, strict=True)]
        for locked in patterns
    ]


def _before(ci: "ChunkInput", index: int) -> str:
    """The text before the chunk's segment at `index`: the chunk's context and the segments
    before it, never text left as written (CGL-111), at most CONTEXT_CHARS."""
    own = [s.text for s in ci.segments[:index] if s.id not in ci.keep.kept]
    return "\n".join(t for t in (ci.context_before, *own) if t)[-CONTEXT_CHARS:]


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
    guide: Guide,
    ci: "ChunkInput",
    t: TranslatorConfig,
) -> list[Candidate]:
    """One plain translator renders a chunk's segments: one candidate per segment."""
    model = ctx.cfg.models[t.model]
    limit = ctx.cfg.output_limit(t)
    ask = _Asker(ctx, profile, guide, ci, t, limit)
    segments = ci.segments
    # The prompt without the text, at its longest: the chunk's widest terms and longest context
    # (CGL-243); a template that uses neither renders as before, so its groups are unchanged.
    chunk_text = "\n".join(s.text for s in segments)
    befores = (ask.before(k) for k in range(len(segments)))
    widest = max(befores, key=_size, default="")
    empty = max(
        (
            ctx.runner.prompts.render(t.prompt, **ask.vars("", terms=terms, context_before=widest))
            for terms in _widest_terms(guide, chunk_text, ask.full)
        ),
        key=lambda p: _size(p.text),
    )
    room = group_room(model, estimate_tokens(empty.text, model.bytes_per_token), limit)
    groups = plain_groups(
        segments, size=t.segments_per_call or 1, room=room, bytes_per_token=model.bytes_per_token
    )
    results = await asyncio.gather(*(ask.group(g) for g in groups), return_exceptions=True)
    texts: list[str] = []
    for result in results:
        if isinstance(result, BaseException):
            raise result
        texts.extend(result)
    served = model.name or t.model
    return [
        Candidate(
            chunk_id=ci.chunk.id,
            translator=t.name,
            model=served,
            start=s.id,
            end=s.id,
            text=text,
            notes="",
        )
        for s, text in zip(segments, texts, strict=True)
    ]


class _Asker:
    """One plain translator's calls for one chunk: what each call's template sees."""

    def __init__(
        self,
        ctx: StageContext,
        profile: DocumentProfile,
        guide: Guide,
        ci: "ChunkInput",
        t: TranslatorConfig,
        limit: int | None,
    ) -> None:
        self.ctx = ctx
        self.profile = profile
        self.guide = guide
        self.ci = ci
        self.t = t
        self.limit = limit
        # the literal seat gets the guide's terms alone, as its JSON prompt does (CGL-243)
        self.full = t.name != LITERAL_SEAT
        self.index = {s.id: k for k, s in enumerate(ci.segments)}

    def before(self, index: int) -> str:
        return _before(self.ci, index) if self.full else ""

    def vars(self, text: str, *, terms: list[Term], context_before: str = "") -> dict[str, object]:
        return plain_vars(
            self.profile.source_lang,
            self.profile.target_lang,
            text,
            terms=terms,
            context_before=context_before,
            style=self.guide.style_guide if self.full else "",
        )

    async def group(self, group: list[Segment]) -> list[str]:
        if len(group) > 1:
            try:
                answer = await self.ask(group)
            except UNUSABLE_OUTPUT:
                pass  # the wrong shape, or too long: ask again one segment at a time
            else:
                return _lines(answer)
        return [await self.one(s) for s in group]

    async def one(self, segment: Segment) -> str:
        if not segment.text.strip():
            return ""  # nothing to translate: no call, which no answer could pass
        try:
            return await self.ask([segment])
        except OVERSIZE_ERRORS as e:
            # Splitting the chunk cannot help a single segment, and the other translators have
            # their answers: this translator fails for the chunk instead.
            raise StructuredOutputError(
                f"translator:{self.t.name}: segment {segment.id} is too long for model "
                f"'{self.t.model}': {e}"
            ) from e

    async def ask(self, group: list[Segment]) -> str:
        sources = [s.text.strip() for s in group]
        text = "\n".join(sources)
        return await self.ctx.runner.run_plain(
            role=f"translator:{self.t.name}",
            model_key=self.t.model,
            prompt_id=self.t.prompt,
            prompt_vars=self.vars(
                text,
                terms=plain_terms(self.guide, text, names=self.full),
                context_before=self.before(self.index[group[0].id]),
            ),
            validate=lambda answer: check_plain_answer(sources, answer),
            max_output_tokens=self.limit,
        )
