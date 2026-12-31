"""The subtitle download (CGL-131): an SRT or WebVTT file with each cue's translation in place of
its text. Every other character of the file stays as it was: the cue numbers, times and cue
settings, a WebVTT file's heading and its NOTE, STYLE and REGION blocks, blank lines, line
breaks and a byte order mark.

A cue's text is the translation of its passages. A passage over sentences of several cues (a
sentence that runs on from one subtitle to the next) is shared out between them by the length
of their original text, at spaces where it has them, or anywhere but inside a letter or a Latin
word in one written mostly without spaces, such as Chinese (a translation with too few places to
cut for every cue leaves the last of them empty; no text is lost or repeated). Line breaks: the
passages of a cue are joined with a line break where its original lines broke between them;
where a cue of several lines comes back as one line, it is broken again at the spaces closest
to where its original lines broke. Bold, italic and underlined words come back as `<b>`, `<i>`
and `<u>` where the passage kept them (CGL-108), and tags kept as written stay as they are. A
cue none of whose text was translated keeps its original text.

The file is written as the original was (CGL-138): UTF-8, or an SRT file's UTF-16 with its byte
order mark or Windows-1252. A translation with letters Windows-1252 has no place for (Russian,
Greek, Chinese) is written as UTF-8 instead, with its byte order mark so players know it, and
the run says so in a document notice (`subtitle_notices`).

A recording a speech model heard as cues (CGL-198) has no subtitle file to write into: its SRT or
WebVTT download is written new, one numbered cue per block with the times it was heard, and
each cue's translation in place of what was heard, as UTF-8."""

import codecs
import hashlib
import itertools
import re
import unicodedata
from bisect import bisect_left
from collections.abc import Sequence

from coglossa.export.office import ExportError, blocks_in_order, mismatch
from coglossa.ingest.audio import is_audio_format, srt_ms, srt_time
from coglossa.ingest.base import IngestError
from coglossa.ingest.subtitles import (
    A_FILE,
    SRT,
    UTF8,
    VTT,
    WINDOWS_1252,
    Cue,
    Encoding,
    decode,
    is_timed,
    read_cues,
)
from coglossa.schema import (
    Block,
    Flag,
    FlagCode,
    InlineMark,
    MarkKind,
    Report,
    Segment,
    Span,
    kept_formatting,
)
from coglossa.segment.markup import (
    MarkKey,
    char_keys,
    clip_marks,
    marks_from_keys,
    shift_marks,
    strip_marked,
)
from coglossa.text import clean_text

_TAGS = ((MarkKind.BOLD, "b"), (MarkKind.ITALIC, "i"), (MarkKind.UNDERLINE, "u"))
_VTT_ESCAPES = {"&": "&amp;", "<": "&lt;", ">": "&gt;"}

Marked = tuple[str, list[InlineMark]]


def _spaceless(c: str) -> bool:
    """A character of a script written without spaces between words: Thai, Lao, Myanmar,
    Khmer, Chinese, Japanese."""
    return (
        "\u0e00" <= c <= "\u0eff"
        or "\u1000" <= c <= "\u109f"
        or "\u1780" <= c <= "\u17ff"
        or ("\u2e80" <= c <= "\u9fff")
    )


_LEADING_VOWELS = set("เแโใไເແໂໃໄ")  # Thai, Lao


def _may_cut(text: str, at: int) -> bool:
    """Whether `text` can be cut before its character `at` without parting a letter from its
    vowel or tone marks (Thai, Lao, Myanmar, Khmer) or a vowel written before its consonant."""
    c = text[at]
    return not (
        unicodedata.category(c).startswith("M") or c in "‌‍" or text[at - 1] in _LEADING_VOWELS
    )


def _in_word(c: str) -> bool:
    """A letter, digit or mark of a script written with spaces (a Latin name, a number)."""
    return (c.isalnum() or unicodedata.category(c).startswith("M")) and not _spaceless(c)


def _in_word_at(text: str, at: int) -> bool:
    """Whether cutting `text` before its character `at` would part a word of another script."""
    return _in_word(text[at - 1]) and _in_word(text[at])


def _mostly_spaceless(text: str) -> bool:
    """Whether `text` is written mostly in a script without spaces: more of its characters are
    in one than it has words in other scripts, so "我们 iPhone 15 的发布会" (six against two)
    is, and an English sentence holding a Chinese name is not (CGL-137)."""
    spaceless = sum(_spaceless(c) for c in text)
    words = sum(1 for i, c in enumerate(text) if _in_word(c) and not (i and _in_word(text[i - 1])))
    return spaceless > words


def _closest(places: Sequence[int], lo: int, ideal: int, *, later: bool) -> int:
    """The place in the sorted `places[lo:]` closest to `ideal`; on a tie the later one when
    `later`, else the earlier. `places[lo:]` is not empty."""
    p = bisect_left(places, ideal, lo)
    if p == len(places):
        return places[p - 1]
    if p == lo:
        return places[p]
    left, right = places[p - 1], places[p]
    if ideal - left < right - ideal or (ideal - left == right - ideal and not later):
        return left
    return right


def split_marked(text: str, marks: Sequence[InlineMark], weights: Sequence[int]) -> list[Marked]:
    """`text` cut into len(weights) parts about as long, in proportion, as `weights`: at the
    space closest to each cut, or, in a text written mostly in a script without spaces
    (Chinese, Japanese, Thai), at any character but inside a word of another script, such as
    a Latin name or a number (CGL-137). The parts are trimmed, with their marks; a part is
    empty when the text has nowhere left to cut."""
    total = sum(weights) or 1
    spaces = [i for i, c in enumerate(text) if c.isspace()]
    # where a text written mostly without spaces may be cut: not inside a letter, nor inside
    # a word of another script; its ends always may
    cuttable = (
        [0, *(i for i in range(1, len(text)) if _may_cut(text, i) and not _in_word_at(text, i))]
        + [len(text)]
        if _mostly_spaceless(text) or (not spaces and any(_spaceless(c) for c in text))
        else None
    )
    cuts: list[tuple[int, int]] = []  # each part's (start, end)
    start, done = 0, 0
    # both lists are sorted, so each cut looks only at the two places either side of its
    # ideal, found by bisection: no scan of the whole text per cut (CGL-143)
    for weight in weights[:-1]:
        done += weight
        ideal = round(len(text) * done / total)
        if cuttable is not None:
            # the closest place to the ideal cut, the later one on a tie
            at = _closest(cuttable, bisect_left(cuttable, start), ideal, later=True)
            cuts.append((start, at))
            start = at
            continue
        lo = bisect_left(spaces, start)
        at = _closest(spaces, lo, ideal, later=False) if lo < len(spaces) else len(text)
        cuts.append((start, at))
        start = min(at + 1, len(text))
    cuts.append((start, len(text)))
    # clip_marks already counts each part's marks from its start (CGL-136: they were shifted
    # twice, so the formatting of every part after the first slipped or was lost)
    return [strip_marked(text[a:b], clip_marks(marks, a, b)) for a, b in cuts]


def cue_texts(report: Report) -> dict[str, Marked]:
    """The translation of each block with a translated passage over any of its text."""
    return _cue_texts(report.blocks, report.segments, report.spans)


def _cue_texts(
    blocks: Sequence[Block], segments: Sequence[Segment], spans: Sequence[Span]
) -> dict[str, Marked]:
    by_block = {b.id: b for b in blocks}
    position = {s.id: k for k, s in enumerate(segments)}
    # each block's parts: (its first and last segment the part translates, text, marks, and
    # whether the text is a translation rather than the source text kept in its place)
    parts: dict[str, list[tuple[Segment, Segment, str, list[InlineMark], bool]]] = {}
    for span in spans:
        covered = segments[position[span.start] : position[span.end] + 1]
        groups = [list(g) for _, g in itertools.groupby(covered, key=lambda s: s.block_id)]
        translated = bool(clean_text(span.text).strip())
        weights = [sum(len(s.text) for s in g) for g in groups]
        if not translated and span.corrected_source is not None:
            # CGL-286: the original a person corrected, never the misheard one
            shares = split_marked(clean_text(span.corrected_source), [], weights)
            translated = True
        elif not translated:
            # CGL-136: a passage translated to nothing keeps its source text, formatting and all
            shares = [_source(by_block[g[0].block_id], g[0].start, g[-1].end) for g in groups]
        else:
            formatting = kept_formatting(span)
            marks = formatting.marks if formatting is not None else []
            if len(groups) == 1:
                shares = [strip_marked(span.text, marks)]
            else:
                shares = split_marked(span.text, marks, weights)
        for group, (text, own) in zip(groups, shares, strict=True):
            part = (group[0], group[-1], text, own, translated)
            parts.setdefault(group[0].block_id, []).append(part)
    out: dict[str, Marked] = {}
    for block_id, own_parts in parts.items():
        if not any(p[4] for p in own_parts):
            continue  # nothing of it was translated: it keeps its text as written
        source = by_block[block_id].text
        text, marks = "", []
        after = 0  # where the source text the last part translates ends
        for first, last, part, part_marks, _ in own_parts:
            if part:
                if text:
                    text += "\n" if "\n" in source[after : first.start] else " "
                marks += shift_marks(part_marks, len(text))
                text += part
            after = last.end
        out[block_id] = (text, marks)
    return out


def downloaded_cues(
    blocks: Sequence[Block], segments: Sequence[Segment], spans: Sequence[Span]
) -> dict[str, Marked]:
    """Each translated cue's text and formatting as the subtitle download writes it, line breaks
    and all, by block id (CGL-148 measures them)."""
    by_block = {b.id: b for b in blocks}
    out: dict[str, Marked] = {}
    for block_id, got in _cue_texts(blocks, segments, spans).items():
        block = by_block[block_id]
        text, marks = _tidy(*got)
        # tidied again: a break at one of two spaces in a row would leave a space at a line's
        # end, and breaks at both a blank line, which would end the cue
        out[block_id] = _tidy(_rebreak(text, block.text, block.provenance.literals), marks)
    return out


def _source(block: Block, start: int, end: int) -> Marked:
    """The block's own text from `start` to `end`, trimmed, with its formatting."""
    return strip_marked(block.text[start:end], clip_marks(block.provenance.marks, start, end))


def _tidy(text: str, marks: list[InlineMark]) -> Marked:
    """One cue's text as a subtitle file can hold it: no blank lines, which would end the cue,
    no "-->", which would start one ("->" in its place), and no spaces at the ends of its
    lines. A carriage return is a line break: a file reader takes it for one. Characters no
    file can hold are removed with their place in the formatting, so it stays on its words
    (CGL-136); a vertical tab or form feed is a line break."""
    keys = char_keys(len(text), marks)
    cleaned = [(d, k) for c, k in zip(text, keys, strict=True) for d in clean_text(c)]
    chars: list[tuple[str, frozenset[MarkKey]]] = []
    for i, (c, k) in enumerate(cleaned):
        if c == "\r":
            if i + 1 < len(cleaned) and cleaned[i + 1][0] == "\n":
                continue
            c = "\n"
        if c == ">":
            while len(chars) >= 2 and chars[-1][0] == "-" and chars[-2][0] == "-":
                chars.pop()  # "-->", "--->" and longer arrows become "->"
        chars.append((c, k))
    lines: list[list[tuple[str, frozenset[MarkKey]]]] = [[]]
    for c, k in chars:
        if c == "\n":
            lines.append([])
        else:
            lines[-1].append((c, k))
    kept: list[tuple[str, frozenset[MarkKey]]] = []
    for line in lines:
        while line and line[0][0].isspace():
            line.pop(0)
        while line and line[-1][0].isspace():
            line.pop()
        if line:
            if kept:
                kept.append(("\n", frozenset()))
            kept += line
    out = "".join(c for c, _ in kept)
    return out, marks_from_keys(out, [k for _, k in kept])


def _rebreak(text: str, source: str, literals: Sequence[str]) -> str:
    """`text`, written on one line, broken at the spaces closest to where the lines of its
    `source` break, never inside a tag kept as written; unchanged when it already has line
    breaks or has too few spaces."""
    if "\n" in text or "\n" not in source:
        return text
    breaks = [i for i, c in enumerate(source) if c == "\n"]
    tag = _protected(text, literals)
    spaces = [i for i, c in enumerate(text) if c == " " and not tag[i]]
    if len(spaces) < len(breaks):
        return text
    chars = list(text)
    # each break takes the free space closest to its ideal place, the earlier one on a tie;
    # a used space is skipped by two path-halving pointer tables, the next free space at or
    # after an index and the one at or before it, so no break scans the whole text (CGL-143)
    after = list(range(len(spaces) + 1))  # after[k]: a free index >= k, or len(spaces)
    before = list(range(len(spaces) + 1))  # before[k + 1]: a free index <= k, or -1 (as 0)

    def _next(k: int) -> int:
        while after[k] != k:
            after[k] = after[after[k]]
            k = after[k]
        return k

    def _prev(k: int) -> int:  # in before's shifted indices
        while before[k] != k:
            before[k] = before[before[k]]
            k = before[k]
        return k

    for b in breaks:
        ideal = round(len(text) * b / len(source))
        p = bisect_left(spaces, ideal)
        right, left = _next(p), _prev(p) - 1
        if right == len(spaces) or (left >= 0 and ideal - spaces[left] <= spaces[right] - ideal):
            k = left
        else:
            k = right
        chars[spaces[k]] = "\n"
        after[k], before[k + 1] = k + 1, k
    return "".join(chars)


def _protected(text: str, literals: Sequence[str]) -> list[bool]:
    """Which characters of `text` are tags kept as written."""
    out = [False] * len(text)
    for literal in sorted(set(literals), key=len, reverse=True):
        for m in re.finditer(re.escape(literal), text):
            out[m.start() : m.end()] = [True] * (m.end() - m.start())
    return out


def shown_lines(text: str, literals: Sequence[str]) -> list[str]:
    """The lines of a cue's text as a viewer sees them (CGL-148): without the tags kept as
    written (a voice `<v Name>`, a class, a karaoke time, `{\\an8}`), each trimmed, and only
    those with something left to read."""
    tag = _protected(text, literals)
    shown = "".join(c for c, t in zip(text, tag, strict=True) if not t)
    return [line.strip() for line in shown.split("\n") if line.strip()]


def render(text: str, marks: list[InlineMark], cue: Cue, fmt: str) -> str:
    """A cue's translated text as the file writes it: its formatting as tags, its line breaks
    the cue's own, and, in a WebVTT file, &, < and > written as character references outside
    the tags kept as written."""
    keys = char_keys(len(text), marks)
    kept = _protected(text, cue.literals) if fmt == VTT else [True] * len(text)
    out: list[str] = []
    i = 0
    while i < len(text):
        j = i + 1
        while j < len(text) and keys[j] == keys[i]:
            j += 1
        kinds = {kind for kind, _ in keys[i]}
        tags = [tag for kind, tag in _TAGS if kind in kinds]
        body = "".join(c if kept[k] else _VTT_ESCAPES.get(c, c) for k, c in enumerate(text[i:j], i))
        out += [f"<{t}>" for t in tags] + [body] + [f"</{t}>" for t in reversed(tags)]
        i = j
    return "".join(out).replace("\n", cue.newline)


def subtitle_notices(
    fmt: str, blocks: Sequence[Block], segments: Sequence[Segment], spans: Sequence[Span]
) -> list[Flag]:
    """The document notices of a subtitle run about its download: the cues it leaves empty
    (CGL-136), and a download written as UTF-8 because the original's Windows-1252 can't hold
    the translation (CGL-138). None for a run of another format."""
    if not is_timed(fmt):
        return []
    return [
        *empty_cue_notices(fmt, blocks, segments, spans),
        *_utf8_notices(blocks, segments, spans),
    ]


def _utf8_notices(
    blocks: Sequence[Block], segments: Sequence[Segment], spans: Sequence[Span]
) -> list[Flag]:
    if not any(b.provenance.encoding == WINDOWS_1252 for b in blocks):
        return []
    texts = _cue_texts(blocks, segments, spans)
    for b in sorted(blocks, key=lambda b: b.provenance.index):
        if b.id in texts and not _holds(_tidy(*texts[b.id])[0], WINDOWS_1252):
            return [
                Flag(
                    code=FlagCode.SUBTITLES_AS_UTF8,
                    explanation=(
                        f"Some letters of the translation, first in {b.provenance.locator}, "
                        "can't be written in Windows-1252, the older text format the original "
                        "subtitle file was saved in, so the downloaded subtitle file is saved as "
                        "UTF-8, which holds every language. Most video players read it; if yours "
                        "shows odd characters, choose UTF-8 in its subtitle settings."
                    ),
                )
            ]
    return []


def _holds(text: str, codec: str) -> bool:
    try:
        text.encode(codec)
    except UnicodeEncodeError:
        return False
    return True


def empty_cue_notices(
    fmt: str, blocks: Sequence[Block], segments: Sequence[Segment], spans: Sequence[Span]
) -> list[Flag]:
    """A document notice naming the cues with text that the subtitle download leaves empty
    (CGL-136): a sentence shared by several cues whose translation was too short for all of
    them. None for a run of another format, or when every cue has text."""
    if not is_timed(fmt):
        return []
    texts = _cue_texts(blocks, segments, spans)
    empty = [
        str(b.provenance.locator)
        for b in sorted(blocks, key=lambda b: b.provenance.index)
        if b.id in texts and not _tidy(*texts[b.id])[0]
    ]
    if not empty:
        return []
    named = empty[0] if len(empty) == 1 else ", ".join(empty[:-1]) + " and " + empty[-1]
    has, which = ("has", "it shares") if len(empty) == 1 else ("have", "each shares")
    return [
        Flag(
            code=FlagCode.EMPTY_CUES,
            explanation=(
                f"In the downloaded subtitle file, {named} {has} no text: {which} a sentence "
                "with the cues next to it, and the translation was too short to share out "
                "between them."
            ),
        )
    ]


def translated_subtitles(report: Report, original: bytes, fmt: str) -> bytes:
    """The SRT (`fmt` "srt") or WebVTT ("vtt") file the run translated, with the translation
    of each cue in place of its text. A recording heard as cues (CGL-198) downloads as either,
    written new from its cues: `original` is not needed for it."""
    name = report.document.source_path.replace("\\", "/").rsplit("/", 1)[-1]
    blocks: list[Block] = blocks_in_order(report)
    if is_audio_format(report.document.format):
        decoded, encoding = heard_subtitles(blocks, fmt), Encoding()
        cues = read_cues(decoded, name, fmt)
        if len(cues) != len(blocks):  # pragma: no cover - the blocks were made to be cues
            raise mismatch(report, "subtitle")
    else:
        if report.document.format != fmt:
            raise ExportError(f"only a translation of {A_FILE[fmt]} can be downloaded as one")
        if hashlib.sha256(original).hexdigest() != report.document.sha256:
            raise ExportError(f"the stored copy of {name} is not the file that was translated")
        try:
            decoded, encoding = decode(original, name, fmt)
            cues = read_cues(decoded, name, fmt)
        except IngestError as e:  # pragma: no cover - the file the run read
            raise ExportError(f"{name} could not be read again ({e})") from e
        if [c.locator for c in cues] != [b.provenance.locator for b in blocks]:
            raise mismatch(report, "subtitle")
    texts = downloaded_cues(report.blocks, report.segments, report.spans)
    out: list[str] = []
    pos = 0
    for cue, block in zip(cues, blocks, strict=True):
        got = texts.get(block.id)
        if got is None:
            continue  # nothing of it was translated: it keeps its text
        out += [decoded[pos : cue.start], render(*got, cue, fmt)]
        pos = cue.end
    out.append(decoded[pos:])
    text = "".join(out)
    if encoding.codec == WINDOWS_1252 and not _holds(text, WINDOWS_1252):
        encoding = Encoding(UTF8, codecs.BOM_UTF8)  # CGL-138: the run's notice says so
    return encoding.encode(text)


_CUE_START = re.compile(r" at (\d+:\d\d:\d\d,\d{3})$")


def heard_subtitles(blocks: Sequence[Block], fmt: str) -> str:
    """CGL-198: the subtitle file of a recording's cues as they were heard, in SRT or WebVTT:
    each block's start from its locator ("cue 3 at 00:01:02,500"), its end that plus its
    duration (a cue heard with no length gets one millisecond). The translation is written into
    it as into an uploaded subtitle file's."""
    out = ["WEBVTT\n\n"] if fmt == VTT else []
    for n, block in enumerate(blocks, 1):
        found = _CUE_START.search(block.provenance.locator or "")
        start = found.group(1) if found else "00:00:00,000"
        end = srt_time(srt_ms(start) + (block.provenance.duration_ms or 1))
        text = block.text if fmt == SRT else "".join(_VTT_ESCAPES.get(c, c) for c in block.text)
        times = f"{start} --> {end}"
        if fmt == VTT:
            out.append(f"{times.replace(',', '.')}\n{text}\n\n")
        else:
            out.append(f"{n}\n{times}\n{text}\n\n")
    return "".join(out)
