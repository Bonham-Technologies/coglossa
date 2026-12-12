"""The Excel download (CGL-110): the translation written back into a copy of the original
workbook. Only the text cells and the drawing objects' alt text (CGL-197) that were read change;
every other part of the file is copied as it is, so formulas, numbers, dates, sheet names and
sizes, merged cells, styles, charts and pictures stay exactly as they were.

The workbook is edited as XML rather than loaded and saved again by a spreadsheet library,
which would drop what it cannot read (charts, shapes). A translated cell holds its text in
place ("inline"), with its words' bold, italic, underlined, superscript and subscript where the
passage kept them (CGL-108) and the look of its first original run; shared texts no cell uses
any more are emptied, so the original text does not stay hidden in the file. A cell whose
sentences were translated together with an earlier cell's is left empty. A picture's title or
description takes its translation in its drawing part; one without a translation keeps its
words, and so does every one in a workbook translated before alt text was read."""

import re
from copy import deepcopy
from typing import Any

from lxml import etree
from openpyxl.utils.cell import coordinate_to_tuple, get_column_letter

from coglossa.export.office import (
    ExportError,
    ZipPackage,
    a_file,
    alt_translation,
    blocks_in_order,
    check_original,
    mismatch,
    translations,
)
from coglossa.export.rows import source_name
from coglossa.ingest.xlsx import (
    APP,
    EXTENSION,
    drawing_objects,
    parse_alt_locator,
    parse_locator,
    part_rels,
    workbook_part,
    worksheets,
)
from coglossa.schema import InlineMark, MarkKind, Report
from coglossa.segment.markup import char_keys
from coglossa.text import clean_text

_MAIN = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
_REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
_XML_SPACE = "{http://www.w3.org/XML/1998/namespace}space"
_RT_STRINGS = f"{_REL}/sharedStrings"
_TEXT_TYPES = ("s", "inlineStr", "str")
# Text Excel would read as an escaped character (`_x000D_`); its "_" is escaped in turn
_LOOKS_ESCAPED = re.compile(r"_(?=x[0-9A-Fa-f]{4}_)")
# Each kind of formatting: the run property that turns it on
_PROPS = (
    (MarkKind.BOLD, "b", None),
    (MarkKind.ITALIC, "i", None),
    (MarkKind.UNDERLINE, "u", None),
    (MarkKind.SUPERSCRIPT, "vertAlign", "superscript"),
    (MarkKind.SUBSCRIPT, "vertAlign", "subscript"),
)


def _q(tag: str) -> str:
    return f"{{{_MAIN}}}{tag}"


def _string_items(c: Any, shared: list[Any]) -> Any | None:
    """The element holding a text cell's text: its shared string, or its own inline string."""
    if c.get("t") == "s":
        v = c.find(_q("v"))
        try:
            return shared[int(v.text)]
        except (AttributeError, IndexError, TypeError, ValueError):
            return None
    return c.find(_q("is"))


def _base_props(item: Any | None) -> Any | None:
    """The look of the cell's first original run, without the formatting the marks set."""
    rpr = None if item is None else item.find(f"{_q('r')}/{_q('rPr')}")
    if rpr is None:
        return None
    rpr = deepcopy(rpr)
    for child in list(rpr):
        if child.tag in {_q(tag) for _, tag, _ in _PROPS}:
            rpr.remove(child)
    return rpr


def _text_element(parent: Any, text: str) -> None:
    t = etree.SubElement(parent, _q("t"))
    t.text = _LOOKS_ESCAPED.sub("_x005F_", text)
    if text != text.strip():
        t.set(_XML_SPACE, "preserve")


def _inline(text: str, marks: list[InlineMark], base: Any | None) -> Any:
    inline = etree.Element(_q("is"))
    if not marks and base is None:
        _text_element(inline, text)
        return inline
    keys = char_keys(len(text), marks)
    start = 0
    while start < len(text):
        end = start + 1
        while end < len(text) and keys[end] == keys[start]:
            end += 1
        r = etree.SubElement(inline, _q("r"))
        rpr = deepcopy(base) if base is not None else etree.Element(_q("rPr"))
        kinds = {kind for kind, _ in keys[start]}
        for kind, tag, value in _PROPS:
            if kind in kinds and rpr.find(_q(tag)) is None:
                prop = etree.SubElement(rpr, _q(tag))
                if value is not None:
                    prop.set("val", value)
        if len(rpr):
            r.append(rpr)
        _text_element(r, text[start:end])
        start = end
    return inline


def _cells(sheet: Any) -> Any:
    """(coordinate, c element) of every cell of a sheet. A row's or a cell's position may be left
    out of the file, and is then the one after the previous one, as openpyxl reads it."""
    row = 0
    for r in sheet.iter(_q("row")):
        row = int(float(r.get("r"))) if r.get("r") else row + 1
        col = 0
        for c in r.iter(_q("c")):
            ref = c.get("r")
            if ref:
                at, col = coordinate_to_tuple(ref)
            else:
                at, col = row, col + 1
            yield f"{get_column_letter(col)}{at}", c


def _write_cell(c: Any, inline: Any | None) -> None:
    """The cell holds `inline`; None leaves it empty (it keeps its look)."""
    for child in list(c):
        if child.tag in (_q("v"), _q("is")):
            c.remove(child)
    if inline is None:
        c.attrib.pop("t", None)
        return
    ext = c.find(_q("extLst"))
    if ext is not None:
        ext.addprevious(inline)
    else:
        c.append(inline)
    c.set("t", "inlineStr")


def translated_xlsx(report: Report, original: bytes) -> bytes:
    check_original(report, original, "xlsx", APP, EXTENSION)
    try:
        return _translated(report, original)
    except ExportError:
        raise
    except Exception as e:  # malformed markup the ingestor's library read past
        raise ExportError(
            f"{source_name(report).name} could not be written back as {a_file(APP)}: part of it "
            "is damaged"
        ) from e


def _translated(report: Report, original: bytes) -> bytes:
    package = ZipPackage(original)
    rels = part_rels(package, workbook_part(package))
    sheets = worksheets(package)
    strings = next((p for _, t, p in rels if t == _RT_STRINGS), None)
    shared = list(package.xml(strings).iter(_q("si"))) if strings else []
    texts = translations(report)
    objects: dict[str, list[tuple[str, Any]]] = {}  # sheet name -> its drawing objects

    wanted: dict[str, dict[str, Any]] = {}  # sheet part -> cell -> its block
    for block in blocks_in_order(report):
        alt = parse_alt_locator(block.provenance.locator)
        if alt is not None:
            name, number, attr = alt
            if name not in objects:
                part = sheets.get(name)
                objects[name] = drawing_objects(package, part) if part is not None else []
            found = objects[name]
            if not 1 <= number <= len(found) or found[number - 1][1].get(attr) is None:
                raise mismatch(report, APP)  # not where the block was read from
            text = alt_translation(texts.get(block.id))
            if text is not None:
                drawing, c_nv_pr = found[number - 1]
                c_nv_pr.set(attr, text)
                package.changed[drawing] = b""
            continue
        where = parse_locator(block.provenance.locator)
        part = sheets.get(where[0]) if where is not None else None
        if where is None or part is None:
            raise mismatch(report, APP)
        wanted.setdefault(part, {})[where[1]] = block
    for part, cells in wanted.items():
        found = 0
        for ref, c in _cells(package.xml(part)):
            block = cells.get(ref)
            if block is None:
                continue
            if c.get("t") not in _TEXT_TYPES or c.find(_q("f")) is not None:
                raise mismatch(report, APP)
            item = texts.get(block.id)
            text, marks = (clean_text(item.text), item.marks) if item else ("", [])
            base = _base_props(_string_items(c, shared))
            _write_cell(c, _inline(text, marks, base) if text else None)
            package.changed[part] = b""
            found += 1
        if found != len(cells):
            raise mismatch(report, APP)
    if strings:
        _empty_unused(package, strings, shared, sheets.values())
    return package.save()


def _empty_unused(package: ZipPackage, strings: str, shared: list[Any], sheets: Any) -> None:
    """Shared texts no cell of any sheet uses any more are emptied (their indexes stay)."""
    used: set[int] = set()
    refs = 0
    for part in sheets:
        if part is None:
            continue
        for v in package.xml(part).iterfind(f".//{_q('c')}[@t='s']/{_q('v')}"):
            refs += 1
            if (v.text or "").strip().isdigit():
                used.add(int(v.text))
    emptied = False
    for n, si in enumerate(shared):
        if n not in used and (len(si) != 1 or si[0].tag != _q("t") or si[0].text):
            for child in list(si):
                si.remove(child)
            etree.SubElement(si, _q("t"))
            emptied = True
    if emptied:
        root = package.xml(strings)
        if root.get("count") is not None:
            root.set("count", str(refs))
        package.changed[strings] = b""
