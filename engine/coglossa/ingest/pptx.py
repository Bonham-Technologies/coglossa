"""PowerPoint (.pptx) ingestion (CGL-110).

Reading order: slide by slide; on each slide its shapes in the order they are stacked (shapes in
a group in place of the group), then the slide's speaker notes. Every paragraph of a text frame
with text is a block: a slide title is a heading, a table cell's paragraph a table cell (with its
position, so the Word download can rebuild the table), the rest paragraphs. Slide numbers and
dates are left out, and so is any paragraph with a field PowerPoint fills in (a slide number or
a date), which keeps its text in the download. Embedded objects, charts and diagrams whose
parts are missing and paragraphs with a field and words besides it cannot be read, and the
document's notices name them; ink is passed over. A shape's description and title (its alt
text, which screen readers read out in place of a picture, CGL-197) are blocks of their own after
the shape's text, unless the shape is marked decorative or the description is only the picture's
file name; a group's come before the shapes in it. Pictures on layouts, masters and notes pages
are not read. Bold, italic, underlined, superscript and subscript runs and links to web and mail
addresses are the block's marks, as for Word files (CGL-108).

A chart's text (CGL-201) is read in the order the chart holds it: each paragraph of its titles,
axis titles and data labels of its own, and each series name and category label (once, however
many series repeat it; never one without letters, nor a number, a number format or a value).
So is the text of each point of a SmartArt diagram's data model. Each is a block of its own
(`chart_text`, `diagram_text`), never joined with the text around it.

The PowerPoint download (`coglossa.export.pptx`) writes the translation back into a copy of the
original deck. It walks the deck the same way (`walk`), so the n-th paragraph it finds is the
paragraph the n-th block was read from."""

import dataclasses
from collections import Counter
from pathlib import Path
from typing import Any

from pptx import Presentation
from pptx.enum.shapes import MSO_SHAPE_TYPE, PP_PLACEHOLDER
from pptx.oxml import parse_xml
from pptx.oxml.ns import qn

from coglossa.ingest.base import (
    OWN_PASSAGE_KINDS,
    IngestError,
    alt_text,
    check_office_file,
    error_reason,
    file_sha256,
    is_decorative,
    strip_nul,
    unread_notices,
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
_R, _BR, _FLD, _RPR, _T = qn("a:r"), qn("a:br"), qn("a:fld"), qn("a:rPr"), qn("a:t")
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
    ("chart", "chart", "charts"),  # one whose part the deck does not hold (CGL-201)
    ("diagram", "diagram", "diagrams"),
    ("object", "embedded object", "embedded objects"),
    ("field", "paragraph with a slide number or date", "paragraphs with a slide number or date"),
)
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
    # a diagram's paragraph (CGL-201): the drawing PowerPoint caches of the diagram, (its part,
    # its root element), which shows the same text
    cache: tuple[Any, Any] | None = None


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


@dataclasses.dataclass(frozen=True)
class PptxLabel:
    """A chart's series name or category label (CGL-201), and every place the chart shows it."""

    values: list[Any]  # the c:v elements
    locator: str
    text: str
    kind: BlockKind = BlockKind.CHART_TEXT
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
    rel = part.rels.get(link.get(_RID, "")) if link is not None and part is not None else None
    href = link_target(rel.target_ref) if rel is not None and rel.is_external else None
    if href is not None:
        keys.add((MarkKind.LINK, href))
    return frozenset(keys)


def _paragraph_text(p: Any, part: Any) -> tuple[str, list[InlineMark]]:
    """The paragraph's text (a line break is "\\n") and its marks, without surrounding space.
    `part` holds the paragraph's links; None reads none (an Excel chart's)."""
    pieces: list[tuple[str, frozenset[MarkKey]]] = []
    for child in p:
        if child.tag == _BR:
            pieces.append(("\n", frozenset()))
        elif child.tag == _R:  # its text is in a:t, whichever parser read it
            pieces.append((child.findtext(_T) or "", run_keys(child, part)))
    text = "".join(t for t, _ in pieces)
    keys = [k for t, k in pieces for _ in t]
    return strip_marked(text, marks_from_keys(text, keys) if any(keys) else [])


# CGL-201: the text of charts and SmartArt diagrams, which PowerPoint and Excel files share
_C = "http://schemas.openxmlformats.org/drawingml/2006/chart"
_DGM = "http://schemas.openxmlformats.org/drawingml/2006/diagram"
_DSP = "http://schemas.microsoft.com/office/drawing/2008/diagram"
_FALLBACK = "{http://schemas.openxmlformats.org/markup-compatibility/2006}Fallback"
_P = qn("a:p")
C_RICH, C_PT, C_TX, C_V, C_F = (f"{{{_C}}}{t}" for t in ("rich", "pt", "tx", "v", "f"))
C_STR_CACHE, C_STR_LIT, C_LVL = (f"{{{_C}}}{t}" for t in ("strCache", "strLit", "lvl"))
DGM_PT, DGM_T, DGM_REL_IDS = (f"{{{_DGM}}}{t}" for t in ("pt", "t", "relIds"))
DIAGRAM_DATA_RID = qn("r:dm")


@dataclasses.dataclass(frozen=True)
class DrawingParagraph:
    """A paragraph with text in a chart (in its `number`-th rich text: a title, an axis title,
    a data label) or a diagram (in its `number`-th point)."""

    p: Any
    number: int
    paragraph: int
    text: str
    marks: list[InlineMark]


@dataclasses.dataclass(frozen=True)
class ChartLabel:
    """A series name or category label of a chart, and every c:v element showing it: each
    series repeats the categories."""

    values: list[Any]
    formula: str | None  # the cells it is taken from (c:f); None when typed in the chart
    level: int  # a category's level, 0 the one next to the data
    index: int  # its place in the series' categories (c:pt idx)
    number: int  # its number among the chart's labels
    text: str


def in_fallback(element: Any) -> bool:
    return any(a.tag == _FALLBACK for a in element.iterancestors())


def _text_paragraphs(container: Any, part: Any, number: int) -> list[DrawingParagraph]:
    """The paragraphs with text of a chart's rich text or a diagram point's text; one with a
    field (a value or a cell a data label shows) is left as it is."""
    out = []
    for n, p in enumerate(container.findall(_P), 1):
        if p.find(_FLD) is not None:
            continue
        text, marks = _paragraph_text(p, part)
        if text:
            out.append(DrawingParagraph(p, number, n, text, marks))
    return out


def _label_place(pt: Any) -> tuple[str | None, int] | None:
    """The formula and level of a string cache's point; None for a number's."""
    cache = pt.getparent()
    if cache.tag == C_LVL:  # a category on several levels (c:multiLvlStrRef)
        level = sum(1 for _ in cache.itersiblings(C_LVL, preceding=True))
        ref = cache.getparent().getparent()
    elif cache.tag == C_STR_CACHE:
        level, ref = 0, cache.getparent()
    elif cache.tag == C_STR_LIT:
        level, ref = 0, None
    else:
        return None
    f = ref.find(C_F) if ref is not None else None
    return (f.text or "").strip() if f is not None else None, level


def chart_text(
    root: Any, part: Any, *, from_cells: bool = True
) -> list[DrawingParagraph | ChartLabel]:
    """A chart's text in the order the chart holds it (CGL-201): the paragraphs of its rich
    texts, and its series names and category labels, each once and only with letters.
    `from_cells` False leaves out the labels a chart takes from cells (c:strRef), whose cells an
    Excel file translates; a fallback copy (mc:Fallback) is never read."""
    out: list[DrawingParagraph | ChartLabel] = []
    labels: dict[tuple[str | None, int, int, str], ChartLabel] = {}
    rich = 0
    for e in root.iter(C_RICH, C_PT, C_TX):
        if in_fallback(e):
            continue
        if e.tag == C_RICH:
            rich += 1
            out += _text_paragraphs(e, part, rich)
            continue
        if e.tag == C_TX:  # a series named in the chart has its name in c:tx/c:v
            formula, level, index = None, 0, 0
        else:
            place = _label_place(e)
            if place is None:
                continue
            (formula, level), raw = place, e.get("idx", "")
            index = int(raw) if raw.isdigit() else 0
        v = e.find(C_V)
        text = strip_nul(v.text or "").strip() if v is not None else ""
        if not any(c.isalpha() for c in text) or (formula is not None and not from_cells):
            continue
        key = (formula, level, index, text)
        if key in labels:
            labels[key].values.append(v)
        else:
            labels[key] = ChartLabel([v], formula, level, index, len(labels) + 1, text)
            out.append(labels[key])
    return out


def diagram_text(root: Any, part: Any) -> list[DrawingParagraph]:
    """The paragraphs with text of a SmartArt diagram's data model, point by point (CGL-201)."""
    out = []
    for number, pt in enumerate(root.iter(DGM_PT), 1):
        t = pt.find(DGM_T)
        if t is not None:
            out += _text_paragraphs(t, part, number)
    return out


def diagram_drawing_rid(root: Any) -> str | None:
    """The relationship of the drawing Office caches of a diagram, from its data model; it is
    one of the relationships of the part the diagram is placed in."""
    ext = next(root.iter(f"{{{_DSP}}}dataModelExt"), None)
    return ext.get("relId") if ext is not None else None


def parse_part(blob: bytes) -> Any:
    """A diagram's part, or an Excel chart, as python-pptx parses a deck's parts (no entities,
    no network), so its paragraphs can be written as a slide's are."""
    return parse_xml(blob)


_CHART_SPACE = f"{{{_C}}}chartSpace"


def _chart_part(frame: Any, part: Any) -> Any:
    """The part of a graphic frame's chart; None when the deck does not hold it (no such
    relationship, one to outside the deck, or a part that is not a chart), and the notices name
    the chart (CGL-201)."""
    rid = frame.chart_rId
    if rid is None or rid not in part.rels or part.rels[rid].is_external:
        return None
    chart_part = part.related_part(rid)
    element = getattr(chart_part, "_element", None)
    return chart_part if element is not None and element.tag == _CHART_SPACE else None


class _Walker:
    def __init__(self) -> None:
        self.paragraphs: list[PptxParagraph | PptxAlt | PptxLabel] = []
        self.unread: Counter[str] = Counter()
        self.tables = 0

    def deck(self, presentation: Any) -> None:
        for number, slide in enumerate(presentation.slides, 1):
            self._shapes(slide.shapes, slide.part, f"slide {number}")
            if slide.has_notes_slide:
                notes = slide.notes_slide
                frame = notes.notes_text_frame
                if frame is not None:
                    where = f"slide {number} notes"
                    self._frame(frame, notes.part, where, BlockKind.PARAGRAPH)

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
                continue
            if shape.has_table:
                self._table(shape, part, where)
            elif shape.has_chart:
                chart_part = _chart_part(element, part)
                if chart_part is None:
                    self.unread["chart"] += 1
                else:
                    self._chart(chart_part, locator)
            elif kind in _OLE:
                self.unread["object"] += 1
            elif _DIAGRAM_URI in shape.element.xpath("./a:graphic/a:graphicData/@uri"):
                self._diagram(element, part, locator)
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

    def _chart(self, chart_part: Any, locator: str) -> None:
        """A chart's text (CGL-201)."""
        for item in chart_text(chart_part._element, chart_part):
            if isinstance(item, ChartLabel):
                where = f"{locator}, chart label {item.number}"
                self.paragraphs.append(PptxLabel(item.values, where, item.text))
            else:
                where = f"{locator}, chart text {item.number}, paragraph {item.paragraph}"
                self.paragraphs.append(
                    PptxParagraph(
                        item.p, chart_part, BlockKind.CHART_TEXT, where, item.text, item.marks
                    )
                )

    def _diagram(self, element: Any, part: Any, locator: str) -> None:
        """A SmartArt diagram's text (CGL-201), with the drawing PowerPoint caches of it; a
        diagram whose data the deck does not hold is named in the notices."""
        rel_ids = next(element.iter(DGM_REL_IDS), None)
        rid = rel_ids.get(DIAGRAM_DATA_RID) if rel_ids is not None else None
        if rid not in part.rels or part.rels[rid].is_external:
            self.unread["diagram"] += 1
            return
        data_part = part.related_part(rid)
        data = parse_part(data_part.blob)
        cache = None
        drawing_rid = diagram_drawing_rid(data)
        if drawing_rid in part.rels and not part.rels[drawing_rid].is_external:
            drawing_part = part.related_part(drawing_rid)
            cache = (drawing_part, parse_part(drawing_part.blob))
        for item in diagram_text(data, data_part):
            where = f"{locator}, diagram text {item.number}, paragraph {item.paragraph}"
            self.paragraphs.append(
                PptxParagraph(
                    item.p,
                    data_part,
                    BlockKind.DIAGRAM_TEXT,
                    where,
                    item.text,
                    item.marks,
                    cache=cache,
                )
            )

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

    def _frame(self, frame: Any, part: Any, locator: str, kind: BlockKind, **extra: Any) -> None:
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


def walk(
    presentation: Any, name: str
) -> tuple[list[PptxParagraph | PptxAlt | PptxLabel], Counter[str]]:
    """Every paragraph with text, alt text and chart label in reading order, and what could not
    be read."""
    walker = _Walker()
    try:
        walker.deck(presentation)
    except Exception as e:  # malformed markup in a file that opens
        raise IngestError(
            f"{name} is not a readable {APP} file: part of it is damaged ({error_reason(e)})"
        ) from e
    return walker.paragraphs, walker.unread


class PptxIngestor:
    format = "pptx"
    extensions = (EXTENSION,)

    def ingest(self, path: Path) -> SourceDocument:
        check_office_file(path, APP, EXTENSION)
        paragraphs, unread = walk(open_deck(str(path), path.name), path.name)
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
                    separate=p.kind in OWN_PASSAGE_KINDS,  # CGL-197, CGL-201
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
