"""Subtitles too long to read (CGL-148). A translation usually runs longer than its original, and a
subtitle file keeps its times, so a translated cue can hold more than fits on a line, more lines
than fit on the screen, or more than a viewer can read while it is shown. After the sweep, each
cue of an SRT or WebVTT run is measured as the subtitle download writes it, and every passage
whose translation is in a cue over a limit is flagged, with what was measured and what is
allowed; a reviewer's change of a passage brings the flags up to date (store/subtitles.py). An
exact text rule: no model call, and the scores never change. The limits are the config file's
`subtitles` section (a run keeps those of its config snapshot); a limit set to false is not
checked.

What counts (the operator guide says the same): every character a viewer sees, spaces and
punctuation included. Tags never count: bold, italic and underline, a voice (`<v Name>`), a class,
a karaoke time or an SRT position (`{\\an8}`); nor do line breaks, the cue's number, times and cue
settings, marks written above or below a letter (Unicode Mn and Me: an accent typed apart, a Thai
tone mark, a Hindi vowel sign below its letter) or invisible characters (Cf); a vowel sign written
beside its letter (Mc) takes room and counts. A wide character (Chinese, Japanese, Korean:
Unicode East Asian Width W or F) counts as `subtitles.wide_char_width` characters. Characters per
line are the longest line's; lines are those with something to read; characters per second are
all of them over the seconds from the cue's start time to its end time (cues read before CGL-148
noted no times: they are checked for lines and their length only).

A cue whose original was already over a limit is flagged for that limit only when the
translation is further over it."""

import math
import unicodedata
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from coglossa.config import SubtitlesConfig
from coglossa.export.subtitles import downloaded_cues, shown_lines
from coglossa.ingest.subtitles import SRT, VTT
from coglossa.schema import Block, Flag, FlagCode, Segment, Span
from coglossa.text import clean_text

# each measure and the setting that limits it
_LIMITS = (
    ("chars_per_line", "max_chars_per_line"),
    ("lines", "max_lines"),
    ("chars_per_second", "max_chars_per_second"),
)
_UNSEEN = ("Mn", "Me", "Cf")  # marks written over a letter, and invisible characters


@dataclass(frozen=True)
class Size:
    chars_per_line: float
    lines: int
    chars_per_second: float | None  # None: the cue's times are not known


def width(text: str, wide: float) -> float:
    """How many characters `text` counts as: a wide character as `wide`, unseen ones as none."""
    total = 0.0
    for c in text:
        if unicodedata.category(c) in _UNSEEN:
            continue
        total += wide if unicodedata.east_asian_width(c) in ("W", "F") else 1
    return total


def measure(lines: Sequence[str], duration_ms: int | None, wide: float) -> Size:
    widths = [width(line, wide) for line in lines]
    cps = sum(widths) * 1000 / duration_ms if duration_ms else None
    return Size(max(widths, default=0), len(widths), cps)


def _number(value: float, above: float | None = None) -> float | int:
    """`value` to one decimal, as a whole number when it is one; never rounded down to `above`,
    the limit it is over (20.04 a second over 20 reads 20.1, not 20)."""
    shown = round(value, 1)
    if above is not None and shown <= above:
        shown = math.ceil(value * 10) / 10
    return int(shown) if shown == int(shown) else shown


def _over(limits: SubtitlesConfig, got: Size, original: Size) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for key, setting in _LIMITS:
        allowed = getattr(limits, setting)
        measured, before = getattr(got, key), getattr(original, key)
        if allowed is None or measured is None or measured <= allowed:
            continue
        if before > allowed and measured <= before:
            continue  # the original was over it already, and the translation is no worse
        out.append(
            {
                "limit": key,
                "measured": _number(measured, allowed),
                "allowed": _number(allowed),
                "original": _number(before),
            }
        )
    return out


def _part(over: dict[str, Any]) -> str:
    measured, allowed = over["measured"], over["allowed"]
    text = {
        "chars_per_line": f"a line of {measured} characters ({allowed} at most)",
        "lines": f"{measured} lines ({allowed} at most)",
        "chars_per_second": f"{measured} characters a second to read ({allowed} at most)",
    }[over["limit"]]
    original = over["original"]
    if original > allowed:
        text += f", up from {original} in the original"
    return text


def _sentence(cue: dict[str, Any]) -> str:
    parts = [_part(o) for o in cue["over"]]
    listed = parts[0] if len(parts) == 1 else ", ".join(parts[:-1]) + " and " + parts[-1]
    return f"In {cue['cue']} the translation has {listed}."


def long_cue_flags(
    fmt: str,
    blocks: Sequence[Block],
    segments: Sequence[Segment],
    spans: Sequence[Span],
    limits: SubtitlesConfig,
) -> dict[str, Flag]:
    """A flag, by span id, for every passage whose translation is in a cue over a limit. None for
    a run of another format."""
    if fmt not in (SRT, VTT):
        return {}
    texts = downloaded_cues(blocks, segments, spans)
    wide = limits.wide_char_width
    cues: dict[str, dict[str, Any]] = {}
    for block in sorted(blocks, key=lambda b: b.provenance.index):
        if block.id not in texts:
            continue
        literals, duration = block.provenance.literals, block.provenance.duration_ms
        got = measure(shown_lines(texts[block.id][0], literals), duration, wide)
        original = measure(shown_lines(block.text, literals), duration, wide)
        over = _over(limits, got, original)
        if over:
            cues[block.id] = {"cue": block.provenance.locator, "over": over}
    if not cues:
        return {}
    position = {s.id: k for k, s in enumerate(segments)}
    found: dict[str, Flag] = {}
    for span in spans:
        if span.kept is not None or not clean_text(span.text).strip():
            continue  # left as written, or empty: the cue shows the original there
        covered = segments[position[span.start] : position[span.end] + 1]
        mine = [cues[b] for b in dict.fromkeys(s.block_id for s in covered) if b in cues]
        if mine:
            found[span.id] = Flag(
                code=FlagCode.SUBTITLE_TOO_LONG,
                explanation=" ".join(_sentence(c) for c in mine),
                evidence={"cues": mine},
            )
    return found


def flag_long_cues(
    fmt: str,
    blocks: Sequence[Block],
    segments: Sequence[Segment],
    spans: list[Span],
    limits: SubtitlesConfig,
) -> list[Span]:
    """`spans` with a flag on each passage whose translation is in a subtitle too long to read."""
    found = long_cue_flags(fmt, blocks, segments, spans, limits)
    return [
        span.model_copy(update={"flags": [*span.flags, found[span.id]]})
        if span.id in found
        else span
        for span in spans
    ]
