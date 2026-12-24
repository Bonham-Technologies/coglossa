"""The Excel download (CGL-110): the translation written back into a copy of the workbook."""

import io
import re
import zipfile

import pytest
import xlsxwriter
from lxml import etree
from openpyxl import Workbook, load_workbook
from openpyxl.cell.rich_text import CellRichText, TextBlock

from coglossa.export.kept import kept_notices
from coglossa.export.office import ExportError
from coglossa.export.xlsx import _label_cells, translated_xlsx
from coglossa.ingest import registry
from coglossa.schema import BlockKind, FlagCode, InlineMark, MarkKind, Report, SpanFormatting
from tests.export.conftest import halved, translated_report
from tests.ingest.office_files import (
    OLE_HEADER,
    alt_workbook,
    chart_workbook,
    notes_workbook,
    table_workbook,
    views_workbook,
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
        for name in a.namelist():  # the chart, the drawing, the styles...
            # the comment is translated too (CGL-202)
            if not re.fullmatch(r"xl/(worksheets/sheet\d|sharedStrings|comments1)\.xml", name):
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


def _xml(data: bytes, name: str):
    return etree.fromstring(_part(data, name).encode())


_MAIN = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
_TC = "{http://schemas.microsoft.com/office/spreadsheetml/2018/threadedcomments}"


def _notes(data: bytes) -> list[tuple[str, list[tuple[str, bool, bool]]]]:
    """Each note's cell and its runs: (text, bold, italic)."""
    out = []
    for c in _xml(data, "xl/comments1.xml").iter(f"{_MAIN}comment"):
        runs = []
        for r in c.find(f"{_MAIN}text"):
            if r.tag == f"{_MAIN}t":
                runs.append((r.text, False, False))
            elif r.tag == f"{_MAIN}r":
                rpr = r.find(f"{_MAIN}rPr")
                bold = rpr is not None and rpr.find(f"{_MAIN}b") is not None
                italic = rpr is not None and rpr.find(f"{_MAIN}i") is not None
                runs.append((r.find(f"{_MAIN}t").text, bold, italic))
        out.append((c.get("ref"), runs))
    return out


def test_comments_and_printed_headers_are_written_back_and_nothing_else_changes(tmp_path):
    """CGL-202: notes keep their author's name and get their translation after it, with its
    words' formatting; threaded comments and replies get theirs; each header or footer section
    gets its translation with its codes as written; everything else is as it was."""
    original = notes_workbook(tmp_path).read_bytes()
    report = _report_of(original, tmp_path, name="notes")
    italic = [InlineMark(start=16, end=27, kind=MarkKind.ITALIC)]
    report = _with_text(report, "À vérifier avant lundi", "[en] À vérifier avant lundi", italic)
    data = translated_xlsx(report, original)
    assert _notes(data) == [
        (
            "A1",
            [
                ("Marie:", True, False),
                ("\n[en] À vérifier ", False, False),
                ("avant lundi", False, True),
            ],
        ),
        ("A2", [("[en] Prix hors taxes", False, False)]),
        ("B1", [("123", False, False)]),
        ("C1", [("[Threaded comment]\n\nComment:\n    Qui paie ?", False, False)]),  # a copy
    ]
    threads = _xml(data, "xl/threadedComments/threadedComment1.xml")
    assert [t.text for t in threads.iter(f"{_TC}text")] == [
        "[en] Qui paie ?",
        "[en] La mairie.",
        "@Paul peux-tu voir ?",  # mentions someone
    ]
    sheet = _xml(data, "xl/worksheets/sheet1.xml")
    printed = {e.tag.removeprefix(_MAIN): e.text for e in sheet.find(f"{_MAIN}headerFooter")}
    assert printed == {
        "oddHeader": '&L&"Arial,Bold"[en] Confidentiel&C[en] Page &P sur &N&R&D',
        "oddFooter": "&C[en] R&&D interne &A",
        "firstHeader": "&C&14 2026",
    }
    with zipfile.ZipFile(io.BytesIO(original)) as a, zipfile.ZipFile(io.BytesIO(data)) as b:
        assert a.namelist() == b.namelist()
        changed = {n for n in a.namelist() if a.read(n) != b.read(n)}
        assert changed == {
            "xl/worksheets/sheet1.xml",
            "xl/comments1.xml",
            "xl/threadedComments/threadedComment1.xml",
            "xl/sharedStrings.xml",
        }
        # in the sheet, only the cells and the headers and footers changed
        before, after = etree.fromstring(a.read("xl/worksheets/sheet1.xml")), sheet
        for tag in ("sheetData", "headerFooter"):
            before.remove(before.find(f"{_MAIN}{tag}"))
            after.remove(after.find(f"{_MAIN}{tag}"))
        assert etree.tostring(before, method="c14n") == etree.tostring(after, method="c14n")
        chartsheet = "xl/chartsheets/sheet1.xml"
        assert a.read(chartsheet) == b.read(chartsheet)
    load_workbook(io.BytesIO(data))  # still opens


def test_a_header_section_whose_translation_loses_a_code_or_is_too_long_keeps_its_words(
    tmp_path,
):
    original = notes_workbook(tmp_path).read_bytes()
    report = _report_of(original, tmp_path, name="notes")
    texts = {"[en] Page &P sur &N": "[en] Page &P", "[en] R&D interne &A": "x" * 300}
    spans = [s.model_copy(update={"text": texts.get(s.text, s.text)}) for s in report.spans]
    data = translated_xlsx(report.model_copy(update={"spans": spans}), original)
    sheet = _xml(data, "xl/worksheets/sheet1.xml")
    printed = {e.tag.removeprefix(_MAIN): e.text for e in sheet.find(f"{_MAIN}headerFooter")}
    assert printed["oddHeader"] == '&L&"Arial,Bold"[en] Confidentiel&CPage &P sur &N&R&D'
    assert printed["oddFooter"] == "&CR&&D interne &A"


def test_comments_and_headers_of_a_run_from_before_or_that_do_not_match(tmp_path):
    """A workbook translated before CGL-202 downloads with its comments and headers as
    written; a block the file has no comment or section for is refused."""
    original = notes_workbook(tmp_path).read_bytes()
    report = _report_of(original, tmp_path, name="notes")
    cells = [b for b in report.blocks if b.kind is BlockKind.TABLE_CELL]
    data = translated_xlsx(report.model_copy(update={"blocks": cells}), original)
    for name in ("xl/comments1.xml", "xl/threadedComments/threadedComment1.xml"):
        assert _part(data, name) == _part(original, name)
    header = _xml(data, "xl/worksheets/sheet1.xml").find(f"{_MAIN}headerFooter")
    assert header[0].text == '&L&"Arial,Bold"Confidentiel&CPage &P sur &N&R&D'
    comment = next(b for b in report.blocks if b.kind is BlockKind.COMMENT)
    for locator in (
        "sheet 'Budget', comment on cell B1",  # no words to translate
        "sheet 'Budget', comment on cell Z9",
        "sheet 'Budget', threaded comment 3",  # mentions someone
        "sheet 'Budget', threaded comment 9",
        "sheet 'Budget', oddHeader section 4",  # the date: no words
        "sheet 'Budget', oddHeader section 9",
        "sheet 'Budget', evenFooter section 1",
        "sheet 'Graphique', oddHeader section 2",  # a chart sheet
        "sheet 'Nowhere', comment on cell A1",
    ):
        moved = comment.model_copy(
            update={"provenance": comment.provenance.model_copy(update={"locator": locator})}
        )
        blocks = [moved if b is comment else b for b in report.blocks]
        with pytest.raises(ExportError, match="does not match the text that was translated"):
            translated_xlsx(report.model_copy(update={"blocks": blocks}), original)


def test_a_header_section_whose_codes_would_read_differently_keeps_its_words(tmp_path):
    """A translated digit right after a font size code (&14) would be read as part of it, so
    that section keeps its words; the other sections still take their translations."""
    raw = tmp_path / "sizes.xlsx"
    wb = xlsxwriter.Workbook(raw)
    ws = wb.add_worksheet("Budget")
    ws.write("A1", "Bonjour")
    ws.set_header("&L&14Rapport annuel&CTotal &12 annuel&RBonjour")
    wb.close()
    original = raw.read_bytes()
    report = _report_of(original, tmp_path, name="sizes")
    texts = {
        "[en] Rapport annuel": "2026 report",  # would join the lead's &14
        "[en] Total &12 annuel": "Total &125 times",  # would join the &12 inside the words
    }
    spans = [s.model_copy(update={"text": texts.get(s.text, s.text)}) for s in report.spans]
    data = translated_xlsx(report.model_copy(update={"spans": spans}), original)
    header = _xml(data, "xl/worksheets/sheet1.xml").find(f"{_MAIN}headerFooter")[0].text
    assert header == "&L&14Rapport annuel&CTotal &12 annuel&R[en] Bonjour"


@pytest.mark.parametrize(
    "view_header",
    [
        "&amp;LVue de Marie&amp;CFeuille &amp;P&amp;R&amp;D",  # the same sections
        "&amp;CVue de Marie",  # other sections
    ],
)
def test_a_custom_views_printed_header_stays_as_written(tmp_path, view_header):
    """A saved custom view's printed header is not the sheet's: it stays as written, and the
    sheet's own header takes its translation."""
    original = views_workbook(tmp_path, view_header).read_bytes()
    report = _report_of(original, tmp_path, name="views")
    data = translated_xlsx(report, original)
    sheet = _xml(data, "xl/worksheets/sheet1.xml")
    view = sheet.find(f"{_MAIN}customSheetViews/{_MAIN}customSheetView/{_MAIN}headerFooter")
    before = _xml(original, "xl/worksheets/sheet1.xml")
    kept = before.find(f"{_MAIN}customSheetViews/{_MAIN}customSheetView/{_MAIN}headerFooter")
    assert etree.tostring(view, method="c14n") == etree.tostring(kept, method="c14n")
    own = sheet.find(f"{_MAIN}headerFooter/{_MAIN}oddHeader").text
    assert own == "&L[en] Rapport annuel&C[en] Page &P&R&D"
    chartsheet = "xl/chartsheets/sheet1.xml"
    assert _part(data, chartsheet) == _part(original, chartsheet)


def test_a_page_number_offset_a_translation_would_add_keeps_the_sections_words(tmp_path):
    """+n or -n written straight after &P or &N adds to or takes from the page number."""
    original = notes_workbook(tmp_path).read_bytes()
    report = _report_of(original, tmp_path, name="notes")
    texts = {"[en] Page &P sur &N": "Page &P+1 of &N"}
    spans = [s.model_copy(update={"text": texts.get(s.text, s.text)}) for s in report.spans]
    data = translated_xlsx(report.model_copy(update={"spans": spans}), original)
    sheet = _xml(data, "xl/worksheets/sheet1.xml")
    header = sheet.find(f"{_MAIN}headerFooter/{_MAIN}oddHeader").text
    assert header == '&L&"Arial,Bold"[en] Confidentiel&CPage &P sur &N&R&D'


def test_a_sheet_with_a_chart_a_note_and_a_header_writes_each_part_once(tmp_path):
    """CGL-201 with CGL-202: a sheet's cells, printed header and note, its chart and diagram
    and the chartsheet's chart all come back translated, each part written once with every
    change in it, and nothing else changes."""
    original = chart_workbook(tmp_path, extras=True).read_bytes()
    data = translated_xlsx(_report_of(original, tmp_path, name="charts"), original)
    with zipfile.ZipFile(io.BytesIO(original)) as a, zipfile.ZipFile(io.BytesIO(data)) as b:
        assert a.namelist() == b.namelist()
        changed = {n for n in a.namelist() if a.read(n) != b.read(n)}
        before = etree.fromstring(a.read("xl/worksheets/sheet1.xml"))
    assert changed == {
        "xl/worksheets/sheet1.xml",
        "xl/sharedStrings.xml",
        "xl/comments1.xml",
        "xl/charts/chart1.xml",
        "xl/charts/chart2.xml",
        "xl/diagrams/data1.xml",
        "xl/diagrams/drawing1.xml",
    }
    sheet = _xml(data, "xl/worksheets/sheet1.xml")
    printed = {e.tag.removeprefix(_MAIN): e.text for e in sheet.find(f"{_MAIN}headerFooter")}
    assert printed == {"oddHeader": "&C[en] Ventes annuelles"}
    for tag in ("sheetData", "headerFooter"):  # only the cells and the header changed
        before.remove(before.find(f"{_MAIN}{tag}"))
        sheet.remove(sheet.find(f"{_MAIN}{tag}"))
    assert etree.tostring(before, method="c14n") == etree.tostring(sheet, method="c14n")
    notes = _xml(data, "xl/comments1.xml")
    assert "[en] Chiffres provisoires" in "".join(notes.itertext())
    chart = _strings(_part(data, "xl/charts/chart1.xml"))
    assert chart[:4] == ["[en] Ventes par région", "[en] Région", "[en] Montant", "[en] Ventes"]
    assert chart[4:7] == ["[en] Nord", "[en] Sud", "2026"]  # A3, with a note, from its cell
    assert _strings(_part(data, "xl/charts/chart2.xml"))[0] == "[en] Évolution"
    assert _strings(_part(data, "xl/diagrams/drawing1.xml"))[0] == "[en] Planifier"
    load_workbook(io.BytesIO(data))  # still opens


def test_a_run_with_notes_but_from_before_chart_text_was_read_still_downloads(tmp_path):
    original = chart_workbook(tmp_path, extras=True).read_bytes()
    report = _report_of(original, tmp_path, name="charts")
    drawn = (BlockKind.CHART_TEXT, BlockKind.DIAGRAM_TEXT)
    old = report.model_copy(update={"blocks": [b for b in report.blocks if b.kind not in drawn]})
    data = translated_xlsx(old, original)
    assert "[en] Chiffres provisoires" in "".join(_xml(data, "xl/comments1.xml").itertext())
    assert _strings(_part(data, "xl/charts/chart1.xml"))[:2] == ["Ventes par région", "Région"]
    assert _part(data, "xl/diagrams/data1.xml") == _part(original, "xl/diagrams/data1.xml")


def test_a_cell_without_a_translation_keeps_its_words(tmp_path):
    """CGL-273: also where another cell with the same words is translated, as Excel stores the
    words of both once."""
    original = workbook(tmp_path).read_bytes()
    report = _report_of(original, tmp_path)
    blank = {
        s.id: s.model_copy(update={"text": ""})
        for s in (report.spans[4], next(s for s in report.spans if s.text == "[en] Total"))
    }
    report = report.model_copy(update={"spans": [blank.get(s.id, s) for s in report.spans]})
    data = translated_xlsx(report, original)
    ws = load_workbook(io.BytesIO(data), rich_text=True)["Budget"]
    was = load_workbook(io.BytesIO(original), rich_text=True)["Budget"]
    assert ws["A3"].value == was["A3"].value and str(was["A3"].value) == "Frais urgents à payer"
    assert ws["A4"].value == "Total"
    assert load_workbook(io.BytesIO(data))["Notes"]["B2"].value == "[en] Total"
    assert ws["A2"].value == "[en] Loyer du bureau"
    [notice] = kept_notices("xlsx", report.blocks, report.segments, report.spans)
    assert notice.code is FlagCode.KEPT_IN_SAME_FILE
    assert notice.explanation.startswith(
        "In the Excel file download, 2 cells keep their original words: "
        "\"Frais urgents à payer\" (sheet 'Budget', cell A3); "
    )
    assert notice.explanation.endswith(
        "Each has a part that was not translated, or shares a sentence with one that does. "
        "The other downloads have what was translated."
    )


def test_a_chart_keeps_the_words_of_a_cell_that_keeps_its_words(tmp_path):
    original = chart_workbook(tmp_path).read_bytes()
    report = _report_of(original, tmp_path, name="charts")
    spans = [s.model_copy(update={"text": ""}) if s.text == "[en] Sud" else s for s in report.spans]
    data = translated_xlsx(report.model_copy(update={"spans": spans}), original)
    cached = _strings(_part(data, "xl/charts/chart1.xml"))
    assert cached[4:7] == ["[en] Nord", "Sud", "2026"]


def test_text_that_keeps_its_words_by_itself_is_not_named(tmp_path):
    """Comments, chart text and alt text without a translation stay as they are (CGL-202)."""
    original = chart_workbook(tmp_path, extras=True).read_bytes()
    report = _report_of(original, tmp_path, name="charts")
    alone = {
        b.id
        for b in report.blocks
        if b.kind in (BlockKind.COMMENT, BlockKind.CHART_TEXT, BlockKind.DIAGRAM_TEXT)
    }
    ids = {s.id for s in report.segments if s.block_id in alone}
    spans = [s.model_copy(update={"text": ""}) if s.start in ids else s for s in report.spans]
    assert len(ids) > 2
    assert kept_notices("xlsx", report.blocks, report.segments, spans) == []


@pytest.mark.parametrize(
    ("text", "first", "part"),
    [
        ("Chiffres provisoires", "Chiffres", "xl/comments1.xml"),
        ("Ventes par région", "Ventes par", "xl/charts/chart1.xml"),
        ("Agir vite", "Agir", "xl/diagrams/data1.xml"),
    ],
)
def test_a_comment_or_chart_text_with_a_part_not_translated_is_not_cut_short(
    tmp_path, text, first, part
):
    original = chart_workbook(tmp_path, extras=True).read_bytes()
    report = halved(_report_of(original, tmp_path, name="charts"), text, first)
    written = re.sub("<[^>]+>", "", _part(translated_xlsx(report, original), part))
    assert text in written and f"[en] {first}" not in written
    [notice] = kept_notices("xlsx", report.blocks, report.segments, report.spans)
    assert f'"{text}"' in notice.explanation


def test_a_chart_label_is_its_own_cells_word(tmp_path):
    """Two cells with the same words, one without a translation: the chart's first label is the
    first cell's."""
    path = tmp_path / "twice.xlsx"
    wb = xlsxwriter.Workbook(path)
    ws = wb.add_worksheet("Ventes")
    ws.write_column("A2", ["Total", "Nord", "Total"])
    ws.write_column("B2", [12, 7, 3])
    chart = wb.add_chart({"type": "column"})
    chart.add_series({"categories": "=Ventes!$A$2:$A$4", "values": "=Ventes!$B$2:$B$4"})
    ws.insert_chart("D2", chart)
    wb.close()
    original = path.read_bytes()
    report = _report_of(original, tmp_path, name="twice")
    first = next(s for s in report.spans if s.text == "[en] Total")
    spans = [s.model_copy(update={"text": ""}) if s is first else s for s in report.spans]
    data = translated_xlsx(report.model_copy(update={"spans": spans}), original)
    cached = [t for t in _strings(_part(data, "xl/charts/chart1.xml")) if "o" in t]
    assert cached == ["Total", "[en] Nord", "[en] Total"]
