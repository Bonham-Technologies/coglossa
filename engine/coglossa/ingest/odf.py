"""OpenDocument ingestion: text documents (.odt), spreadsheets (.ods) and presentations
(.odp) (CGL-146), read from the package's content.xml with lxml.

Text documents and presentations: every paragraph and heading with text is a block, in document
order: a heading (`text:h`, or a paragraph in a heading style, or a slide's title) is a heading
at its level, a paragraph in a list a list item, a table cell's paragraph a table cell with its
position, the rest paragraphs. A text box or shape anchored in a paragraph follows it; a slide's
speaker notes follow the slide; footnotes and endnotes come after the body, each block of a note
carrying its mark and the paragraph that cites it the note's mark. Spreadsheets are read as
Excel workbooks are (`coglossa.ingest.xlsx`): only cells holding text, each cell one block named
by its sheet and cell, so formulas, numbers, dates and text with no letters never change. In a
text document's table too, a cell holding a number, a date or a formula is left as it is.

Bold, italic, underlined, superscript and subscript words (set by the span's style and the styles
it is based on) and links to web and mail addresses are the block's marks (CGL-108). A paragraph
holding a field (a page number, a date, a cross-reference) or a link inside the document keeps
its text, since the download could not put the field back among the translated words; the
notices name it when it has words besides the field. So does a paragraph holding a tracked
change's mark (an insertion, a deletion or a format change), whose marks could not be put back
among the translated words without changing what accepting or rejecting it does. A comment
(CGL-202) is a passage of its own, its paragraphs its lines, after the paragraph it is in (in a
spreadsheet after the sheet's cells, in a presentation after the slide's notes); one holding
anything else (a list, a field) is named. Charts, embedded objects, tables of contents and
indexes (which the office program rebuilds), page headers and footers, a presentation's footer
text, and a spreadsheet's text boxes and shapes are not read; the notices name them. Deleted
text kept by tracked changes is not read either.

A picture's or shape's title and description (svg:title and svg:desc, its alt text, CGL-197) are
blocks of their own: after the paragraph the picture is in, in a presentation where the picture
is on its slide, and in a spreadsheet after the sheet's cells. A picture marked decorative, a
description that is only a file name, and pictures in master pages (styles.xml) are not read.

The download (`coglossa.export.odf`) walks the file the same way (`walk`), so the n-th unit it
finds is the one the n-th block was read from, and writes the translation in its place."""

import dataclasses
import io
import re
import zipfile
from collections import Counter
from pathlib import Path
from typing import Any

from lxml import etree

from coglossa.ingest.base import (
    IngestError,
    alt_text,
    check_office_file,
    error_reason,
    file_sha256,
    password_advice,
    unread_notices,
    xml_parser,
)
from coglossa.schema import (
    Block,
    BlockKind,
    InlineMark,
    MarkKind,
    Provenance,
    Region,
    SourceDocument,
    TableCellPosition,
)
from coglossa.segment.markup import (
    MarkKey,
    join_marked,
    link_target,
    marks_from_keys,
    strip_marked,
)

NS = {
    "office": "urn:oasis:names:tc:opendocument:xmlns:office:1.0",
    "style": "urn:oasis:names:tc:opendocument:xmlns:style:1.0",
    "text": "urn:oasis:names:tc:opendocument:xmlns:text:1.0",
    "table": "urn:oasis:names:tc:opendocument:xmlns:table:1.0",
    "draw": "urn:oasis:names:tc:opendocument:xmlns:drawing:1.0",
    "fo": "urn:oasis:names:tc:opendocument:xmlns:xsl-fo-compatible:1.0",
    "xlink": "http://www.w3.org/1999/xlink",
    "presentation": "urn:oasis:names:tc:opendocument:xmlns:presentation:1.0",
    "officeooo": "http://openoffice.org/2009/office",
    "calcext": "urn:org:documentfoundation:names:experimental:calc:xmlns:calcext:1.0",
    "manifest": "urn:oasis:names:tc:opendocument:xmlns:manifest:1.0",
    "svg": "urn:oasis:names:tc:opendocument:xmlns:svg-compatible:1.0",
    "loext": "urn:org:documentfoundation:names:experimental:office:xmlns:loext:1.0",
}


def q(name: str) -> str:
    """ "text:p" as lxml names it."""
    prefix, local = name.split(":")
    return f"{{{NS[prefix]}}}{local}"


@dataclasses.dataclass(frozen=True)
class OdfFormat:
    format: str
    extension: str
    app: str  # what messages call the file: "an OpenDocument text file"
    body: str  # the element under office:body that holds the content


ODT = OdfFormat("odt", ".odt", "OpenDocument text", "office:text")
ODS = OdfFormat("ods", ".ods", "OpenDocument spreadsheet", "office:spreadsheet")
ODP = OdfFormat("odp", ".odp", "OpenDocument presentation", "office:presentation")
FORMATS = {f.format: f for f in (ODT, ODS, ODP)}
EDITOR = "LibreOffice"  # the program a refusal says to open the file in
CONTENT, STYLES, MANIFEST = "content.xml", "styles.xml", "META-INF/manifest.xml"
_CHART_TYPE = "application/vnd.oasis.opendocument.chart"

P, H, SPAN, A = q("text:p"), q("text:h"), q("text:span"), q("text:a")
S, TAB, LINE_BREAK = q("text:s"), q("text:tab"), q("text:line-break")
NOTE = q("text:note")
TABLE, ROW, CELL, COVERED = (
    q("table:table"),
    q("table:table-row"),
    q("table:table-cell"),
    q("table:covered-table-cell"),
)
_ROW_GROUPS = {q("table:table-header-rows"), q("table:table-rows"), q("table:table-row-group")}
_LIST_ITEMS = {q("text:list-item"), q("text:list-header")}
_DRAW = NS["draw"]
_ANNOTATIONS = {q("office:annotation"), q("officeooo:annotation")}
# A comment's author and date (dc:creator, dc:date, meta:date-string), which stay as written
_COMMENT_INFO = (
    "{http://purl.org/dc/elements/1.1/}",
    "{urn:oasis:names:tc:opendocument:xmlns:meta:1.0}",
)
_OBJECTS = {q("draw:object"), q("draw:object-ole")}
_INDEX_BODY = q("text:index-body")
# A drawing object's alt text (CGL-197): (element, what a locator calls it)
_ALT = {q("svg:title"): "alt title", q("svg:desc"): "alt text"}
_DECORATIVE = q("loext:decorative")
STYLE_NAME, HREF = q("text:style-name"), q("xlink:href")
VALUE_TYPE, FORMULA = q("office:value-type"), q("table:formula")
# Inside a paragraph: what holds no text and stays in the paragraph when its text is replaced
# (notes, pictures and boxes, comments, bookmarks and other marks)
_KEPT = (
    {
        q(f"text:{name}")
        for name in (
            "note",
            "bookmark",
            "bookmark-start",
            "bookmark-end",
            "reference-mark",
            "reference-mark-start",
            "reference-mark-end",
            "soft-page-break",
            "change",
            "change-start",
            "change-end",
            "toc-mark",
            "toc-mark-start",
            "toc-mark-end",
            "alphabetical-index-mark",
            "alphabetical-index-mark-start",
            "alphabetical-index-mark-end",
            "user-index-mark",
            "user-index-mark-start",
            "user-index-mark-end",
        )
    }
    | _ANNOTATIONS
    | {q("office:annotation-end")}
)
# Between paragraphs: what holds no text to translate (deleted text kept by tracked changes,
# declarations, forms, a spreadsheet's validation messages, a presentation's footer texts)
# A tracked change's marks: a paragraph holding one keeps its text, since moving the marks out of
# its words would change what accepting or rejecting the change does (rejecting an insertion
# could delete original text)
_CHANGES = {q("text:change"), q("text:change-start"), q("text:change-end")}
_SKIPPED = (
    {
        q(name)
        for name in (
            "text:tracked-changes",
            "office:forms",
            "table:content-validations",
            "table:named-expressions",
            "table:database-ranges",
            "table:data-pilot-tables",
            "presentation:settings",
            "presentation:header-decl",
            "presentation:footer-decl",
            "presentation:date-time-decl",
            "draw:page-thumbnail",
        )
    }
    | _ANNOTATIONS
    | _OBJECTS
)
_FOOTERS = (q("presentation:header-decl"), q("presentation:footer-decl"))
_MASTER_PARTS = tuple(
    q(f"style:{name}")
    for name in ("header", "header-left", "header-first", "footer", "footer-left", "footer-first")
)
_LOOSE_SPACE = re.compile("[ \t\n\r]+")  # whitespace in the file's text, shown as one space
# What a paragraph's text may expand to (CGL-146). The unpacked size guard (`check_office_file`)
# bounds the file's XML, but a text:s says how many spaces it stands for, so a few bytes can
# claim a hundred, and a paragraph with marks keeps a look for each of its characters while it
# is read: unbounded, a 7 KB file took a minute and gigabytes. No line on a page holds more than
# about a hundred spaces, no real paragraph runs to a million characters, and no real file writes
# a million spaces as counts, so a file past either limit is refused as too large. Tabs and line
# breaks are one character each, and repeated table rows and cells are only counted.
_MAX_SPACES = 100  # a text:s that claims more is read as this many
_MAX_PARAGRAPH_CHARS = 1_000_000  # characters one paragraph may hold
_MAX_COUNTED_SPACES = 1_000_000  # spaces the text:s of one file may stand for, in all
_MAX_GRID = 50_000  # a table larger than this many cells gets no positions to rebuild it from
# What cannot be read, in the order a notice names it: (key, singular, plural)
_UNREADABLE = (
    ("chart", "chart", "charts"),
    ("object", "embedded object", "embedded objects"),
    ("comment", "comment", "comments"),
    ("box", "text box or shape", "text boxes and shapes"),
    ("index", "table of contents or index", "tables of contents and indexes"),
    ("furniture", "page header or footer", "page headers and footers"),
    ("footer", "slide footer", "slide footers"),
    (
        "field",
        "paragraph with a field (such as a page number or date)",
        "paragraphs with a field (such as a page number or date)",
    ),
    (
        "tracked",
        "paragraph with tracked changes (accept or reject them first)",
        "paragraphs with tracked changes (accept or reject them first)",
    ),
)

# The text properties marks come from: (ODF attribute, the key `Props` keeps it under)
_PROPERTY_ATTRS = (
    (q("fo:font-weight"), "weight"),
    (q("fo:font-style"), "style"),
    (q("style:text-underline-style"), "underline"),
    (q("style:text-position"), "position"),
)
Props = dict[str, str]


def _local(tag: Any) -> str:
    return tag.rsplit("}", 1)[-1] if isinstance(tag, str) else ""


def _count(element: Any, attr: str) -> int:
    """A repeat or span count; 1 when missing or not a number."""
    try:
        return max(1, int(element.get(q(attr), "1")))
    except ValueError:
        return 1


def column_letters(n: int) -> str:
    letters = ""
    while n:
        n, rest = divmod(n - 1, 26)
        letters = chr(65 + rest) + letters
    return letters


def has_letters(text: str) -> bool:
    return any(c.isalpha() for c in text)


def props_keys(props: Props) -> frozenset[MarkKey]:
    keys: set[MarkKey] = set()
    weight = props.get("weight", "")
    if weight == "bold" or (weight.isdigit() and int(weight) >= 600):
        keys.add((MarkKind.BOLD, None))
    if props.get("style") in ("italic", "oblique"):
        keys.add((MarkKind.ITALIC, None))
    if props.get("underline", "none") != "none":
        keys.add((MarkKind.UNDERLINE, None))
    position = (props.get("position") or "0%").split()[0]
    if position == "super" or (position.endswith("%") and _percent(position) > 0):
        keys.add((MarkKind.SUPERSCRIPT, None))
    elif position == "sub" or (position.endswith("%") and _percent(position) < 0):
        keys.add((MarkKind.SUBSCRIPT, None))
    return frozenset(keys)


def _percent(value: str) -> float:
    try:
        return float(value[:-1])
    except ValueError:
        return 0.0


class Styles:
    """The text and paragraph styles content.xml can name: its own automatic styles and the
    common styles in styles.xml."""

    def __init__(self, content: Any, styles: Any | None) -> None:
        self.automatic = content.find(q("office:automatic-styles"))
        self.common: dict[tuple[str, str], Any] = {}
        self.own: dict[tuple[str, str], Any] = {}
        if styles is not None:
            for s in styles.iterfind(f"{q('office:styles')}/{q('style:style')}"):
                self.common[(s.get(q("style:family"), ""), s.get(q("style:name"), ""))] = s
        if self.automatic is not None:
            for s in self.automatic.iterfind(q("style:style")):
                self.own[(s.get(q("style:family"), ""), s.get(q("style:name"), ""))] = s

    def get(self, family: str, name: str | None) -> Any | None:
        if name is None:
            return None
        return self.own.get((family, name), self.common.get((family, name)))

    def chain(self, family: str, name: str | None) -> list[Any]:
        """The style and the styles it is based on, nearest first."""
        out: list[Any] = []
        style = self.get(family, name)
        while style is not None and all(style is not s for s in out):
            out.append(style)
            parent = style.get(q("style:parent-style-name"))
            style = self.common.get((family, parent)) if parent else None
        return out

    def text_props(self, name: str | None) -> Props:
        props: Props = {}
        for style in reversed(self.chain("text", name)):
            text = style.find(q("style:text-properties"))
            if text is not None:
                for attr, key in _PROPERTY_ATTRS:
                    if text.get(attr) is not None:
                        props[key] = text.get(attr)
        return props

    def heading_level(self, name: str | None) -> int | None:
        """The level of a paragraph style that is a heading's (its outline level), 0 for a
        Title; None for any other."""
        for style in self.chain("paragraph", name):
            level = style.get(q("style:default-outline-level"))
            if level is not None:
                return int(level) if level.isdigit() else 1
            if style.get(q("style:name")) == "Title":
                return 0
        return None


@dataclasses.dataclass
class Inline:
    """A paragraph's text and marks, what it holds besides text, and how it looks."""

    text: str
    marks: list[InlineMark]
    kept: list[Any]  # elements that stay when its text is replaced, in order
    field: bool  # it holds a field or an internal link: its text is left as it is
    base: str | None = None  # the style of the span its first character is in
    off: set[str] = dataclasses.field(default_factory=set)  # properties a span turned off
    tracked: bool = False  # it holds a tracked change's mark: its text is left as it is


class TooLarge(Exception):
    """The file's text expands past a limit above; `walk` refuses the file as too large."""


@dataclasses.dataclass
class Budget:
    """What one file's paragraphs have used of `_MAX_COUNTED_SPACES`."""

    spaces: int = 0


def read_inline(p: Any, styles: Styles, budget: Budget) -> Inline:
    """The paragraph's text ("\\n" for a line break), its marks, without surrounding space.
    Spaces in the file's text collapse to one, as the office programs show them. Raises
    `TooLarge` past the paragraph's or the file's limit (`budget`)."""
    pieces: list[tuple[str, frozenset[MarkKey]]] = []  # runs of text in one look, not empty
    kept: list[Any] = []
    state: dict[str, Any] = {"field": False, "tracked": False, "base": None, "off": set()}
    size = 0

    def add(text: str | None, keys: frozenset[MarkKey], span: str | None, loose: bool) -> None:
        nonlocal size
        if loose and text:  # a run of whitespace is one space, none after a space
            text = _LOOSE_SPACE.sub(" ", text)
            if text[0] == " " and pieces and pieces[-1][0][-1] == " ":
                text = text[1:]
        if not text:
            return
        if size + len(text) > _MAX_PARAGRAPH_CHARS:
            raise TooLarge(f"a paragraph of more than {_MAX_PARAGRAPH_CHARS:,} characters")
        if state["base"] is None and not text.isspace():
            state["base"] = span or ""
        pieces.append((text, keys))
        size += len(text)

    def walk(element: Any, props: Props, href: str | None, span: str | None) -> None:
        keys = props_keys(props) | ({(MarkKind.LINK, href)} if href else set())
        add(element.text, frozenset(keys), span, True)
        for child in element:
            tag = child.tag
            if tag == SPAN:
                name = child.get(STYLE_NAME)
                own = styles.text_props(name)
                for key, value in own.items():
                    if not props_keys({key: value}):
                        state["off"].add(key)
                walk(child, {**props, **own}, href, name or span)
            elif tag == A:
                target = link_target(child.get(HREF))
                if target is None:
                    state["field"] = True  # a link inside the document, or to a file
                walk(child, props, target or href, span)
            elif tag == S:
                spaces = min(_count(child, "text:c"), _MAX_SPACES)
                budget.spaces += spaces
                if budget.spaces > _MAX_COUNTED_SPACES:
                    raise TooLarge(f"more than {_MAX_COUNTED_SPACES:,} spaces written as a count")
                add(" " * spaces, frozenset(keys), span, False)
            elif tag == TAB:
                add("\t", frozenset(keys), span, False)
            elif tag == LINE_BREAK:
                add("\n", frozenset(keys), span, False)
            elif tag in _KEPT or _is_drawing(child):
                kept.append(child)
                state["tracked"] |= tag in _CHANGES
            elif isinstance(tag, str):  # a field, or something else that is not plain text
                state["field"] = True
            add(child.tail, frozenset(keys), span, True)

    walk(p, {}, None, None)
    text = "".join(t for t, _ in pieces)
    marks: list[InlineMark] = []
    if any(k for _, k in pieces):
        marks = marks_from_keys(text, [k for t, k in pieces for _ in t])
    text, marks = strip_marked(text, marks)
    base = state["base"] or None
    return Inline(text, marks, kept, state["field"], base, state["off"], state["tracked"])


@dataclasses.dataclass
class Unit:
    """What one block was read from: a paragraph, or a spreadsheet cell and its paragraphs."""

    element: Any  # the text:p or text:h, or the table:table-cell
    paragraphs: list[Any]  # the paragraphs its text comes from (a cell may have several)
    inline: Inline
    kind: BlockKind
    locator: str
    level: int | None = None
    cell: TableCellPosition | None = None
    region: Region | None = None
    note: str | None = None
    note_refs: list[str] = dataclasses.field(default_factory=list)


@dataclasses.dataclass(frozen=True)
class _Context:
    where: str = ""  # the locator's start: "slide 2", "table 1 row 2 col 1", "footnote 1"
    region: Region | None = None
    note: str | None = None
    cell: TableCellPosition | None = None
    tabled: bool = False  # in a table cell (whose position is known only in a small table)
    listed: bool = False
    title: bool = False  # a presentation's title frame


def _join(*parts: str) -> str:
    return ", ".join(p for p in parts if p)


class _Walker:
    def __init__(self, fmt: OdfFormat, styles: Styles) -> None:
        self.fmt = fmt
        self.styles = styles
        self.units: list[Unit] = []
        self.unread: Counter[str] = Counter()
        self.paragraphs = 0
        self.tables = 0
        self.boxes = 0
        self.alts = 0  # alt texts read: they number their own locators (CGL-197)
        self.comments = 0  # comments read: likewise (CGL-202)
        self.notes: list[tuple[Any, _Context]] = []
        self.budget = Budget()

    def body(self, body: Any) -> None:
        if self.fmt is ODS:
            for sheet in body.iterchildren(TABLE):
                self._sheet(sheet)
            return
        if self.fmt is ODP:
            for n, page in enumerate(body.iterchildren(q("draw:page")), 1):
                self._container(page, _Context(where=f"slide {n}"))
                notes = page.find(q("presentation:notes"))
                if notes is not None:
                    self._container(notes, _Context(where=f"slide {n} notes"))
                for annotation in page.iterchildren(*_ANNOTATIONS):
                    self._comment(annotation, f"slide {n}")
            return
        self._container(body, _Context())
        for note, ctx in self.notes:
            self._container(note.find(q("text:note-body")), ctx)

    def _container(self, element: Any, ctx: _Context) -> None:
        if element is None:
            return
        for child in element:
            tag = child.tag
            if tag in (P, H):
                self._paragraph(child, ctx)
            elif tag == TABLE:
                self._table(child, ctx)
            elif tag in _LIST_ITEMS:
                self._container(child, dataclasses.replace(ctx, listed=True))
            elif tag == _INDEX_BODY:
                self.unread["index"] += 1
            elif tag in _ALT:
                self._alt(child, ctx.where)
            elif tag in _SKIPPED or tag == q("presentation:notes"):
                continue  # notes are read after their slide
            elif not isinstance(tag, str) or _local(tag).endswith(("-source", "-decls")):
                continue  # comments, processing instructions, index templates, declarations
            elif tag == q("draw:frame") and child.get(q("presentation:class")) == "title":
                self._container(child, dataclasses.replace(ctx, title=True))
            else:  # lists, sections, frames, text boxes, shapes, groups
                self._container(child, ctx)

    def _kind(self, p: Any, ctx: _Context) -> tuple[BlockKind, int | None]:
        if ctx.region is not None:
            return BlockKind.FOOTNOTE, None
        if ctx.tabled:
            return BlockKind.TABLE_CELL, None
        if ctx.title:
            return BlockKind.HEADING, 1
        if p.tag == H:
            level = p.get(q("text:outline-level"), "1")
            return BlockKind.HEADING, int(level) if level.isdigit() else 1
        level = self.styles.heading_level(p.get(STYLE_NAME))
        if level is not None:
            return BlockKind.HEADING, level
        return (BlockKind.LIST_ITEM if ctx.listed else BlockKind.PARAGRAPH), None

    def _paragraph(self, p: Any, ctx: _Context) -> None:
        self.paragraphs += 1
        inline = read_inline(p, self.styles, self.budget)
        refs: list[str] = []
        for element in inline.kept:
            if element.tag == NOTE:
                mark = (element.findtext(q("text:note-citation")) or "").strip()
                endnote = element.get(q("text:note-class")) == "endnote"
                region = Region.ENDNOTE if endnote else Region.FOOTNOTE
                where = f"{region.value} {mark}" if mark else region.value
                self.notes.append(
                    (element, _Context(where=where, region=region, note=mark or None))
                )
                if mark:
                    refs.append(mark)
        if inline.tracked or inline.field:
            if has_letters(inline.text):
                self.unread["tracked" if inline.tracked else "field"] += 1
        elif inline.text:
            kind, level = self._kind(p, ctx)
            self.units.append(
                Unit(
                    element=p,
                    paragraphs=[p],
                    inline=inline,
                    kind=kind,
                    locator=_join(ctx.where, f"paragraph {self.paragraphs}"),
                    level=level,
                    cell=ctx.cell,
                    region=ctx.region,
                    note=ctx.note,
                    note_refs=refs,
                )
            )
        for element in inline.kept:  # comments (CGL-202), text boxes and shapes follow it
            if element.tag in _ANNOTATIONS:
                self._comment(element, ctx.where)
            elif _is_drawing(element):
                self.boxes += 1
                inner = dataclasses.replace(ctx, where=_join(ctx.where, f"text box {self.boxes}"))
                self._container(element, dataclasses.replace(inner, title=False, listed=False))

    def _alt(self, element: Any, where: str) -> None:
        """A drawing object's svg:title or svg:desc, unless it is decorative (CGL-197)."""
        parent = element.getparent()
        if not _is_drawing(parent) or parent.get(_DECORATIVE) == "true":
            return
        text = alt_text("".join(element.itertext()))
        if text is None:
            return
        self.alts += 1
        locator = _join(where, f"{_ALT[element.tag]} {self.alts}")
        inline = Inline(text, [], [], False)
        self.units.append(Unit(element, [], inline, BlockKind.ALT_TEXT, locator))

    def _comment(self, annotation: Any, where: str) -> None:
        """A comment's paragraphs, as one passage (CGL-202): unless it holds anything else (a
        list, a field, a tracked change), which the notices then name."""
        paragraphs = []
        for child in annotation:
            if child.tag in (P, H):
                paragraphs.append(child)
            elif isinstance(child.tag, str) and child.tag.startswith(_COMMENT_INFO):
                continue  # its author and date
            elif isinstance(child.tag, str):
                return
        inlines = [read_inline(p, self.styles, self.budget) for p in paragraphs]
        if any(i.tracked or i.field for i in inlines):
            return
        text, marks = strip_marked(*join_marked([(i.text, i.marks) for i in inlines], "\n"))
        if not has_letters(text):
            return
        self.comments += 1
        kept = [k for i in inlines for k in i.kept]
        base = next((i.base for i in inlines if i.text), None)
        inline = Inline(text, marks, kept, False, base, set().union(*(i.off for i in inlines)))
        locator = _join(where, f"comment {self.comments}")
        self.units.append(Unit(annotation, paragraphs, inline, BlockKind.COMMENT, locator))

    def _sheet_alts(self, element: Any, where: str) -> None:
        """The alt text of a sheet's drawing objects, in the order the sheet holds them; not
        in comments or anything else left out."""
        for child in element:
            if child.tag in _SKIPPED:
                continue
            if child.tag in _ALT:
                self._alt(child, where)
            else:
                self._sheet_alts(child, where)

    def _table(self, table: Any, ctx: _Context) -> None:
        self.tables += 1
        number = self.tables
        cells, rows, cols = _grid(table)
        positioned = rows * cols <= _MAX_GRID
        for tc, row, col in cells:
            if not text_cell(tc):
                continue
            position = (
                TableCellPosition(
                    table=number,
                    rows=rows,
                    cols=cols,
                    row=row,
                    col=col,
                    # a span past the table's edge ends at it (the Word download merges to it)
                    row_span=min(_count(tc, "table:number-rows-spanned"), rows - row + 1),
                    col_span=min(_count(tc, "table:number-columns-spanned"), cols - col + 1),
                    parent=ctx.cell,
                )
                if positioned
                else None
            )
            where = _join(ctx.where, f"table {number} row {row} col {col}")
            cell = position if position is not None else ctx.cell
            self._container(
                tc, _Context(where=where, region=ctx.region, note=ctx.note, cell=cell, tabled=True)
            )

    def _sheet(self, sheet: Any) -> None:
        name = sheet.get(q("table:name"), "")
        cells, _, _ = _grid(sheet)
        for tc, row, col in cells:
            if not text_cell(tc):
                continue
            paragraphs = list(tc.iterchildren(P, H))
            inlines = [read_inline(p, self.styles, self.budget) for p in paragraphs]
            text, marks = strip_marked(*join_marked([(i.text, i.marks) for i in inlines], "\n"))
            if not has_letters(text):
                continue
            if any(i.tracked or i.field for i in inlines):
                self.unread["tracked" if any(i.tracked for i in inlines) else "field"] += 1
                continue
            inline = Inline(
                text,
                marks,
                [k for i in inlines for k in i.kept],
                False,
                next((i.base for i in inlines if i.text), None),
                set().union(*(i.off for i in inlines)),
            )
            locator = f"sheet '{name}', cell {column_letters(col)}{row}"
            self.units.append(Unit(tc, paragraphs, inline, BlockKind.TABLE_CELL, locator))
        self._sheet_alts(sheet, f"sheet '{name}'")
        for tc, row, col in cells:  # CGL-202: on any cell, text or not
            for annotation in tc.iterchildren(*_ANNOTATIONS):
                self._comment(annotation, f"sheet '{name}', cell {column_letters(col)}{row}")


def text_cell(tc: Any) -> bool:
    """A cell whose text is its value: not a number, date or other value, nor a formula."""
    return tc.get(VALUE_TYPE) in (None, "string") and tc.get(FORMULA) is None


def _rows(table: Any) -> Any:
    for child in table:
        if child.tag == ROW:
            yield child
        elif child.tag in _ROW_GROUPS:
            yield from _rows(child)


def _grid(table: Any) -> tuple[list[tuple[Any, int, int]], int, int]:
    """Each cell of a table with its row and column (repeated rows and cells counted), and the
    number of rows and columns."""
    cells: list[tuple[Any, int, int]] = []
    row = cols = 0
    for tr in _rows(table):
        col = 0
        for tc in tr:
            if tc.tag == CELL:
                cells.append((tc, row + 1, col + 1))
            if tc.tag in (CELL, COVERED):
                col += _count(tc, "table:number-columns-repeated")
        cols = max(cols, col)
        row += _count(tr, "table:number-rows-repeated")
    return cells, row, cols


@dataclasses.dataclass
class OdfDocument:
    """content.xml and styles.xml, read; and what the manifest says each part is."""

    content: Any
    styles: Any | None
    media_types: dict[str, str]


def read_package(data: bytes, name: str, fmt: OdfFormat) -> OdfDocument:
    """The file's parts; a password-protected file is refused, and so is one that is not the
    kind of OpenDocument file its extension says."""
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            names = set(z.namelist())
            media: dict[str, str] = {}
            if MANIFEST in names:
                manifest = etree.fromstring(z.read(MANIFEST), xml_parser())
                for entry in manifest.iter(q("manifest:file-entry")):
                    if entry.find(q("manifest:encryption-data")) is not None:
                        raise IngestError(
                            f"{name} is password-protected, so it can't be read; "
                            f"{password_advice(EDITOR, fmt.extension)}"
                        )
                    path = entry.get(q("manifest:full-path"), "")
                    media[path.rstrip("/")] = entry.get(q("manifest:media-type"), "")
            content = etree.fromstring(z.read(CONTENT), xml_parser())
            styles = etree.fromstring(z.read(STYLES), xml_parser()) if STYLES in names else None
    except IngestError:
        raise
    except (zipfile.BadZipFile, KeyError, ValueError, EOFError, etree.XMLSyntaxError) as e:
        raise IngestError(f"{name} is not a readable {fmt.app} file ({error_reason(e)})") from e
    if body_of(content, fmt) is None:
        raise IngestError(f"{name} is not a readable {fmt.app} file")
    return OdfDocument(content, styles, media)


def body_of(content: Any, fmt: OdfFormat) -> Any | None:
    body = content.find(q("office:body"))
    return None if body is None else body.find(q(fmt.body))


def walk(document: OdfDocument, name: str, fmt: OdfFormat) -> tuple[list[Unit], Counter[str]]:
    """Every unit with text in reading order, and what could not be read."""
    walker = _Walker(fmt, Styles(document.content, document.styles))
    body = body_of(document.content, fmt)
    try:
        walker.body(body)
        _count_unread(walker.unread, document, body, fmt)
        walker.unread["comment"] -= walker.comments
    except TooLarge as e:  # the wording of the unpacked size guard (`check_office_file`)
        raise IngestError(
            f"{name} is too large to translate once unpacked ({e}); split it into smaller "
            "files and try again"
        ) from e
    except Exception as e:  # malformed content in a file that opens
        raise IngestError(
            f"{name} is not a readable {fmt.app} file: part of it is damaged ({error_reason(e)})"
        ) from e
    return walker.units, walker.unread


def _count_unread(unread: Counter[str], document: OdfDocument, body: Any, fmt: OdfFormat) -> None:
    for element in body.iter(*_OBJECTS):
        target = (element.get(HREF) or "").removeprefix("./").rstrip("/")
        chart = document.media_types.get(target) == _CHART_TYPE
        unread["chart" if chart else "object"] += 1
    # the comments with words; those read are taken off (CGL-202)
    unread["comment"] += sum(
        1 for a in body.iter(*_ANNOTATIONS) if any(_words(p) for p in a.iter(P, H))
    )
    if fmt is ODS:  # a sheet's text boxes and shapes, outermost ones
        shapes = (e for e in body.iter(f"{{{_DRAW}}}*") if not _is_drawing(e.getparent()))
        unread["box"] += sum(1 for e in shapes if any(_words(p) for p in e.iter(P, H)))
    if fmt is ODP:
        unread["footer"] += sum(1 for e in body.iter(*_FOOTERS) if _words(e))
    elif document.styles is not None:
        unread["furniture"] += _furniture(document)


def _is_drawing(element: Any) -> bool:
    return isinstance(element.tag, str) and element.tag.startswith(f"{{{_DRAW}}}")


def _words(element: Any) -> bool:
    return has_letters("".join(element.itertext()))


def _furniture(document: OdfDocument) -> int:
    """The page headers and footers with words of the master pages the document uses."""
    styles = document.styles
    masters = list(styles.iterfind(f"{q('office:master-styles')}/{q('style:master-page')}"))
    if not masters:
        return 0
    used = {masters[0].get(q("style:name"))}  # the first is the default page style
    for root in (document.content, styles):
        used |= {
            v for v in root.xpath("//@style:master-page-name", namespaces=NS) if isinstance(v, str)
        }
    count = 0
    for master in masters:
        if master.get(q("style:name")) not in used:
            continue
        for part in master.iterchildren(*_MASTER_PARTS):
            if part.get(q("style:display")) != "false" and _words(part):
                count += 1
    return count


def notices(unread: Counter[str]) -> list[str]:
    return unread_notices((unread[key], one, many) for key, one, many in _UNREADABLE)


class _OdfIngestor:
    fmt: OdfFormat

    def ingest(self, path: Path) -> SourceDocument:
        check_office_file(path, self.fmt.app, self.fmt.extension, EDITOR)
        document = read_package(path.read_bytes(), path.name, self.fmt)
        units, unread = walk(document, path.name, self.fmt)
        blocks = [
            Block(
                id=f"b{i + 1}",
                kind=u.kind,
                text=u.inline.text,
                provenance=Provenance(
                    source_path=str(path),
                    index=i,
                    locator=u.locator,
                    level=u.level,
                    region=u.region,
                    cell=u.cell,
                    note=u.note,
                    note_refs=u.note_refs,
                    marks=u.inline.marks,
                    separate=u.kind in (BlockKind.ALT_TEXT, BlockKind.COMMENT),  # CGL-197, 202
                ),
            )
            for i, u in enumerate(units)
        ]
        return SourceDocument(
            source_path=str(path),
            format=self.fmt.format,
            sha256=file_sha256(path),
            blocks=blocks,
            notices=notices(unread),
        )


class OdtIngestor(_OdfIngestor):
    fmt, format, extensions = ODT, ODT.format, (ODT.extension,)


class OdsIngestor(_OdfIngestor):
    fmt, format, extensions = ODS, ODS.format, (ODS.extension,)


class OdpIngestor(_OdfIngestor):
    fmt, format, extensions = ODP, ODP.format, (ODP.extension,)
