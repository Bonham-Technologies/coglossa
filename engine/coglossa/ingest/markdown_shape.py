"""What a Markdown block is made of besides its words (CGL-280): the outline of its lines, and the
links, code spans, tags and labels inside them. A translation takes a block's place in the
same-file download only when both are the original's (`coglossa.export.md_text`); any doubt keeps
the original.

It reads a block by itself, never the file, so the run's notices, made without the file, and the
download agree. Every pattern here is tried a bounded number of times per character."""

import re
from collections import Counter

_QUOTES = re.compile(r"(?:[ \t]*>)+ ?")
_MARKER = re.compile(r"([-*+]|\d{1,9}[.)])(?=[ \t]|$)")
_FENCE = re.compile(r"`{3}|~{3}|:{3}")
_RULE = re.compile(r"=+|(?:-[ \t]*)+|(?:\*[ \t]*)+|(?:_[ \t]*)+")
_DELIMITERS = re.compile(r"\|?[ \t]*:?-+:?[ \t]*(?:\|[ \t]*:?-+:?[ \t]*)*\|?")
_RUN = re.compile(r">+")
_ALERT = re.compile(r"\[![A-Za-z]+\][-+]?")
_CHECKBOX = re.compile(r"\[[ xX]\](?=[ \t])")
_HEADING = re.compile(r"#{1,6}(?=[ \t]|$)")
# a link's holds its address and perhaps a title: `[Fixed]: two bugs` is only words
_DEFINITION = re.compile(
    r"\[(\^[^\[\]]+|[^\[\]]+(?=\]:\s*+(?:(?:<[^<>]*>|\S++)(?:\s++[\"'(].*)?)?\s*+$))\]:"
)
_ESCAPE = re.compile(r"\\([!-/:-@\[-`{-~])")
CODE_SPAN = re.compile(r"(?<!`)(`+)(?!`)(.+?)(?<!`)\1(?!`)", re.DOTALL)

# --- HTML blocks, as CommonMark starts and ends them ---
_NAMES = (
    "address|article|aside|base|basefont|blockquote|body|caption|center|col|colgroup|dd|details|"
    "dialog|dir|div|dl|dt|fieldset|figcaption|figure|footer|form|frame|frameset|h[1-6]|head|"
    "header|hr|html|iframe|legend|li|link|main|menu|menuitem|nav|noframes|ol|optgroup|option|p|"
    "param|search|section|summary|table|tbody|td|tfoot|th|thead|title|tr|track|ul"
)
_ATTRIBUTES = r"(?:\s+[A-Za-z_:][\w.:-]*(?:\s*=\s*(?:[^\s\"'=<>`]+|'[^']*'|\"[^\"]*\"))?)*\s*/?"
_TAG = rf"<(?:/[A-Za-z][A-Za-z0-9-]*\s*|[A-Za-z][A-Za-z0-9-]*{_ATTRIBUTES})>"
_TO_AN_END = [
    (re.compile(start, re.IGNORECASE), re.compile(end, re.IGNORECASE))
    for start, end in (
        (r"<(?:script|pre|style|textarea)(?=[\s>]|$)", r"</(?:script|pre|style|textarea)>"),
        (r"<!--", r"-->"),
        (r"<\?", r"\?>"),
        (r"<!\[CDATA\[", r"\]\]>"),
        (r"<![A-Za-z]", r">"),
    )
]
_BLOCK_TAG = re.compile(rf"</?(?:{_NAMES})(?=\s|/?>|$)", re.IGNORECASE)
_LONE_TAG = re.compile(rf"{_TAG}\s*")
BLANK_LINE = re.compile(r"\Z")  # what ends the blocks that last until a blank line

# --- Inside a line ---
_INLINE = re.compile(
    rf"{_TAG}"
    r"|<[A-Za-z][A-Za-z0-9+.-]{1,31}:[^\s<>]*>|<[^\s<>@]+@[^\s<>@]+>"  # addresses in <…>
    r"|(?<=\]\()<[^<>\n]*>"  # a link's target in <…>
    r"|\{\{[^{}\n]*\}\}|\{%[^%\n]*%\}|\{[#.:][^{}\n]*\}"  # what a site builder reads
)
_TARGET = re.compile(r"\]\(")
_AFTER_TARGET = re.compile(r"\s*(?:\)|(?<=\s)[\"'(])")
_TARGET_END = re.compile(r"\s*\)|\s+(?:\"[^\"]*\"|'[^']*'|\([^()]*\))\s*\)")  # after any title
_BRACKET = re.compile(r"[\[\]]")
_BRACKETS = re.compile(r"\[([^\[\]]*)\]")
_MAX_PARENTHESES = 32  # inside one another in a link's target, as CommonMark's own readers

Token = tuple[object, ...]


def quoted(line: str) -> tuple[int, str]:
    """How many blockquote markers (>) a line starts with, and what comes after them."""
    m = _QUOTES.match(line)
    return (m.group().count(">"), line[m.end() :]) if m else (0, line)


def _contents(line: str) -> tuple[list[str], str]:
    """The markers a line starts with, of quotes and list items, and what comes after them."""
    markers: list[str] = []
    at = 0
    while True:
        space = at
        while space < len(line) and line[space] in " \t":
            space += 1
        if m := _RUN.match(line, space):
            markers.extend(m.group())
            at = m.end()
        elif m := _MARKER.match(line, space):
            # the first one's indent says which list it is in
            outer = not markers or markers[-1] == ">"
            markers.append(line[at:space] + m.group() if outer else m.group())
            at = m.end()
        else:
            return markers, line[space:].rstrip()


def starts_html(body: str, *, in_text: bool) -> re.Pattern[str] | None:
    """What ends the HTML block that this starts, or None. `in_text`: the line before is text, in
    which a lone tag starts no block."""
    if not body.startswith("<"):
        return None
    for start, end in _TO_AN_END:
        if start.match(body):
            return end
    if _BLOCK_TAG.match(body) or not in_text and _LONE_TAG.fullmatch(body):
        return BLANK_LINE
    return None


class HtmlBlocks:
    """Which lines of a block's text, read in order, are in an HTML block or comment."""

    def __init__(self) -> None:
        self.end: re.Pattern[str] | None = None
        self.depth = 0  # of the blockquote the block stands in, which ends it too
        self.text = False  # the line before is text

    def holds(self, line: str) -> bool:
        depth, body = quoted(line)
        if self.end is not None and depth < self.depth:
            self.end = None
        started = False
        if self.end is None:
            body = _contents(body)[1]
            self.end = starts_html(body, in_text=self.text)
            if self.end is None:
                self.text = bool(body)
                return False
            self.depth, self.text, started = depth, False, True
        if self.end is BLANK_LINE:
            if not body.strip():
                self.end = None
                return False
        elif self.end.search(body, 2 if started else 0):
            self.end = None
        return True


def definition(line: str) -> str | None:
    """The label a line defines, for a link or a footnote (`[label]: …`), or None."""
    m = _DEFINITION.match(_contents(line)[1])
    return _label(m.group(1)) if m else None


def _label(text: str) -> str:
    return " ".join(_escaped(text).split()).casefold()


def _escaped(text: str) -> str:
    """Escaped punctuation as characters of no meaning, one for each."""
    return _ESCAPE.sub(lambda m: chr(0xE000 + ord(m.group(1))), text)


def _cells(row: str) -> tuple[bool, ...]:
    """A table row's cells: whether each holds anything."""
    row = _escaped(row).strip().removeprefix("|").removesuffix("|")
    return tuple(bool(cell.strip()) for cell in row.split("|"))


def _table_rows(bodies: list[str]) -> set[int]:
    """The lines of a table: its header, the line under it, and all that come after."""
    for n, body in enumerate(bodies):
        if n and "|" in body and "|" in bodies[n - 1] and _DELIMITERS.fullmatch(body):
            return set(range(n - 1, len(bodies)))
    return set()


def outline(text: str) -> list[Token] | None:
    """What each line of a block is, but for lines of plain text that go on with the one before:
    those may be wrapped anywhere, and in a quote with or without its marker. None for a block that
    holds a line no translation is written over: HTML, or a definition."""
    lines = [_contents(line) for line in text.split("\n")]
    rows = _table_rows([body for _, body in lines])
    out: list[Token] = []
    html = HtmlBlocks()
    open_at = -1  # how deep in quotes the text is that a plain line would go on with
    for n, (line, (markers, body)) in enumerate(zip(text.split("\n"), lines, strict=True)):
        if html.holds(line) or _DEFINITION.match(body):
            return None
        box = _CHECKBOX.match(body) if markers and markers[-1] != ">" else None
        body = body[box.end() :].lstrip() if box else body
        depth = markers.count(">")
        said: Token | None = None
        going_on = False
        if not body:
            said = ("blank",)
        elif _FENCE.match(body):
            said = ("fence", line.rstrip())
        elif n in rows and _DELIMITERS.fullmatch(body):
            said = ("columns", body)
        elif n in rows:
            said = ("row", _cells(body))
        elif _RULE.fullmatch(body):
            said = ("rule", body)
        elif _ALERT.fullmatch(body):
            said = ("alert", body)
        elif heading := _HEADING.match(body):
            said = ("heading", len(heading.group()))
        else:
            going_on = depth == len(markers) and depth <= open_at
            open_at = depth if not going_on else open_at
        if said is not None:
            open_at = -1
        if not going_on:
            out.append((tuple(markers), box.group() if box else "", *(said or ("text",))))
    # an empty line at the end of a quote says nothing, but one where there was none starts one
    while len(out) > 1 and out[-1][-1] == "blank" and _goes_on(out[-1][0], out[-2][0]):
        out.pop()
    return out


def _goes_on(markers: object, before: object) -> bool:
    """Whether a line with these markers is in a quote the line before it is in."""
    assert isinstance(markers, tuple) and isinstance(before, tuple)
    return set(markers) <= {">"} and markers == before[: len(markers)]


def is_plain(text: str) -> bool:
    """A paragraph of text and nothing else."""
    return outline(text) == [((), "", "text")]


def _targets(text: str) -> list[Token]:
    """Where the links and pictures in a text lead, and whether each reads as one: a bracket or a
    title's quotes that don't match make it only text."""
    out: list[Token] = []
    opened, closing = 0, set()  # where a bracket closes one that was opened
    for m in _BRACKET.finditer(text):
        if m.group() == "[":
            opened += 1
        elif opened:
            opened -= 1
            closing.add(m.start())
    at = 0
    while m := _TARGET.search(text, at):
        whole = m.start() in closing
        at = start = m.end()
        while start < len(text) and text[start].isspace():
            start += 1
        end, deep = start, 0
        while end < len(text) and not text[end].isspace() and deep <= _MAX_PARENTHESES:
            if text[end] == ")":
                if not deep:
                    break
                deep -= 1
            deep += text[end] == "("
            end += 1
        if _AFTER_TARGET.match(text, end):
            whole = whole and _TARGET_END.match(text, end) is not None
            out.append(("target", text[start:end], whole))
            at = end
    return out


def inline(text: str, labels: frozenset[str]) -> Counter[Token]:
    """What stands inside a text that a translation must hold as often, in any order: code spans,
    tags and comments, addresses, link and picture targets, labels and footnote marks. `labels`:
    those the file defines, without which `[a word]` is only a word in brackets."""
    found: Counter[Token] = Counter()

    def code(m: re.Match[str]) -> str:
        found["code", " ".join(m.group(2).split())] += 1
        return "\x00"

    text = CODE_SPAN.sub(code, text)
    pieces, at = [], 0
    while (start := text.find("<!--", at)) >= 0 and (end := text.find("-->", start + 4)) >= 0:
        found["comment", text[start:end]] += 1
        pieces.append(text[at:start])
        at = end + 3
    text = _escaped("".join([*pieces, text[at:]]))

    def tag(m: re.Match[str]) -> str:
        found["tag", m.group()] += 1
        return "\x00"

    text = _INLINE.sub(tag, text)
    found.update(_targets(text))
    found["pictures",] += text.count("![")
    for m in _BRACKETS.finditer(text):
        said, start, end = m.group(1), m.start(), m.end()
        before, after = text[start - 1 : start], text[end : end + 1]
        if said.startswith(("^", "!")):
            found["mark", said] += 1
        elif before == "[" and after == "]":  # [[a page]] of a wiki
            found["page", said.partition("|")[0]] += 1
        elif before == "]" or after != "(" and _label(said) in labels:
            found["label", _label(said)] += 1
    return +found
