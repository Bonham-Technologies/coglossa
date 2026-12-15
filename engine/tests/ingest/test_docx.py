import zipfile

import docx
import pytest
from docx.oxml import parse_xml
from docx.oxml.ns import nsdecls

from coglossa.ingest.base import MAX_OFFICE_MEMBERS, IngestError
from coglossa.ingest.docx import DocxIngestor
from coglossa.schema import BlockKind, MarkKind, Region, TableCellPosition
from tests.ingest.docx_parts import (
    add_character_style,
    add_chart,
    add_complex_field_link,
    add_content_control,
    add_custom_xml,
    add_diagram,
    add_embedded_object,
    add_equation,
    add_field_link,
    add_hyperlink,
    add_imported_chunk,
    add_newer_chart,
    add_note_reference,
    add_notes,
    add_picture,
    add_text_box,
    add_tracked_insertion,
    add_tracked_picture,
    full_document,
    picture_xml,
    wrap_cell,
    wrap_rows,
)


def test_docx_in_document_order(tmp_path):
    d = docx.Document()
    d.add_heading("Report", level=1)
    d.add_paragraph("Intro paragraph.")
    d.add_paragraph("")  # empty paragraphs are skipped
    d.add_paragraph("A bullet", style="List Bullet")
    table = d.add_table(rows=1, cols=2)
    table.cell(0, 0).text = "Left"
    table.cell(0, 1).text = ""
    d.add_paragraph("* * *")
    d.add_paragraph("After the table.")
    path = tmp_path / "r.docx"
    d.save(path)

    doc = DocxIngestor().ingest(path)
    assert doc.format == "docx"
    assert [(b.kind, b.text) for b in doc.blocks] == [
        (BlockKind.HEADING, "Report"),
        (BlockKind.PARAGRAPH, "Intro paragraph."),
        (BlockKind.LIST_ITEM, "A bullet"),
        (BlockKind.TABLE_CELL, "Left"),
        (BlockKind.BREAK, "* * *"),
        (BlockKind.PARAGRAPH, "After the table."),
    ]
    assert doc.blocks[3].provenance.locator == "table 1 row 1 col 1"


def test_merged_cells_are_not_duplicated(tmp_path):
    d = docx.Document()
    table = d.add_table(rows=1, cols=2)
    merged = table.cell(0, 0).merge(table.cell(0, 1))
    merged.text = "Spans both"
    path = tmp_path / "m.docx"
    d.save(path)
    assert [b.text for b in DocxIngestor().ingest(path).blocks] == ["Spans both"]


def test_corrupt_docx_is_ingest_error(tmp_path):
    path = tmp_path / "broken.docx"
    path.write_bytes(b"not a zip")
    with pytest.raises(IngestError, match="broken.docx is not a readable Word file"):
        DocxIngestor().ingest(path)


def test_a_password_protected_or_old_word_file_is_refused_in_plain_words(tmp_path):
    path = tmp_path / "locked.docx"
    path.write_bytes(bytes.fromhex("d0cf11e0a1b11ae1") + bytes(504))
    with pytest.raises(IngestError, match="locked.docx is password-protected or saved in an older"):
        DocxIngestor().ingest(path)


def _with_member_size(path, member, size):
    """Rewrite the unpacked size the zip's central directory records for `member`, so a small
    file declares it unpacks to `size` bytes (as a zip bomb does)."""
    data = bytearray(path.read_bytes())
    name = member.encode()
    at = data.find(b"PK\x01\x02")
    while at != -1:
        name_len = int.from_bytes(data[at + 28 : at + 30], "little")
        if data[at + 46 : at + 46 + name_len] == name:
            data[at + 24 : at + 28] = size.to_bytes(4, "little")
            path.write_bytes(bytes(data))
            return
        at = data.find(b"PK\x01\x02", at + 4)
    raise AssertionError(f"{member} not in {path}")


def test_a_word_file_that_unpacks_to_too_much_is_refused(tmp_path):
    """CGL-132: the zip bomb guard the PowerPoint and Excel readers use covers Word too."""
    d = docx.Document()
    d.add_paragraph("Hello")
    path = tmp_path / "bomb.docx"
    d.save(path)
    assert path.stat().st_size < 100_000
    _with_member_size(path, "word/document.xml", 300 * 1024 * 1024)
    with pytest.raises(
        IngestError, match=r"bomb.docx is too large to translate once unpacked \(more than 256 MB\)"
    ):
        DocxIngestor().ingest(path)


def test_a_word_file_whose_part_is_larger_than_it_says_is_refused(tmp_path):
    """A part that claims to be small but unpacks to much more is refused by the guard, which
    unpacks in small pieces, before the library would unpack all of it at once."""
    d = docx.Document()
    d.add_paragraph("Hello")
    path = tmp_path / "liar.docx"
    d.save(path)
    with zipfile.ZipFile(path, "a", compression=zipfile.ZIP_DEFLATED) as z:
        z.writestr("filler/big.xml", b"\0" * (8 * 1024 * 1024))
    _with_member_size(path, "filler/big.xml", 100)
    with pytest.raises(IngestError, match=r"liar.docx is not a readable Word file \(.*CRC"):
        DocxIngestor().ingest(path)


def test_a_word_file_with_too_many_parts_is_refused(tmp_path):
    d = docx.Document()
    d.add_paragraph("Hello")
    path = tmp_path / "parts.docx"
    d.save(path)
    with zipfile.ZipFile(path, "a") as z:
        for n in range(MAX_OFFICE_MEMBERS):
            z.writestr(f"filler/part{n}.xml", "")
    with pytest.raises(IngestError, match=r"parts.docx holds too many parts to translate"):
        DocxIngestor().ingest(path)


def test_a_word_file_just_within_the_limits_is_read(tmp_path):
    d = docx.Document()
    d.add_paragraph("Hello")
    path = tmp_path / "fine.docx"
    d.save(path)
    with zipfile.ZipFile(path) as z:
        count = len(z.infolist())
    with zipfile.ZipFile(path, "a") as z:
        for n in range(MAX_OFFICE_MEMBERS - count):
            z.writestr(f"filler/part{n}.xml", "")
    assert [b.text for b in DocxIngestor().ingest(path).blocks] == ["Hello"]


@pytest.mark.parametrize("bad", ["w:gridSpan", "w:gridBefore"])
def test_a_damaged_part_inside_a_docx_is_ingest_error(tmp_path, bad):
    """A file that opens but holds malformed markup fails with a plain message, not a crash."""
    d = docx.Document()
    table = d.add_table(rows=1, cols=1)
    table.cell(0, 0).text = "Cell"
    if bad == "w:gridSpan":
        properties = table.cell(0, 0)._tc.get_or_add_tcPr()
    else:
        properties = table.rows[0]._tr.get_or_add_trPr()
    properties.append(parse_xml(f'<{bad} {nsdecls("w")} w:val="abc"/>'))
    path = tmp_path / "damaged.docx"
    d.save(path)
    with pytest.raises(IngestError, match="damaged.docx is not a readable DOCX file: part of it"):
        DocxIngestor().ingest(path)


# CGL-87: footnotes, endnotes, headers, footers, text boxes and nested tables are read, with
# the structure the clean export rebuilds; what still cannot be read is named in a notice.


def test_every_part_of_a_word_file_is_read_in_reading_order(tmp_path):
    doc = DocxIngestor().ingest(full_document(tmp_path / "full.docx"))
    got = [(b.kind, b.text, b.provenance.region, b.provenance.locator) for b in doc.blocks]
    assert got == [
        (BlockKind.PARAGRAPH, "Acme Confidential", Region.HEADER, "header"),
        (BlockKind.HEADING, "Annual report", None, None),
        (BlockKind.HEADING, "Background", None, None),
        (BlockKind.PARAGRAPH, "The figures are audited.", None, None),
        (BlockKind.PARAGRAPH, "See the box.", None, None),
        (BlockKind.PARAGRAPH, "Boxed fact.", None, "text box 1"),
        (BlockKind.TABLE_CELL, "Outer A", None, "table 1 row 1 col 1"),
        (BlockKind.TABLE_CELL, "Outer B", None, "table 1 row 1 col 2"),
        (BlockKind.TABLE_CELL, "Inner 1", None, "table 1 row 1 col 2, table 2 row 1 col 1"),
        (BlockKind.TABLE_CELL, "Inner 2", None, "table 1 row 1 col 2, table 2 row 1 col 2"),
        (BlockKind.TABLE_CELL, "After inner", None, "table 1 row 1 col 2"),
        (BlockKind.TABLE_CELL, "Outer C", None, "table 1 row 2 col 1"),
        (BlockKind.PARAGRAPH, "Closing words.", None, None),
        (BlockKind.PARAGRAPH, "Second section.", None, None),
        (BlockKind.FOOTNOTE, "Audited by Example LLP.", Region.FOOTNOTE, "footnote 1"),
        (BlockKind.FOOTNOTE, "Figures are rounded.", Region.ENDNOTE, "endnote i"),
        (BlockKind.PARAGRAPH, "Internal use", Region.FOOTER, "footer"),
    ]
    assert [b.provenance.index for b in doc.blocks] == list(range(len(doc.blocks)))
    assert all(b.provenance.source_path == str(tmp_path / "full.docx") for b in doc.blocks)
    assert doc.notices == []
    by_text = {b.text: b.provenance for b in doc.blocks}
    assert by_text["Annual report"].level == 0
    assert by_text["Background"].level == 2
    assert by_text["The figures are audited."].note_refs == ["1"]
    assert by_text["Closing words."].note_refs == ["i"]
    assert by_text["Audited by Example LLP."].note == "1"
    assert by_text["Figures are rounded."].note == "i"
    outer_b = by_text["Outer B"].cell
    assert outer_b == TableCellPosition(table=1, rows=2, cols=2, row=1, col=2)
    assert by_text["Inner 2"].cell == TableCellPosition(
        table=2, rows=1, cols=2, row=1, col=2, parent=outer_b
    )
    assert by_text["After inner"].cell == outer_b


def test_merged_cells_record_their_span(tmp_path):
    d = docx.Document()
    table = d.add_table(rows=3, cols=3)
    table.cell(0, 0).merge(table.cell(1, 1)).text = "Square"
    table.cell(2, 2).text = "Corner"
    path = tmp_path / "spans.docx"
    d.save(path)
    blocks = DocxIngestor().ingest(path).blocks
    square = TableCellPosition(table=1, rows=3, cols=3, row=1, col=1, row_span=2, col_span=2)
    assert [(b.text, b.provenance.cell) for b in blocks] == [
        ("Square", square),
        ("Corner", TableCellPosition(table=1, rows=3, cols=3, row=3, col=3)),
    ]


def test_a_note_of_several_paragraphs_and_an_uncited_note(tmp_path):
    d = docx.Document()
    add_note_reference(d.add_paragraph("Cited."), 3)
    add_notes(d, {2: "Never cited.", 3: "First part.\nSecond part."})
    path = tmp_path / "notes.docx"
    d.save(path)
    blocks = DocxIngestor().ingest(path).blocks
    assert [(b.text, b.provenance.note, b.provenance.note_refs) for b in blocks] == [
        ("Cited.", None, ["1"]),
        ("First part.", "1", []),
        ("Second part.", "1", []),
        ("Never cited.", "2", []),
    ]


def test_header_and_footer_variants_and_tables(tmp_path):
    d = docx.Document()
    section = d.sections[0]
    section.different_first_page_header_footer = True
    section.first_page_header.paragraphs[0].text = "Cover header"
    section.header.paragraphs[0].text = "Running header"
    section.even_page_header.paragraphs[0].text = "Unused even header"  # odd/even is off
    grid = section.footer.add_table(rows=1, cols=1, width=section.page_width)
    grid.cell(0, 0).text = "Footer cell"
    d.add_paragraph("Body.")
    path = tmp_path / "hf.docx"
    d.save(path)
    blocks = DocxIngestor().ingest(path).blocks
    assert [(b.text, b.provenance.region, b.provenance.locator) for b in blocks] == [
        ("Running header", Region.HEADER, "header"),
        ("Cover header", Region.HEADER, "first-page header"),
        ("Body.", None, None),
        ("Footer cell", Region.FOOTER, "footer, table 1 row 1 col 1"),
    ]


def test_even_page_headers_are_read_when_the_file_uses_them(tmp_path):
    d = docx.Document()
    d.settings.odd_and_even_pages_header_footer = True
    d.sections[0].even_page_header.paragraphs[0].text = "Even header"
    d.add_paragraph("Body.")
    path = tmp_path / "even.docx"
    d.save(path)
    blocks = DocxIngestor().ingest(path).blocks
    assert [(b.text, b.provenance.locator) for b in blocks] == [
        ("Even header", "even-page header"),
        ("Body.", None),
    ]


def test_text_in_content_controls_tracked_insertions_and_old_text_boxes(tmp_path):
    d = docx.Document()
    edited = d.add_paragraph("Kept ")
    add_tracked_insertion(edited, "and inserted.")
    old_box = d.add_paragraph("Old box:")
    add_text_box(old_box, ["Legacy box."], fallback=False)
    add_content_control(d, "Inside a control.")
    add_custom_xml(d, "Inside custom XML.")
    table = d.add_table(rows=1, cols=1)
    table.cell(0, 0).text = "Cell text"
    add_text_box(table.cell(0, 0).paragraphs[0], ["Box in a cell."])
    table.cell(0, 0).add_paragraph("More cell text")
    path = tmp_path / "wrapped.docx"
    d.save(path)
    blocks = DocxIngestor().ingest(path).blocks
    in_cell = "table 1 row 1 col 1"
    assert [(b.kind, b.text, b.provenance.locator) for b in blocks] == [
        (BlockKind.PARAGRAPH, "Kept and inserted.", None),
        (BlockKind.PARAGRAPH, "Old box:", None),
        (BlockKind.PARAGRAPH, "Legacy box.", "text box 1"),
        (BlockKind.PARAGRAPH, "Inside a control.", None),
        (BlockKind.PARAGRAPH, "Inside custom XML.", None),
        (BlockKind.TABLE_CELL, "Cell text", in_cell),
        (BlockKind.PARAGRAPH, "Box in a cell.", f"{in_cell}, text box 2"),
        (BlockKind.TABLE_CELL, "More cell text", in_cell),
    ]
    assert blocks[6].provenance.cell == blocks[5].provenance.cell


def test_content_that_cannot_be_read_is_named_in_a_notice(tmp_path):
    d = docx.Document()
    para = d.add_paragraph("Results ")
    add_chart(para)
    add_chart(d.add_paragraph())
    add_equation(para)
    add_diagram(d.add_paragraph("Org chart"))
    add_embedded_object(d.add_paragraph())
    add_imported_chunk(d)
    add_imported_chunk(d)
    d.add_comment(para.runs[0], text="Check this", author="Ann")
    path = tmp_path / "charts.docx"
    d.save(path)
    doc = DocxIngestor().ingest(path)
    assert [b.text for b in doc.blocks] == ["Results", "Org chart"]
    assert doc.notices == [
        "Some parts of this file couldn't be read, so they aren't translated: 2 charts, "
        "1 diagram, 1 embedded object, 2 embedded documents, 1 equation and 1 comment."
    ]


def test_one_thing_that_cannot_be_read(tmp_path):
    d = docx.Document()
    add_chart(d.add_paragraph("Sales"))
    path = tmp_path / "chart.docx"
    d.save(path)
    assert DocxIngestor().ingest(path).notices == [
        "Some parts of this file couldn't be read, so they aren't translated: 1 chart."
    ]


def test_a_repeated_header_is_read_once_but_repeats_within_one_are_kept(tmp_path):
    """Sections that repeat a header (a table in it too) add nothing; a header's own repeated
    text, such as two cells that say the same, and a header that differs are all kept."""
    d = docx.Document()
    for n, label in enumerate(["Draft", "Draft", "Final"]):
        section = d.sections[0] if n == 0 else d.add_section()
        section.header.is_linked_to_previous = False
        section.header.paragraphs[0].text = "Acme"
        grid = section.header.add_table(rows=1, cols=2, width=section.page_width)
        grid.cell(0, 0).text = grid.cell(0, 1).text = label
        add_chart(section.header.add_paragraph())
        d.add_paragraph(f"Section {n + 1}.")
    path = tmp_path / "repeat.docx"
    d.save(path)
    doc = DocxIngestor().ingest(path)
    header = [b for b in doc.blocks if b.provenance.region is Region.HEADER]
    assert [(b.text, b.provenance.locator) for b in header] == [
        ("Acme", "header"),
        ("Draft", "header, table 1 row 1 col 1"),
        ("Draft", "header, table 1 row 1 col 2"),
        ("Acme", "section 3 header"),
        ("Final", "section 3 header, table 2 row 1 col 1"),
        ("Final", "section 3 header, table 2 row 1 col 2"),
    ]
    assert [b.id for b in doc.blocks] == [f"b{n}" for n in range(1, len(doc.blocks) + 1)]
    assert doc.notices == [
        "Some parts of this file couldn't be read, so they aren't translated: 2 charts."
    ]


def test_rows_and_cells_in_content_controls_are_read(tmp_path):
    """A repeating section wraps table rows (or cells) in a content control."""
    d = docx.Document()
    table = d.add_table(rows=1, cols=2)
    table.cell(0, 0).text, table.cell(0, 1).text = "Name", "Role"
    wrap_rows(table, [["Ann", "Chair"]])
    wrap_cell(table.rows[0], "Notes")
    path = tmp_path / "repeating.docx"
    d.save(path)
    blocks = DocxIngestor().ingest(path).blocks
    assert [(b.text, b.provenance.locator) for b in blocks] == [
        ("Name", "table 1 row 1 col 1"),
        ("Role", "table 1 row 1 col 2"),
        ("Notes", "table 1 row 1 col 3"),
        ("Ann", "table 1 row 2 col 1"),
        ("Chair", "table 1 row 2 col 2"),
    ]
    assert {(b.provenance.cell.rows, b.provenance.cell.cols) for b in blocks} == {(2, 3)}


def test_a_header_that_differs_only_in_what_cannot_be_read_is_still_counted(tmp_path):
    """A header with no text, or the same text, is not a repeat when it holds other content."""
    d = docx.Document()
    section = d.sections[0]
    section.header.is_linked_to_previous = False  # an empty primary header
    section.different_first_page_header_footer = True
    add_embedded_object(section.first_page_header.paragraphs[0])
    later = d.add_section()
    later.header.is_linked_to_previous = False
    later.header.paragraphs[0].text = "Acme"
    final = d.add_section()
    final.header.is_linked_to_previous = False
    final.header.paragraphs[0].text = "Acme"
    add_chart(final.header.paragraphs[0])
    d.add_paragraph("Body.")
    path = tmp_path / "empty-header.docx"
    d.save(path)
    doc = DocxIngestor().ingest(path)
    assert doc.notices == [
        "Some parts of this file couldn't be read, so they aren't translated: 1 chart and "
        "1 embedded object."
    ]


def _marked(block) -> list[tuple[MarkKind, str | None, str]]:
    return [(m.kind, m.href, block.text[m.start : m.end]) for m in block.provenance.marks]


def test_inline_formatting_is_recorded_as_marks(tmp_path):
    """CGL-108: bold, italic, a link and a superscript in one paragraph."""
    d = docx.Document()
    p = d.add_paragraph("  The ")
    p.add_run("cat").bold = True
    p.add_run(" and ")
    p.add_run("the dog").italic = True
    p.add_run(" see ")
    add_hyperlink(p, d.part, "here", "https://example.org/a")
    p.add_run(" and H")
    p.add_run("2").font.subscript = True
    p.add_run("O")
    p.add_run("3").font.superscript = True
    p.add_run(" ")
    p.add_run("under").underline = True
    p.add_run(" ")
    p.add_run("strong").style = "Strong"  # bold by its character style
    styled_off = p.add_run(" not")
    styled_off.style = "Strong"
    styled_off.bold = False  # the run's own formatting wins over its style
    d.add_paragraph("Plain text.")
    d.add_paragraph().add_run("* * *").bold = True
    path = tmp_path / "f.docx"
    d.save(path)

    blocks = DocxIngestor().ingest(path).blocks
    assert blocks[0].text == "The cat and the dog see here and H2O3 under strong not"
    assert _marked(blocks[0]) == [
        (MarkKind.BOLD, None, "cat"),
        (MarkKind.ITALIC, None, "the dog"),
        (MarkKind.LINK, "https://example.org/a", "here"),
        (MarkKind.SUBSCRIPT, None, "2"),
        (MarkKind.SUPERSCRIPT, None, "3"),
        (MarkKind.UNDERLINE, None, "under"),
        (MarkKind.BOLD, None, "strong"),
    ]
    assert blocks[1].provenance.marks == []  # no formatting
    assert blocks[2].kind is BlockKind.BREAK and blocks[2].provenance.marks == []


def test_marks_follow_cells_notes_and_headers(tmp_path):
    d = docx.Document()
    cell = d.add_table(rows=1, cols=1).cell(0, 0)
    cell.text = "First line"
    second = cell.add_paragraph("Second ")
    second.add_run("bold").bold = True
    note_paragraph = d.add_paragraph("Body")
    add_note_reference(note_paragraph, 1)
    add_notes(d, {1: "A note"})
    header = d.sections[0].header.paragraphs[0]
    header.text = "Visit "
    add_hyperlink(header, d.sections[0].header.part, "us", "https://example.org/h")
    path = tmp_path / "c.docx"
    d.save(path)

    blocks = {b.text: b for b in DocxIngestor().ingest(path).blocks}
    assert _marked(blocks["First line\nSecond bold"]) == [(MarkKind.BOLD, None, "bold")]
    assert _marked(blocks["Visit us"]) == [(MarkKind.LINK, "https://example.org/h", "us")]
    assert blocks["A note"].provenance.marks == []


def test_links_to_scripts_or_local_files_are_no_links(tmp_path):
    d = docx.Document()
    p = d.add_paragraph("See ")
    add_hyperlink(p, d.part, "this", "javascript:alert(1)")
    p.add_run(" and ")
    add_hyperlink(p, d.part, "that", "file:///C:/secret.docx")
    path = tmp_path / "l.docx"
    d.save(path)

    blocks = DocxIngestor().ingest(path).blocks
    assert blocks[0].text == "See this and that" and blocks[0].provenance.marks == []


def test_a_character_style_inherits_bold_through_based_on(tmp_path):
    """CGL-129: a style based on a bold style is bold unless it says otherwise; a cycle of
    styles based on each other is read, not followed for ever."""
    d = docx.Document()
    add_character_style(d, "Loud", "Strong", bold=None)
    add_character_style(d, "Louder", "Loud", bold=None)
    add_character_style(d, "Hushed", "Loud", bold=False)
    ping = add_character_style(d, "Ping", "Strong", bold=None)
    add_character_style(d, "Pong", "Ping", bold=None)
    ping.base_style = d.styles["Pong"]  # Ping and Pong are based on each other
    p = d.add_paragraph("A ")
    p.add_run("loud").style = "Louder"
    p.add_run(" and ")
    p.add_run("hushed").style = "Hushed"
    p.add_run(" and ")
    p.add_run("looped").style = "Pong"
    path = tmp_path / "s.docx"
    d.save(path)

    blocks = DocxIngestor().ingest(path).blocks
    assert blocks[0].text == "A loud and hushed and looped"
    assert _marked(blocks[0]) == [(MarkKind.BOLD, None, "loud")]


def test_links_made_with_hyperlink_fields_are_recorded(tmp_path):
    """CGL-129: a simple field and a complex field, with Word's switches; only addresses a
    Word file may open are links, and the field's instruction is not text."""
    d = docx.Document()
    p = d.add_paragraph("See ")
    add_field_link(p, "this", 'HYPERLINK "https://example.org/simple"')
    p.add_run(" and ")
    add_complex_field_link(p, ["that ", "page"], ' HYPERLINK "https://example.org/x" \\o "Tip" ')
    p.add_run(" or ")
    add_field_link(p, "mail", "hyperlink mailto:a@example.org")
    p.add_run(" not ")
    add_complex_field_link(p, ["this"], 'HYPERLINK "javascript:alert(1)"')
    p.add_run(" nor ")
    add_field_link(p, "there", 'HYPERLINK \\l "_Toc1"')  # a place in the same file
    p.add_run(" nor ")
    add_complex_field_link(p, ["3"], "PAGE")
    p.add_run(".")
    path = tmp_path / "f.docx"
    d.save(path)

    blocks = DocxIngestor().ingest(path).blocks
    assert blocks[0].text == "See this and that page or mail not this nor there nor 3."
    assert _marked(blocks[0]) == [
        (MarkKind.LINK, "https://example.org/simple", "this"),
        (MarkKind.LINK, "https://example.org/x", "that page"),
        (MarkKind.LINK, "mailto:a@example.org", "mail"),
    ]


def alt_document(path):
    """CGL-197: pictures with alt text in the body, alone in a paragraph, in a table cell, in a
    text box, in a footnote and in a header two sections repeat; and pictures whose alt text is
    not read."""
    d = docx.Document()
    for n in range(2):
        section = d.sections[0] if n == 0 else d.add_section()
        section.header.is_linked_to_previous = False
        add_picture(section.header.paragraphs[0], "Le logo de la société")
        d.add_paragraph(f"Section {n + 1}.")
    pictured = d.add_paragraph("Le chat dort.")
    add_picture(pictured, "Un chat dort sur un toit.", title="Le chat", fallback="Copie")
    add_picture(d.add_paragraph(), "Le soleil se lève.")  # a paragraph holding only a picture
    add_picture(d.add_paragraph(), "photo.jpg")
    add_picture(d.add_paragraph(), "Une bordure", decorative=True)
    add_picture(d.add_paragraph(), "   ")
    cell = d.add_table(rows=1, cols=1).cell(0, 0)
    cell.text = "Nord"
    add_picture(cell.paragraphs[0], "Une carte du nord")
    add_text_box(
        d.add_paragraph("Voir le cadre."), ["Dans le cadre."], picture=picture_xml("Un schéma")
    )
    noted = d.add_paragraph("Une note")
    add_note_reference(noted, 1)
    add_notes(d, {1: "La source."})
    add_picture(d.add_paragraph(), "Fin de la note", title=None)
    path = path / "alt.docx"
    d.save(path)
    return path


def test_alt_text_is_read_after_the_paragraph_its_picture_is_in(tmp_path):
    """CGL-197: a picture's title and description are blocks of their own after its paragraph
    (or its cell); not a fallback copy's, a decorative picture's, a file name or a picture in a
    text box twice; a header repeated by another section is read once, its logo too."""
    doc = DocxIngestor().ingest(alt_document(tmp_path))
    got = [(b.kind, b.text, b.provenance.locator) for b in doc.blocks]
    assert got == [
        (BlockKind.ALT_TEXT, "Le logo de la société", "header, picture 1, alt text"),
        (BlockKind.PARAGRAPH, "Section 1.", None),
        (BlockKind.PARAGRAPH, "Section 2.", None),
        (BlockKind.PARAGRAPH, "Le chat dort.", None),
        (BlockKind.ALT_TEXT, "Le chat", "picture 2, alt title"),
        (BlockKind.ALT_TEXT, "Un chat dort sur un toit.", "picture 2, alt text"),
        (BlockKind.ALT_TEXT, "Le soleil se lève.", "picture 3, alt text"),
        (BlockKind.TABLE_CELL, "Nord", "table 1 row 1 col 1"),
        (BlockKind.ALT_TEXT, "Une carte du nord", "table 1 row 1 col 1, picture 4, alt text"),
        (BlockKind.PARAGRAPH, "Voir le cadre.", None),
        (BlockKind.PARAGRAPH, "Dans le cadre.", "text box 1"),
        (BlockKind.ALT_TEXT, "Un schéma", "text box 1, picture 5, alt text"),
        (BlockKind.PARAGRAPH, "Une note", None),
        (BlockKind.ALT_TEXT, "Fin de la note", "picture 6, alt text"),
        (BlockKind.FOOTNOTE, "La source.", "footnote 1"),
    ]
    alt = [b for b in doc.blocks if b.kind is BlockKind.ALT_TEXT]
    assert all(b.provenance.separate and b.provenance.marks == [] for b in alt)
    assert alt[0].provenance.region is Region.HEADER
    assert [b.id for b in doc.blocks] == [f"b{n}" for n in range(1, len(doc.blocks) + 1)]


def test_a_fallback_copy_of_a_drawing_object_gives_no_alt_text(tmp_path):
    """CGL-213: an object stored as mc:AlternateContent (a newer chart type, say) has a picture
    copy for older readers in mc:Fallback with the same description. Only the mc:Choice is
    read, so the description is one passage, not two, whether the AlternateContent is in a run
    or directly in the paragraph, in the body or in a header."""
    d = docx.Document()
    add_newer_chart(d.add_paragraph("Les ventes."), "Les ventes par mois")
    add_newer_chart(d.sections[0].header.paragraphs[0], "Le logo animé", in_run=False)
    path = tmp_path / "newer-chart.docx"
    d.save(path)
    doc = DocxIngestor().ingest(path)
    assert [(b.kind, b.text, b.provenance.locator) for b in doc.blocks] == [
        (BlockKind.ALT_TEXT, "Le logo animé", "header, picture 1, alt text"),
        (BlockKind.PARAGRAPH, "Les ventes.", None),
        (BlockKind.ALT_TEXT, "Les ventes par mois", "picture 2, alt text"),
    ]


def test_a_picture_in_deleted_or_moved_away_text_is_not_read(tmp_path):
    """CGL-197: like the words around it, a picture that tracked changes deleted or moved away
    is not read; the picture where the move put it is."""
    d = docx.Document()
    p = d.add_paragraph("Le texte.")
    add_tracked_picture(p, "Une image supprimée")
    add_tracked_picture(p, "Une image déplacée", change="moveFrom")
    add_tracked_picture(p, "Une image arrivée", change="moveTo")
    path = tmp_path / "tracked.docx"
    d.save(path)
    doc = DocxIngestor().ingest(path)
    assert [(b.kind, b.text) for b in doc.blocks] == [
        (BlockKind.PARAGRAPH, "Le texte."),
        (BlockKind.ALT_TEXT, "Une image arrivée"),
    ]
