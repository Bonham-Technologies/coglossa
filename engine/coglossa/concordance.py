"""How past approved translations render a term (CGL-287): in the guide panel, and for the step
that drafts a translation guide. Plain text work, with no model and no database.

A text is read as words: runs of letters and digits, or single characters in scripts written
without spaces. A phrase is up to MAX_WORDS words (MAX_CHARACTERS characters in those scripts)
with nothing but spaces, hyphens or apostrophes between them, compared whatever its case."""

import math
import re
from collections import Counter
from collections.abc import Callable, Collection, Iterable, Iterator, Sequence
from dataclasses import dataclass, field
from typing import Any, NamedTuple

from coglossa.memory import MAX_EXAMPLE_CHARS, normalize
from coglossa.scoring.rules import term_in
from coglossa.segment.text_metrics import SPACELESS_RANGES

MAX_WORDS = 4
MIN_CHARACTERS, MAX_CHARACTERS = 2, 8

# Letters and digits with the marks written on them, which Python's \w leaves out: accents, the
# points of Hebrew and Arabic, the vowel signs of the Indic scripts (but not their full stops).
_MARKS = r"\u0300-\u036f\u0591-\u05c7\u0610-\u061a\u064b-\u065f\u0670\u06d6-\u06ed"
_INDIC = r"\u0900-\u0963\u0966-\u0dff"
_WORD = re.compile(
    rf"(?P<spaceless>[{SPACELESS_RANGES}])|(?:(?![{SPACELESS_RANGES}])[^\W_]|[{_MARKS}{_INDIC}])+"
)
_JOINS = re.compile(r"[\s\-'’‐‑]*")  # what may stand between two words of a phrase


class Phrase(NamedTuple):
    key: str  # its words, casefolded: with a space between, or none in scripts without spaces
    words: int  # its length: in words, or in characters in those scripts
    start: int
    end: int
    spaceless: bool


def words_of(text: str) -> set[str]:
    """Its words, casefolded."""
    return {m.group().casefold() for m in _WORD.finditer(text)}


def phrases(text: str, of: Collection[str] | None = None) -> Iterator[Phrase]:
    """Every phrase of `text`, each place it is at; `of`: only those made of these words."""
    words = [
        (m.start(), m.end(), m["spaceless"] is not None, m.group().casefold())
        for m in _WORD.finditer(text)
    ]
    for i, (start, _, spaceless, _) in enumerate(words):
        parts: list[str] = []
        longest = MAX_CHARACTERS if spaceless else MAX_WORDS
        for j in range(i, min(i + longest, len(words))):
            left, right, kind, word = words[j]
            if (
                kind != spaceless
                or (of is not None and word not in of)
                or (j > i and not _joined(text, words[j - 1][1], left, kind))
            ):
                break
            parts.append(word)
            if not spaceless or len(parts) >= MIN_CHARACTERS:
                key = ("" if spaceless else " ").join(parts)
                yield Phrase(key, len(parts), start, right, spaceless)


def _joined(text: str, end: int, start: int, spaceless: bool) -> bool:
    if spaceless:
        return end == start
    return text[end:start] == " " or _JOINS.fullmatch(text, end, start) is not None


def _within(short: str, long: str, spaceless: bool) -> bool:
    """Whether one phrase's words are part of another's, by their keys."""
    return short in long if spaceless else f" {short} " in f" {long} "


def _edges(p: Phrase) -> tuple[str, ...]:
    """A phrase's first and last words: one that starts or ends with "the" renders no term."""
    return () if p.spaceless else (p.key.split(" ")[0], p.key.split(" ")[-1])


# How past translations render one term ---------------------------------------------------------

Row = tuple[str, str, str]  # a unit: id, original, translation

MAX_PAIRS = 5  # shown with the count
CANDIDATES_FROM = 100  # the newest matching units a rendering is looked for in
LOOKED_AT = 1_000  # the newest matching units a rendering is counted in
OTHERS = 2_000  # the newest other units it is compared with
# A phrase is the term's rendering when it is in this many of the units looked at, in this share
# of them, and that share is this many times its share of the other units' translations
MIN_UNITS, MIN_SHARE, TIMES_RARER = 2, 1 / 3, 4
MIN_OTHERS = 4  # with fewer other units, nothing tells the term's words from ones such as "the"
# A longer phrase the best one is part of is preferred, up to the term's own length, when it is
# in nearly as many of the units
NEARLY = 0.8


@dataclass(frozen=True)
class Rendering:
    text: str  # as it is most often written
    count: int  # units that have it
    of: int  # units looked at
    exact: bool  # the units are the term and nothing else, and it is their whole translation


@dataclass
class _Found:
    """A phrase in the matching units' translations."""

    phrase: Phrase
    count: int = 0
    written: Counter[str] = field(default_factory=Counter)


class TermView:
    """What a memory says about a term. `add` is given the units that may have it in their
    original, newest first, a batch at a time; then `compare` the newest others. Only counts are
    kept between batches, so a large memory is never held at once."""

    def __init__(self, term: str) -> None:
        self.term = normalize(term)
        self.count = 0  # units whose original has the term as a word (rules.term_in)
        self._first: list[Row] = []
        self._whole: list[Row] = []  # the first of those whose original is the term alone
        self._alone: Counter[str] = Counter()  # their translations, casefolded
        self._alone_written: dict[str, str] = {}  # as the newest unit writes it
        self._looked_at = 0
        self._found: dict[str, _Found] = {}
        self._others = 0
        self._elsewhere: Counter[str] = Counter()

    def add(self, rows: Iterable[Row]) -> None:
        for row in rows:
            _, source, target = row
            source = normalize(source)
            if not term_in(self.term, source):
                continue
            self.count += 1
            if len(self._first) < MAX_PAIRS:
                self._first.append(row)
            if source.casefold() == self.term.casefold():
                if len(self._whole) < MAX_PAIRS:
                    self._whole.append(row)
                written = normalize(target)
                self._alone[written.casefold()] += 1
                self._alone_written.setdefault(written.casefold(), written)
            if self._looked_at < LOOKED_AT:
                self._look_at(target)

    def _look_at(self, target: str) -> None:
        self._looked_at += 1
        seen: dict[str, Phrase] = {}
        for p in phrases(target):
            seen.setdefault(p.key, p)
        for key, p in seen.items():
            found = self._found.get(key)
            if found is None:
                if self._looked_at > CANDIDATES_FROM:
                    continue
                found = self._found[key] = _Found(p)
            found.count += 1
            found.written[normalize(target[p.start : p.end])] += 1

    def _often(self) -> None:
        enough = max(MIN_UNITS, self._looked_at * MIN_SHARE)
        self._found = {k: f for k, f in self._found.items() if f.count >= enough}

    def compare(self, rows: Iterable[Row]) -> None:
        """The translations of units without the term: what is common in them too, such as
        "the", renders nothing in particular."""
        self._often()
        for _, source, target in rows:
            if self._others == OTHERS:
                return
            if term_in(self.term, normalize(source)):
                continue
            self._others += 1
            self._elsewhere.update({p.key for p in phrases(target)} & self._found.keys())

    @property
    def pairs(self) -> list[Row]:
        """Up to MAX_PAIRS of them: first those that are the term alone, then the newest."""
        whole = {row[0] for row in self._whole}
        return [*self._whole, *(r for r in self._first if r[0] not in whole)][:MAX_PAIRS]

    def rendering(self) -> Rendering | None:
        """The term's most common rendering; None when no one rendering stands out."""
        return self._rendering_alone() if self._alone else self._rendering_within()

    def _rendering_alone(self) -> Rendering | None:
        (key, count), *rest = self._alone.most_common(2)
        if rest and rest[0][1] == count:
            return None
        return Rendering(self._alone_written[key], count, self._alone.total(), exact=True)

    def _share_elsewhere(self, key: str) -> float:
        return self._elsewhere[key] / self._others

    def _stands_out(self, key: str) -> bool:
        share = self._found[key].count / self._looked_at
        return share >= TIMES_RARER * self._share_elsewhere(key)

    def _rendering_within(self) -> Rendering | None:
        if self._others < MIN_OTHERS:
            return None
        self._often()
        found = {
            k: f.count / self._looked_at - self._share_elsewhere(k)
            for k, f in self._found.items()
            if self._stands_out(k) and all(self._stands_out(w) for w in _edges(f.phrase))
        }
        if not found:
            return None
        most = max(found.values())
        best = self._one_of([k for k, score in found.items() if math.isclose(score, most)])
        if best is None:
            return None
        best = self._fuller(best, [k for k, score in found.items() if score >= NEARLY * most])
        chosen = self._found[best]
        written = max(chosen.written.items(), key=lambda w: (w[1], w[0]))[0]
        return Rendering(written, chosen.count, self._looked_at, exact=False)

    @property
    def _length(self) -> int:
        return max(1, len(_WORD.findall(self.term)))

    def _one_of(self, keys: list[str]) -> str | None:
        """Of phrases as common as each other, the one of the term's own length, or the one all
        the others are part of; None when they compete."""
        alike = [self._found[k].phrase for k in keys]
        longest = max(alike, key=lambda p: (p.words, p.key))
        if not longest.spaceless:
            nearest = min(abs(p.words - self._length) for p in alike)
            near = [p for p in alike if abs(p.words - self._length) == nearest]
            if len(near) == 1:
                return near[0].key
            if longest.words > self._length + 1:
                return None
        whole = all(_within(p.key, longest.key, longest.spaceless) for p in alike)
        return longest.key if whole else None

    def _fuller(self, best: str, keys: list[str]) -> str:
        phrase = self._found[best].phrase
        if phrase.spaceless:
            return best
        fuller = [
            p
            for p in (self._found[k].phrase for k in keys)
            if p.words <= self._length and _within(best, p.key, p.spaceless)
        ]
        # `best` itself may be longer than the term
        return max(
            fuller, key=lambda p: (p.words, self._found[p.key].count, p.key), default=phrase
        ).key


# Past translations for the guide step ----------------------------------------------------------

GUIDE_TERMS = 12  # terms one guide call is given pairs for
GUIDE_TERM_PAIRS = 3  # pairs for each
GUIDE_PAIRS = 20  # pairs in all
EXCERPT_TERMS = 6  # for an excerpt of a long file, whose every excerpt is a call
EXCERPT_CHARS = MAX_EXAMPLE_CHARS // 2
_KEPT = 8  # the newest units kept for a phrase; the shortest of them are given
COMMON = 0.2  # a phrase in this share of a memory's units is an everyday word, not a term,
COMMON_FROM = 20  # unless the memory has fewer units than this


@dataclass(frozen=True)
class GuideExample:
    id: str
    source: str
    target: str
    terms: tuple[str, ...]  # the phrases of the text it shows a rendering of, as written there

    def prompt_dump(self) -> dict[str, Any]:
        return {"source": self.source, "translation": self.target, "terms": list(self.terms)}


@dataclass(frozen=True)
class GuideMemory:
    """The past translations that share a phrase with a document, looked up once for its guide.
    Of the rest of the memory nothing is kept."""

    units: int  # originals the memory has
    found: dict[str, tuple[int, list[Row]]]  # phrase key: units that have it, the newest _KEPT

    @classmethod
    def build(cls, rows: Iterable[Row], texts: Iterable[str]) -> "GuideMemory":
        """`rows`: the memory's units, newest first; of one original only the newest counts.
        `texts`: the document's."""
        wanted: set[str] = set()
        words: set[str] = set()
        for text in texts:
            wanted.update(p.key for p in phrases(text))
            words |= words_of(text)
        seen: set[str] = set()
        counts: Counter[str] = Counter()
        newest: dict[str, list[Row]] = {}
        for row in rows:
            source = normalize(row[1])
            if source in seen:
                continue
            seen.add(source)
            for key in {p.key for p in phrases(row[1], words)} & wanted:
                counts[key] += 1
                kept = newest.setdefault(key, [])
                if len(kept) < _KEPT:
                    kept.append(row)
        return cls(units=len(seen), found={k: (counts[k], kept) for k, kept in newest.items()})

    def examples(
        self,
        text: str,
        known: Sequence[str] = (),
        *,
        terms: int = GUIDE_TERMS,
        chars: int = MAX_EXAMPLE_CHARS,
        fits: Callable[[list[GuideExample]], bool] = lambda _: True,
    ) -> list[GuideExample]:
        """The pairs for a guide of `text`: for each of up to `terms` terms, its shortest recent
        ones, a pair for every term before a second for any, at most GUIDE_PAIRS and `chars` of
        text and while they fit. `known`: an earlier guide's terms and names, which come first."""
        chosen = self._terms(text, known, terms)
        given: dict[str, tuple[Row, list[str]]] = {}
        size = 0
        for turn in range(GUIDE_TERM_PAIRS):
            for written, rows in chosen:
                if turn >= len(rows):
                    continue
                row = rows[turn]
                if row[0] in given:
                    given[row[0]][1].append(written)
                    if fits(_as_examples(given)):
                        continue
                    given[row[0]][1].pop()
                    continue
                more = len(row[1]) + len(row[2])
                if len(given) == GUIDE_PAIRS or size + more > chars:
                    continue
                given[row[0]] = (row, [written])
                if not fits(_as_examples(given)):
                    del given[row[0]]
                    continue
                size += more
        return _as_examples(given)

    def _terms(self, text: str, known: Sequence[str], most: int) -> list[tuple[str, list[Row]]]:
        counts: Counter[str] = Counter()
        first: dict[str, Phrase] = {}
        for p in phrases(text):
            if p.key in self.found:
                counts[p.key] += 1
                first.setdefault(p.key, p)
        earlier = {k for k in (_whole_key(w) for w in known) if k in first}

        def score(key: str) -> tuple[bool, float, str]:
            often = 1 + math.log(counts[key])
            rare = math.log(1 + self.units / self.found[key][0])
            return key in earlier, often * rare * math.sqrt(first[key].words), key

        chosen: list[Phrase] = []
        for key in sorted(first, key=score, reverse=True):
            p = first[key]
            if key not in earlier and (
                self._everyday(text[p.start : p.end], p)
                or any(
                    _within(key, c.key, c.spaceless) and counts[key] <= counts[c.key]
                    for c in chosen
                )
            ):
                continue
            chosen.append(p)
            if len(chosen) == most:
                break
        return [
            (
                text[p.start : p.end],
                sorted(self.found[p.key][1], key=lambda r: len(r[1]) + len(r[2])),
            )
            for p in chosen
        ]

    def _everyday(self, written: str, p: Phrase) -> bool:
        """Whether a phrase is too common or too short to be a term: "Of", but not "EU"."""
        if self.units >= COMMON_FROM and self.found[p.key][0] > COMMON * self.units:
            return True
        return not p.spaceless and p.words == 1 and _too_short(written)


def _too_short(word: str) -> bool:
    if word.isdigit():
        return True
    if word.lower() == word.upper():  # a script without capitals, whose words can be shorter
        return len(word) < 2
    return len(word) < 4 and not (len(word) > 1 and word.isupper())


def _whole_key(text: str) -> str | None:
    """The key of a term that is one phrase; None when it is longer, or no words at all."""
    words = len(_WORD.findall(text))
    return next((p.key for p in phrases(text) if p.words == words), None)


def _as_examples(given: dict[str, tuple[Row, list[str]]]) -> list[GuideExample]:
    return [
        GuideExample(i, source, target, tuple(written))
        for (i, source, target), written in given.values()
    ]
