"""Repeated originals (CGL-113). Chunks are translated in parallel by several models, so a heading,
table label, warning or form field that comes back several times can be translated differently
each time; the guide keeps names and terms consistent, not whole sentences. After the sweep,
passages whose original is the same are grouped, and where their translations differ each one is
flagged with the other versions and where they are. Spacing and final punctuation are ignored on
both sides. An exact text rule: no model call, and the scores never change. Passages left as
written, empty ones and originals without a letter (numbers, list markers) are skipped.

The pipeline compares one file's passages; the worker compares a set's finished files
(store/repeats.py)."""

import unicodedata
from collections.abc import Hashable, Sequence
from dataclasses import dataclass
from typing import Any

from coglossa.schema import Flag, FlagCode, Segment, Span
from coglossa.stages.sweep import span_sources

# Sentence-final and clause-final marks of the scripts the engine reads; a trailing run of them
# (with spacing) is not part of the comparison.
FINAL_PUNCTUATION = ".,:;!?…‥。、，．：；！？؟،؛۔।॥"
MAX_PLACES = 5  # places listed per other version; `count` says how many there are
MAX_VERSIONS = 5  # other versions listed per flag; `more_versions` counts the rest (CGL-153)
_QUOTE_MAX = 80


@dataclass(frozen=True)
class Passage:
    key: Hashable  # what the flag is returned under
    source: str
    text: str
    place: dict[str, Any]  # where it is, as the evidence names it: {"number": n, ...}
    origin: Hashable = None  # which file; places in another file name it
    file: str | None = None  # the file's name


def _split(text: str) -> tuple[str, str, str]:
    """Leading spacing, body, and the trailing run of spacing and final punctuation."""
    start, end = 0, len(text)
    while start < end and text[start].isspace():
        start += 1
    while end > start and (text[end - 1] in FINAL_PUNCTUATION or text[end - 1].isspace()):
        end -= 1
    return text[:start], text[start:end], text[end:]


def normalise(text: str) -> str:
    """The text as the check compares it: spacing collapsed, final punctuation dropped."""
    return _split(" ".join(unicodedata.normalize("NFC", text).split()))[1]


def same_ending_as(chosen: str, old: str) -> str:
    """`chosen` with the leading spacing and the final punctuation of `old`, the passage it
    replaces: those are not part of the comparison, so each passage keeps its own."""
    lead, _, end = _split(old)
    return lead + _split(chosen)[1] + end


def compared(p: Passage) -> bool:
    """Whether the check looks at the passage: it has a translation, and its original a letter."""
    return bool(normalise(p.text)) and any(ch.isalpha() for ch in p.source)


def repeat_flags(passages: Sequence[Passage]) -> dict[Hashable, Flag]:
    """A flag for every passage whose original another passage shares with a different
    translation."""
    groups: dict[str, list[Passage]] = {}
    for p in passages:
        if compared(p):
            groups.setdefault(normalise(p.source), []).append(p)
    found: dict[Hashable, Flag] = {}
    for group in groups.values():
        versions: dict[str, list[Passage]] = {}
        for p in group:
            versions.setdefault(normalise(p.text), []).append(p)
        if len(versions) < 2:
            continue
        for p in group:
            mine = normalise(p.text)
            others = [places for text, places in versions.items() if text != mine]
            found[p.key] = _flag(p, others)
    return found


def _where(here: Passage, there: Passage) -> dict[str, Any]:
    place = dict(there.place)
    if there.origin != here.origin and there.file is not None:
        place["file"] = there.file
    return place


def _named(place: dict[str, Any]) -> str:
    named = f"passage {place['number']}"
    return f"{named} of {place['file']}" if "file" in place else named


def _quoted(text: str) -> str:
    text = " ".join(text.split())
    return text if len(text) <= _QUOTE_MAX else text[: _QUOTE_MAX - 1].rstrip() + "…"


def _flag(here: Passage, others: list[list[Passage]]) -> Flag:
    evidence: list[dict[str, Any]] = []
    parts: list[str] = []
    for version in others[:MAX_VERSIONS]:
        places = [_where(here, p) for p in version[:MAX_PLACES]]
        evidence.append({"text": version[0].text, "count": len(version), "places": places})
        named = ", ".join(_named(place) for place in places)
        if len(version) > len(places):
            named += f" and {len(version) - len(places)} more"
        parts.append(f"“{_quoted(version[0].text)}” ({named})")
    found: dict[str, Any] = {"source": here.source, "others": evidence}
    more = len(others) - len(evidence)
    if more:
        found["more_versions"] = more
        parts.append(f"and {more} other version{'' if more == 1 else 's'}")
    return Flag(
        code=FlagCode.INCONSISTENT_REPEAT,
        explanation="The same original is translated differently elsewhere: "
        + "; ".join(parts)
        + ".",
        evidence=found,
    )


def flag_repeats(spans: list[Span], segments: list[Segment]) -> list[Span]:
    """`spans` with a flag on each passage translated differently elsewhere in the file."""
    passages = [
        Passage(key=i, source=source, text=span.text, place={"number": i + 1, "span_id": span.id})
        for i, (span, source) in enumerate(zip(spans, span_sources(spans, segments), strict=True))
        if span.kept is None
    ]
    found = repeat_flags(passages)
    return [
        span.model_copy(update={"flags": [*span.flags, found[i]]}) if i in found else span
        for i, span in enumerate(spans)
    ]
