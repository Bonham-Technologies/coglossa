"""PowerPoint (.pptx) ingestion (CGL-110).

Reading order: slide by slide; on each slide its shapes in the order they are stacked (shapes in
a group in place of the group), then the slide's speaker notes. Every paragraph of a text frame
with text is a block: a slide title is a heading, a table cell's paragraph a table cell (with its
position, so the Word download can rebuild the table), the rest paragraphs. Slide numbers and
dates are left out, and so is any paragraph with a field PowerPoint fills in (a slide number or
a date), which keeps its text in the download. Charts, SmartArt diagrams, embedded objects and
paragraphs with a field and words besides it cannot be read, and the document's notices name
them; ink is passed over. A shape's description and title (its alt text, which screen readers
read out in place of a picture, CGL-197) are blocks of their own after the shape's text, unless
the shape is marked decorative or the description is only the picture's file name; a group's
come before the shapes in it. Pictures on layouts, masters and notes pages are not read. After
a slide's notes come its comments, each followed by its replies (CGL-202, both the older and the
modern kind; one that mentions someone is named, not read), and after the slides the footer,
header and date of each master, its layouts and the notes master; a slide's date or slide number
is read when it has words. The handout pages' headers and footers are named, not read. Bold,
italic, underlined, superscript and subscript runs and links to web and mail addresses are the
block's marks, as for Word files (CGL-108).

The PowerPoint download (`coglossa.export.pptx`) writes the translation back into a copy of the
original deck. It walks the deck the same way (`walk`), so the n-th paragraph it finds is the
paragraph the n-th block was read from."""

import dataclasses
from collections import Counter
from pathlib import Path
from typing import Any

from lxml import etree
from pptx import Presentation
from pptx.enum.shapes import MSO_SHAPE_TYPE, PP_PLACEHOLDER
from pptx.opc.constants import RELATIONSHIP_TYPE as RT
from pptx.oxml.ns import qn

from coglossa.ingest.base import (
    IngestError,
    alt_text,
    check_office_file,
    error_reason,
    file_sha256,
    is_decorative,
    strip_nul,
    unread_notices,
    xml_parser,
)
from coglossa.schema import (
    Block,
    BlockKind,
    InlineMark,
    MarkKind,
    Provenance,
    SourceDocument,
    TableCellPosition,
)
from coglossa.segment.markup import MarkKey, link_target, marks_from_keys, strip_marked

APP, EXTENSION = "PowerPoint", ".pptx"
_R, _BR, _FLD, _RPR = qn("a:r"), qn("a:br"), qn("a:fld"), qn("a:rPr")
_HLINK = qn("a:hlinkClick")
_RID = qn("r:id")
_TRUE = ("1", "true")
_TITLES = {  # placeholder -> heading level: 0 a title slide's title, 1 a slide's title
    PP_PLACEHOLDER.CENTER_TITLE: 0,
    PP_PLACEHOLDER.TITLE: 1,
    PP_PLACEHOLDER.VERTICAL_TITLE: 1,
}
_LEFT_OUT = (PP_PLACEHOLDER.SLIDE_NUMBER, PP_PLACEHOLDER.DATE)
_DIAGRAM_URI = "http://schemas.openxmlformats.org/drawingml/2006/diagram"
_OLE = (MSO_SHAPE_TYPE.EMBEDDED_OLE_OBJECT, MSO_SHAPE_TYPE.LINKED_OLE_OBJECT)
# What cannot be read, in the order a notice names it: (key, singular, plural)
_UNREADABLE = (
    ("chart", "chart", "charts"),
    ("diagram", "diagram", "diagrams"),
    ("object", "embedded object", "embedded objects"),
    ("field", "paragraph with a slide number or date", "paragraphs with a slide number or date"),
    ("mention", "comment that mentions someone", "comments that mention someone"),
    (
        "handout",
        "header or footer of the handout pages",
        "headers and footers of the handout pages",
    ),
)
# CGL-202: the placeholders a layout, a master or the notes master holds a deck's footer, header,
# date and slide number in; on a slide, the date and slide number are read only when they have
# words (a slide's footer is read as any other text)
_FURNITURE = (
    PP_PLACEHOLDER.FOOTER,
    PP_PLACEHOLDER.HEADER,
    PP_PLACEHOLDER.DATE,
    PP_PLACEHOLDER.SLIDE_NUMBER,
)
_RT_MODERN_COMMENTS = "http://schemas.microsoft.com/office/2018/10/relationships/comments"
_P = "http://schemas.openxmlformats.org/presentationml/2006/main"
_P188 = "http://schemas.microsoft.com/office/powerpoint/2018/8/main"
_A = "http://schemas.openxmlformats.org/drawingml/2006/main"
_CONTENT_PART = qn("p:contentPart")  # ink, which python-pptx cannot make a shape of


@dataclasses.dataclass(frozen=True)
class PptxParagraph:
    """A paragraph with text, where it is and what it says."""

    p: Any  # the a:p element
    part: Any  # the slide's or notes slide's part, which holds its links
    kind: BlockKind
    locator: str
    text: str
    marks: list[InlineMark]
    level: int | None = None
    cell: TableCellPosition | None = None
    # CGL-202: read since comments, headers and footers were (a layout's, a master's, or a
    # slide's date or slide number with words), so a run from before may have no block for it
    added: bool = False


@dataclasses.dataclass(frozen=True)
class PptxComment:
    """A comment or a reply on a slide (CGL-202): `element` holds its text, a p:text in a
    comments part of the kind older versions write, or a p188:txBody in a modern one."""

    element: Any
    partname: str  # the comments part, as the package names it ("/ppt/comments/comment1.xml")
    locator: str
    text: str
    kind: BlockKind = BlockKind.COMMENT
    marks: list[InlineMark] = dataclasses.field(default_factory=list)
    level: int | None = None
    cell: TableCellPosition | None = None


@dataclasses.dataclass(frozen=True)
class PptxAlt:
    """A shape's alt text (CGL-197): its description (`descr`) or title (`title`)."""

    c_nv_pr: Any  # the shape's p:cNvPr, which holds it
    attr: str
    locator: str
    text: str
    kind: BlockKind = BlockKind.ALT_TEXT
    marks: list[InlineMark] = dataclasses.field(default_factory=list)
    level: int | None = None
    cell: TableCellPosition | None = None


# A shape's alt text, in the order it is read: (attribute, what its locator calls it)
_ALT = (("title", "alt title"), ("descr", "alt text"))
_C_NV_PR = qn("p:cNvPr")


def run_keys(r: Any, part: Any) -> frozenset[MarkKey]:
    """A run's own formatting and the web or mail address it links to."""
    rpr = r.find(_RPR)
    if rpr is None:
        return frozenset()
    keys: set[MarkKey] = set()
    if rpr.get("b") in _TRUE:
        keys.add((MarkKind.BOLD, None))
    if rpr.get("i") in _TRUE:
        keys.add((MarkKind.ITALIC, None))
    if rpr.get("u") not in (None, "none"):
        keys.add((MarkKind.UNDERLINE, None))
    baseline = rpr.get("baseline")
    if baseline is not None and baseline.lstrip("-").isdigit() and int(baseline):
        keys.add((MarkKind.SUPERSCRIPT if int(baseline) > 0 else MarkKind.SUBSCRIPT, None))
    link = rpr.find(_HLINK)
    rel = part.rels.get(link.get(_RID, "")) if link is not None else None
    href = link_target(rel.target_ref) if rel is not None and rel.is_external else None
    if href is not None:
        keys.add((MarkKind.LINK, href))
    return frozenset(keys)


def _paragraph_text(p: Any, part: Any) -> tuple[str, list[InlineMark]]:
    """The paragraph's text (a line break is "\\n") and its marks, without surrounding space."""
    pieces: list[tuple[str, frozenset[MarkKey]]] = []
    for child in p:
        if child.tag == _BR:
            pieces.append(("\n", frozenset()))
        elif child.tag == _R:
            pieces.append((child.text, run_keys(child, part)))
    text = "".join(t for t, _ in pieces)
    keys = [k for t, k in pieces for _ in t]
    return strip_marked(text, marks_from_keys(text, keys) if any(keys) else [])


Item = PptxParagraph | PptxAlt | PptxComment


def is_added(item: Item) -> bool:
    """An item a run from before alt text (CGL-197) or comments, headers and footers (CGL-202)
    were read may have no block for; each is translated on its own (`separate`)."""
    return not isinstance(item, PptxParagraph) or item.added


def modern_text(tx_body: Any) -> str | None:
    """A modern comment's text, its paragraphs as lines; None when a paragraph holds anything
    but runs and line breaks (a mention of someone, a field), which a translation would lose."""
    lines = []
    for p in tx_body.iter(f"{{{_A}}}p"):
        line = []
        for child in p:
            if child.tag == _R:
                line.append(child.findtext(qn("a:t")) or "")
            elif child.tag == _BR:
                line.append("\n")
            elif child.tag not in (qn("a:pPr"), qn("a:endParaRPr")):
                return None
        lines.append("".join(line))
    return strip_nul("\n".join(lines)).strip()


def _mentions(element: Any) -> bool:
    """A comment or reply that mentions someone; a comment's replies are not looked into, since
    each says so for itself."""
    return any(
        "mention" in etree.QName(e).localname.lower()
        for child in element
        if child.tag != f"{{{_P188}}}replyLst"
        for e in child.iter("{*}*")
    )


class _Walker:
    def __init__(self) -> None:
        self.paragraphs: list[Item] = []
        self.unread: Counter[str] = Counter()
        self.tables = 0
        self.comment_parts: dict[str, Any] = {}  # comments part name -> its XML, as read

    def deck(self, presentation: Any) -> None:
        for number, slide in enumerate(presentation.slides, 1):
            self._shapes(slide.shapes, slide.part, f"slide {number}")
            if slide.has_notes_slide:
                notes = slide.notes_slide
                frame = notes.notes_text_frame
                if frame is not None:
                    where = f"slide {number} notes"
                    self._frame(frame, notes.part, where, BlockKind.PARAGRAPH)
            self._comments(slide.part, f"slide {number}")
        for m, master in enumerate(presentation.slide_masters, 1):
            self._furniture(master, f"master {m}")
            for n, layout in enumerate(master.slide_layouts, 1):
                self._furniture(layout, f"master {m} layout {n}")
        rels = presentation.part.rels.values()
        notes_master = next((r for r in rels if r.reltype == RT.NOTES_MASTER), None)
        if notes_master is not None:  # read without making one, as `notes_master` would
            self._furniture(notes_master.target_part.notes_master, "notes master")
        handout = next((r for r in rels if r.reltype == RT.HANDOUT_MASTER), None)
        if handout is not None:
            root = etree.fromstring(handout.target_part.blob, xml_parser())
            for sp in root.iter(qn("p:sp")):
                ph = sp.find(f"{qn('p:nvSpPr')}/{qn('p:nvPr')}/{qn('p:ph')}")
                words = "".join(t.text or "" for t in sp.iter(qn("a:t")) if t.getparent().tag == _R)
                if ph is not None and any(c.isalpha() for c in words):
                    self.unread["handout"] += 1

    def _furniture(self, holder: Any, where: str) -> None:
        """The footer, header, date and slide number of a layout or a master (CGL-202)."""
        for shape in holder.placeholders:
            if shape.placeholder_format.type in _FURNITURE and shape.has_text_frame:
                locator = f"{where}, shape {shape.shape_id}"
                self._frame(shape.text_frame, holder.part, locator, BlockKind.PARAGRAPH, added=True)

    def _comments(self, part: Any, where: str) -> None:
        """The slide's comments, each followed by its replies (CGL-202)."""
        number = 0
        for rel in part.rels.values():
            if rel.is_external or rel.reltype not in (RT.COMMENTS, _RT_MODERN_COMMENTS):
                continue
            target = rel.target_part
            name = str(target.partname)
            if name not in self.comment_parts:
                self.comment_parts[name] = etree.fromstring(target.blob, xml_parser())
            root = self.comment_parts[name]
            if rel.reltype == RT.COMMENTS:
                for cm in root.iter(f"{{{_P}}}cm"):
                    number += 1
                    element = cm.find(f"{{{_P}}}text")
                    if element is not None:
                        text = strip_nul(element.text or "").replace("\r\n", "\n").strip()
                        self._comment(element, name, f"{where}, comment {number}", text)
                continue
            for cm in root.iter(f"{{{_P188}}}cm"):
                number += 1
                bodies = [(cm.find(f"{{{_P188}}}txBody"), f"{where}, comment {number}")]
                bodies += [
                    (reply.find(f"{{{_P188}}}txBody"), f"{where}, comment {number} reply {r}")
                    for r, reply in enumerate(cm.iter(f"{{{_P188}}}reply"), 1)
                ]
                for body, locator in bodies:
                    if body is None:
                        continue
                    text = None if _mentions(body.getparent()) else modern_text(body)
                    if text is None:
                        self.unread["mention"] += 1
                    else:
                        self._comment(body, name, locator, text)

    def _comment(self, element: Any, partname: str, locator: str, text: str) -> None:
        if any(c.isalpha() for c in text):
            self.paragraphs.append(PptxComment(element, partname, locator, text))

    def _shapes(self, shapes: Any, part: Any, where: str) -> None:
        for element in shapes._iter_member_elms():
            if element.tag == _CONTENT_PART:
                continue
            shape = shapes._shape_factory(element)
            try:
                kind = shape.shape_type
            except NotImplementedError:  # a shape with no outline python-pptx knows
                kind = None
            locator = f"{where}, shape {shape.shape_id}"
            if kind == MSO_SHAPE_TYPE.GROUP:
                self._alt(element, locator)
                self._shapes(shape.shapes, part, where)
                continue
            placeholder = shape.placeholder_format.type if shape.is_placeholder else None
            if placeholder in _LEFT_OUT:
                if shape.has_text_frame:  # read when it has words (CGL-202)
                    self._frame(shape.text_frame, part, locator, BlockKind.PARAGRAPH, words=True)
                continue
            if shape.has_table:
                self._table(shape, part, where)
            elif shape.has_chart:
                self.unread["chart"] += 1
            elif kind in _OLE:
                self.unread["object"] += 1
            elif _DIAGRAM_URI in shape.element.xpath("./a:graphic/a:graphicData/@uri"):
                self.unread["diagram"] += 1
            if shape.has_text_frame:
                level = _TITLES.get(placeholder)
                kind = BlockKind.PARAGRAPH if level is None else BlockKind.HEADING
                self._frame(shape.text_frame, part, locator, kind, level=level)
            self._alt(element, locator)

    def _alt(self, element: Any, locator: str) -> None:
        """The shape's description and title, unless it is decorative (CGL-197)."""
        c_nv_pr = element[0].find(_C_NV_PR) if len(element) else None  # in p:nvPicPr, …
        if c_nv_pr is None or is_decorative(c_nv_pr):
            return
        for attr, name in _ALT:
            text = alt_text(c_nv_pr.get(attr))
            if text is not None:
                self.paragraphs.append(PptxAlt(c_nv_pr, attr, f"{locator}, {name}", text))

    def _table(self, shape: Any, part: Any, where: str) -> None:
        self.tables += 1
        number, table = self.tables, shape.table
        rows, cols = len(table.rows), len(table.columns)
        for r, row in enumerate(table.rows, 1):
            for c, cell in enumerate(row.cells, 1):
                if cell.is_spanned:
                    continue
                merged = cell.is_merge_origin
                position = TableCellPosition(
                    table=number,
                    rows=rows,
                    cols=cols,
                    row=r,
                    col=c,
                    row_span=cell.span_height if merged else 1,
                    col_span=cell.span_width if merged else 1,
                )
                locator = f"{where}, table {number} row {r} col {c}"
                self._frame(cell.text_frame, part, locator, BlockKind.TABLE_CELL, cell=position)

    def _frame(
        self,
        frame: Any,
        part: Any,
        locator: str,
        kind: BlockKind,
        *,
        words: bool = False,
        **extra: Any,
    ) -> None:
        """`words`: a slide's date or slide number, read only when it has words (CGL-202)."""
        if words:
            extra["added"] = True
        for n, paragraph in enumerate(frame.paragraphs, 1):
            if paragraph._p.find(_FLD) is not None:
                # a slide number or date PowerPoint fills in: the download could not put it back
                # in the translated words, so the paragraph keeps its text, and is named when it
                # has words besides the field
                text, _ = _paragraph_text(paragraph._p, part)
                if any(c.isalpha() for c in text):
                    self.unread["field"] += 1
                continue
            text, marks = _paragraph_text(paragraph._p, part)
            if words and not any(c.isalpha() for c in text):
                continue
            if text:
                where = f"{locator}, paragraph {n}"
                self.paragraphs.append(
                    PptxParagraph(paragraph._p, part, kind, where, text, marks, **extra)
                )


def open_deck(source: Any, name: str) -> Any:
    try:
        return Presentation(source)
    except Exception as e:  # python-pptx raises several unrelated types for bad files
        raise IngestError(f"{name} is not a readable {APP} file ({error_reason(e)})") from e


def walk(presentation: Any, name: str) -> tuple[list[Item], Counter[str], dict[str, Any]]:
    """Every paragraph with text, alt text and comment in reading order, what could not be
    read, and the comments parts as read (by part name), which hold the comments' elements."""
    walker = _Walker()
    try:
        walker.deck(presentation)
    except Exception as e:  # malformed markup in a file that opens
        raise IngestError(
            f"{name} is not a readable {APP} file: part of it is damaged ({error_reason(e)})"
        ) from e
    return walker.paragraphs, walker.unread, walker.comment_parts


class PptxIngestor:
    format = "pptx"
    extensions = (EXTENSION,)

    def ingest(self, path: Path) -> SourceDocument:
        check_office_file(path, APP, EXTENSION)
        paragraphs, unread, _ = walk(open_deck(str(path), path.name), path.name)
        blocks = [
            Block(
                id=f"b{i + 1}",
                kind=p.kind,
                text=p.text,
                provenance=Provenance(
                    source_path=str(path),
                    index=i,
                    locator=p.locator,
                    level=p.level,
                    cell=p.cell,
                    marks=p.marks,
                    # CGL-197, CGL-202
                    separate=is_added(p),
                ),
            )
            for i, p in enumerate(paragraphs)
        ]
        return SourceDocument(
            source_path=str(path),
            format=self.format,
            sha256=file_sha256(path),
            blocks=blocks,
            notices=unread_notices((unread[k], one, many) for k, one, many in _UNREADABLE),
        )
