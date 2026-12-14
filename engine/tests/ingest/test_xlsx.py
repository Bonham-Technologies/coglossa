"""Excel ingestion (CGL-110)."""

import zipfile

import pytest
from openpyxl import Workbook
from openpyxl.cell.rich_text import CellRichText, TextBlock
from openpyxl.cell.text import InlineFont

from coglossa.ingest import registry
from coglossa.ingest.base import IngestError
from coglossa.ingest.xlsx import (
    XlsxIngestor,
    alt_locator,
    cell_locator,
    note_locator,
    parse_alt_locator,
    parse_locator,
    parse_note_locator,
    parse_print_locator,
    parse_thread_locator,
    print_codes,
    print_locator,
    print_sections,
    print_text,
    thread_locator,
)
from coglossa.schema import BlockKind, InlineMark, MarkKind
from tests.ingest.office_files import (
    OLE_HEADER,
    alt_workbook,
    chart_workbook,
    notes_workbook,
    table_workbook,
    views_workbook,
    workbook,
)


def test_only_text_cells_are_read(tmp_path):
    doc = registry.ingest_file(workbook(tmp_path))
    assert doc.format == "xlsx"
    assert [(b.provenance.locator, b.text) for b in doc.blocks] == [
        ("sheet 'Budget', cell A1", "Poste"),
        ("sheet 'Budget', cell B1", "Montant"),
        ("sheet 'Budget', cell C1", "Date"),
        ("sheet 'Budget', cell A2", "Loyer du bureau"),
        ("sheet 'Budget', cell A3", "Frais urgents à payer"),
        ("sheet 'Budget', cell A4", "Total"),
        ("sheet 'Budget', cell A6", "Validé par la direction"),
        ("sheet 'Budget', comment on cell A6", "À vérifier"),  # CGL-202
        ("sheet 'Notes', cell B2", "Total"),
    ]  # never a number, date, boolean, formula, number stored as text or blank text
    assert [b.kind for b in doc.blocks].count(BlockKind.TABLE_CELL) == 8
    assert all(b.provenance.cell is None for b in doc.blocks)
    assert doc.blocks[4].provenance.marks == [InlineMark(start=6, end=13, kind=MarkKind.BOLD)]
    # the chart has no text of its own (CGL-201), and the comment is read (CGL-202)
    assert doc.notices == []


def test_rich_text_formatting_and_text_boxes(tmp_path):
    wb = Workbook()
    wb.active["A1"] = CellRichText(
        [
            "  m",
            TextBlock(InlineFont(vertAlign="superscript"), "2"),
            " de H",
            TextBlock(InlineFont(vertAlign="subscript"), "2"),
            "O ",
            TextBlock(InlineFont(i=True, u="single"), "vite"),
            TextBlock(InlineFont(u="none"), " "),
        ]
    )
    path = tmp_path / "rich.xlsx"
    wb.save(path)
    with zipfile.ZipFile(path, "a") as z:  # a drawing with a text box, as Excel writes one
        z.writestr(
            "xl/drawings/drawing1.xml",
            '<xdr:wsDr xmlns:xdr="http://schemas.openxmlformats.org/drawingml/2006/'
            'spreadsheetDrawing" xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main">'
            "<xdr:twoCellAnchor><xdr:sp><xdr:txBody><a:p><a:r><a:t>Note</a:t></a:r></a:p>"
            "</xdr:txBody></xdr:sp></xdr:twoCellAnchor><xdr:twoCellAnchor><xdr:sp><xdr:txBody>"
            "<a:p><a:r><a:t> </a:t></a:r></a:p></xdr:txBody></xdr:sp></xdr:twoCellAnchor>"
            "</xdr:wsDr>",
        )
        z.writestr(  # and one drawn on a chart (CGL-201)
            "xl/drawings/drawing2.xml",
            '<c:userShapes xmlns:c="http://schemas.openxmlformats.org/drawingml/2006/chart" '
            'xmlns:cdr="http://schemas.openxmlformats.org/drawingml/2006/chartDrawing" '
            'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main"><cdr:relSizeAnchor>'
            "<cdr:sp><cdr:txBody><a:p><a:r><a:t>Pic</a:t></a:r></a:p></cdr:txBody></cdr:sp>"
            "</cdr:relSizeAnchor></c:userShapes>",
        )
    doc = XlsxIngestor().ingest(path)
    assert [b.text for b in doc.blocks] == ["m2 de H2O vite"]
    assert doc.blocks[0].provenance.marks == [
        InlineMark(start=1, end=2, kind=MarkKind.SUPERSCRIPT),
        InlineMark(start=7, end=8, kind=MarkKind.SUBSCRIPT),
        InlineMark(start=10, end=14, kind=MarkKind.ITALIC),
        InlineMark(start=10, end=14, kind=MarkKind.UNDERLINE),
    ]
    assert doc.notices == [
        "Some parts of this file couldn't be read, so they aren't translated: 2 text boxes."
    ]


def test_locators_name_the_sheet_and_the_cell():
    assert parse_locator(cell_locator("Q1 ', cell 'x", "AB12")) == ("Q1 ', cell 'x", "AB12")
    assert parse_locator("slide 1, shape 2, paragraph 1") is None
    assert parse_locator(None) is None


def test_a_workbook_without_text_has_nothing_to_translate(tmp_path):
    wb = Workbook()
    wb.active["A1"] = 3
    wb.active["A2"] = "=A1*2"
    path = tmp_path / "numbers.xlsx"
    wb.save(path)
    with pytest.raises(IngestError, match="no translatable text"):
        registry.ingest_file(path)


def test_a_password_protected_workbook_says_so(tmp_path):
    path = tmp_path / "secret.xlsx"
    path.write_bytes(OLE_HEADER)
    with pytest.raises(IngestError, match="secret.xlsx is password-protected") as e:
        registry.ingest_file(path)
    assert "older Excel format" in str(e.value) and "save it as a .xlsx file" in str(e.value)


def test_a_file_that_is_no_workbook_is_refused(tmp_path):
    path = tmp_path / "plain.xlsx"
    path.write_bytes(b"a,b\n1,2\n")
    with pytest.raises(IngestError, match=r"^plain.xlsx is not a readable Excel file$"):
        registry.ingest_file(path)
    path = tmp_path / "other.xlsx"
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("hello.txt", "hi")
    with pytest.raises(IngestError, match=r"other.xlsx is not a readable Excel file \("):
        registry.ingest_file(path)


def test_a_damaged_workbook_is_refused(tmp_path, monkeypatch):
    path = workbook(tmp_path)

    def broken(path, headings, left):
        raise ValueError("bad drawing")

    monkeypatch.setattr("coglossa.ingest.xlsx._unread", broken)
    with pytest.raises(IngestError, match=r"part of it is damaged \(bad drawing\)"):
        registry.ingest_file(path)


def test_a_workbook_that_unpacks_to_too_much_is_refused(tmp_path, monkeypatch):
    path = workbook(tmp_path)
    monkeypatch.setattr("coglossa.ingest.base.MAX_OFFICE_UNCOMPRESSED_BYTES", 1024)
    with pytest.raises(IngestError, match="budget.xlsx is too large to translate once unpacked"):
        registry.ingest_file(path)


def test_a_tables_heading_and_totals_rows_are_not_read(tmp_path):
    """Excel requires a table's heading cells to match the names its columns keep (CGL-110)."""
    doc = registry.ingest_file(table_workbook(tmp_path))
    assert [(b.provenance.locator, b.text) for b in doc.blocks] == [
        ("sheet 'Clients', cell D1", "Hors du tableau"),
        ("sheet 'Clients', cell A2", "Dupont"),
        ("sheet 'Clients', cell B2", "Paris"),
        ("sheet 'Clients', cell A3", "Martin"),
        ("sheet 'Clients', cell B3", "Lyon"),
    ]
    assert doc.notices == [
        "Some parts of this file couldn't be read, so they aren't translated: 3 table headings."
    ]


def test_alt_text_of_pictures_charts_and_shapes_is_read_after_each_sheets_cells(tmp_path):
    """CGL-197: each drawing object's title and description, nested groups included, after its
    sheet's cells; never a file name, a decorative picture, a fallback copy (mc:Fallback) or a
    chartsheet's chart, which keeps its text."""
    doc = XlsxIngestor().ingest(alt_workbook(tmp_path))
    assert [(b.kind, b.provenance.locator, b.text) for b in doc.blocks] == [
        (BlockKind.TABLE_CELL, "sheet 'Plan d'été', cell A1", "Bonjour"),
        (BlockKind.ALT_TEXT, "sheet 'Plan d'été', drawing object 1, alt title", "Notre logo"),
        (BlockKind.ALT_TEXT, "sheet 'Plan d'été', drawing object 1, alt text", "Le logo"),
        (BlockKind.ALT_TEXT, "sheet 'Plan d'été', drawing object 4, alt text", "Ventes par mois"),
        (BlockKind.ALT_TEXT, "sheet 'Plan d'été', drawing object 5, alt text", "Deux plans"),
        (BlockKind.ALT_TEXT, "sheet 'Plan d'été', drawing object 6, alt text", "Le plan du site"),
        (BlockKind.ALT_TEXT, "sheet 'Plan d'été', drawing object 7, alt text", "Une flèche"),
        (BlockKind.TABLE_CELL, "sheet 'Notes', cell A1", "Fin"),
        (BlockKind.ALT_TEXT, "sheet 'Notes', drawing object 1, alt text", "La mairie"),
    ]
    assert [b.provenance.separate for b in doc.blocks] == [
        b.kind is BlockKind.ALT_TEXT for b in doc.blocks
    ]


def test_cell_and_alt_text_locators_never_read_as_each_other():
    """A sheet's name may hold anything a locator says: the end of each locator decides."""
    tricky = "a', cell A1', drawing object 1, alt text"
    cell, alt = cell_locator(tricky, "B2"), alt_locator(tricky, 3, "descr")
    assert parse_locator(cell) == (tricky, "B2")
    assert parse_alt_locator(cell) is None
    assert parse_alt_locator(alt) == (tricky, 3, "descr")
    assert parse_locator(alt) is None
    assert parse_alt_locator(alt_locator("x", 2, "title")) == ("x", 2, "title")


def test_chart_and_diagram_text_are_read_as_their_own_passages(tmp_path):
    """CGL-201: a chart's titles and the series names typed in the chart are blocks of their
    own after the sheet's cells, and so is the text of a SmartArt diagram; categories and
    series names the chart takes from cells are not (the cells are translated), and a
    chartsheet's chart is read too."""
    doc = XlsxIngestor().ingest(chart_workbook(tmp_path))
    chart, diagram = "sheet 'Ventes', chart 1", "sheet 'Ventes', diagram 1"
    assert [(b.kind, b.text, b.provenance.locator) for b in doc.blocks] == [
        (BlockKind.TABLE_CELL, "Région", "sheet 'Ventes', cell A1"),
        (BlockKind.TABLE_CELL, "Ventes", "sheet 'Ventes', cell B1"),
        (BlockKind.TABLE_CELL, "Nord", "sheet 'Ventes', cell A2"),
        (BlockKind.TABLE_CELL, "Sud", "sheet 'Ventes', cell A3"),
        (BlockKind.CHART_TEXT, "Ventes par région", f"{chart}, text 1, paragraph 1"),
        (BlockKind.CHART_TEXT, "Prévision", f"{chart}, label 1"),
        (BlockKind.CHART_TEXT, "Région", f"{chart}, text 2, paragraph 1"),
        (BlockKind.CHART_TEXT, "Montant", f"{chart}, text 3, paragraph 1"),
        (BlockKind.DIAGRAM_TEXT, "Planifier", f"{diagram}, text 2, paragraph 1"),
        (BlockKind.DIAGRAM_TEXT, "Agir vite", f"{diagram}, text 4, paragraph 1"),
        (BlockKind.DIAGRAM_TEXT, "2026", f"{diagram}, text 5, paragraph 1"),
        (BlockKind.CHART_TEXT, "Évolution", "sheet 'Graphique', chart 1, text 1, paragraph 1"),
    ]
    assert [b.provenance.separate for b in doc.blocks] == [False] * 4 + [True] * 8
    assert doc.blocks[9].provenance.marks == [InlineMark(start=0, end=4, kind=MarkKind.BOLD)]
    assert doc.notices == []


def test_comments_and_printed_headers_and_footers_are_read(tmp_path):
    """CGL-202: notes, threaded comments and replies are comments of their own; each section of
    a printed header or footer with words is a passage whose codes are kept as written. A
    note's author name stays out of it, and what is left as written is named."""
    doc = registry.ingest_file(notes_workbook(tmp_path))
    extra = [b for b in doc.blocks if b.kind is not BlockKind.TABLE_CELL]
    assert [(b.kind, b.provenance.locator, b.text, b.provenance.literals) for b in extra] == [
        (BlockKind.COMMENT, "sheet 'Budget', comment on cell A1", "À vérifier avant lundi", []),
        (BlockKind.COMMENT, "sheet 'Budget', comment on cell A2", "Prix hors taxes", []),
        (BlockKind.COMMENT, "sheet 'Budget', threaded comment 1", "Qui paie ?", []),
        (BlockKind.COMMENT, "sheet 'Budget', threaded comment 2", "La mairie.", []),
        (BlockKind.PARAGRAPH, "sheet 'Budget', oddHeader section 2", "Confidentiel", []),
        (
            BlockKind.PARAGRAPH,
            "sheet 'Budget', oddHeader section 3",
            "Page &P sur &N",
            ["&P", "&N"],
        ),
        (BlockKind.PARAGRAPH, "sheet 'Budget', oddFooter section 2", "R&D interne &A", ["&A"]),
    ]
    assert all(b.provenance.separate for b in extra)
    assert extra[0].provenance.marks == [InlineMark(start=11, end=22, kind=MarkKind.ITALIC)]
    # the chart sheet's chart is read (CGL-201): it has no text of its own
    assert doc.notices == [
        "Some parts of this file couldn't be read, so they aren't translated: "
        "1 comment that mentions someone, 1 copy of a threaded comment kept for older versions "
        "of Excel and 1 printed header or footer of a chart sheet."
    ]


def test_locators_of_comments_and_headers_read_as_nothing_else():
    note = note_locator("Q1', cell 'x", "B2")
    thread = thread_locator("S", 3)
    printed = print_locator("S", "evenFooter", 2)
    assert parse_note_locator(note) == ("Q1', cell 'x", "B2")
    assert parse_thread_locator(thread) == ("S", 3)
    assert parse_print_locator(printed) == ("S", "evenFooter", 2)
    for locator in (note, thread, printed):
        assert parse_locator(locator) is None and parse_alt_locator(locator) is None
    assert parse_note_locator(cell_locator("S", "B2")) is None


def test_printed_header_codes_round_trip():
    for value in (
        '&L&"Arial,Bold"Confidentiel&CPage &P sur &N&R&D',
        "R&&D &K00FF00vert&K01+033 &14 2026 &",
        '&"unterminated',
        "Texte sans section",
        "",
    ):
        sections = print_sections(value)
        assert "".join(s.written(s.written_core) for s in sections) == value
    left, centre, right = print_sections('&L&"Arial,Bold"Confidentiel&CPage &P sur &N&R&D')[1:]
    assert (left.lead, left.text, left.trail) == ('&"Arial,Bold"', "Confidentiel", "")
    assert (centre.text, centre.codes) == ("Page &P sur &N", ["&P", "&N"])
    assert not right.has_words
    assert print_text("Page &P of &N & more", ["&P", "&N"]) == "Page &P of &N && more"
    assert print_text("&N pages, page &P", ["&P", "&N"]) == "&N pages, page &P"
    assert print_text("Page &P", ["&P", "&N"]) is None  # a code lost
    assert print_text("R&D", []) == "R&&D"


def test_custom_views_printed_headers_are_named_not_read(tmp_path):
    """CGL-202: a saved custom view's printed header (of a sheet or a chart sheet) is left as
    written and named; it is never read as the sheet's own."""
    doc = registry.ingest_file(views_workbook(tmp_path, "&amp;LVue de Marie&amp;CFeuille"))
    printed = [b.provenance.locator for b in doc.blocks if "Header" in b.provenance.locator]
    assert printed == ["sheet 'Budget', oddHeader section 2", "sheet 'Budget', oddHeader section 3"]
    assert [b.text for b in doc.blocks if "Header" in b.provenance.locator] == [
        "Rapport annuel",
        "Page &P",
    ]
    assert doc.notices == [  # the chart sheet's chart is read (CGL-201)
        "Some parts of this file couldn't be read, so they aren't translated: "
        "1 printed header or footer of a chart sheet and 2 printed headers and footers of "
        "custom views."
    ]


def test_print_codes_see_a_page_number_offset():
    assert print_codes("Page &P+1 of &N") != print_codes("Page &P of &N")
    assert print_codes("&P-2 &14 R&&D") == print_codes("&P-2 &14 RD")
