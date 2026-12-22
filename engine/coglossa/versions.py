"""A file's new version (CGL-244): which passages of the earlier version it keeps. Pure functions:
`store.versions` reads the earlier version, the worker's carry stage stores the plan and
`stages.chunk` puts the kept passages in their places with no model call.

A passage is kept only when all of this holds; otherwise it is translated as any other:
- a person checked its text in the earlier version, and that text is what is kept;
- its original is the same text. Only Unicode composition and spacing are set aside: a changed
  final punctuation mark is a change (unlike `stages.repeats.normalise`);
- its originals stand together, in the same order, in one chunk of the new version. Originals are
  paired as a diff pairs lines, so the order around a repeated original decides which is which,
  and one no unchanged stretch ties to an original that is there once, or to the file's start or
  end, is not kept: it could be any of them;
- it follows the new run's guide: every locked term and name, whenever it was locked, and no
  rendering the guide says to avoid."""

import unicodedata
from bisect import bisect_left
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass, field
from itertools import pairwise
from typing import Any

from pydantic import BaseModel, Field

from coglossa.schema import (
    Block,
    CarriedFrom,
    CarriedPassage,
    Chunk,
    Flag,
    FlagCode,
    FlagStatus,
    Guide,
    Segment,
    Span,
)
from coglossa.schema.views import RemovedPassage
from coglossa.segment.keep import chunk_keep
from coglossa.segment.markup import clip_marks, formatting_flag, normalize_marks
from coglossa.stages.ocr import picture_flag
from coglossa.stages.sweep import follows_guide, passage_source
from coglossa.stages.transcribe import transcribed_flag
from coglossa.stages.translate import _separate_starts

MAX_REMOVED = 500  # removed passages a run lists; the count covers them all

# Flags computed again for the new version's own passages, never copied: a repeat or a subtitle
# flag names passages and cues of the earlier file, and a copied one that is no longer open would
# keep the check from ever raising its own (store.repeats.sync_flag).
_RECOMPUTED = frozenset({FlagCode.INCONSISTENT_REPEAT, FlagCode.SUBTITLE_TOO_LONG})
# Flags a kept passage was just proved not to deserve
_GUIDE_FLAGS = frozenset({FlagCode.TERMINOLOGY_VIOLATION, FlagCode.AVOIDED_TERM})


def normalise(text: str) -> str:
    """The text two originals are compared by: composed characters (NFC) and single spaces."""
    return " ".join(unicodedata.normalize("NFC", text).split())


def pair_segments(old: Sequence[str], new: Sequence[str]) -> list[int | None]:
    """For each old text, the place of the new one it pairs with; None: it has none.

    What the two begin and end with alike pairs, and so does a text that is there once in each,
    where the most of those keep their order. A repeated text pairs only in an unbroken stretch
    of the same texts from one of these: the stretch from the beginning is taken first, then the
    one from the end, then those around the single texts. So where one of several repeats is
    gone, the ones the stretch reaches first are kept: [A, X, B, X, C] and [A, X, C] pair the
    first X. (A patience diff: difflib's takes hours on a long table whose cells repeat.)"""
    a, b = [normalise(t) for t in old], [normalise(t) for t in new]
    places: list[int | None] = [None] * len(a)
    head = 0
    while head < min(len(a), len(b)) and a[head] == b[head]:
        places[head] = head
        head += 1
    tail = 0
    while tail < min(len(a), len(b)) - head and a[-1 - tail] == b[-1 - tail]:
        places[len(a) - 1 - tail] = len(b) - 1 - tail
        tail += 1
    end_a, end_b = len(a) - tail, len(b) - tail
    in_a, in_b = Counter(a), Counter(b)
    place_in_b = {t: k for k, t in enumerate(b) if in_b[t] == 1}
    once = [
        (k, place_in_b[a[k]]) for k in range(head, end_a) if in_a[a[k]] == 1 and a[k] in place_in_b
    ]
    next_a, next_b = head, head  # everything before these is settled
    anchors = _in_order(once)
    for (i, j), (stop_a, stop_b) in pairwise([*anchors, (end_a, end_b)]):
        back = 0
        while i - back >= next_a and j - back >= next_b and a[i - back] == b[j - back]:
            places[i - back] = j - back
            back += 1
        on = 1
        while i + on < stop_a and j + on < stop_b and a[i + on] == b[j + on]:
            places[i + on] = j + on
            on += 1
        next_a, next_b = i + on, j + on
    return places


def _in_order(pairs: Sequence[tuple[int, int]]) -> list[tuple[int, int]]:
    """The most of `pairs`, sorted by their first place, whose second places rise too."""
    ends: list[int] = []  # the lowest second place a run of each length ends with
    last: list[int] = []  # and the pair it ends with
    before: list[int | None] = []
    for n, (_, place) in enumerate(pairs):
        length = bisect_left(ends, place)
        before.append(last[length - 1] if length else None)
        ends[length : length + 1] = [place]
        last[length : length + 1] = [n]
    found: list[tuple[int, int]] = []
    at = last[-1] if last else None
    while at is not None:
        found.append(pairs[at])
        at = before[at]
    return found[::-1]


@dataclass(frozen=True)
class Paired:
    # by passage, the places of its originals in the new version: together and in order
    places: dict[int, tuple[int, ...]]
    removed: list[int]  # passages with an original that is nowhere in the new version


def pair_passages(
    old: Sequence[str], new: Sequence[str], passages: Sequence[tuple[int, int]]
) -> Paired:
    """`passages`: the first and last place in `old` of each earlier passage. One whose originals
    are all in the new version but moved, no longer together, or repeated with nothing to say
    which they are (pair_segments), is neither paired nor removed."""
    found = pair_segments(old, new)
    old, new = [normalise(t) for t in old], [normalise(t) for t in new]
    taken = {place for place in found if place is not None}
    elsewhere = Counter(t for k, t in enumerate(new) if k not in taken)

    places: dict[int, tuple[int, ...]] = {}
    removed: list[int] = []
    for n, (first, last) in enumerate(passages):
        own = found[first : last + 1]
        together = tuple(p for p in own if p is not None)
        if len(together) == len(own) and all(q == p + 1 for p, q in pairwise(together)):
            places[n] = together
        gone = False
        for k, place in enumerate(own, start=first):
            if place is None:
                gone = gone or not elsewhere[old[k]]
                elsewhere[old[k]] -= elsewhere[old[k]] > 0
        if gone:
            removed.append(n)
    return Paired(places, removed)


@dataclass(frozen=True)
class Check:
    """A person's latest check of a passage's text."""

    text: str  # the text they approved
    version: int  # the version they approved it in
    event: int  # the stored review event that says who and when


@dataclass(frozen=True)
class EarlierPassage:
    span_id: str  # its row in the earlier run
    number: int  # 1-based reading order
    span: Span  # as the earlier run has it now
    check: Check | None  # None: no person checked it, or a flag on it was reopened since
    scores_version: int  # the version its scores were computed in
    scored_before_edit: bool = False  # the approved text is not the text that was scored


@dataclass(frozen=True)
class EarlierVersion:
    version: int
    run_id: str
    passages: Sequence[EarlierPassage]
    segments: Sequence[Segment]
    blocks: Sequence[Block]


class CarryPlan(BaseModel):
    """What the new version keeps and what is gone from the earlier one: the carry stage's
    output, so a retry keeps the same passages whatever became of the earlier version."""

    from_version: int
    carried: dict[str, list[CarriedPassage]] = Field(default_factory=dict)  # by chunk id
    sent_back_for_guide: int = 0
    removed_total: int = 0
    removed: list[RemovedPassage] = Field(default_factory=list)

    @staticmethod
    def load(output: dict[str, Any] | None) -> "CarryPlan | None":
        """The stored stage output's plan; None for a run with no earlier version to keep
        anything from."""
        return CarryPlan.model_validate(output["plan"]) if output and output.get("plan") else None

    def to_translate(self, chunks: Sequence[Chunk]) -> list[Chunk]:
        """The chunks without the originals of kept passages, and without a chunk they fill."""
        left = []
        for chunk in chunks:
            ids = list(chunk.segment_ids)
            for p in self.carried.get(chunk.id, ()):
                del ids[ids.index(p.start) : ids.index(p.end) + 1]
            if ids:
                left.append(chunk.model_copy(update={"segment_ids": ids}))
        return left


@dataclass
class _Side:
    """One version's originals with what their blocks say about them."""

    segments: Sequence[Segment]
    blocks: Sequence[Block]
    by_id: dict[str, Block] = field(init=False)
    position: dict[str, int] = field(init=False)
    starts: frozenset[str] = field(init=False)  # no passage may join these to the text before

    def __post_init__(self) -> None:
        self.by_id = {b.id: b for b in self.blocks}
        self.position = {s.id: k for k, s in enumerate(self.segments)}
        self.starts = _separate_starts(self.segments, self.by_id)
        self.keep = chunk_keep(self.segments, self.by_id)

    def joins(self, own: Sequence[Segment]) -> list[bool]:
        """For each step from one segment to the next, whether it stays in one block."""
        return [a.block_id == b.block_id for a, b in pairwise(own)]

    def marks(self, own: Sequence[Segment]) -> list[tuple[object, ...]]:
        """The inline formatting of the segments, by the words it is on."""
        found: list[tuple[object, ...]] = []
        for k, segment in enumerate(own):
            block = self.by_id.get(segment.block_id)
            if block is None:
                continue
            clipped = clip_marks(block.provenance.marks, segment.start, segment.end)
            for m in normalize_marks(segment.text, clipped):
                before, on = segment.text[: m.start], segment.text[m.start : m.end]
                found.append((k, m.kind, m.href, normalise(before), normalise(on)))
        return found

    def literals(self, own: Sequence[Segment]) -> set[str]:
        return set(self.keep.literals_of([s.id for s in own]))

    def from_picture(self, own: Sequence[Segment]) -> bool:
        return any(self.by_id[s.block_id].provenance.from_picture for s in own)

    def from_audio(self, own: Sequence[Segment]) -> bool:
        return any(self.by_id[s.block_id].provenance.from_audio for s in own)


def plan_carry(
    earlier: EarlierVersion,
    segments: Sequence[Segment],
    blocks: Sequence[Block],
    chunks: Sequence[Chunk],
    guide: Guide,
) -> CarryPlan:
    """What the new version, `segments` in `blocks` cut in `chunks`, keeps of `earlier`. `guide`
    is the one the sweep would enforce on the new run now."""
    old, new = _Side(earlier.segments, earlier.blocks), _Side(segments, blocks)
    paired = pair_passages(
        [s.text for s in old.segments],
        [s.text for s in new.segments],
        [(old.position[p.span.start], old.position[p.span.end]) for p in earlier.passages],
    )
    chunk_of = {sid: c.id for c in chunks for sid in c.segment_ids}
    plan = CarryPlan(from_version=earlier.version, removed_total=len(paired.removed))
    for n in paired.removed[:MAX_REMOVED]:
        p = earlier.passages[n]
        texts = [s.text for s in _own(old, p.span)]
        plan.removed.append(RemovedPassage(number=p.number, source=passage_source(texts)))
    for n, places in paired.places.items():
        passage = earlier.passages[n]
        if passage.check is None or not passage.check.text.strip():
            continue
        if passage.span.kept is not None:
            continue
        was, own = _own(old, passage.span), [new.segments[k] for k in places]
        if not _same_place(old, was, new, own) or len({chunk_of.get(s.id) for s in own}) != 1:
            continue
        if not follows_guide([s.text for s in own], passage.check.text, guide):
            plan.sent_back_for_guide += 1
            continue
        kept = _kept(earlier, passage, passage.check, old, was, new, own)
        plan.carried.setdefault(chunk_of[own[0].id], []).append(kept)
    return plan


def _own(side: _Side, span: Span) -> Sequence[Segment]:
    return side.segments[side.position[span.start] : side.position[span.end] + 1]


def _same_place(old: _Side, was: Sequence[Segment], new: _Side, own: Sequence[Segment]) -> bool:
    """Whether the originals, whose texts are the same, can take the same translation: none is
    left as written now, they join across the same block ends, none starts text translated on
    its own, and no new part of them must come back as written."""
    return (
        not any(s.id in new.keep.kept for s in own)
        and old.joins(was) == new.joins(own)
        and not any(s.id in new.starts for s in own[1:])
        and new.literals(own) <= old.literals(was)
    )


def _kept(
    earlier: EarlierVersion,
    passage: EarlierPassage,
    check: Check,
    old: _Side,
    was: Sequence[Segment],
    new: _Side,
    own: Sequence[Segment],
) -> CarriedPassage:
    span = passage.span
    marks = new.marks(own)
    same_marks = marks == old.marks(was)
    formatting = span.formatting
    if formatting is not None and not (same_marks and formatting.text == check.text):
        formatting = None  # made for another text, or for formatting the original no longer has
    return CarriedPassage(
        start=own[0].id,
        end=own[-1].id,
        text=check.text,
        agreement=span.agreement,
        rationale=span.rationale,
        issues=span.issues,
        score=span.score,
        flags=_flags(
            span.flags,
            lost=bool(marks) and formatting is None,
            same_marks=same_marks,
            pictured=new.from_picture(own),
            heard=new.from_audio(own),
        ),
        judge_errors=span.judge_errors,
        back_translation=span.back_translation,
        formatting=formatting,
        origin=CarriedFrom(
            from_version=earlier.version,
            origin_version=passage.scores_version,
            checked_version=check.version,
            scored_before_edit=passage.scored_before_edit,
            from_run_id=earlier.run_id,
            from_span_id=passage.span_id,
        ),
        check_event=check.event,
    )


def _flags(
    flags: Sequence[Flag], *, lost: bool, same_marks: bool, pictured: bool, heard: bool
) -> list[Flag]:
    """The flags a kept passage starts with: the earlier passage's, with a person's decisions on
    them, except those that say nothing about it any more. None is `resolved` or raised by the
    sweep: undoing the sweep for a retry would reopen or delete it (outputs.undo_sweep)."""
    about_source = {
        # a decision about lost formatting holds while the same formatting is lost
        FlagCode.FORMATTING_LOST: (lost, lost and same_marks, formatting_flag),
        FlagCode.READ_FROM_PICTURE: (pictured, pictured, picture_flag),
        FlagCode.TRANSCRIBED_FROM_AUDIO: (heard, heard, transcribed_flag),
    }
    kept: list[Flag] = []
    for f in flags:
        if f.status is FlagStatus.RESOLVED or f.code in _RECOMPUTED:
            continue
        if f.code in _GUIDE_FLAGS and f.status is FlagStatus.OPEN:
            continue
        if f.code in about_source and not about_source[f.code][1]:
            continue
        evidence = {k: v for k, v in f.evidence.items() if k != "raised_by"}
        kept.append(f.model_copy(update={"evidence": evidence}))
    have = {f.code for f in kept}
    return kept + [
        make() for code, (wanted, _, make) in about_source.items() if wanted and code not in have
    ]
