"""The Excel download (CGL-110): the translation written back into a copy of the workbook."""

import io
import re
import zipfile

import pytest
from lxml import etree
from openpyxl import Workbook, load_workbook
from openpyxl.cell.rich_text import CellRichText, TextBlock

from coglossa.export.office import ExportError
from coglossa.export.xlsx import _label_cells, translated_xlsx
from coglossa.ingest import registry
from coglossa.schema import BlockKind, InlineMark, MarkKind, Report, SpanFormatting
from tests.export.conftest import translated_report
from tests.ingest.office_files import (
    OLE_HEADER,
    alt_workbook,
    chart_workbook,
    table_workbook,
    workbook,
)


def _report_of(data: bytes, tmp_path, name: str = "budget") -> Report:
    path = tmp_path / f"{name}.xlsx"
    path.write_bytes(data)
    blocks = registry.ingest_file(path).blocks
    return translated_report(blocks, data, fmt="xlsx", name=name)


def _cells(data: bytes) -> dict[tuple[str, str], tuple]:
    """Every cell of every sheet: its value, its type and its number format."""
    wb = load_workbook(io.BytesIO(data))
    return {
        (ws.title, c.coordinate): (c.value, c.data_type, c.number_format, c.font.b)
        for ws in wb.worksheets
        for row in ws.iter_rows()
        for c in row
    }


def _shape(data: bytes) -> list:
    wb = load_workbook(io.BytesIO(data))
    return [
        (ws.title, ws.dimensions, sorted(str(r) for r in ws.merged_cells.ranges))
        for ws in wb.worksheets
    ]


def _part(data: bytes, name: str) -> str:
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        return z.read(name).decode("utf-8")


def test_text_cells_are_translated_and_nothing_else_changes(tmp_path):
    """Acceptance 2: formulas, numbers, dates and the sheets' names and sizes are unchanged."""
    original = workbook(tmp_path).read_bytes()
    report = _report_of(original, tmp_path)
    data = translated_xlsx(report, original)
    translated = {
        ("Budget", "A1"),
        ("Budget", "B1"),
        ("Budget", "C1"),
        ("Budget", "A2"),
        ("Budget", "A3"),
        ("Budget", "A4"),
        ("Budget", "A6"),
        ("Notes", "B2"),
    }
    before, after = _cells(original), _cells(data)
    assert before.keys() == after.keys()
    for key, (value, kind, number_format, bold) in before.items():
        if key in translated:
            assert after[key] == (f"[en] {value}", kind, number_format, bold), key
        else:
            assert after[key] == (value, kind, number_format, bold), key
    assert after[("Budget", "B4")][0] == "=SUM(B2:B3)"
    assert after[("Notes", "B3")][0] == "=Budget!B4*2"
    assert after[("Budget", "E1")][0] == "00123"
    assert after[("Budget", "A1")][3] is True  # the cell's own bold stays
    assert _shape(data) == _shape(original)
    with zipfile.ZipFile(io.BytesIO(original)) as a, zipfile.ZipFile(io.BytesIO(data)) as b:
        assert a.namelist() == b.namelist()
        for name in a.namelist():  # the chart, the drawing, the comment, the styles...
            if not re.fullmatch(r"xl/worksheets/sheet\d\.xml|xl/sharedStrings\.xml", name):
                assert a.read(name) == b.read(name), name
    strings = _part(data, "xl/sharedStrings.xml")
    assert "Loyer du bureau" not in strings  # the original text does not stay hidden
    assert "00123" in strings  # still used by its cell
    assert 'count="2"' in strings  # two cells still use a shared string (E1, E2)


def _with_text(report: Report, block_text: str, text: str, marks: list[InlineMark]) -> Report:
    block = next(b for b in report.blocks if b.text == block_text)
    segment = next(s for s in report.segments if s.block_id == block.id)
    formatting = SpanFormatting(text=text, marks=marks)
    spans = [
        s.model_copy(update={"text": text, "formatting": formatting})
        if s.start == segment.id
        else s
        for s in report.spans
    ]
    return report.model_copy(update={"spans": spans})


def test_words_keep_their_formatting_and_the_cells_look(tmp_path):
    original = workbook(tmp_path).read_bytes()
    marks = [
        InlineMark(start=0, end=6, kind=MarkKind.BOLD),
        InlineMark(start=7, end=12, kind=MarkKind.ITALIC),
        InlineMark(start=7, end=12, kind=MarkKind.UNDERLINE),
        InlineMark(start=14, end=15, kind=MarkKind.SUPERSCRIPT),
        InlineMark(start=17, end=18, kind=MarkKind.SUBSCRIPT),
    ]
    report = _report_of(original, tmp_path)
    report = _with_text(report, "Frais urgents à payer", "Urgent costs x2 y3 ", marks)
    report = _with_text(report, "Loyer du bureau", "Office rent", [])
    data = translated_xlsx(report, original)
    ws = load_workbook(io.BytesIO(data), rich_text=True)["Budget"]
    rich = ws["A3"].value
    assert isinstance(rich, CellRichText)
    blocks = [b for b in rich if isinstance(b, TextBlock)]
    assert [b.text for b in blocks] == ["Urgent", " ", "costs", " x", "2", " y", "3", " "]
    assert [bool(b.font.b) for b in blocks][:3] == [True, False, False]
    assert (blocks[2].font.i, blocks[2].font.u) == (True, "single")
    assert (blocks[4].font.vertAlign, blocks[6].font.vertAlign) == ("superscript", "subscript")
    assert {b.font.rFont for b in blocks} == {"Calibri"}  # the first original run's look
    assert ws["A2"].value == "Office rent"
    assert '<t xml:space="preserve">' in _part(data, "xl/worksheets/sheet1.xml")


def test_a_cell_translated_with_the_one_before_is_left_empty(tmp_path):
    original = workbook(tmp_path).read_bytes()
    report = _report_of(original, tmp_path)
    first, second = report.spans[3], report.spans[4]  # A2 and A3
    merged = first.model_copy(update={"end": second.end, "text": "[en] Rent and costs."})
    spans = [merged if s is first else s for s in report.spans if s is not second]
    data = translated_xlsx(report.model_copy(update={"spans": spans}), original)
    ws = load_workbook(io.BytesIO(data))["Budget"]
    assert (ws["A2"].value, ws["A3"].value) == ("[en] Rent and costs.", None)


def test_inline_text_and_cell_extensions(tmp_path):
    wb = Workbook()
    wb.active.title = "Feuille"
    wb.active["A1"] = "Bonjour"
    wb.active["B1"] = "Au revoir"
    buffer = io.BytesIO()
    wb.save(buffer)
    original = _rewrite(
        buffer.getvalue(),
        "xl/worksheets/sheet1.xml",
        lambda xml: xml.replace("</is></c>", "</is><extLst/></c>", 1),
    )
    report = _report_of(original, tmp_path, name="inline")
    data = translated_xlsx(report, original)
    sheet = _part(data, "xl/worksheets/sheet1.xml")
    assert "<is><t>[en] Bonjour</t></is><extLst/>" in sheet
    assert load_workbook(io.BytesIO(data))["Feuille"]["B1"].value == "[en] Au revoir"


def _rewrite(data: bytes, name: str, change) -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(data)) as zin, zipfile.ZipFile(out, "w") as zout:
        for info in zin.infolist():
            content = zin.read(info)
            if info.filename == name:
                content = change(content.decode("utf-8")).encode("utf-8")
            zout.writestr(info, content)
    return out.getvalue()


def test_only_the_file_that_was_translated_can_be_written_back(tmp_path):
    original = workbook(tmp_path).read_bytes()
    report = _report_of(original, tmp_path)
    as_deck = report.model_copy(
        update={"document": report.document.model_copy(update={"format": "pptx"})}
    )
    with pytest.raises(ExportError, match="only a translation of an Excel file"):
        translated_xlsx(as_deck, original)
    with pytest.raises(ExportError, match="stored copy of budget.xlsx is not the file"):
        translated_xlsx(report, original + b"x")
    for locator in (
        "sheet 'Gone', cell A1",
        "slide 1, shape 2, paragraph 1",
        "sheet 'Budget', cell Z99",
        "sheet 'Budget', cell B2",
    ):
        block = report.blocks[0]
        moved = block.model_copy(
            update={"provenance": block.provenance.model_copy(update={"locator": locator})}
        )
        changed = report.model_copy(update={"blocks": [moved, *report.blocks[1:]]})
        with pytest.raises(ExportError, match="does not match the text that was translated"):
            translated_xlsx(changed, original)


def test_a_file_that_cannot_be_written_back_says_so(tmp_path):
    original = workbook(tmp_path).read_bytes()
    report = _report_of(original, tmp_path)
    for data, message in (
        (OLE_HEADER, "budget.xlsx is password-protected"),
        (b"a,b", "budget.xlsx is not a readable Excel file"),
        (
            _rewrite(original, "xl/sharedStrings.xml", lambda xml: xml[:40]),
            "budget.xlsx could not be written back as an Excel file: part of it is damaged",
        ),
    ):
        broken = report.model_copy(
            update={"document": translated_report([], data, fmt="xlsx", name="budget").document}
        )
        with pytest.raises(ExportError, match=message):
            translated_xlsx(broken, data)


def test_cells_without_a_position_in_the_file_are_found(tmp_path):
    """A row's and a cell's position may be left out of the file; Excel and openpyxl then count
    from the one before, and so does the download."""
    wb = Workbook()
    wb.active.title = "Feuille"
    wb.active["A1"] = "Bonjour"
    wb.active["B1"] = 3
    wb.active["C1"] = "Au revoir"
    wb.active["A2"] = "Merci"
    buffer = io.BytesIO()
    wb.save(buffer)
    original = _rewrite(
        buffer.getvalue(),
        "xl/worksheets/sheet1.xml",
        lambda xml: re.sub(r' r="[A-Z]*[0-9]+"', "", xml),
    )
    report = _report_of(original, tmp_path, name="positions")
    data = translated_xlsx(report, original)
    ws = load_workbook(io.BytesIO(data))["Feuille"]
    assert [ws[c].value for c in ("A1", "B1", "C1", "A2")] == [
        "[en] Bonjour",
        3,
        "[en] Au revoir",
        "[en] Merci",
    ]


def test_text_that_looks_like_an_escaped_character_stays_as_it_is(tmp_path):
    """Excel reads `_x0041_` in a cell's text as "A": a translation that says it literally has
    its "_" escaped in turn, and a line break the file escaped (`_x000D_`) is read as one."""
    original = _rewrite(
        workbook(tmp_path).read_bytes(),
        "xl/sharedStrings.xml",
        lambda xml: xml.replace("Loyer du bureau", "Loyer_x000D_\ndu bureau", 1),
    )
    report = _report_of(original, tmp_path)
    assert report.blocks[3].text == "Loyer\ndu bureau"
    spans = [
        s.model_copy(update={"text": "Code _x0041_ here"}) if n == 3 else s
        for n, s in enumerate(report.spans)
    ]
    data = translated_xlsx(report.model_copy(update={"spans": spans}), original)
    assert "<t>Code _x005F_x0041_ here</t>" in _part(data, "xl/worksheets/sheet1.xml")


def test_a_tables_heading_cells_still_match_its_column_names(tmp_path):
    """Excel repairs, and so drops, a table whose heading cells differ from its columns' names."""
    original = table_workbook(tmp_path).read_bytes()
    data = translated_xlsx(_report_of(original, tmp_path, name="clients"), original)
    ws = load_workbook(io.BytesIO(data))["Clients"]
    names = re.findall(r'<tableColumn [^>]*name="([^"]*)"', _part(data, "xl/tables/table1.xml"))
    assert names == ["Nom", "Ville"]
    assert [ws["A1"].value, ws["B1"].value] == names
    assert ws["A4"].value == "Total général"
    assert [ws["A2"].value, ws["D1"].value] == ["[en] Dupont", "[en] Hors du tableau"]
    assert _part(data, "xl/tables/table1.xml") == _part(original, "xl/tables/table1.xml")


_CNVPR = "{http://schemas.openxmlformats.org/drawingml/2006/spreadsheetDrawing}cNvPr"


def _alt_of(data: bytes, name: str) -> list[tuple[str | None, str | None]]:
    """(title, description) of each drawing object of a drawing part, fallback copies too."""
    root = etree.fromstring(_part(data, name).encode())
    return [(c.get("title"), c.get("descr")) for c in root.iter(_CNVPR)]


def test_alt_text_is_written_back_in_place_and_nothing_else_changes(tmp_path):
    """CGL-197: each drawing object's translated title and description replace the original
    ones in its drawing; every other part is copied as it is, and a chartsheet's chart keeps
    its alt text."""
    original = alt_workbook(tmp_path).read_bytes()
    data = translated_xlsx(_report_of(original, tmp_path, name="alt"), original)
    assert _alt_of(data, "xl/drawings/drawing1.xml") == [
        ("[en] Notre logo", "[en] Le logo"),
        (None, "photo.png"),
        (None, "Bord"),  # decorative
        (None, "[en] Ventes par mois"),
        (None, "[en] Deux plans"),
        (None, "[en] Le plan du site"),
        (None, "[en] Une flèche"),
        (None, "Une flèche"),  # the fallback copy is left as it is
    ]
    assert _alt_of(data, "xl/drawings/drawing2.xml") == [(None, "[en] La mairie")]
    with zipfile.ZipFile(io.BytesIO(original)) as a, zipfile.ZipFile(io.BytesIO(data)) as b:
        assert a.namelist() == b.namelist()
        changed = {n for n in a.namelist() if a.read(n) != b.read(n)}
        assert changed == {
            "xl/worksheets/sheet1.xml",
            "xl/worksheets/sheet2.xml",
            "xl/drawings/drawing1.xml",
            "xl/drawings/drawing2.xml",
            "xl/sharedStrings.xml",  # the cells' original texts, emptied
        }
        # in a drawing, only the alt text changed
        for name in ("xl/drawings/drawing1.xml", "xl/drawings/drawing2.xml"):
            before, after = etree.fromstring(a.read(name)), etree.fromstring(b.read(name))
            for c, out in zip(before.iter(_CNVPR), after.iter(_CNVPR), strict=True):
                for attr in ("title", "descr"):
                    if out.get(attr) is not None:
                        c.set(attr, out.get(attr))
            assert etree.tostring(before, method="c14n") == etree.tostring(after, method="c14n")


def test_alt_text_without_a_translation_keeps_its_original_words(tmp_path):
    original = alt_workbook(tmp_path).read_bytes()
    report = _report_of(original, tmp_path, name="alt")
    spans = [
        s.model_copy(update={"text": ""}) if s.text == "[en] Le plan du site" else s
        for s in report.spans
        if s.text != "[en] Deux plans"
    ]
    data = translated_xlsx(report.model_copy(update={"spans": spans}), original)
    alt = _alt_of(data, "xl/drawings/drawing1.xml")
    assert alt[4:6] == [(None, "Deux plans"), (None, "Le plan du site")]


def test_alt_text_of_a_run_from_before_or_that_does_not_match(tmp_path):
    """A workbook translated before CGL-197 downloads with its alt text as written; an alt
    text block whose object or attribute the file does not have is refused."""
    original = alt_workbook(tmp_path).read_bytes()
    report = _report_of(original, tmp_path, name="alt")
    cells = [b for b in report.blocks if b.kind is not BlockKind.ALT_TEXT]
    data = translated_xlsx(report.model_copy(update={"blocks": cells}), original)
    assert _part(data, "xl/drawings/drawing1.xml") == _part(original, "xl/drawings/drawing1.xml")
    alt = next(b for b in report.blocks if b.kind is BlockKind.ALT_TEXT)
    for locator in (
        "sheet 'Plan d'été', drawing object 99, alt text",
        "sheet 'Plan d'été', drawing object 2, alt title",  # no title there
        "sheet 'Graphique', drawing object 1, alt text",  # a chartsheet
        "sheet 'Nowhere', drawing object 1, alt text",
    ):
        moved = alt.model_copy(
            update={"provenance": alt.provenance.model_copy(update={"locator": locator})}
        )
        blocks = [moved if b is alt else b for b in report.blocks]
        with pytest.raises(ExportError, match="does not match the text that was translated"):
            translated_xlsx(report.model_copy(update={"blocks": blocks}), original)


_C = "{http://schemas.openxmlformats.org/drawingml/2006/chart}"
_A = "{http://schemas.openxmlformats.org/drawingml/2006/main}"


def _strings(xml: str) -> list[str]:
    """Every paragraph's text of a chart or a diagram part, then every value it caches."""
    root = etree.fromstring(xml.encode())
    paragraphs = ["".join(t.text or "" for t in p.iter(f"{_A}t")) for p in root.iter(f"{_A}p")]
    return [p for p in paragraphs if p] + [v.text or "" for v in root.iter(f"{_C}v")]


def _skeleton(xml: str) -> bytes:
    """A chart or diagram part without its words (runs, line breaks, cached words)."""
    root = etree.fromstring(xml.encode(), etree.XMLParser(remove_blank_text=True))
    for p in root.iter(f"{_A}p"):
        for child in list(p):
            if child.tag in (f"{_A}r", f"{_A}br"):
                p.remove(child)
    for v in root.iter(f"{_C}v"):
        if v.getparent().getparent().tag != f"{_C}numCache":
            v.text = ""
    return etree.tostring(root, method="c14n")


def test_chart_and_diagram_text_is_written_back_and_matches_the_cells(tmp_path):
    """CGL-201: a chart's titles and the series name typed in it, and a diagram's text (in its
    data model and in the drawing Excel caches), come back translated; the categories and
    series name a chart shows from cells show the cells' translation, on a chartsheet too;
    numbers, number formats and every other part stay as they were."""
    original = chart_workbook(tmp_path).read_bytes()
    data = translated_xlsx(_report_of(original, tmp_path, name="charts"), original)
    with zipfile.ZipFile(io.BytesIO(original)) as a, zipfile.ZipFile(io.BytesIO(data)) as b:
        assert a.namelist() == b.namelist()
        changed = {n for n in a.namelist() if a.read(n) != b.read(n)}
    assert changed == {
        "xl/worksheets/sheet1.xml",
        "xl/sharedStrings.xml",
        "xl/charts/chart1.xml",
        "xl/charts/chart2.xml",
        "xl/diagrams/data1.xml",
        "xl/diagrams/drawing1.xml",
    }
    for name in changed - {"xl/worksheets/sheet1.xml", "xl/sharedStrings.xml"}:
        assert _skeleton(_part(original, name)) == _skeleton(_part(data, name))
    cells = load_workbook(io.BytesIO(data))["Ventes"]
    labels = [cells["A2"].value, cells["A3"].value, cells["A4"].value]
    assert labels == ["[en] Nord", "[en] Sud", "2026"]
    assert _strings(_part(data, "xl/charts/chart1.xml")) == [
        "[en] Ventes par région",
        "[en] Région",
        "[en] Montant",
        cells["B1"].value,  # "[en] Ventes", from its cell
        *labels,
        *("12", "7", "3"),
        "[en] Prévision",  # typed in the chart
        *labels,
        *("12", "7", "3"),
    ]
    assert _strings(_part(data, "xl/charts/chart2.xml")) == [
        "[en] Évolution",
        *labels,
        *("12", "7", "3"),
    ]
    for name in ("xl/diagrams/data1.xml", "xl/diagrams/drawing1.xml"):
        assert _strings(_part(data, name)) == ["[en] Planifier", "[en] Agir vite", "[en] 2026"]
    assert "<c:formatCode>General</c:formatCode>" in _part(data, "xl/charts/chart1.xml")
    assert '<c:numFmt formatCode="0.0" sourceLinked="0"/>' in _part(data, "xl/charts/chart1.xml")


def test_a_chart_shows_what_its_cells_hold(tmp_path):
    """A label whose cell was left empty (translated with the cell before) is empty in the
    chart too; one whose cell has no translation, or whose cached words are not the cell's,
    stays as it was."""
    original = chart_workbook(tmp_path).read_bytes()
    report = _report_of(original, tmp_path, name="charts")
    spans = [s for s in report.spans if s.text != "[en] Sud"]
    data = translated_xlsx(report.model_copy(update={"spans": spans}), original)
    cached = _strings(_part(data, "xl/charts/chart1.xml"))
    assert cached[4:7] == ["[en] Nord", "", "2026"]
    stale = _rewrite(
        original,
        "xl/charts/chart1.xml",
        lambda xml: xml.replace("<c:v>Nord</c:v>", "<c:v>Nord-Est</c:v>", 1),
    )
    report = _report_of(stale, tmp_path, name="charts")
    cached = _strings(_part(translated_xlsx(report, stale), "xl/charts/chart1.xml"))
    assert cached[4] == "Nord-Est"
    assert cached[11] == "[en] Nord"


def test_a_run_from_before_chart_text_was_read_still_downloads(tmp_path):
    """A workbook translated before CGL-201 has no chart or diagram blocks: its download works,
    its charts keep their own words and show their cells' translation; a chart block the
    workbook does not have is refused."""
    original = chart_workbook(tmp_path).read_bytes()
    report = _report_of(original, tmp_path, name="charts")
    cells = [b for b in report.blocks if b.kind is BlockKind.TABLE_CELL]
    data = translated_xlsx(report.model_copy(update={"blocks": cells}), original)
    chart = _strings(_part(data, "xl/charts/chart1.xml"))
    assert chart[:4] == ["Ventes par région", "Région", "Montant", "[en] Ventes"]
    assert _part(data, "xl/diagrams/data1.xml") == _part(original, "xl/diagrams/data1.xml")
    chart_block = next(b for b in report.blocks if b.kind is BlockKind.CHART_TEXT)
    for locator in (
        "sheet 'Ventes', chart 2, text 1, paragraph 1",
        "sheet 'Ventes', chart 1, label 7",
        "sheet 'Nowhere', chart 1, text 1, paragraph 1",
    ):
        moved = chart_block.model_copy(
            update={"provenance": chart_block.provenance.model_copy(update={"locator": locator})}
        )
        blocks = [moved if b is chart_block else b for b in report.blocks]
        with pytest.raises(ExportError, match="does not match the text that was translated"):
            translated_xlsx(report.model_copy(update={"blocks": blocks}), original)


def test_chart_text_without_a_translation_keeps_its_words(tmp_path):
    original = chart_workbook(tmp_path).read_bytes()
    report = _report_of(original, tmp_path, name="charts")
    keep = {"[en] Ventes par région", "[en] Prévision"}
    spans = [s for s in report.spans if s.text not in keep]
    chart = _strings(
        _part(
            translated_xlsx(report.model_copy(update={"spans": spans}), original),
            "xl/charts/chart1.xml",
        )
    )
    assert chart[:2] == ["Ventes par région", "[en] Région"]
    assert "Prévision" in chart


def test_the_cells_a_chart_label_may_come_from():
    """CGL-201: categories down a column or across a row, on several levels (the last column
    or row is the one next to the data), in a sheet whose name is quoted; nothing for a
    formula naming another workbook's cells, a defined name or several ranges."""
    assert _label_cells("Ventes!$A$2:$A$4", 0, 1) == [("Ventes", "A3")]
    assert _label_cells("'Plan d''été'!$B$1:$D$1", 0, 2) == [("Plan d'été", "D1")]
    # both readings of a block of cells, of which the cell's words pick one
    assert _label_cells("Ventes!$A$2:$B$4", 1, 0) == [("Ventes", "A2"), ("Ventes", "A3")]
    assert _label_cells("Ventes!$B$1:$D$2", 1, 2) == [("Ventes", "D1")]
    assert _label_cells("Ventes!$B$1", 0, 0) == [("Ventes", "B1"), ("Ventes", "B1")]
    for formula in ("[1]Ventes!$A$2:$A$4", "Noms", "(Ventes!$A$2,Ventes!$A$4)"):
        assert _label_cells(formula, 0, 0) == []


def test_parts_of_a_chart_or_diagram_that_are_not_written_are_copied_as_they_are(tmp_path):
    """CGL-201: only the charts and diagrams on the sheets are read again for the download; a
    diagram's layout or colours, even damaged, is copied as it is, and a chart stored outside
    xl/charts is translated like any other."""
    original = chart_workbook(tmp_path).read_bytes()
    for name in ("xl/diagrams/layout1.xml", "xl/diagrams/colors1.xml"):
        original = _rewrite(original, name, lambda xml: xml[: len(xml) // 2])
    original = _rewrite(
        original,
        "xl/drawings/_rels/drawing2.xml.rels",
        lambda xml: xml.replace("../charts/chart2.xml", "../other/chart9.xml"),
    )
    original = _rewrite(
        original,
        "[Content_Types].xml",
        lambda xml: xml.replace("/xl/charts/chart2.xml", "/xl/other/chart9.xml"),
    )
    out = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(original)) as a, zipfile.ZipFile(out, "w") as b:
        for info in a.infolist():
            raw = a.read(info)
            if info.filename == "xl/charts/chart2.xml":
                info.filename = "xl/other/chart9.xml"
            b.writestr(info, raw)
    original = out.getvalue()
    data = translated_xlsx(_report_of(original, tmp_path, name="charts"), original)
    for name in ("xl/diagrams/layout1.xml", "xl/diagrams/colors1.xml"):
        assert _part(data, name) == _part(original, name)
    assert _strings(_part(data, "xl/other/chart9.xml"))[0] == "[en] Évolution"
    assert _strings(_part(data, "xl/diagrams/data1.xml"))[0] == "[en] Planifier"
