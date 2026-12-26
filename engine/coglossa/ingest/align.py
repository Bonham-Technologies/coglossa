"""Which passage of a translation goes with which passage of its original (CGL-285), when the
two are separate files. The matches keep both files' order and maximise what they say in common:
one passage with one, two with one or one with two, and any passage may be left without a match.

A match counts for its similarity (the cosine of the two texts' vectors) less `SKIP`, so two
passages less alike than that are never matched, and weak matches above it can exist for a caller
to flag. Two passages are read as one only when, joined, they are closer to the other side than
either is alone by `MERGE_MARGIN`: a short passage missing from the translation is then missing,
not merged into its neighbour. A passage without letters (a number, a row of dots) has no meaning
to compare: it matches only one that is the same (`Side.codes`), and counts for so little that it
never pulls the passages around it out of place.

The best path is looked for in a band around the straight line from the start of both files to
their end, so the work grows with the passages, not with their square. When the path meets the
band's edge, or few passages match in it, the band is widened and the path looked for again. The
sums are whole numbers, so the same vectors always give the same matches."""

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    import numpy as np

    Array = np.ndarray[Any, Any]

MAX_PASSAGES = 5000  # on each side; the widest search then takes under a minute and 130 MB
SKIP = 0.3
MERGE_MARGIN = 0.05
BAND = 64  # passages on each side of the line, more by as many as one file has over the other
_SCALE = 10_000  # similarities are compared to four decimals
_NO_LETTERS = 500  # what a match of two passages without letters counts for: 0.05
_NEVER = -(10**12)
_ROWS = 256  # passages compared at a time

_MISSING, _ADDED, _ONE_ONE, _TWO_ONE, _ONE_TWO = range(5)
_STEPS = {_MISSING: (1, 0), _ADDED: (0, 1), _ONE_ONE: (1, 1), _TWO_ONE: (2, 1), _ONE_TWO: (1, 2)}


@dataclass(frozen=True)
class Side:
    """One file's passages. `vectors`: unit length, one row each; zeros for one without letters,
    whose number in `codes` is that of every passage it is the same as (-1: it has letters).
    `merged`: the vector of the passage joined with the next one, where `has_merged`."""

    vectors: "Array"
    codes: "Array"
    merged: "Array"
    has_merged: "Array"


@dataclass(frozen=True)
class Match:
    original: tuple[int, ...]  # one place in the original, or two neighbouring ones
    translation: tuple[int, ...]
    similarity: float


def align(a: Side, b: Side) -> list[Match]:
    """The matches of `a` (the original) and `b` (its translation), in order."""
    n, m = len(a.codes), len(b.codes)
    if not n or not m:
        return []
    half = BAND + abs(n - m)
    while True:
        steps, at_edge = _best_path(a, b, half)
        matched = [s for s in steps if s[2] >= _ONE_ONE]
        if half >= m or not (at_edge or 2 * len(matched) < min(n, m)):
            return [_match(a, b, *s) for s in matched]
        half *= 2


def _match(a: Side, b: Side, i: int, j: int, step: int) -> Match:
    """The match that ends after `i` passages of the original and `j` of the translation."""
    da, db = _STEPS[step]
    if a.codes[i - 1] >= 0:
        similarity = 1.0
    else:
        left = a.merged[i - 2] if da == 2 else a.vectors[i - 1]
        right = b.merged[j - 2] if db == 2 else b.vectors[j - 1]
        similarity = round(min(1.0, float(left @ right)), 4)
    return Match(tuple(range(i - da, i)), tuple(range(j - db, j)), similarity)


def _best_path(a: Side, b: Side, half: int) -> tuple[list[tuple[int, int, int]], bool]:
    """The steps (passages of `a` and of `b` read once it is taken, and its kind) of the best
    path within `half` columns of the line, and whether it met the band's edge."""
    import numpy as np

    n, m = len(a.codes), len(b.codes)
    width = min(m + 1, 2 * half + 1)
    line = (np.arange(n + 1) * m + n // 2) // n
    low = np.clip(line - half, 0, m + 1 - width)
    taken = np.empty((n + 1, width), dtype=np.int8)
    taken[0] = _ADDED
    before, last = np.full(width, _NEVER, dtype=np.int64), np.zeros(width, dtype=np.int64)
    skip = round(SKIP * _SCALE)

    def reached(row: "Array", shift: int) -> "Array":
        """`row`, an earlier row's sums, moved to where this row's columns are."""
        out = np.full(width, _NEVER, dtype=np.int64)
        if shift >= 0:  # always less than `width`, as the band is wider than the files differ
            out[: width - shift] = row[shift:]
        else:
            out[-shift:] = row[:shift]
        return out

    for start in range(1, n + 1, _ROWS):
        stop = min(n + 1, start + _ROWS)
        block = _Block(a, b, start, stop, int(low[start]), int(low[stop - 1]) + width - 1)
        for i in range(start, stop):
            at = int(low[i])
            one, back = at - int(low[i - 1]), at - int(low[max(0, i - 2)])
            best = reached(last, one)  # the original's passage is missing from the translation
            kind = np.full(width, _MISSING, dtype=np.int8)
            options = [(_ONE_ONE, reached(last, one - 1), block.one_one(i, at, width))]
            if i > 1 and a.has_merged[i - 2]:
                options.append((_TWO_ONE, reached(before, back - 1), block.two_one(i, at, width)))
            if block.b_merged:
                options.append((_ONE_TWO, reached(last, one - 2), block.one_two(i, at, width)))
            for step, since, similarity in options:
                total = since + similarity - skip
                better = total >= best if step == _ONE_ONE else total > best
                best = np.where(better, total, best)
                kind[better] = step
            carried = np.maximum.accumulate(best)  # passages the translation adds count nothing
            kind[carried > best] = _ADDED
            taken[i] = kind
            before, last = last, carried
    return _steps_back(taken, low, width, m)


def _steps_back(
    taken: "Array", low: "Array", width: int, m: int
) -> tuple[list[tuple[int, int, int]], bool]:
    i, j = len(taken) - 1, m
    steps: list[tuple[int, int, int]] = []
    at_edge = False
    while i > 0 or j > 0:
        at = j - int(low[i])
        at_edge = at_edge or (at == 0 and j > 0) or (at == width - 1 and j < m)
        step = int(taken[i, at])
        steps.append((i, j, step))
        da, db = _STEPS[step]
        i, j = i - da, j - db
    return steps[::-1], at_edge


class _Block:
    """The similarities of some of the original's passages with the translation's in the band."""

    def __init__(self, a: Side, b: Side, start: int, stop: int, first: int, last: int) -> None:
        import numpy as np

        self.top = max(0, start - 2)  # the first passage of `a` held: two before the first row's
        self.left = max(0, first - 2)
        here, there = slice(self.top, stop - 1), slice(self.left, last)
        codes = a.codes[here, None]
        plain = np.where(
            (codes < 0) & (b.codes[None, there] < 0),
            _whole(a.vectors[here] @ b.vectors[there].T),
            _NEVER,
        )
        same = (codes >= 0) & (codes == b.codes[None, there])
        plain[same] = round(SKIP * _SCALE) + _NO_LETTERS
        self.plain = _padded(plain)
        self.b_merged = bool(b.has_merged[there].any())
        margin = round(MERGE_MARGIN * _SCALE)
        if a.has_merged[here].any():
            joined = _whole(a.merged[here] @ b.vectors[there].T)[:-1]
            alone = np.maximum(plain[:-1], plain[1:])
            holds = a.has_merged[here][:-1, None]
            self.a_joined = _padded(np.where(holds & (joined >= alone + margin), joined, _NEVER))
        if self.b_merged:
            joined = _whole(a.vectors[here] @ b.merged[there].T)[:, :-1]
            alone = np.maximum(plain[:, :-1], plain[:, 1:])
            holds = b.has_merged[there][None, :-1]
            self.b_joined = _padded(np.where(holds & (joined >= alone + margin), joined, _NEVER))

    def _row(self, held: "Array", passage: int, column: int, width: int) -> "Array":
        begin = column - self.left + 2
        return held[passage - self.top, begin : begin + width]

    def one_one(self, i: int, at: int, width: int) -> "Array":
        return self._row(self.plain, i - 1, at - 1, width)

    def two_one(self, i: int, at: int, width: int) -> "Array":
        return self._row(self.a_joined, i - 2, at - 1, width)

    def one_two(self, i: int, at: int, width: int) -> "Array":
        return self._row(self.b_joined, i - 1, at - 2, width)


def _whole(similarities: "Array") -> "Array":
    import numpy as np

    return np.rint(similarities * _SCALE).astype(np.int64)


def _padded(held: "Array") -> "Array":
    """Two columns in front that match nothing: a row at the translation's start reads them."""
    import numpy as np

    return np.pad(held, ((0, 0), (2, 1)), constant_values=_NEVER)
