"""DOCX ingestion in reading order (CGL-87).

Reading order: the page headers first, then the body in document order, then the footnotes, the
endnotes and the page footers. In the body a text box follows the paragraph it is anchored in, a
nested table sits in place inside its cell, and text in content controls and tracked insertions
is read where it stands (tracked deletions are not). Notes come after the body, not after their
reference, so a sentence is never split by its note: footnotes are numbered 1, 2, … and endnotes
i, ii, … in the order they are first cited, a block that cites one records its mark
(`note_refs`) and each note's blocks carry it (`note`). A header or footer that another section
repeats exactly is read once. Table rows and cells in content controls are read. Charts,
diagrams, embedded objects and documents, equations and comments cannot be read: the
document's notices name them (a document notice, not a run error). Bold, italic, underlined,
superscript and subscript runs (set on the run or by its character style and the styles that
one is based on) and links to web and mail addresses (hyperlinks, and HYPERLINK fields since
CGL-129) are recorded as the block's marks (CGL-108). A picture's (or another drawing object's)
title and description (its alt text, wp:docPr, CGL-197) are blocks of their own after the
paragraph, or the cell, it is in, unless it is marked decorative or the description is only a
file name; the copy of a drawing object kept for older readers (mc:Fallback, CGL-213) and
pictures only in old-style (VML) markup are not read.

With an ocr role the pictures themselves are found too (CGL-241, `read_with_pictures`): each
non-decorative picture, after its alt text, so the text a model reads in it comes where the
picture is. Those in a drawing group or canvas, and those that fill a shape, are found one by one
(CGL-259), after the alt text of the whole drawing. A picture in old-style markup or linked from
another file is named, not read.

The Word download that writes the translation back into the original (CGL-240,
`coglossa.export.docx_file`) walks the file as it was read (`walk`), and each block's `Source` says
which paragraphs it came from. A paragraph it can't write back safely is marked here
(`word_kept`), so the notice about it and the download can't disagree."""

import dataclasses
import re
from collections import Counter
from collections.abc import Callable, Iterator
from functools import cache
from pathlib import Path
from typing import IO, Any

import docx
from docx.enum.style import WD_STYLE_TYPE
from docx.opc.constants import RELATIONSHIP_TYPE as RT
from docx.oxml import parse_xml
from docx.oxml.ns import qn
from docx.text.run import Run
from lxml import etree

from coglossa.ingest.base import (
    UNREAD_PREFIX,
    IngestError,
    alt_text,
    check_office_file,
    file_sha256,
    is_decorative,
    is_scene_break,
)
from coglossa.ingest.pictures import EmbeddedPicture, picture_key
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

_NS = {
    "w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main",
    "mc": "http://schemas.openxmlformats.org/markup-compatibility/2006",
    "c": "http://schemas.openxmlformats.org/drawingml/2006/chart",
    "dgm": "http://schemas.openxmlformats.org/drawingml/2006/diagram",
    "m": "http://schemas.openxmlformats.org/officeDocument/2006/math",
    "r": "http://schemas.openxmlformats.org/officeDocument/2006/relationships",
    "wp": "http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing",
    "a": "http://schemas.openxmlformats.org/drawingml/2006/main",
    "pic": "http://schemas.openxmlformats.org/drawingml/2006/picture",
    "wps": "http://schemas.microsoft.com/office/word/2010/wordprocessingShape",
    "wpg": "http://schemas.microsoft.com/office/word/2010/wordprocessingGroup",
    "v": "urn:schemas-microsoft-com:vml",
}
# A drawing object's alt text, in the order it is read: (attribute, what its locator calls it)
ALT = (("title", "alt title"), ("descr", "alt text"))
_P, _TBL, _SDT, _SDT_CONTENT = qn("w:p"), qn("w:tbl"), qn("w:sdt"), qn("w:sdtContent")
_CUSTOM_XML, _ALT_CHUNK = qn("w:customXml"), qn("w:altChunk")
_TR, _TC = qn("w:tr"), qn("w:tc")
_PICT = qn("w:pict")
_ALTERNATE = f"{{{_NS['mc']}}}AlternateContent"
# What a drawing object holds, under its wp:inline or wp:anchor (CGL-241): a picture, a shape, a
# group or a canvas; and the properties of its own that each thing in it has (CGL-259)
_DRAWN = "./a:graphic/a:graphicData/*"
_OWN_PROPERTIES = "./pic:nvPicPr/pic:cNvPr | ./wps:cNvPr | ./wpg:cNvPr"
_BLIP = qn("a:blip")
# Not a drawing object's own pictures: its text boxes' (read with their paragraphs), the copy
# for older readers, and a hidden fill Office keeps
_NOT_DRAWN = {qn("w:txbxContent"), f"{{{_NS['mc']}}}Fallback", qn("a:extLst")}
# What shows a picture in old-style markup (w:pict): the picture, or a shape's fill
_OLD_PICTURE = "*[self::v:imagedata or self::v:fill[@r:id and @type!='pattern']]"
_LIVE = "[not(ancestor::w:del) and not(ancestor::w:moveFrom)]"
_HEADING_RE = re.compile(r"heading\s*(\d+)")
# A HYPERLINK field's instruction and its address: `HYPERLINK "https://…" \o "tip"`
_HYPERLINK_FIELD = re.compile(r'\s*HYPERLINK\s+(?:"([^"]*)"|([^\s"\\]\S*))', re.IGNORECASE)
# Its switches for a tooltip and for the frame it opens in, each with a quoted value that may hold
# an escaped quote, and the hyperlink's own settings for them
_LINK_SWITCH = re.compile(r'\\([ot])\s+"((?:[^"\\]|\\.)*)"', re.IGNORECASE)
_LINK_SETTINGS = {"o": qn("w:tooltip"), "t": qn("w:tgtFrame")}
_FLD_CHAR, _INSTR_TEXT = qn("w:fldChar"), qn("w:instrText")
_BR, RPR = qn("w:br"), qn("w:rPr")
# What a run holds of a paragraph's words and its links' fields, which a translation replaces;
# anything else in a run (a picture, a note's mark, a page break) stays in it (CGL-240)
_WORDS = {
    _FLD_CHAR,
    _INSTR_TEXT,
    *map(
        qn,
        ("w:t", "w:tab", "w:cr", "w:noBreakHyphen", "w:softHyphen", "w:lastRenderedPageBreak"),
    ),
}
# What a translation can't be written around (CGL-240): tracked changes, content controls and
# other markup inside the paragraph, equations, symbols from a symbol font, position tabs and
# phonetic guides
_UNWRITABLE = "*[{}]".format(
    " or ".join(
        f"self::{tag}"
        for tag in (
            *("w:ins", "w:del", "w:moveFrom", "w:moveTo", "w:rPrChange"),
            *("w:sdt", "w:smartTag", "w:customXml", "m:oMath", "w:sym", "w:ptab", "w:ruby"),
        )
    )
)
# Fonts that draw signs in place of letters, and the characters such a font has of its own: a
# translation that took the look of these words could not be read
_SYMBOL_FONTS = {
    *("symbol", "webdings", "wingdings", "wingdings 2", "wingdings 3"),
    *("zapf dingbats", "zapfdingbats", "marlett", "mt extra"),
}
_SYMBOL = re.compile("[\uf000-\uf0ff]")
# A content control Word fills in again from the file's data, around the paragraph
_BOUND = "boolean(ancestor::w:sdt[w:sdtPr/*[local-name() = 'dataBinding']])"
_RUN_MARKS = (
    ("bold", MarkKind.BOLD),
    ("italic", MarkKind.ITALIC),
    ("underline", MarkKind.UNDERLINE),
    ("superscript", MarkKind.SUPERSCRIPT),
    ("subscript", MarkKind.SUBSCRIPT),
)

# What cannot be read, in the order a notice names it: (singular, plural, XPath under a paragraph)
_UNREADABLE = (
    ("chart", "charts", "c:chart"),
    ("diagram", "diagrams", "dgm:relIds"),
    ("embedded object", "embedded objects", "w:object"),
    ("embedded document", "embedded documents", None),  # w:altChunk, a block of its own
    ("equation", "equations", "m:oMath[not(ancestor::m:oMath)]"),
    ("comment", "comments", None),  # in the comments part
)
_ROMAN = (
    (1000, "m"),
    (900, "cm"),
    (500, "d"),
    (400, "cd"),
    (100, "c"),
    (90, "xc"),
    (50, "l"),
    (40, "xl"),
    (10, "x"),
    (9, "ix"),
    (5, "v"),
    (4, "iv"),
    (1, "i"),
)


@cache
def _compiled(path: str) -> etree.XPath:
    return etree.XPath(path, namespaces=_NS)


def _xpath(element: Any, path: str) -> Any:
    return _compiled(path)(element)


def _blips(element: Any) -> Iterator[Any]:
    """The pictures a drawing object shows, in document order, a shape's picture fill too
    (CGL-259); not what is marked decorative in it."""
    for child in element.iterchildren("*"):  # not comments
        if child.tag == _BLIP:
            yield child
        elif child.tag not in _NOT_DRAWN and not any(
            is_decorative(own) for own in _xpath(child, _OWN_PROPERTIES)
        ):
            yield from _blips(child)


def _roman(n: int) -> str:
    out = ""
    for value, letters in _ROMAN:
        while n >= value:
            out, n = out + letters, n - value
    return out


def _paragraph_kind(style_name: str, text: str) -> BlockKind:
    style = style_name.lower()
    if style.startswith(("heading", "title")):
        return BlockKind.HEADING
    if is_scene_break(text):
        return BlockKind.BREAK
    if style.startswith("list"):
        return BlockKind.LIST_ITEM
    return BlockKind.PARAGRAPH


def _heading_level(style_name: str) -> int | None:
    style = style_name.lower()
    if style.startswith("title"):
        return 0
    match = _HEADING_RE.match(style)
    return int(match.group(1)) if match else None


def _field_target(instruction: str) -> str | None:
    """The address a HYPERLINK field's instruction links to, when a Word file may link to it."""
    match = _HYPERLINK_FIELD.match(instruction)
    return None if match is None else link_target(match.group(1) or match.group(2))


def is_words(child: Any) -> bool:
    """Whether a run's child is part of the paragraph's words (a line break is, a page or column
    break is not)."""
    return child.tag in _WORDS or (child.tag == _BR and child.type == "textWrapping")


def _web_field(instruction: str) -> bool:
    """A HYPERLINK field to a web address, with no place inside the page (\\l) to lose."""
    return _field_target(instruction) is not None and "\\l" not in instruction.lower()


def _other_field(runs: list[Any]) -> bool:
    """Whether the runs hold a complex field that is not one whole link to a web address around
    words alone."""
    instruction: str | None = None  # the open field's, so far
    for r in runs:
        for child in r:
            if child.tag == _FLD_CHAR:
                begins = child.get(qn("w:fldCharType")) == "begin"
                if begins != (instruction is None):
                    return True  # a field in a field, or the end of an earlier paragraph's
                if begins:
                    instruction = ""
                elif not _web_field(instruction or ""):
                    return True
                elif child.get(qn("w:fldCharType")) == "end":
                    instruction = None
            elif instruction is not None:
                if child.tag == _INSTR_TEXT:
                    instruction += child.text or ""
                elif child.tag != RPR and not is_words(child):
                    return True
    return instruction is not None


def _in_open_fields(root: Any) -> set[Any]:
    """The paragraphs that start inside a field an earlier paragraph opened (the entries of a
    table of contents)."""
    inside: set[Any] = set()
    depth = 0
    for element in root.iter(_P, _FLD_CHAR):
        if element.tag == _P:
            if depth:
                inside.add(element)
        elif element.get(qn("w:fldCharType")) == "begin":
            depth += 1
        elif element.get(qn("w:fldCharType")) == "end":
            depth = max(depth - 1, 0)
    return inside


def link_fields(runs: list[Any]) -> list[str | None]:
    """For each run, the instruction of the HYPERLINK complex field to a web address it shows the
    result of (begin, instruction, separate, result, end), the innermost one when fields are
    nested."""
    fields: list[list[Any]] = []  # [instruction so far, showing its result] for each open field
    out: list[str | None] = []
    for r in runs:
        for child in r:
            if child.tag == _INSTR_TEXT and fields and not fields[-1][1]:
                fields[-1][0] += child.text or ""
            elif child.tag == _FLD_CHAR:
                kind = child.get(qn("w:fldCharType"))
                if kind == "begin":
                    fields.append(["", False])
                elif kind == "separate" and fields:
                    fields[-1][1] = True
                elif kind == "end" and fields:
                    fields.pop()
        shown = (i for i, shows in reversed(fields) if shows)
        out.append(next((i for i in shown if _field_target(i) is not None), None))
    return out


def link_settings(instruction: str) -> dict[str, str]:
    """The tooltip and the target frame a HYPERLINK field's instruction gives its link, as the
    settings of a hyperlink (CGL-267)."""
    found = {}
    for switch, value in _LINK_SWITCH.findall(instruction):
        found[_LINK_SETTINGS[switch.lower()]] = re.sub(r"\\(.)", r"\1", value)
    return found


def _join(*parts: str | None) -> str | None:
    return ", ".join(p for p in parts if p) or None


def _plural_list(names: list[str]) -> str:
    return names[0] if len(names) == 1 else f"{', '.join(names[:-1])} and {names[-1]}"


def unread_notice(counts: Counter[str]) -> list[str]:
    names = [
        f"{counts[one]} {one if counts[one] == 1 else many}"
        for one, many, _ in _UNREADABLE
        if counts[one]
    ]
    return [f"{UNREAD_PREFIX}{_plural_list(names)}."] if names else []


def _related_part(part: Any, reltype: str) -> Any | None:
    for rel in part.rels.values():
        if rel.reltype == reltype and not rel.is_external:
            return rel.target_part
    return None


def _xml_of(part: Any) -> Any:
    element = getattr(part, "element", None)
    return element if element is not None else parse_xml(part.blob)


def _related_xml(part: Any, reltype: str) -> Any | None:
    target = _related_part(part, reltype)
    return None if target is None else _xml_of(target)


@dataclasses.dataclass(frozen=True)
class _Context:
    region: Region | None = None
    locator: str | None = None
    cell: TableCellPosition | None = None
    note: str | None = None  # the mark of the note being read


def _own(p: Any) -> str:
    """What an XPath step adds to find only the paragraph's own elements: not those of the
    paragraphs of its text boxes, nor of fallback copies (the old readers' duplicate of a text
    box)."""
    depth = int(_xpath(p, "count(ancestor-or-self::w:p)"))
    return f"[count(ancestor::w:p) = {depth} and not(ancestor::mc:Fallback)]"


def own_finder(p: Any) -> Callable[[str], list[Any]]:
    """Finds elements of the paragraph's own (`_own`) by XPath."""
    own = _own(p)
    return lambda path: _xpath(p, f".//{path}{own}")


@dataclasses.dataclass
class Source:
    """Where a block's text is in the file (CGL-240): its paragraphs, each with its own words as
    read (a cell's are one block, the empty ones too), or the drawing object whose title or
    description it is. `copies`: the same place in the headers or footers that repeat this one."""

    part: Any
    paragraphs: list[tuple[Any, str]] = dataclasses.field(default_factory=list)
    doc_pr: Any | None = None
    copies: list["Source"] = dataclasses.field(default_factory=list)


@dataclasses.dataclass
class _Paragraph:
    text: str
    refs: list[str]
    boxes: list[Any]
    marks: list[InlineMark] = dataclasses.field(default_factory=list)
    pictures: list[Any] = dataclasses.field(default_factory=list)  # their wp:docPr (CGL-197)
    kept: bool = False  # a translation can't be written back into it (CGL-240)


@dataclasses.dataclass
class _Cell:
    tc: Any
    row: int
    col: int
    col_span: int
    row_span: int = 1


def _shape(provenance: Provenance) -> tuple[Any, ...]:
    """Where a header or footer block sits, without the table numbering, which differs between
    two copies of the same header."""
    cell = provenance.cell
    position: list[tuple[int, ...]] = []
    while cell is not None:
        position.append((cell.rows, cell.cols, cell.row, cell.col, cell.row_span, cell.col_span))
        cell = cell.parent
    return (provenance.level, tuple(position), tuple(provenance.note_refs))


class Reader:
    def __init__(self, document: Any, source_path: str, *, pictures: bool = False) -> None:
        self.document = document
        self.source_path = source_path
        self.find_pictures = pictures  # CGL-241: with an ocr role
        self.embedded: list[EmbeddedPicture] = []
        self.images = 0  # pictures found, numbered apart from those whose alt text is read
        self.keys: dict[str, str] = {}  # picture_key by stored part: each is hashed once
        self.styles = {s.style_id: s.name for s in document.styles if s.style_id}
        default = document.styles.default(WD_STYLE_TYPE.PARAGRAPH)
        self.default_style = default.name if default is not None else ""
        self.blocks: list[Block] = []
        self.sources: list[Source] = []  # each block's (CGL-240)
        self.in_fields: dict[Any, set[Any]] = {}  # `_in_open_fields` by part's root
        self.unread: Counter[str] = Counter()
        self.marks: dict[tuple[str, str], str] = {}  # (note kind, note id) -> mark
        self.tables = 0
        self.text_boxes = 0
        self.pictures = 0  # drawing objects whose alt text is read (CGL-197)
        # header and footer parts already read, and the first block of each
        self.furniture: dict[tuple[Any, ...], int] = {}
        self.part = document.part  # the part being read, whose relationships links name
        by_type: dict[Any, dict[str, Any]] = {
            WD_STYLE_TYPE.CHARACTER: {},
            WD_STYLE_TYPE.PARAGRAPH: {},
        }
        for s in document.styles:
            by_type.setdefault(s.type, {})[s.style_id] = s
        self.char_styles = by_type[WD_STYLE_TYPE.CHARACTER]
        self.paragraph_styles = by_type[WD_STYLE_TYPE.PARAGRAPH]

    def read(self) -> None:
        self._page_furniture(Region.HEADER)
        self._container(self.document.element.body, _Context())
        self._notes("footnote", RT.FOOTNOTES, Region.FOOTNOTE)
        self._notes("endnote", RT.ENDNOTES, Region.ENDNOTE)
        self._page_furniture(Region.FOOTER)
        comments = _related_xml(self.document.part, RT.COMMENTS)
        if comments is not None:
            self.unread["comment"] += len(_xpath(comments, "./w:comment"))

    def _add(
        self,
        kind: BlockKind,
        text: str,
        ctx: _Context,
        *,
        paragraphs: list[tuple[Any, str]] | None = None,
        doc_pr: Any | None = None,
        **extra: Any,
    ) -> None:
        index = len(self.blocks)
        provenance = Provenance(
            source_path=self.source_path,
            index=index,
            locator=ctx.locator,
            region=ctx.region,
            cell=ctx.cell,
            note=ctx.note,
            **extra,
        )
        self.blocks.append(Block(id=f"b{index + 1}", kind=kind, text=text, provenance=provenance))
        self.sources.append(Source(self.part, paragraphs or [], doc_pr))

    def _mark(self, kind: str, note_id: str) -> str:
        key = (kind, note_id)
        if key not in self.marks:
            n = 1 + sum(1 for k, _ in self.marks if k == kind)
            self.marks[key] = str(n) if kind == "footnote" else _roman(n)
        return self.marks[key]

    def _children(self, element: Any, tags: tuple[str, ...] = (_P, _TBL)) -> list[Any]:
        """The children of `element` with one of `tags` (a container's paragraphs and tables, a
        table's rows or a row's cells), unwrapping content controls and custom XML."""
        out: list[Any] = []
        for child in element:
            if child.tag in tags:
                out.append(child)
            elif child.tag == _SDT:
                for content in child.iterchildren(_SDT_CONTENT):
                    out.extend(self._children(content, tags))
            elif child.tag == _CUSTOM_XML:
                out.extend(self._children(child, tags))
            elif child.tag == _ALT_CHUNK:
                self.unread["embedded document"] += 1
        return out

    def _paragraph(self, p: Any) -> _Paragraph:
        """The paragraph's own text, the notes it cites and its text boxes; what cannot be read
        is counted. Content of the paragraphs of its text boxes and of fallback copies is left
        out."""
        find, own = own_finder(p), _own(p)
        runs = find("w:r[not(ancestor::w:del) and not(ancestor::w:moveFrom)]")
        texts = [r.text for r in runs]
        fields = link_fields(runs)
        keys = [
            k
            for r, t, field in zip(runs, texts, fields, strict=True)
            for k in [self.format(r, field)] * len(t)
        ]
        text = "".join(texts)
        refs = [
            self._mark(ref.tag.rsplit("}", 1)[1].removesuffix("Reference"), ref.get(qn("w:id")))
            for ref in find("*[self::w:footnoteReference or self::w:endnoteReference]")
        ]
        for name, _, path in _UNREADABLE:
            if path is not None:
                self.unread[name] += len(find(path))
        return _Paragraph(
            text=text,
            refs=refs,
            boxes=find("w:txbxContent"),
            marks=marks_from_keys(text, keys) if any(keys) else [],
            # not a picture in deleted or moved-away text kept by tracked changes
            pictures=find("wp:docPr[not(ancestor::w:del) and not(ancestor::w:moveFrom)]")
            # CGL-241: old-style pictures, named when pictures are read; not a text box for the
            # pictures in it, which are its own paragraphs' (CGL-259)
            + (find(f"w:pict[.//{_OLD_PICTURE}{own}]{_LIVE}") if self.find_pictures else []),
            kept=bool(text.strip()) and self._unwritable(p, find, runs, texts),
        )

    def _unwritable(
        self, p: Any, find: Callable[[str], list[Any]], runs: list[Any], texts: list[str]
    ) -> bool:
        """Whether a translation can't take the place of the paragraph's words without losing
        something of the file (CGL-240): a field or a link other than one to a web address,
        what `_UNWRITABLE` lists, signs typed in a symbol font, words some of which are hidden,
        words with a copy for older readers, and a content control filled in from the file's
        data."""
        if find(_UNWRITABLE) or _xpath(p, _BOUND) or _other_field(runs):
            return True
        if not all(_web_field(f.get(qn("w:instr")) or "") for f in find("w:fldSimple")):
            return True
        if any(_xpath(h, ".//w:t") and not self._web_link(h) for h in find("w:hyperlink")):
            return True
        worded = [r for r, t in zip(runs, texts, strict=True) if t.strip()]
        if len({bool(Run(r, None).font.hidden) for r in worded}) > 1:
            return True
        if any(_SYMBOL.search(r.text) or self._font_name(r) in _SYMBOL_FONTS for r in worded):
            return True
        copied = find("mc:AlternateContent")
        if any(a in copied for r in worded for a in r.iterancestors(_ALTERNATE)):
            return True
        root = p.getroottree().getroot()
        if root not in self.in_fields:
            self.in_fields[root] = _in_open_fields(root)
        return p in self.in_fields[root]

    def _web_link(self, hyperlink: Any) -> bool:
        """A hyperlink to a web address, with no place inside the page to lose."""
        rel = self.part.rels.get(hyperlink.get(qn("r:id")) or "")
        if hyperlink.get(qn("w:anchor")) or hyperlink.get(qn("w:docLocation")):
            return False
        return rel is not None and rel.is_external and link_target(rel.target_ref) is not None

    def fonts(self, r: Any) -> list[Any]:
        """A run's own font settings, after its character style's, after those of the styles that
        one is based on: the last that sets something decides it."""
        fonts = [Run(r, None).font]
        style = self.char_styles.get(r.style)
        seen: set[str] = set()  # styles based on each other end the chain
        while style is not None and style.style_id not in seen:
            seen.add(style.style_id)
            fonts.insert(0, style.font)
            style = style.base_style
        return fonts

    def _font_name(self, r: Any) -> str:
        names = [font.name for font in self.fonts(r) if font.name]
        return names[-1].lower() if names else ""

    def format(self, r: Any, field: str | None = None) -> frozenset[MarkKey]:
        """A run's formatting: its own, over its character style's, over those of the styles
        that one is based on; and the web address of the link it is in, a hyperlink or a
        HYPERLINK field (`field`: its instruction, from `link_fields`)."""
        fonts = self.fonts(r)
        keys: set[MarkKey] = set()
        for attr, kind in _RUN_MARKS:
            value = None
            for font in fonts:
                own = getattr(font, attr)
                value = own if own is not None else value
            if value:
                keys.add((kind, None))
        rid = _xpath(r, "string(ancestor::w:hyperlink[1]/@r:id)")
        rel = self.part.rels.get(rid) if rid else None
        href = link_target(rel.target_ref) if rel is not None and rel.is_external else None
        simple = _xpath(r, "ancestor::w:fldSimple/@w:instr")
        targets = (_field_target(i) for i in reversed(simple))  # the innermost first
        href = href or next((t for t in targets if t is not None), None)
        href = href or (_field_target(field) if field is not None else None)
        if href is not None:
            keys.add((MarkKind.LINK, href))
        return frozenset(keys)

    def _container(self, element: Any, ctx: _Context, *, cell: bool = False) -> None:
        """A cell's paragraphs are joined into one block, up to a nested table or a text box."""
        buffer: list[tuple[str, list[InlineMark]]] = []
        refs: list[str] = []
        pictures: list[Any] = []
        read: list[tuple[Any, _Paragraph]] = []  # the paragraphs in the buffer

        def flush() -> None:
            text, marks = strip_marked(*join_marked(buffer, "\n"))
            if text:
                self._add(
                    BlockKind.TABLE_CELL,
                    text,
                    ctx,
                    paragraphs=[(p, own.text) for p, own in read],
                    note_refs=list(refs),
                    marks=marks,
                    word_kept=any(own.kept for _, own in read),
                )
            self._alt(pictures, ctx)
            read.clear()
            buffer.clear()
            refs.clear()
            pictures.clear()

        for child in self._children(element):
            if child.tag == _TBL:
                flush()
                self._table(child, ctx)
                continue
            paragraph = self._paragraph(child)
            if cell:
                read.append((child, paragraph))
                buffer.append((paragraph.text, paragraph.marks))
                refs.extend(paragraph.refs)
                pictures.extend(paragraph.pictures)
                if paragraph.boxes:
                    flush()
            else:
                self._paragraph_block(child, paragraph, ctx)
                self._alt(paragraph.pictures, ctx)
            for box in paragraph.boxes:
                self.text_boxes += 1
                box_ctx = dataclasses.replace(
                    ctx, locator=_join(ctx.locator, f"text box {self.text_boxes}")
                )
                self._container(box, box_ctx)
        flush()

    def _alt(self, pictures: list[Any], ctx: _Context) -> None:
        """The title and description of each drawing object, unless it is decorative."""
        for doc_pr in pictures:
            if doc_pr.tag == _PICT:  # old-style markup, found only with an ocr role
                self._picture(None, ctx)
                continue
            if is_decorative(doc_pr):
                continue
            texts = [(name, alt_text(doc_pr.get(attr))) for attr, name in ALT]
            if any(text is not None for _, text in texts):
                self.pictures += 1
            for name, text in texts:
                if text is not None:
                    where = _join(ctx.locator, f"picture {self.pictures}, {name}")
                    alt_ctx = dataclasses.replace(ctx, locator=where)
                    self._add(BlockKind.ALT_TEXT, text, alt_ctx, separate=True, doc_pr=doc_pr)
            if self.find_pictures:
                for drawn in _xpath(doc_pr.getparent(), _DRAWN):
                    for blip in _blips(drawn):  # none in a chart or a diagram
                        self._picture(blip, ctx)

    def _picture(self, blip: Any | None, ctx: _Context) -> None:
        """A picture whose text a model may read (CGL-241), after the blocks read so far:
        stored in the file, or (no blip, or one that links to another file) named only."""
        self.images += 1
        rel = self.part.rels.get(blip.get(qn("r:embed")) or "") if blip is not None else None
        stored = rel is not None and not rel.is_external
        data = rel.target_part.blob if stored else None
        key = None
        if data is not None:
            name = str(rel.target_part.partname)
            key = self.keys.get(name) or self.keys.setdefault(name, picture_key(data))
        self.embedded.append(
            EmbeddedPicture(
                after=len(self.blocks),
                locator=_join(ctx.locator, f"image {self.images}") or "",
                key=key,
                source=data,
                region=ctx.region,
                cell=ctx.cell,
                note=ctx.note,
            )
        )

    def _paragraph_block(self, p: Any, paragraph: _Paragraph, ctx: _Context) -> None:
        text, marks = strip_marked(paragraph.text, paragraph.marks)
        if not text:
            return
        source = {"paragraphs": [(p, paragraph.text)], "word_kept": paragraph.kept}
        if ctx.note is not None:
            self._add(
                BlockKind.FOOTNOTE, text, ctx, note_refs=paragraph.refs, marks=marks, **source
            )
            return
        style_id = p.style
        style = self.default_style if style_id is None else self.styles.get(style_id, style_id)
        kind = _paragraph_kind(style or "", text)
        level = _heading_level(style or "") if kind is BlockKind.HEADING else None
        if kind is BlockKind.BREAK:  # nothing is written in its place
            marks, source["word_kept"] = [], False
        self._add(kind, text, ctx, level=level, note_refs=paragraph.refs, marks=marks, **source)

    def _table(self, tbl: Any, ctx: _Context) -> None:
        self.tables += 1
        number = self.tables
        rows = self._children(tbl, (_TR,))
        cells: list[_Cell] = []
        above: dict[int, _Cell] = {}  # grid column -> the cell a vertical merge continues
        width = 0
        for r, tr in enumerate(rows, start=1):
            col = 1 + sum(int(v) for v in _xpath(tr, "./w:trPr/w:gridBefore/@w:val"))
            for tc in self._children(tr, (_TC,)):
                span = tc.grid_span
                origin = above.get(col)
                if tc.vMerge == "continue" and origin is not None:
                    origin.row_span = r - origin.row + 1
                else:
                    above[col] = _Cell(tc=tc, row=r, col=col, col_span=span)
                    cells.append(above[col])
                col += span
            width = max(width, col - 1)
        cols = max(width, len(_xpath(tbl, "./w:tblGrid/w:gridCol")))
        for c in cells:
            position = TableCellPosition(
                table=number,
                rows=len(rows),
                cols=cols,
                row=c.row,
                col=c.col,
                row_span=c.row_span,
                col_span=c.col_span,
                parent=ctx.cell,
            )
            locator = _join(ctx.locator, f"table {number} row {c.row} col {c.col}")
            cell_ctx = dataclasses.replace(ctx, cell=position, locator=locator)
            self._container(c.tc, cell_ctx, cell=True)

    def _page_furniture(self, region: Region) -> None:
        """Every section's headers (or footers) that are in use and not linked to the
        previous section's. A header (or footer) that repeats one already read, block for
        block, is read once; within one, every block is kept, repeats too. The locator names
        the variant and, after the first, the section: "header", "first-page header",
        "even-page footer", "section 2 header" (`coglossa.export.docx` rebuilds from it)."""
        name = region.value
        odd_and_even = self.document.settings.odd_and_even_pages_header_footer
        for number, section in enumerate(self.document.sections, 1):
            where = "" if number == 1 else f"section {number} "
            variants = [("", getattr(section, name))]
            if section.different_first_page_header_footer:
                variants.append(("first-page ", getattr(section, f"first_page_{name}")))
            if odd_and_even:
                variants.append(("even-page ", getattr(section, f"even_page_{name}")))
            for prefix, part in variants:
                if not part.is_linked_to_previous:
                    self.part = part.part
                    self._furniture_part(part._element, region, where + prefix + name)
        self.part = self.document.part

    def _furniture_part(self, element: Any, region: Region, locator: str) -> None:
        start, tables, boxes = len(self.blocks), self.tables, self.text_boxes
        pictures, found, images = self.pictures, len(self.embedded), self.images
        unread = self.unread.copy()
        self._container(element, _Context(region=region, locator=locator))
        added = self.blocks[start:]
        # what this part could not hold makes it differ too, even with no text or the same text
        left_out = tuple(sorted((self.unread - unread).items()))
        key = (region, left_out, *((b.kind, b.text, _shape(b.provenance)) for b in added))
        if self.find_pictures:  # CGL-241: and so do its pictures
            key += tuple((p.key, p.after - start) for p in self.embedded[found:])
        if key not in self.furniture:
            self.furniture[key] = start
            return
        # a repeat: forget it, its tables, text boxes and pictures, and what it could not hold;
        # the download writes the first one's translation in it too (CGL-240), or in neither
        for i, copy in enumerate(added, self.furniture[key]):
            self.sources[i].copies.append(self.sources[start + i - self.furniture[key]])
            if copy.provenance.word_kept:
                self.blocks[i].provenance.word_kept = True
        del self.blocks[start:]
        del self.sources[start:]
        del self.embedded[found:]
        self.tables, self.text_boxes, self.unread = tables, boxes, unread
        self.pictures, self.images = pictures, images

    def _notes(self, kind: str, reltype: str, region: Region) -> None:
        part = _related_part(self.document.part, reltype)
        if part is None:
            return
        root = _xml_of(part)
        self.part = part
        notes = {
            n.get(qn("w:id")): n
            for n in _xpath(root, f"./w:{kind}")
            if n.get(qn("w:type")) in (None, "normal")  # not the separators
        }
        cited = [note_id for k, note_id in self.marks if k == kind and note_id in notes]
        for note_id in cited + [i for i in notes if i not in cited]:
            mark = self._mark(kind, note_id)
            ctx = _Context(region=region, locator=f"{kind} {mark}", note=mark)
            self._container(notes[note_id], ctx)
        self.part = self.document.part


def walk(file: str | IO[bytes], name: str, source_path: str, *, pictures: bool) -> Reader:
    """The file read block by block: what ingest stores, and where each block came from."""
    try:
        document = docx.Document(file)
    except Exception as e:  # python-docx raises several unrelated types for bad files
        raise IngestError(f"{name} is not a readable DOCX file ({e})") from e
    reader = Reader(document, source_path, pictures=pictures)
    try:
        reader.read()
    except Exception as e:  # malformed markup in a file that opens: bad numbers, ids, parts
        raise IngestError(f"{name} is not a readable DOCX file: part of it is damaged ({e})") from e
    return reader


def _read(path: Path, *, pictures: bool) -> tuple[SourceDocument, list[EmbeddedPicture]]:
    check_office_file(path, "Word", ".docx")
    reader = walk(str(path), path.name, str(path), pictures=pictures)
    doc = SourceDocument(
        source_path=str(path),
        format=DocxIngestor.format,
        sha256=file_sha256(path),
        blocks=reader.blocks,
        notices=unread_notice(reader.unread),
    )
    return doc, reader.embedded


def read_with_pictures(path: Path) -> tuple[SourceDocument, list[EmbeddedPicture]]:
    """The document, and the pictures in it (CGL-241)."""
    return _read(path, pictures=True)


class DocxIngestor:
    format = "docx"
    extensions = (".docx",)

    def ingest(self, path: Path) -> SourceDocument:
        return _read(path, pictures=False)[0]
