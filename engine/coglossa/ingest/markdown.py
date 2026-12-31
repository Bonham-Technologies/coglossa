"""Markdown ingestion: headings, list items, paragraphs and breaks. A fenced code block
(```, or ~~~ with a language), also indented under a list item or inside a > blockquote, is one
block left as written (CGL-111): it is never sent to a model and comes back unchanged. Limits:
a fence not closed inside its blockquote, one inside more than 8 > markers, one on a list
marker's line ("1. ```") and a code block indented without a fence are read as text and
translated. A `code span` inside a sentence stays part of the sentence, so the sentence still
reads whole, and its text is checked to come back unchanged; a paragraph that is only a code
span is left as written.

Each block comes with its place in the file, for the same-file download (CGL-280,
`coglossa.export.md_file`). A block that download must leave alone wherever its words went is marked
(`word_kept`): one that holds a line of the front matter, of an HTML block or comment, of a link or
footnote definition, or of code read here as text (`_held_lines`)."""

import bisect
import re
from collections.abc import Iterator, Sequence
from dataclasses import dataclass, field, replace
from itertools import accumulate
from pathlib import Path

from coglossa.ingest.base import (
    NO_PROTECTION,
    Protection,
    file_sha256,
    is_scene_break,
    make_blocks,
    paragraph_places,
    read_utf8,
    strip_nul,
    trim_blank_lines,
)
from coglossa.ingest.markdown_shape import BLANK_LINE, CODE_SPAN, definition, starts_html
from coglossa.schema import BlockKind, KeepReason, SourceDocument

# What a run's document says its format is: a queued run has the file's extension
MARKDOWN_FORMATS = frozenset({"md", "markdown"})

_HEADING_RE = re.compile(r"#{1,6}\s+")
_LIST_RE = re.compile(r"^\s*(?:[-*+]|\d+[.)])\s+(.*)$")
_FENCE_RE = re.compile(r"^([ \t]*)(`{3,}|~{3,})(.*)$")
_QUOTES_RE = re.compile(r"(?:[ \t]*>)*")
_QUOTE_RE = re.compile(r"[ \t]*> ?")
_RUN_RE = re.compile(r">+")
_CLOSING_RE = re.compile(r"[ \t]*(`{3,}|~{3,})[ \t]*")
# a fence inside more blockquote markers than this is read as text
_MAX_DEPTH = 8


@dataclass(frozen=True)
class Piece:
    """A block, and where it stands in the text it was read from. A code block's place is its
    lines, fences and all."""

    kind: BlockKind
    text: str
    start: int
    end: int
    keep: KeepReason | None = None
    literals: tuple[str, ...] = ()
    held: bool = False  # by its place: a translation is never written there (CGL-280)


def _heading(line: str) -> tuple[int, int] | None:
    """Where a heading line's words are: `^#{1,6}\\s+(.+?)\\s*#*\\s*$`, without that pattern's
    second look at every space of a long run of them."""
    m = _HEADING_RE.match(line)
    if m is None:
        return None
    start, end = m.end(), len(line.rstrip())
    if end <= start:  # no words: the pattern takes the last space for them, when it has two
        return (start - 1, start) if len(m.group().lstrip("#")) > 1 else None
    end = start + len(line[start:end].rstrip("#").rstrip())
    return start, max(end, start + 1)


def _paragraph_pieces(para: str, at: int) -> Iterator[Piece]:
    """The blocks of one paragraph, which stands at `at`: headings, one a line, then the rest."""
    pos = 0
    while pos < len(para):
        stop = para.find("\n", pos)
        stop = len(para) if stop < 0 else stop
        line = para[pos:stop]
        if pos:  # what comes after a heading is read without the space around it
            lead = len(line) - len(line.lstrip())
            pos, line = pos + lead, line[lead:]
        words = _heading(line)
        if words is None:
            break
        start, end = words
        yield Piece(BlockKind.HEADING, line[start:end], at + pos + start, at + pos + end)
        pos = stop + 1
    else:
        return
    rest, at = para[pos:], at + pos
    if is_scene_break(rest):
        yield Piece(BlockKind.BREAK, rest, at, at + len(rest))
        return
    items = [_LIST_RE.match(line) for line in rest.split("\n")]
    if not all(items):
        yield Piece(BlockKind.PARAGRAPH, rest, at, at + len(rest))
        return
    for m in items:
        assert m is not None
        yield Piece(BlockKind.LIST_ITEM, m.group(1), at + m.start(1), at + m.end(1))
        at += len(m.string) + 1


def _protection(text: str) -> Protection:
    """A block that is one code span is left as written; otherwise its code spans' text is
    checked in the translation."""
    spans = list(CODE_SPAN.finditer(text))
    if len(spans) == 1 and spans[0].group() == text.strip():
        return KeepReason.CODE, []
    literals = [m.group(2).strip() for m in spans]
    return None, [t for t in literals if t]


def _depth(line: str) -> int:
    """How many blockquote markers (>) the line starts with."""
    m = _QUOTES_RE.match(line)
    return m.group().count(">") if m else 0


def _unquote(line: str, depth: int) -> str:
    """`line` without its first `depth` blockquote markers, each with the space after it."""
    for _ in range(depth):
        m = _QUOTE_RE.match(line)
        if m is None:
            break
        line = line[m.end() :]
    return line


def _dedent(line: str, indent: int) -> str:
    """`line` without up to `indent` characters of its leading whitespace."""
    k = 0
    while k < indent and k < len(line) and line[k] in " \t":
        k += 1
    return line[k:]


def _opens_fence(line: str, depth: int) -> re.Match[str] | None:
    """A fence that opens a code block at blockquote `depth`. A bare ~~~ is a scene break, as
    in plain text files, so a tilde fence needs an info string (~~~python); a backtick fence's
    may not hold one."""
    if "```" not in line and "~~~" not in line:
        return None
    m = _FENCE_RE.match(_unquote(line, depth))
    if m is None:
        return None
    fence, info = m.group(2), m.group(3).strip()
    if fence[0] == "`" and "`" in info:
        return None
    if fence[0] == "~" and not info:
        return None
    return m


def _next_greater(values: Sequence[int]) -> list[int]:
    """For each index, the next index whose value is strictly greater (len(values) if none)."""
    out = [len(values)] * len(values)
    stack: list[int] = []
    for k, v in enumerate(values):
        while stack and values[stack[-1]] < v:
            out[stack.pop()] = k
        stack.append(k)
    return out


def _next_lower(values: Sequence[int]) -> list[int]:
    """For each index, the next index whose value is strictly smaller (len(values) if none)."""
    out = [len(values)] * len(values)
    stack: list[int] = []
    for k, v in enumerate(values):
        while stack and values[stack[-1]] > v:
            out[stack.pop()] = k
        stack.append(k)
    return out


@dataclass
class _Closers:
    """The closing lines of one fence character at one blockquote depth, in reading order."""

    lines: list[int] = field(default_factory=list)
    lengths: list[int] = field(default_factory=list)
    longer: list[int] = field(default_factory=list)  # next closer that is longer

    def first(self, after: int, length: int) -> int:
        """The first closing line after line `after` at least `length` long, or -1. Each hop
        to a longer closer adds a character, so this costs at most the opener's length."""
        k = bisect.bisect_right(self.lines, after)
        while k < len(self.lines) and self.lengths[k] < length:
            k = self.longer[k]
        return self.lines[k] if k < len(self.lines) else -1


def _sections(lines: list[str]) -> Iterator[tuple[bool, str, int, int]]:
    """The lines cut at fenced code blocks: (True, code, …) for each block, (False, text, …)
    between, each with its first line's number and the number after its last.
    A fence may be indented (under a list item) and inside up to `_MAX_DEPTH` blockquote
    markers; its body and its closing line lose the same markers and up to the same indent. A
    fence that is not closed before the file or its blockquote ends opens no block: its text is
    translated as before.

    Linear time: every line's depth and whether it can close a fence are read once; finding
    where a blockquote ends hops over lines at most `_MAX_DEPTH` + 1 times, and finding a
    closing line costs at most the opening fence's length."""
    # depths above _MAX_DEPTH are all one: no fence opens there, and they never end a quote
    depths = [min(_depth(line), _MAX_DEPTH + 1) if ">" in line else 0 for line in lines]
    shallower = _next_lower(depths)
    closers: dict[tuple[str, int], _Closers] = {}
    for j, line in enumerate(lines):
        if depths[j] > _MAX_DEPTH or ("```" not in line and "~~~" not in line):
            continue
        m = _CLOSING_RE.fullmatch(_unquote(line, depths[j]))
        if m is not None:
            found = closers.setdefault((m.group(1)[0], depths[j]), _Closers())
            found.lines.append(j)
            found.lengths.append(len(m.group(1)))
    for found in closers.values():
        found.longer = _next_greater(found.lengths)

    prose = 0  # the first line of the text not yet given
    i = 0
    while i < len(lines):
        depth = depths[i]
        opening = _opens_fence(lines[i], depth) if depth <= _MAX_DEPTH else None
        end = -1
        if opening is not None:
            fence = opening.group(2)
            stop = i + 1  # where the blockquote the fence opens in ends
            while stop < len(lines) and depths[stop] >= depth:
                stop = shallower[stop]
            found = closers.get((fence[0], depth))
            end = found.first(i, len(fence)) if found is not None else -1
            if end >= stop:
                end = -1
        if opening is None or end < 0:
            i += 1
            continue
        yield False, "\n".join(lines[prose:i]), prose, i
        indent = len(opening.group(1))
        code = [_dedent(_unquote(line, depth), indent) for line in lines[i + 1 : end]]
        yield True, trim_blank_lines(code), i, end + 1
        i = prose = end + 1
    yield False, "\n".join(lines[prose:]), prose, len(lines)


_FRONT_MATTER = {"---": ("---", "..."), "+++": ("+++",)}  # YAML and TOML, and what closes each
_FIRST_KEY = re.compile(r"#|\[|[^\s:=][^:=]*(?::(?:\s|$)|=)")
_UNDERLINE_RE = re.compile(r"(?:=+|-+)[ \t]*$")
_TITLE_RE = re.compile(r"#{1,6}(?=[ \t]|$)")  # a heading, also one without words
_MARKER_RE = re.compile(r"(?:[-*+]|\d{1,9}[.)])(?=[ \t]|$)")


def front_matter(lines: Sequence[str]) -> int:
    """How many lines the settings at the top of the file take, fences included; 0 without any.
    A rule at the top of a text is not front matter: its first line must read as a setting."""
    closes = _FRONT_MATTER.get(lines[0].rstrip())
    if closes is None:
        return 0
    first = next((line for line in lines[1:] if line.strip()), "")
    if first.rstrip() not in closes and not _FIRST_KEY.match(first):
        return 0
    return next((n + 1 for n, line in enumerate(lines) if n and line.rstrip() in closes), 0)


def _space(text: str, at: int = 0, start: int = 0) -> tuple[int, int]:
    """How many columns the space at `at` takes, a tab going to the next multiple of 4 of the
    line's, and where it ends. `start`: the column `at` stands at."""
    column = start
    while at < len(text) and text[at] in " \t":
        column += 4 - column % 4 if text[at] == "\t" else 1
        at += 1
    return column - start, at


def _rule(body: str) -> int:
    """Where a rule (`---`, `* * *`) would start at the earliest in a line: from there on it has
    nothing but three or more of its character and space. The line's length when it has none."""
    char = body.rstrip()[-1:]
    if not char or char not in "-*_":
        return len(body)
    start = len(body.rstrip(f"{char} \t"))
    return start if body.count(char, start) >= 3 else len(body)


def _after_quote(line: str, at: int, column: int) -> tuple[int, int, int]:
    """After the quote marker (>) at `at`, which stands at `column`: the column where what it
    holds starts, past one space; and where the line's next words start, with their column."""
    space, at = _space(line, at + 1, column + 1)
    return column + 1 + min(space, 1), at, column + 1 + space


def _fence(text: str) -> tuple[str, str] | None:
    """The fence a text starts with, and what comes after it on its line. "```npm i``` does it"
    has none: it is a code span."""
    m = _FENCE_RE.match(text) if text.startswith(("```", "~~~")) else None
    if m is None or m.group(2)[0] == "`" and "`" in m.group(3):
        return None
    return m.group(2), m.group(3).strip()


def _longest_closers(lines: Sequence[str]) -> list[dict[str, int]]:
    """For each line, the longest line after it that could close a fence, by its character."""
    out: list[dict[str, int]] = [{}] * len(lines)
    longest: dict[str, int] = {}
    for n in range(len(lines) - 1, -1, -1):
        out[n] = longest
        if "```" in lines[n] or "~~~" in lines[n]:
            quotes = _QUOTES_RE.match(lines[n])
            m = _CLOSING_RE.fullmatch(lines[n], quotes.end() if quotes else 0)
            if m and len(m.group(1)) > longest.get(m.group(1)[0], 0):
                longest = {**longest, m.group(1)[0]: len(m.group(1))}
    return out


def _starts_in_text(line: str, marker: re.Match[str]) -> bool:
    """Whether a list may start right after a line of text: only with words and, when it is
    numbered, at 1."""
    words = _space(line, marker.end())[1] < len(line)
    return words and (not marker[0][0].isdigit() or marker[0][:-1] == "1")


class _Blocks:
    """Which lines of a file a translation is never written over because of the block they are in:
    HTML, code by its indent (four columns or more past the quote or list item it stands in, and not
    going on with a paragraph), and fenced code. It follows the quotes and list items that are open
    from line to line, one inside another, as CommonMark does, and so finds the fenced code that the
    reader (`_sections`), which knows no list items, takes for text: "1. ```sh", and what comes
    after a fence that its list item ended.

    Two fences are text here too, as the reader has them: tildes without a language, and one that
    no line further on could close. On a list marker's line both are code."""

    def __init__(self, lines: Sequence[str], first: int) -> None:
        self.lines = lines
        self.n = first  # the line to read next
        self.closers = _longest_closers(lines)
        # what is open, outermost first: a quote is 0, a list item how many columns its words
        # start past the start of what it stands in
        self.open: list[int] = []
        self.quotes: list[int] = []  # where the quotes are in `open`
        self.text = False  # the line before is text this one could go on with
        self.bare = False  # the line before is a list marker with nothing after it
        # the fenced code or HTML block that is open, and how much of `open` it stands in
        self.fence = ""
        self.html: re.Pattern[str] | None = None
        self.depth = 0

    def _close(self, count: int) -> None:
        """Leaves only the first `count` open."""
        del self.open[count:]
        while self.quotes and self.quotes[-1] >= count:
            self.quotes.pop()

    def _within(self, line: str) -> tuple[int, int, int, int]:
        """How many of what is open a line stands in; the column where the innermost of those
        starts; and where the line's own words start, with their column."""
        start = known = quotes = 0
        column, at = _space(line)
        while known < len(self.open):
            if at == len(line):  # a blank line ends only quotes
                known = self.quotes[quotes] if quotes < len(self.quotes) else len(self.open)
                break
            width = self.open[known]
            if width == 0:
                if column - start >= 4 or line[at] != ">":
                    break
                # `>>>` in one go, in as many quotes right inside one another
                run = _RUN_RE.match(line, at)
                assert run is not None
                run_of = min(len(run.group()), len(self.quotes) - quotes)
                if self.quotes[quotes + run_of - 1] != known + run_of - 1:
                    run_of = 1
                start, at, column = _after_quote(line, at + run_of - 1, column + run_of - 1)
                quotes += run_of
                known += run_of - 1
            elif column - start >= width:
                start += width
            else:
                break
            known += 1
        return known, start, at, column

    def _goes_on(self, line: str, known: int, start: int, at: int, column: int) -> bool:
        """Whether a line is still in the fenced code or HTML block that is open."""
        fence, html = self.fence, self.html
        if known < self.depth or html is BLANK_LINE and at == len(line):
            self.fence, self.html = "", None
            return False
        if html is not None:
            if html is not BLANK_LINE and html.search(line, at):
                self.html = None
        elif (
            column - start < 4
            and line.startswith(fence, at)
            and not line[at:].rstrip(" \t").strip(fence[0])
        ):
            self.fence = ""
        return True

    def _starts(self, line: str, at: int, marked: bool) -> bool:
        """Whether fenced code or HTML starts at `at`. `marked`: right after a list marker."""
        found = _fence(line[at:])
        if found is not None:
            fence, info = found
            closes = self.closers[self.n].get(fence[0], 0) >= len(fence)
            if marked or closes and (fence[0] == "`" or info):
                self.fence = fence
            return bool(self.fence)
        self.html = starts_html(line[at:].rstrip(), in_text=self.text)
        return self.html is not None

    def holds_next(self) -> bool:
        """Whether the next line is in such a block."""
        held = self._holds(self.lines[self.n])
        self.n += 1
        return held

    def _holds(self, line: str) -> bool:
        known, start, at, column = self._within(line)
        if (self.fence or self.html) and self._goes_on(line, known, start, at, column):
            return True
        bare, self.bare = self.bare, False
        if at == len(line):
            # an item can't start with a blank line
            self._close(known - 1 if bare and known == len(self.open) else known)
            self.text = False
            return False
        rule = _rule(line)
        marked = False
        # by position: a line can be one marker after another (CGL-280)
        while at < len(line):
            if column - start >= 4:
                if self.text:
                    return False  # too far in to start a block of its own: it goes on with the text
                self._close(known)
                return True
            goes_on = self.text and known == len(self.open)
            marker = _MARKER_RE.match(line, at)
            if goes_on and _UNDERLINE_RE.match(line, at):
                self.text = False  # it makes a heading of the text before it
                return False
            if at >= rule or _TITLE_RE.match(line, at):
                self._close(known)
                self.text = False
                return False
            if line[at] == ">":
                self._close(known)
                self.quotes.append(known)
                self.open.append(0)
                start, at, column = _after_quote(line, at, column)
                marked = False
            elif marker and not (goes_on and not _starts_in_text(line, marker)):
                self._close(known)
                words = column + marker.end() - at
                space, at = _space(line, marker.end(), words)
                self.bare = at == len(line)
                column = words + space
                # five columns or more: code, one column after the marker
                inner = words + 1 if self.bare or space >= 5 else column
                self.open.append(inner - start)
                start = inner
                marked = True
            elif self._starts(line, at, marked):
                self._close(known)
                self.depth, self.text = known, False
                if self.html not in (None, BLANK_LINE) and self.html.search(line, at + 2):
                    self.html = None
                return True
            else:
                # a fence that never closes ends the text before it as any other does
                ends = is_scene_break(line[at:]) or _fence(line[at:]) is not None
                if ends or not self.text:  # else it goes on with the text, wherever it stands
                    self._close(known)
                self.text = not ends
                return False
            known += 1
            self.text = False
        return False


def _held_lines(lines: list[str]) -> list[bool]:
    """Which lines a translation is never written over (CGL-280): the front matter, HTML blocks,
    link and footnote definitions, and code (`_Blocks`)."""
    top = front_matter(lines)
    blocks = _Blocks(lines, top)
    return [
        n < top or blocks.holds_next() or definition(line) is not None
        for n, line in enumerate(lines)
    ]


def pieces(text: str) -> list[Piece]:
    """The blocks of a Markdown text whose line ends are line feeds, with their places."""
    lines = text.split("\n")
    starts = [0, *accumulate(len(line) + 1 for line in lines)]
    out: list[Piece] = []
    for is_code, part, first, last in _sections(lines):
        at = starts[first]
        if is_code:
            if part:
                end = starts[last] - 1
                out.append(Piece(BlockKind.PARAGRAPH, part, at, end, KeepReason.CODE))
            continue
        out += [p for para, k in paragraph_places(part) for p in _paragraph_pieces(para, at + k)]
    counted = [0, *accumulate(_held_lines(lines))]

    def protected(piece: Piece) -> Piece:
        if piece.keep is not None or piece.kind is BlockKind.BREAK:
            return piece
        first = bisect.bisect_right(starts, piece.start) - 1
        last = bisect.bisect_left(starts, piece.end)
        keep, literals = _protection(piece.text)
        return replace(
            piece, keep=keep, literals=tuple(literals), held=counted[last] > counted[first]
        )

    return [protected(piece) for piece in out]


class MarkdownIngestor:
    format = "md"
    extensions = (".md", ".markdown")

    def ingest(self, path: Path) -> SourceDocument:
        found = pieces(strip_nul(read_utf8(path)).replace("\r\n", "\n").replace("\r", "\n"))
        blocks = make_blocks(
            str(path),
            [(p.kind, p.text, None) for p in found],
            protect=[
                (p.keep, list(p.literals)) if p.keep or p.literals else NO_PROTECTION for p in found
            ],
        )
        for block, piece in zip(blocks, found, strict=True):
            block.provenance.word_kept = piece.held and piece.keep is None
        return SourceDocument(
            source_path=str(path),
            format=self.format,
            sha256=file_sha256(path),
            blocks=blocks,
        )
