"""Excel (.xlsx) ingestion (CGL-110).

Only cells that hold text are read, sheet by sheet and row by row: formulas, numbers, dates,
booleans and errors never are, and neither is text with no letters in it (a code or a number
stored as text, "00123"), so none of them can change in the translation. Each text cell is one
block (a table cell without a position: a sheet is no table to rebuild in a Word file), and its
locator names the sheet and the cell, which is how the Excel download (`coglossa.export.xlsx`)
finds it again. Sheet names are not translated, since formulas refer to them. Bold, italic,
underlined, superscript and subscript words inside a cell are the block's marks (CGL-108);
formatting of the whole cell stays on the cell. The title and description (alt text, CGL-197) of
each picture, chart, shape and group on a sheet are blocks of their own after the sheet's cells,
unless the object is marked decorative or the description is only a file name; a chartsheet's
chart keeps its alt text. The text of each chart and SmartArt diagram on a sheet (CGL-201) is read
as PowerPoint's is (`coglossa.ingest.pptx.chart_text`, `diagram_text`), in blocks of their own
after the sheet's alt text, and a chartsheet's chart after every sheet; a chart's series names and
categories taken from cells are not, since the cells are read (the download makes the chart show
their translation). Then (CGL-202) the sheet's notes (each a comment of its own, without the
author's name Excel writes at its start), its threaded comments and replies, and each section of
its printed headers and footers that has words, with the codes inside the words (&P, &N, …) kept
as written (`print_sections`). Charts of the newer kinds (waterfall, treemap and the like), text
boxes (on a sheet or drawn on a chart), a threaded comment that mentions someone, the copy of a
threaded comment Excel keeps for its older versions, a chart sheet's printed headers and footers,
and those a sheet's saved custom views keep cannot be read, and the document's notices name them.
Neither are the heading and totals rows of a table ("Format as Table"), which Excel requires to
match the table's own column names; the notices name them too."""

import dataclasses
import posixpath
import re
import zipfile
from collections import Counter
from pathlib import Path
from typing import Any, Protocol

import openpyxl
from lxml import etree
from openpyxl.cell.rich_text import CellRichText, TextBlock
from openpyxl.utils.cell import range_boundaries
from openpyxl.utils.escape import unescape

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
from coglossa.ingest.pptx import (
    DGM_REL_IDS,
    DIAGRAM_DATA_RID,
    ChartLabel,
    chart_text,
    diagram_drawing_rid,
    diagram_text,
    in_fallback,
)
from coglossa.schema import Block, BlockKind, InlineMark, MarkKind, Provenance, SourceDocument
from coglossa.segment.markup import MarkKey, marks_from_keys, strip_marked

APP, EXTENSION = "Excel", ".xlsx"
_LOCATOR = re.compile(r"sheet '(.*)', cell ([A-Z]+[0-9]+)")
_CHART_PART = re.compile(r"xl/charts/chartEx[^/]*\.xml")  # a newer kind of chart, not read
_DRAWING_PART = re.compile(r"xl/drawings/[^/]*\.xml")
# a text box on a sheet, or one drawn on a chart (c:userShapes, CGL-201)
_SHAPE_WITH_TEXT = etree.XPath(
    "//xdr:sp[.//a:t[normalize-space()]] | //cdr:sp[.//a:t[normalize-space()]]",
    namespaces={
        "xdr": "http://schemas.openxmlformats.org/drawingml/2006/spreadsheetDrawing",
        "cdr": "http://schemas.openxmlformats.org/drawingml/2006/chartDrawing",
        "a": "http://schemas.openxmlformats.org/drawingml/2006/main",
    },
)


_ALT_LOCATOR = re.compile(r"sheet '(.*)', drawing object ([0-9]+), alt (text|title)")
_ALT_NAMES = {"descr": "text", "title": "title"}  # attribute -> its name in a locator
_REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
_PKG_REL = "http://schemas.openxmlformats.org/package/2006/relationships"
_MAIN = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
RT_DOCUMENT = f"{_REL}/officeDocument"
RT_SHEET = f"{_REL}/worksheet"
RT_CHARTSHEET = f"{_REL}/chartsheet"
_RT_DRAWING = f"{_REL}/drawing"
_GRAPHIC_DATA = "{http://schemas.openxmlformats.org/drawingml/2006/main}graphicData"
_C_CHART = "{http://schemas.openxmlformats.org/drawingml/2006/chart}chart"
_RID = f"{{{_REL}}}id"
_DRAWING_LOCATOR = re.compile(
    r"sheet '(.*)', (?:chart|diagram) [0-9]+, (?:text [0-9]+, paragraph [0-9]+|label [0-9]+)"
)
# A drawing object's non-visual properties, which hold its alt text; not a fallback copy
_DRAWING_OBJECTS = etree.XPath(
    "//xdr:cNvPr[not(ancestor::mc:Fallback)]",
    namespaces={
        "xdr": "http://schemas.openxmlformats.org/drawingml/2006/spreadsheetDrawing",
        "mc": "http://schemas.openxmlformats.org/markup-compatibility/2006",
    },
)


class Parts(Protocol):
    """A workbook's package: its zip, and its parts read as XML (once each)."""

    zip: zipfile.ZipFile

    def xml(self, name: str) -> Any: ...


class PartReader:
    def __init__(self, z: zipfile.ZipFile) -> None:
        self.zip = z
        self.trees: dict[str, Any] = {}

    def xml(self, name: str) -> Any:
        if name not in self.trees:
            self.trees[name] = etree.fromstring(self.zip.read(name), xml_parser())
        return self.trees[name]


def part_rels(parts: Parts, name: str) -> list[tuple[str, str, str]]:
    """(id, type, part name) of the internal relationships of part `name`."""
    folder, base = posixpath.split(name)
    rels_name = posixpath.join(folder, "_rels", f"{base}.rels")
    if rels_name not in parts.zip.namelist():
        return []
    out = []
    for rel in parts.xml(rels_name).iter(f"{{{_PKG_REL}}}Relationship"):
        if rel.get("TargetMode") == "External":
            continue
        target = rel.get("Target", "")
        path = target.lstrip("/") if target.startswith("/") else posixpath.join(folder, target)
        out.append((rel.get("Id", ""), rel.get("Type", ""), posixpath.normpath(path)))
    return out


def workbook_part(parts: Parts) -> str:
    return next(p for _, t, p in part_rels(parts, "") if t == RT_DOCUMENT)


def worksheets(parts: Parts) -> dict[str, str | None]:
    """Each sheet's name and its worksheet part; None for a chartsheet or a sheet without one."""
    workbook = workbook_part(parts)
    by_id = {rid: path for rid, t, path in part_rels(parts, workbook) if t == RT_SHEET}
    return {
        s.get("name"): by_id.get(s.get(f"{{{_REL}}}id", ""))
        for s in parts.xml(workbook).iter(f"{{{_MAIN}}}sheet")
    }


def chartsheets(parts: Parts) -> dict[str, str]:
    """Each chartsheet's name and part."""
    workbook = workbook_part(parts)
    by_id = {rid: path for rid, t, path in part_rels(parts, workbook) if t == RT_CHARTSHEET}
    sheets = (
        (s.get("name"), by_id.get(s.get(_RID, "")))
        for s in parts.xml(workbook).iter(f"{{{_MAIN}}}sheet")
    )
    return {name: part for name, part in sheets if part is not None}


@dataclasses.dataclass(frozen=True)
class DrawingText:
    """Text of a chart or a diagram on a sheet (CGL-201): a paragraph or a chart's label."""

    locator: str
    kind: BlockKind
    text: str
    marks: list[InlineMark]
    part: str  # the chart's, or the diagram's data model's, part
    p: Any = None  # the a:p element of a paragraph
    values: list[Any] = dataclasses.field(default_factory=list)  # the c:v elements of a label
    cache: str | None = None  # the part of the drawing Excel caches of a diagram


def sheet_graphics(parts: Parts, sheet: str) -> list[tuple[str, str, str | None]]:
    """("chart" or "diagram", its part, the part of the drawing cached of a diagram) of each
    chart and SmartArt diagram on sheet part `sheet` (a worksheet or a chartsheet), in the order
    its drawings hold them; a fallback copy (mc:Fallback) is not one."""
    names = set(parts.zip.namelist())
    out: list[tuple[str, str, str | None]] = []
    for _, t, drawing in part_rels(parts, sheet):
        if t != _RT_DRAWING or drawing not in names:
            continue
        rels = {rid: path for rid, _, path in part_rels(parts, drawing)}
        for data in parts.xml(drawing).iter(_GRAPHIC_DATA):
            if in_fallback(data):
                continue
            chart, ids = data.find(_C_CHART), data.find(DGM_REL_IDS)
            if chart is not None and rels.get(chart.get(_RID, "")) in names:
                out.append(("chart", rels[chart.get(_RID, "")], None))
            elif ids is not None and rels.get(ids.get(DIAGRAM_DATA_RID, "")) in names:
                part = rels[ids.get(DIAGRAM_DATA_RID, "")]
                cache = rels.get(diagram_drawing_rid(parts.xml(part)) or "")
                out.append(("diagram", part, cache if cache in names else None))
    return out


def sheet_drawing_text(parts: Parts, name: str, sheet: str) -> list[DrawingText]:
    """The text of the charts and diagrams on sheet part `sheet`, named `name` (CGL-201)."""
    out: list[DrawingText] = []
    counts: Counter[str] = Counter()
    for kind, part, cache in sheet_graphics(parts, sheet):
        counts[kind] += 1
        where = f"sheet '{name}', {kind} {counts[kind]}"
        root = parts.xml(part)
        if kind == "diagram":
            out += [
                DrawingText(
                    f"{where}, text {item.number}, paragraph {item.paragraph}",
                    BlockKind.DIAGRAM_TEXT,
                    item.text,
                    item.marks,
                    part,
                    p=item.p,
                    cache=cache,
                )
                for item in diagram_text(root, None)
            ]
            continue
        for item in chart_text(root, None, from_cells=False):
            if isinstance(item, ChartLabel):
                locator = f"{where}, label {item.number}"
                out.append(
                    DrawingText(
                        locator, BlockKind.CHART_TEXT, item.text, [], part, values=item.values
                    )
                )
            else:
                locator = f"{where}, text {item.number}, paragraph {item.paragraph}"
                out.append(
                    DrawingText(
                        locator, BlockKind.CHART_TEXT, item.text, item.marks, part, p=item.p
                    )
                )
    return out


def parse_drawing_locator(locator: str | None) -> str | None:
    """The sheet name of a chart's or a diagram's text block (CGL-201); None for any other."""
    match = _DRAWING_LOCATOR.fullmatch(locator or "")
    return None if match is None else match.group(1)


def drawing_objects(parts: Parts, sheet: str) -> list[tuple[str, Any]]:
    """(drawing part, xdr:cNvPr) of every drawing object on worksheet part `sheet` in the order
    the drawing holds them, a group before the objects in it (CGL-197); a fallback copy
    (mc:Fallback) of an object is not one."""
    return [
        (drawing, c_nv_pr)
        for _, t, drawing in part_rels(parts, sheet)
        if t == _RT_DRAWING and drawing in parts.zip.namelist()
        for c_nv_pr in _DRAWING_OBJECTS(parts.xml(drawing))
    ]


def sheet_alt_texts(parts: Parts, sheet: str) -> list[tuple[int, str, str]]:
    """(object number, attribute, text) of each alt text on worksheet part `sheet` to translate:
    a title, then a description, of each object not marked decorative."""
    out = []
    for n, (_, c_nv_pr) in enumerate(drawing_objects(parts, sheet), 1):
        if is_decorative(c_nv_pr):
            continue
        for attr in ("title", "descr"):
            text = alt_text(c_nv_pr.get(attr))
            if text is not None:
                out.append((n, attr, text))
    return out


def alt_locator(sheet: str, number: int, attr: str) -> str:
    return f"sheet '{sheet}', drawing object {number}, alt {_ALT_NAMES[attr]}"


def parse_alt_locator(locator: str | None) -> tuple[str, int, str] | None:
    """The sheet name, object number and attribute of an alt text block's locator; None for
    any other locator. A cell's locator ends with its cell, an alt text's with "alt …", so
    neither reads as the other, whatever the sheet's name holds."""
    match = _ALT_LOCATOR.fullmatch(locator or "")
    if match is None:
        return None
    attr = next(a for a, name in _ALT_NAMES.items() if name == match.group(3))
    return match.group(1), int(match.group(2)), attr


def cell_locator(sheet: str, coordinate: str) -> str:
    return f"sheet '{sheet}', cell {coordinate}"


def parse_locator(locator: str | None) -> tuple[str, str] | None:
    """The sheet name and cell coordinate of a block's locator; None for any other locator."""
    match = _LOCATOR.fullmatch(locator or "")
    return None if match is None else (match.group(1), match.group(2))


# CGL-202: comments and printed headers and footers
_RT_COMMENTS = f"{_REL}/comments"
_RT_THREADED = "http://schemas.microsoft.com/office/2017/10/relationships/threadedComment"
_THREADED = "http://schemas.microsoft.com/office/spreadsheetml/2018/threadedcomments"
_NOTE_LOCATOR = re.compile(r"sheet '(.*)', comment on cell ([A-Z]+[0-9]+)")
_THREAD_LOCATOR = re.compile(r"sheet '(.*)', threaded comment ([0-9]+)")
HEADER_FOOTERS = (
    "oddHeader",
    "oddFooter",
    "evenHeader",
    "evenFooter",
    "firstHeader",
    "firstFooter",
)
_PRINT_LOCATOR = re.compile(rf"sheet '(.*)', ({'|'.join(HEADER_FOOTERS)}) section ([0-9]+)")
# A header's or footer's codes: && (an ampersand), &"font,style", a colour, a font size, and &
# with one character (&P page number, &N pages, &D date, &L left section, &B bold, …); a lone &
# at the end is kept as it is
_PRINT_CODE = re.compile(
    r'&(?:"[^"]*"?|K(?:[0-9A-Fa-f]{6}|[0-9]{2}[+-][0-9]{3})|[0-9]+|.|$)', re.DOTALL
)
_SECTION_CODES = ("&L", "&C", "&R")
# What prints in place of a code (a page number, the date, the file's name, a picture): not a look
_CONTENT_CODES = frozenset(f"&{c}" for c in "PNDTFAZG&")


def _is_look(code: str) -> bool:
    """A code that sets how the words look (font, size, colour, bold, …) rather than printing
    something: one at the start or end of a section stays outside its words."""
    return code not in _CONTENT_CODES


MAX_PRINT_CHARS = 255  # what Excel takes in one header or footer


def sheet_parts(parts: Parts, sheet: str, rel_type: str) -> list[str]:
    """The parts worksheet part `sheet` relates to with `rel_type`."""
    return [p for _, t, p in part_rels(parts, sheet) if t == rel_type and p in parts.zip.namelist()]


def _xml_keys(rpr: Any) -> frozenset[MarkKey]:
    """The marks of a comment run's properties (rPr): a b, i or u element turns its formatting on
    unless its val says off."""
    if rpr is None:
        return frozenset()
    keys: set[MarkKey] = set()
    for tag, kind in (("b", MarkKind.BOLD), ("i", MarkKind.ITALIC), ("u", MarkKind.UNDERLINE)):
        e = rpr.find(f"{{{_MAIN}}}{tag}")
        if e is not None and e.get("val", "true") not in ("0", "false", "none"):
            keys.add((kind, None))
    align = rpr.find(f"{{{_MAIN}}}vertAlign")
    if align is not None and align.get("val") == "superscript":
        keys.add((MarkKind.SUPERSCRIPT, None))
    elif align is not None and align.get("val") == "subscript":
        keys.add((MarkKind.SUBSCRIPT, None))
    return frozenset(keys)


@dataclasses.dataclass(frozen=True)
class Note:
    """An Excel note (a comment of the kind older versions write, xl/comments*.xml) to
    translate. When it starts with its author's name and a colon in a run of its own, as Excel
    writes one, that run (`kept`) stays as written and `lead` is the space after it."""

    ref: str  # the cell it is on
    element: Any  # its <text>
    kept: int  # the runs at its start that stay as written: 0 or 1
    lead: str
    text: str
    marks: list[InlineMark]


def _note(comment: Any, authors: list[str]) -> Note | None:
    element = comment.find(f"{{{_MAIN}}}text")
    if element is None:
        return None
    runs = [c for c in element if c.tag in (f"{{{_MAIN}}}r", f"{{{_MAIN}}}t")]
    pieces = []
    for run in runs:
        t = run if run.tag == f"{{{_MAIN}}}t" else run.find(f"{{{_MAIN}}}t")
        rpr = None if run.tag == f"{{{_MAIN}}}t" else run.find(f"{{{_MAIN}}}rPr")
        pieces.append((_plain(strip_nul(t.text or "")) if t is not None else "", _xml_keys(rpr)))
    author_id = comment.get("authorId", "")
    author = (
        authors[int(author_id)] if author_id.isdigit() and int(author_id) < len(authors) else ""
    )
    kept = int(len(pieces) > 1 and bool(author) and pieces[0][0].strip() == f"{author}:")
    rest = pieces[kept:]
    raw = "".join(t for t, _ in rest)
    lead = raw[: len(raw) - len(raw.lstrip())]
    keys = [k for t, k in rest for _ in t]
    text, marks = strip_marked(raw, marks_from_keys(raw, keys) if any(keys) else [])
    if not any(c.isalpha() for c in text):
        return None
    return Note(comment.get("ref", ""), element, kept, lead, text, marks)


def sheet_notes(parts: Parts, sheet: str) -> tuple[list[Note], int]:
    """The notes on worksheet part `sheet` to translate, and how many are the copy of a threaded
    comment Excel keeps for its older versions (left as written: the threaded comment is what
    Excel shows)."""
    threaded = {
        c.get("ref")
        for part in sheet_parts(parts, sheet, _RT_THREADED)
        for c in parts.xml(part).iter(f"{{{_THREADED}}}threadedComment")
    }
    notes, copies = [], 0
    for part in sheet_parts(parts, sheet, _RT_COMMENTS):
        root = parts.xml(part)
        authors = [a.text or "" for a in root.iter(f"{{{_MAIN}}}author")]
        for comment in root.iter(f"{{{_MAIN}}}comment"):
            if comment.get("ref") in threaded:
                copies += 1
                continue
            note = _note(comment, authors)
            if note is not None:
                notes.append(note)
    return notes, copies


def sheet_threads(parts: Parts, sheet: str) -> tuple[list[tuple[Any, str]], int]:
    """(text element, text) of each threaded comment and reply on worksheet part `sheet` to
    translate, numbered from 1 in the order the file holds them (`thread_locator`), with None
    for one that is not; and how many mention someone (left as written: a mention is a place
    in the text that a translation would move)."""
    out: list[tuple[Any, str]] = []
    mentions = 0
    for part in sheet_parts(parts, sheet, _RT_THREADED):
        for comment in parts.xml(part).iter(f"{{{_THREADED}}}threadedComment"):
            element = comment.find(f"{{{_THREADED}}}text")
            text = _plain(strip_nul(element.text or "")).strip() if element is not None else ""
            if any(True for _ in comment.iter(f"{{{_THREADED}}}mention")):
                mentions += any(c.isalpha() for c in text)
                text = ""
            out.append((element, text))
    return out, mentions


def note_locator(sheet: str, ref: str) -> str:
    return f"sheet '{sheet}', comment on cell {ref}"


def thread_locator(sheet: str, number: int) -> str:
    return f"sheet '{sheet}', threaded comment {number}"


def parse_note_locator(locator: str | None) -> tuple[str, str] | None:
    match = _NOTE_LOCATOR.fullmatch(locator or "")
    return None if match is None else (match.group(1), match.group(2))


def parse_thread_locator(locator: str | None) -> tuple[str, int] | None:
    match = _THREAD_LOCATOR.fullmatch(locator or "")
    return None if match is None else (match.group(1), int(match.group(2)))


@dataclasses.dataclass(frozen=True)
class PrintSection:
    """A section of a printed header or footer (its left, centre or right part): `code` the &L,
    &C or &R that starts it ("" before the first), then `lead`, the words (`core`) and `trail`
    as the file writes them. The codes and spaces around the words stay outside them."""

    code: str
    lead: str
    core: list[tuple[str, bool]]  # (piece, is it a code)
    trail: str

    @property
    def text(self) -> str:
        """The words as a passage reads them: && is an ampersand, every other code as written."""
        return "".join("&" if code and p == "&&" else p for p, code in self.core)

    @property
    def codes(self) -> list[str]:
        """The codes among the words, each as written: the translation must keep them."""
        return [p for p, code in self.core if code and p != "&&"]

    @property
    def written_core(self) -> str:
        """The words as the file writes them."""
        return "".join(p for p, _ in self.core)

    @property
    def has_words(self) -> bool:
        return any(c.isalpha() for p, code in self.core if not code for c in p)

    def written(self, core: str) -> str:
        return f"{self.code}{self.lead}{core}{self.trail}"


def print_sections(value: str) -> list[PrintSection]:
    """A header's or footer's text as its sections, in the order it holds them."""
    units: list[tuple[str, bool]] = []  # single characters, and codes
    at = 0
    for m in _PRINT_CODE.finditer(value):
        units += [(c, False) for c in value[at : m.start()]]
        units.append((m.group(), True))
        at = m.end()
    units += [(c, False) for c in value[at:]]
    groups: list[list[tuple[str, bool]]] = [[]]
    for unit in units:
        if unit[1] and unit[0] in _SECTION_CODES:
            groups.append([unit])
        else:
            groups[-1].append(unit)
    sections = []
    for group in groups:
        code = group[0][0] if group and group[0][1] and group[0][0] in _SECTION_CODES else ""
        body = group[1:] if code else group

        def outside(u: tuple[str, bool]) -> bool:
            return (u[1] and _is_look(u[0])) or (not u[1] and u[0].isspace())

        start, end = 0, len(body)
        while start < end and outside(body[start]):
            start += 1
        while end > start and outside(body[end - 1]):
            end -= 1
        sections.append(
            PrintSection(
                code,
                "".join(p for p, _ in body[:start]),
                _joined(body[start:end]),
                "".join(p for p, _ in body[end:]),
            )
        )
    return sections


def _joined(units: list[tuple[str, bool]]) -> list[tuple[str, bool]]:
    """Single characters joined into pieces of text between the codes."""
    out: list[tuple[str, bool]] = []
    for p, code in units:
        if not code and out and not out[-1][1]:
            out[-1] = (out[-1][0] + p, False)
        else:
            out.append((p, code))
    return out


def print_text(translation: str, codes: list[str]) -> str | None:
    """A translation as a header or footer writes it: each of `codes` it holds as written, and
    every other & doubled. None when it does not hold each code as often as the original does,
    since the header or footer would then print something else."""
    known = sorted(set(codes), key=len, reverse=True)
    out, used, at = [], Counter[str](), 0
    while at < len(translation):
        code = next((c for c in known if translation.startswith(c, at)), None)
        if code is not None:
            out.append(code)
            used[code] += 1
            at += len(code)
        else:
            out.append("&&" if translation[at] == "&" else translation[at])
            at += 1
    return "".join(out) if used == Counter(codes) else None


def print_codes(value: str) -> Counter[str]:
    """The codes a header's or footer's text holds, as Excel reads them, && (an ampersand) aside.
    A translated section whose codes read differently from the original's (a digit right after a
    font size, &14, would be read as part of it; +2 right after &P would add to the page number)
    keeps its original words."""
    codes: Counter[str] = Counter()
    for m in _PRINT_CODE.finditer(value):
        code = m.group()
        if code.upper() in ("&P", "&N"):  # a page number with +n or -n is another number
            offset = _PAGE_OFFSET.match(value, m.end())
            code += offset.group() if offset else ""
        if code != "&&":
            codes[code] += 1
    return codes


_PAGE_OFFSET = re.compile(r"[+-][0-9]+")


def print_length(value: str) -> int:
    """A header's or footer's length as Excel counts it (MAX_PRINT_CHARS): in UTF-16 units."""
    return len(value.encode("utf-16-le")) // 2


def header_footers(parts: Parts, sheet: str, *, views: bool = False) -> list[tuple[Any, str]]:
    """(element, name) of each printed header and footer of sheet part `sheet` that has text:
    the sheet's own; with `views`, those its saved custom views keep (left as written)."""
    root = parts.xml(sheet)
    path = "customSheetViews/customSheetView/headerFooter" if views else "headerFooter"
    out = []
    for hf in root.findall("/".join(f"{{{_MAIN}}}{tag}" for tag in path.split("/"))):
        for name in HEADER_FOOTERS:
            element = hf.find(f"{{{_MAIN}}}{name}")
            if element is not None and element.text:
                out.append((element, name))
    return out


def sheet_print_texts(parts: Parts, sheet: str) -> list[tuple[str, int, PrintSection]]:
    """(header or footer, section number, section) of each section with words of worksheet part
    `sheet`'s printed headers and footers."""
    return [
        (name, n, section)
        for element, name in header_footers(parts, sheet)
        for n, section in enumerate(print_sections(element.text), 1)
        if section.has_words
    ]


def _printed_with_words(parts: Parts, sheet: str, *, views: bool = False) -> int:
    """How many of sheet part `sheet`'s printed headers and footers (`header_footers`) have
    words."""
    return sum(
        1
        for element, _ in header_footers(parts, sheet, views=views)
        if any(section.has_words for section in print_sections(element.text))
    )


def print_locator(sheet: str, name: str, number: int) -> str:
    return f"sheet '{sheet}', {name} section {number}"


def parse_print_locator(locator: str | None) -> tuple[str, str, int] | None:
    match = _PRINT_LOCATOR.fullmatch(locator or "")
    return None if match is None else (match.group(1), match.group(2), int(match.group(3)))


def _font_keys(font: Any) -> frozenset[MarkKey]:
    keys: set[MarkKey] = set()
    if font.b:
        keys.add((MarkKind.BOLD, None))
    if font.i:
        keys.add((MarkKind.ITALIC, None))
    if font.u not in (None, "none"):
        keys.add((MarkKind.UNDERLINE, None))
    if font.vertAlign == "superscript":
        keys.add((MarkKind.SUPERSCRIPT, None))
    elif font.vertAlign == "subscript":
        keys.add((MarkKind.SUBSCRIPT, None))
    return frozenset(keys)


def _plain(text: str) -> str:
    return unescape(text).replace("\r\n", "\n").replace("\r", "\n")


def _cell_text(value: str | CellRichText) -> tuple[str, list[InlineMark]]:
    """The cell's text and marks. A character XML cannot hold, such as the carriage return of a
    Windows line break, is written `_x000D_` in the file; openpyxl leaves that as it is, so it is
    read here, and every line break becomes a line feed."""
    if not isinstance(value, CellRichText):
        return _plain(value).strip(), []
    pieces = [
        (_plain(p.text), _font_keys(p.font))
        if isinstance(p, TextBlock)
        else (_plain(p), frozenset())
        for p in value
    ]
    text = "".join(t for t, _ in pieces)
    keys = [k for t, k in pieces for _ in t]
    return strip_marked(text, marks_from_keys(text, keys) if any(keys) else [])


def _table_labels(sheet: Any) -> set[tuple[int, int]]:
    """(row, column) of the cells in the heading and totals rows of the sheet's tables. Excel
    keeps each column's name in the table too, and repairs (drops) a table whose heading cells
    no longer match it; renaming the column would break the formulas that name it."""
    cells: set[tuple[int, int]] = set()
    for table in sheet.tables.values():
        first_col, first_row, last_col, last_row = range_boundaries(table.ref)
        heading = 1 if table.headerRowCount is None else table.headerRowCount
        totals = table.totalsRowCount or 0
        rows = [*range(first_row, first_row + heading), *range(last_row - totals + 1, last_row + 1)]
        cells.update((r, c) for r in rows for c in range(first_col, last_col + 1))
    return cells


def _unread(path: Path, headings: int, left: Counter[str]) -> list[str]:
    with zipfile.ZipFile(path) as z:
        names = z.namelist()
        charts = sum(1 for n in names if _CHART_PART.fullmatch(n))
        boxes = 0
        for name in names:
            if _DRAWING_PART.fullmatch(name):
                boxes += len(_SHAPE_WITH_TEXT(etree.fromstring(z.read(name), xml_parser())))
    return unread_notices(
        [
            (charts, "chart", "charts"),
            (left["mention"], "comment that mentions someone", "comments that mention someone"),
            (
                left["copy"],
                "copy of a threaded comment kept for older versions of Excel",
                "copies of threaded comments kept for older versions of Excel",
            ),
            (boxes, "text box", "text boxes"),
            (headings, "table heading", "table headings"),
            (
                left["chartsheet"],
                "printed header or footer of a chart sheet",
                "printed headers and footers of chart sheets",
            ),
            (
                left["view"],
                "printed header or footer of a custom view",
                "printed headers and footers of custom views",
            ),
        ]
    )


# (kind, locator, text, marks, literals) of a block read from a sheet's drawings, charts,
# diagrams, comments or printed headers and footers
_Extra = tuple[BlockKind, str, str, list[InlineMark], list[str]]


def _drawn(texts: list[DrawingText]) -> list[_Extra]:
    """The blocks of a sheet's charts' and diagrams' text (CGL-201)."""
    return [(t.kind, t.locator, t.text, t.marks, []) for t in texts]


def _extras(path: Path) -> tuple[dict[str, list[_Extra]], list[_Extra], Counter[str]]:
    """Each worksheet's alt texts, the text of its charts and diagrams (`sheet_drawing_text`),
    its comments and its printed headers and footers, in that order, by its name; the text of
    the chartsheets' charts, which come after every sheet; and what of them is left as
    written."""
    left: Counter[str] = Counter()
    out: dict[str, list[_Extra]] = {}
    charted: list[_Extra] = []
    with zipfile.ZipFile(path) as z:
        parts = PartReader(z)
        for name, part in worksheets(parts).items():
            if part is None:
                continue
            items: list[_Extra] = [
                (BlockKind.ALT_TEXT, alt_locator(name, n, attr), text, [], [])
                for n, attr, text in sheet_alt_texts(parts, part)
            ]
            items += _drawn(sheet_drawing_text(parts, name, part))
            notes, copies = sheet_notes(parts, part)
            left["copy"] += copies
            items += [
                (BlockKind.COMMENT, note_locator(name, n.ref), n.text, n.marks, []) for n in notes
            ]
            threads, mentions = sheet_threads(parts, part)
            left["mention"] += mentions
            items += [
                (BlockKind.COMMENT, thread_locator(name, n), text, [], [])
                for n, (_, text) in enumerate(threads, 1)
                if text
            ]
            items += [
                (BlockKind.PARAGRAPH, print_locator(name, hf, n), sec.text, [], sec.codes)
                for hf, n, sec in sheet_print_texts(parts, part)
            ]
            out[name] = items
            left["view"] += _printed_with_words(parts, part, views=True)
        for name, chartsheet in chartsheets(parts).items():
            charted += _drawn(sheet_drawing_text(parts, name, chartsheet))
            left["chartsheet"] += _printed_with_words(parts, chartsheet)
            left["view"] += _printed_with_words(parts, chartsheet, views=True)
    return out, charted, left


def _add_extras(blocks: list[Block], source: str, extras: list[_Extra]) -> None:
    """Blocks of their own (`separate`) for `extras`."""
    for kind, locator, text, marks, literals in extras:
        index = len(blocks)
        provenance = Provenance(
            source_path=source,
            index=index,
            locator=locator,
            marks=marks,
            literals=literals,
            separate=True,
        )
        blocks.append(Block(id=f"b{index + 1}", kind=kind, text=text, provenance=provenance))


class XlsxIngestor:
    format = "xlsx"
    extensions = (EXTENSION,)

    def ingest(self, path: Path) -> SourceDocument:
        check_office_file(path, APP, EXTENSION)
        try:
            workbook = openpyxl.load_workbook(path, rich_text=True)
        except Exception as e:  # openpyxl raises several unrelated types for bad files
            reason = error_reason(e)
            raise IngestError(f"{path.name} is not a readable {APP} file ({reason})") from e
        blocks: list[Block] = []
        headings = 0
        try:
            extras, charted, left = _extras(path)
            for sheet in workbook.worksheets:
                labels = _table_labels(sheet)
                # the cells that exist, row by row; iter_rows would make every empty cell of a
                # sheet whose recorded size is far larger than its content
                for _, cell in sorted(sheet._cells.items()):
                    if cell.data_type != "s" or cell.value is None:
                        continue
                    text, marks = _cell_text(cell.value)
                    if not any(c.isalpha() for c in text):
                        continue
                    if (cell.row, cell.column) in labels:
                        headings += 1
                        continue
                    index = len(blocks)
                    provenance = Provenance(
                        source_path=str(path),
                        index=index,
                        locator=cell_locator(sheet.title, cell.coordinate),
                        marks=marks,
                    )
                    blocks.append(
                        Block(
                            id=f"b{index + 1}",
                            kind=BlockKind.TABLE_CELL,
                            text=text,
                            provenance=provenance,
                        )
                    )
                _add_extras(blocks, str(path), extras.get(sheet.title, []))
            _add_extras(blocks, str(path), charted)  # CGL-201
            notices = _unread(path, headings, left)
        except Exception as e:  # malformed content in a file that opens
            raise IngestError(
                f"{path.name} is not a readable {APP} file: part of it is damaged "
                f"({error_reason(e)})"
            ) from e
        return SourceDocument(
            source_path=str(path),
            format=self.format,
            sha256=file_sha256(path),
            blocks=blocks,
            notices=notices,
        )
