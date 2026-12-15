"""Subtitle files: SubRip (.srt) and WebVTT (.vtt) (CGL-131).

Every cue with text is one block, its lines joined with line breaks, so a sentence over two
lines of a cue is read as one sentence. The cue's number, its times and cue settings, a WebVTT
file's heading, and its NOTE, STYLE and REGION blocks are never part of a block: the subtitle
download (`coglossa.export.subtitles`) writes each cue's translation in place of its text and
leaves every other character of the file as it was.

Inside a cue, `<b>`, `<i>` and `<u>` are the block's marks, as bold, italic and underlined
words are for Word files (CGL-108). Other tags (a WebVTT voice `<v Name>`, a class `<c.name>`, a
language `<lang en>`, ruby or a karaoke time `<00:00:01.000>`, an SRT `<font>` or a `{\\an8}`
position) are kept as written: tags that open the cue or close it, around all of its text,
stay outside the block; tags inside its text stay in the block's text, protected as text the
translation must keep (CGL-111). In a WebVTT file, `&amp;`, `&lt;` and the other character
references in a cue are read as the characters they stand for.

Each block notes how long its cue is on screen (`duration_ms`, CGL-148), for the check of
subtitles too long to read (`coglossa.stages.subtitle_length`).

A cue whose times cannot be read (a timing line such as `00:00:01,000 --> 00:00:04,000` that is
missing or broken) makes the whole file unreadable, with the line named: a guess could move
text into the wrong cue.

A file is read as UTF-8. An SRT file may also be UTF-16 with its byte order mark, or, when it is
not valid UTF-8, Windows-1252, as older tools save them (CGL-138); each of its blocks notes that
encoding, and its download is written in it. WebVTT is UTF-8 by its standard."""

import codecs
import html
import re
from dataclasses import dataclass, field
from pathlib import Path

from coglossa.ingest.audio import is_audio_format
from coglossa.ingest.base import IngestError, file_sha256, make_blocks
from coglossa.schema import BlockKind, InlineMark, MarkKind, SourceDocument
from coglossa.segment.markup import MarkKey, marks_from_keys

SRT, VTT = "srt", "vtt"
NAMES = {SRT: "SRT subtitle", VTT: "WebVTT subtitle"}
A_FILE = {SRT: "an SRT subtitle file", VTT: "a WebVTT subtitle file"}
EXAMPLES = {SRT: "00:00:01,000 --> 00:00:04,000", VTT: "00:00:01.000 --> 00:00:04.000"}

_TIME = {
    # hours, minutes and seconds, then milliseconds after a comma (a dot is read too)
    SRT: r"\d+:[0-5]\d:[0-5]\d[,.]\d{1,3}",
    # hours are optional
    VTT: r"(?:\d{2,}:)?[0-5]\d:[0-5]\d\.\d{3}",
}
_TIMING = {
    fmt: re.compile(rf"^[ \t]*({t})[ \t]*-->[ \t]*({t})(?:[ \t]+.*)?$") for fmt, t in _TIME.items()
}
_EOL = re.compile(r"\r\n|\r|\n")
_TAG = {
    # a letter or / after the <, as in <i> and </font>: "1 < 2" and "<< Bonjour >>" are text
    SRT: re.compile(r"</?[A-Za-z][^<>\r\n]*>|\{\\[^{}\r\n]*\}"),  # also an ASS override, {\an8}
    VTT: re.compile(r"<[^<>\r\n]*>"),
}
_FORMATTING = {"b": MarkKind.BOLD, "i": MarkKind.ITALIC, "u": MarkKind.UNDERLINE}
_VTT_BLOCK = re.compile(r"(?:NOTE|STYLE|REGION)(?:[ \t]|$)")  # WebVTT blocks with no cue text
_SHOWN = 60  # characters of a broken line an error message shows


def is_timed(fmt: str) -> bool:
    """A document of subtitle cues: an SRT or WebVTT file, or (CGL-198) a recording a speech
    model heard as cues."""
    return fmt in (SRT, VTT) or is_audio_format(fmt)


UTF8, WINDOWS_1252 = "utf-8", "cp1252"
_BOMS = (  # a file that starts with one of these is written in its codec; WebVTT only UTF-8
    (codecs.BOM_UTF8, UTF8, "UTF-8"),
    (codecs.BOM_UTF16_LE, "utf-16-le", "UTF-16"),
    (codecs.BOM_UTF16_BE, "utf-16-be", "UTF-16"),
)


@dataclass(frozen=True)
class Encoding:
    """How a subtitle file's text is written: its codec and the byte order mark it starts
    with, if any (CGL-138)."""

    codec: str = UTF8
    bom: bytes = b""

    def encode(self, text: str) -> bytes:
        return self.bom + text.encode(self.codec)


def decode(data: bytes, name: str, fmt: str) -> tuple[str, Encoding]:
    """A subtitle file's text and how it is written: UTF-8, or for an SRT file UTF-16 with its
    byte order mark or Windows-1252 (CGL-138). Anything else is refused in plain words."""
    for bom, codec, label in _BOMS if fmt == SRT else _BOMS[:1]:
        if data.startswith(bom):
            try:
                return data[len(bom) :].decode(codec), Encoding(codec, bom)
            except UnicodeDecodeError as e:
                raise _not_valid(name, label, len(bom) + e.start) from e
    if b"\x00" in data[:1024] and not data.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        # NUL bytes at the start: UTF-16 saved without its byte order mark (CGL-184)
        raise IngestError(
            f"{name} looks like UTF-16 saved without its byte-order marker; "
            "re-save it as UTF-8 and try again"
        )
    try:
        return data.decode(UTF8), Encoding()
    except UnicodeDecodeError as e:
        if fmt == SRT and not _mostly_utf8(data):
            try:  # Windows-1252 leaves five bytes undefined, so not every file is valid in it
                return data.decode(WINDOWS_1252), Encoding(WINDOWS_1252)
            except UnicodeDecodeError:
                pass
        raise _not_valid(name, "UTF-8", e.start) from e


# A well-formed UTF-8 letter of two, three or four bytes; then, read as one mistake each, the
# start of one cut short, or any other byte from 0x80 up (as Python's UTF-8 decoder reads them)
_UTF8_RUN = re.compile(
    rb"([\xc2-\xdf][\x80-\xbf]|\xe0[\xa0-\xbf][\x80-\xbf]|[\xe1-\xec\xee\xef][\x80-\xbf]{2}"
    rb"|\xed[\x80-\x9f][\x80-\xbf]|\xf0[\x90-\xbf][\x80-\xbf]{2}|[\xf1-\xf3][\x80-\xbf]{3}"
    rb"|\xf4[\x80-\x8f][\x80-\xbf]{2})"
    rb"|\xe0[\xa0-\xbf]|[\xe1-\xec\xee\xef][\x80-\xbf]|\xed[\x80-\x9f]"
    rb"|\xf0[\x90-\xbf][\x80-\xbf]?|[\xf1-\xf3][\x80-\xbf]{1,2}|\xf4[\x80-\x8f][\x80-\xbf]?"
    rb"|[\x80-\xff]"
)


def _mostly_utf8(data: bytes) -> bool:
    """Whether a file that is not valid UTF-8 has more well-formed UTF-8 letters of two bytes or
    more than mistakes (CGL-157): a UTF-8 file cut in the middle of a letter, or joined to
    another file. Windows-1252 writes each accented letter as one byte, which is a mistake in
    UTF-8 unless it is an upper-case letter or ß followed by a byte such as „ … or “, as in
    "Spaß“" or "ÉTÉ…"; those pairs are rare, so a tie, and a file of plain ASCII with one stray
    byte, stay Windows-1252."""
    letters = mistakes = 0
    for m in _UTF8_RUN.finditer(data):
        if m.group(1):
            letters += 1
        else:
            mistakes += 1
    return letters > mistakes


def _not_valid(name: str, label: str, at: int) -> IngestError:
    return IngestError(
        f"{name} is not valid {label} (byte {at}); re-save it as UTF-8 and try again"
    )


@dataclass(frozen=True)
class _Line:
    start: int
    end: int  # before its line break
    text: str


@dataclass(frozen=True)
class Cue:
    """A cue with text: where its text is in the file and what it says."""

    number: int  # its place among the file's cues, from 1
    time: str  # its start time as written
    start: int  # the part of the file the translation replaces: from its first character
    end: int  # to the character after its last; tags around it and spaces stay as they are
    text: str
    marks: list[InlineMark] = field(default_factory=list)
    literals: list[str] = field(default_factory=list)  # tags inside the text, kept as written
    newline: str = "\n"  # the line break the cue's lines are written with
    duration_ms: int | None = None  # how long it is on screen; None when it ends before it starts

    @property
    def locator(self) -> str:
        return f"cue {self.number} at {self.time}"


def _lines(text: str) -> list[_Line]:
    out: list[_Line] = []
    pos = 0
    while pos < len(text):
        m = _EOL.search(text, pos)
        end = m.start() if m else len(text)
        out.append(_Line(pos, end, text[pos:end]))
        pos = m.end() if m else len(text)
    return out


def _groups(lines: list[_Line], fmt: str) -> list[list[tuple[int, _Line]]]:
    """The file's blocks: runs of lines that are not blank, with their numbers from 1. In a
    WebVTT file only an empty line is blank, so a line of spaces stays in its cue (YouTube's
    automatic captions have one); SRT players take a line of spaces for a blank line too."""
    groups: list[list[tuple[int, _Line]]] = []
    current: list[tuple[int, _Line]] = []
    for n, line in enumerate(lines, 1):
        if line.text if fmt == VTT else line.text.strip():
            current.append((n, line))
        elif current:
            groups.append(current)
            current = []
    if current:
        groups.append(current)
    return groups


def _shown(text: str) -> str:
    text = text.strip()
    return text if len(text) <= _SHOWN else text[: _SHOWN - 1] + "…"


class _Reader:
    def __init__(self, text: str, name: str, fmt: str) -> None:
        self.text, self.name, self.fmt = text, name, fmt
        self.timing = _TIMING[fmt]
        self.cues: list[Cue] = []
        self.count = 0  # every cue, with text or not

    def fail(self, n: int, problem: str) -> IngestError:
        return IngestError(
            f"{self.name} is not a readable {NAMES[self.fmt]} file: line {n} {problem}"
        )

    def bad_timing(self, n: int, line: _Line) -> IngestError:
        return self.fail(
            n,
            f"should give the cue's start and end times, as in {EXAMPLES[self.fmt]}, but reads "
            f"“{_shown(line.text)}”",
        )

    def read(self) -> list[Cue]:
        groups = _groups(_lines(self.text), self.fmt)
        if self.fmt == VTT:
            groups = self._vtt_heading(groups)
            groups = [g for g in groups if any(line.text.strip() for _, line in g)]
        for group in groups:
            if self.fmt == VTT and self._vtt_block(group):
                # a NOTE, STYLE or REGION block: nothing to translate, but cues may follow it
                group = self._after_vtt_block(group)
            if group:
                self._group(group)
        return self.cues

    def _vtt_block(self, group: list[tuple[int, _Line]]) -> bool:
        """A NOTE, STYLE or REGION block, not a cue whose identifier only starts like one: as
        WebVTT parsers do, a block whose second line has --> is a cue, so broken times there
        fail as any cue's do instead of hiding its text (CGL-144)."""
        if not _VTT_BLOCK.match(group[0][1].text):
            return False
        return len(group) < 2 or "-->" not in group[1][1].text

    def _after_vtt_block(self, group: list[tuple[int, _Line]]) -> list[tuple[int, _Line]]:
        """The cues that follow a NOTE, STYLE or REGION block with no blank line between them
        (CGL-158). As in WebVTT's "collect a WebVTT block", a line with --> after the block's
        second line ends the block and starts a cue there; the line before it stays the
        block's, as only a block's first line can be a cue's identifier."""
        cut = next((k for k, (_, line) in enumerate(group) if k and "-->" in line.text), len(group))
        return group[cut:]

    def _vtt_heading(self, groups: list[list[tuple[int, _Line]]]) -> list[list[tuple[int, _Line]]]:
        first = self.text.split("\n", 1)[0].split("\r", 1)[0]
        if not re.match(r"WEBVTT(?:[ \t]|$)", first):
            raise IngestError(
                f"{self.name} is not a readable {NAMES[VTT]} file: its first line should be "
                f"WEBVTT, but reads “{_shown(first)}”"
            )
        heading, rest = groups[0], groups[1:]
        for n, line in heading:
            if "-->" in line.text:
                raise self.fail(n, "is a cue's times; leave a blank line after the WEBVTT heading")
        return rest

    def _starts_cue(self, k: int, lines: list[tuple[int, _Line]]) -> int:
        """Where the timing line of the cue that starts at lines[k] is."""
        n, line = lines[k]
        if self.timing.match(line.text):
            return k
        following = lines[k + 1] if k + 1 < len(lines) else None
        # a cue's number (SRT) or its identifier (WebVTT, any line without -->)
        named = line.text.strip().isdigit() if self.fmt == SRT else "-->" not in line.text
        if named and following is not None:
            if self.timing.match(following[1].text):
                return k + 1
            raise self.bad_timing(*following)
        if named:
            raise self.fail(
                n,
                f"should be followed by the cue's start and end times, as in {EXAMPLES[self.fmt]}",
            )
        raise self.bad_timing(n, line)

    def _group(self, lines: list[tuple[int, _Line]]) -> None:
        k = 0
        while k < len(lines):
            t = self._starts_cue(k, lines)
            end = t + 1
            # a cue's text runs to a blank line; a timing line before one starts the next cue
            while end < len(lines):
                line = lines[end][1].text
                if self.fmt == VTT and "-->" in line:
                    break
                if self.fmt == SRT and self.timing.match(line):
                    if lines[end - 1][1].text.strip().isdigit() and end - 1 > t:
                        end -= 1  # the number of the next cue
                    break
                end += 1
            self._cue(lines[t][1], [line for _, line in lines[t + 1 : end]])
            k = end

    def _cue(self, timing: _Line, lines: list[_Line]) -> None:
        self.count += 1
        if not lines:
            return
        start, end = lines[0].start, lines[-1].end
        raw = self.text[start:end]
        m = _EOL.search(raw) or _EOL.match(self.text, timing.end)
        newline = m.group() if m else "\n"
        found = cue_text(raw, self.fmt)
        if found is None:
            return
        a, b, text, marks, literals = found
        time, until = self.timing.match(timing.text).groups()  # type: ignore[union-attr]
        duration = _ms(until) - _ms(time)
        self.cues.append(
            Cue(
                self.count,
                time,
                start + a,
                start + b,
                text,
                marks,
                literals,
                newline,
                duration if duration > 0 else None,
            )
        )


def _ms(time: str) -> int:
    """A cue time as written (`01:02:03,5`, `02:03.500`) in milliseconds: its digits after the
    comma or dot are a fraction of a second."""
    clock, _, fraction = time.replace(",", ".").rpartition(".")
    hours, minutes, seconds = ([0, 0] + [int(p) for p in clock.split(":")])[-3:]
    return ((hours * 60 + minutes) * 60 + seconds) * 1000 + int(fraction.ljust(3, "0")[:3])


def _tokens(raw: str, fmt: str) -> list[tuple[str, int, int, MarkKind | None]]:
    """The cue's text as pieces (kind, start, end, formatting): "text", "open" and "close" of
    bold, italic or underlined words, and "tag" for every other tag. A closing </i> with no <i>
    open is another tag."""
    out: list[tuple[str, int, int, MarkKind | None]] = []
    opened: dict[MarkKind, int] = {}
    pos = 0
    for m in _TAG[fmt].finditer(raw):
        if m.start() > pos:
            out.append(("text", pos, m.start(), None))
        name = m.group()[1:-1].strip().lower()
        closing = name.startswith("/")
        kind = _FORMATTING.get(name.lstrip("/").strip()) if m.group()[0] == "<" else None
        if kind is not None and not closing:
            opened[kind] = opened.get(kind, 0) + 1
            out.append(("open", m.start(), m.end(), kind))
        elif kind is not None and opened.get(kind):
            opened[kind] -= 1
            out.append(("close", m.start(), m.end(), kind))
        else:
            out.append(("tag", m.start(), m.end(), None))
        pos = m.end()
    if pos < len(raw):
        out.append(("text", pos, len(raw), None))
    return out


def cue_text(raw: str, fmt: str) -> tuple[int, int, str, list[InlineMark], list[str]] | None:
    """A cue's text as written (its lines and their line breaks): the part of it a
    translation replaces (`raw[a:b]`), and that part's plain text, marks and protected tags;
    None when it has no text."""
    tokens = _tokens(raw, fmt)

    def outer(kind: str, a: int, b: int) -> bool:
        return kind == "tag" or not raw[a:b].strip()

    first, last = 0, len(tokens)
    while first < last and outer(*tokens[first][:3]):
        first += 1
    while last > first and outer(*tokens[last - 1][:3]):
        last -= 1
    if any(kind == "tag" for kind, *_ in tokens[first:last]):
        first, last = 0, len(tokens)  # tags inside the text: every tag stays in it
    if first == last:
        return None
    a, b = tokens[first][1], tokens[last - 1][2]
    while a < b and raw[a].isspace():
        a += 1
    while b > a and raw[b - 1].isspace():
        b -= 1
    chars: list[str] = []
    keys: list[frozenset[MarkKey]] = []
    literals: list[str] = []
    active: dict[MarkKind, int] = {}
    for kind, start, end, mark in tokens:
        start, end = max(start, a), min(end, b)
        if start >= end:
            continue
        key = frozenset((k, None) for k, n in active.items() if n)
        piece = raw[start:end]
        if kind == "open":
            active[mark] = active.get(mark, 0) + 1  # type: ignore[index]
            continue
        if kind == "close":
            active[mark] -= 1  # type: ignore[index]
            continue
        if kind == "tag":
            literals.append(piece)
        else:
            piece = _EOL.sub("\n", piece)
            if fmt == VTT:
                piece = html.unescape(piece)
        chars.append(piece)
        keys += [key] * len(piece)
    text = "".join(chars)
    if not text.strip():
        return None
    return a, b, text, marks_from_keys(text, keys), literals


def read_cues(text: str, name: str, fmt: str) -> list[Cue]:
    """Every cue with text, in the order of the file. `text` is the decoded file."""
    return _Reader(text, name, fmt).read()


class _SubtitleIngestor:
    format: str
    extensions: tuple[str, ...]

    def ingest(self, path: Path) -> SourceDocument:
        text, encoding = decode(path.read_bytes(), path.name, self.format)
        cues = read_cues(text, path.name, self.format)
        items = [(BlockKind.PARAGRAPH, c.text, c.locator) for c in cues]
        protect = [(None, c.literals) for c in cues]
        blocks = make_blocks(str(path), items, [c.marks for c in cues], protect)
        # CGL-138: the run's notices need to know a file's encoding; CGL-148: the reading-speed
        # check, how long each cue is on screen
        codec = {"encoding": encoding.codec} if encoding.codec != UTF8 else {}
        blocks = [
            b.model_copy(
                update={
                    "provenance": b.provenance.model_copy(
                        update={**codec, "duration_ms": c.duration_ms}
                    )
                }
            )
            for b, c in zip(blocks, cues, strict=True)
        ]
        return SourceDocument(
            source_path=str(path), format=self.format, sha256=file_sha256(path), blocks=blocks
        )


class SrtIngestor(_SubtitleIngestor):
    format = SRT
    extensions = (".srt",)


class VttIngestor(_SubtitleIngestor):
    format = VTT
    extensions = (".vtt",)
