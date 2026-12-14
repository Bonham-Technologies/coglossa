"""OpenDocument ingestion (CGL-146): text documents, spreadsheets and presentations."""

import zipfile

import pytest

from coglossa.ingest import registry
from coglossa.ingest.base import MAX_OFFICE_MEMBERS, IngestError
from coglossa.ingest.odf import OdtIngestor, column_letters
from coglossa.schema import BlockKind, InlineMark, MarkKind, Region
from tests.ingest.odf_files import (
    TRACKED_BODY,
    alt_text_files,
    package,
    presentation,
    spreadsheet,
    text_document,
)
from tests.ingest.office_files import OLE_HEADER

UNREAD = "Some parts of this file couldn't be read, so they aren't translated: "


def _write(tmp_path, name: str, data: bytes):
    path = tmp_path / name
    path.write_bytes(data)
    return path


def test_a_text_document_is_read_in_order(tmp_path):
    doc = registry.ingest_file(text_document(tmp_path))
    assert doc.format == "odt"
    assert [(b.kind, b.text) for b in doc.blocks] == [
        (BlockKind.HEADING, "Rapport annuel"),
        (BlockKind.HEADING, "Les résultats"),  # a paragraph in a heading style
        (BlockKind.PARAGRAPH, "Le chat voit vite ici.\nDeuxième  ligne\tfin."),
        (BlockKind.LIST_ITEM, "Un élément"),
        (BlockKind.TABLE_CELL, "Région"),
        (BlockKind.TABLE_CELL, "Ventes"),
        (BlockKind.TABLE_CELL, "Nord"),  # its neighbours hold a number and a formula
        (BlockKind.PARAGRAPH, "Voir la note ici."),
        (BlockKind.PARAGRAPH, "Sous l'image."),
        (BlockKind.ALT_TEXT, "Un chat"),  # the picture's alt text (CGL-197)
        (BlockKind.PARAGRAPH, "Une note à côté."),  # the text box after its paragraph
        (BlockKind.PARAGRAPH, "Texte commenté."),
        (BlockKind.COMMENT, "Un commentaire."),  # after the paragraph it is in (CGL-202)
        (BlockKind.PARAGRAPH, "* * *"),
        (BlockKind.FOOTNOTE, "Une note de bas de page."),  # notes after the body
    ]
    by_text = {b.text: b.provenance for b in doc.blocks}
    assert (by_text["Rapport annuel"].level, by_text["Les résultats"].level) == (1, 2)
    assert by_text["Le chat voit vite ici.\nDeuxième  ligne\tfin."].marks == [
        InlineMark(start=3, end=7, kind=MarkKind.BOLD),
        InlineMark(start=13, end=17, kind=MarkKind.ITALIC),  # through the style it is based on
        InlineMark(start=18, end=21, kind=MarkKind.LINK, href="https://example.org/ici"),
    ]
    region = by_text["Région"]
    assert region.locator == "table 1 row 1 col 1, paragraph 5"
    cell = region.cell
    assert (cell.table, cell.rows, cell.cols, cell.row, cell.col) == (1, 2, 3, 1, 1)
    assert (cell.row_span, cell.col_span) == (1, 2)
    assert by_text["Ventes"].cell.col == 3
    assert by_text["Voir la note ici."].note_refs == ["1"]
    note = by_text["Une note de bas de page."]
    assert (note.region, note.note, note.locator) == (
        Region.FOOTNOTE,
        "1",
        "footnote 1, paragraph 15",
    )
    assert by_text["Une note à côté."].locator == "text box 2, paragraph 11"
    assert doc.notices == [
        UNREAD + "1 chart, 1 table of contents or index, 1 page header or footer and "
        "1 paragraph with a field (such as a page number or date)."
    ]


def test_a_spreadsheet_reads_only_its_text_cells(tmp_path):
    doc = registry.ingest_file(spreadsheet(tmp_path))
    assert doc.format == "ods"
    assert [(b.kind, b.provenance.locator, b.text) for b in doc.blocks] == [
        (BlockKind.TABLE_CELL, "sheet 'Ventes', cell A1", "Région"),
        (BlockKind.TABLE_CELL, "sheet 'Ventes', cell D1", "Remarque"),
        (BlockKind.TABLE_CELL, "sheet 'Ventes', cell A2", "Le nord du pays"),
        # repeated rows and cells are counted; the cell's two paragraphs are its lines
        (BlockKind.TABLE_CELL, "sheet 'Ventes', cell C5", "Ligne un\nLigne deux"),
        (BlockKind.COMMENT, "sheet 'Ventes', cell D1, comment 1", "Vérifier."),  # CGL-202
        (BlockKind.TABLE_CELL, "sheet 'Résumé', cell A1", "Total annuel"),
    ]
    assert doc.blocks[2].provenance.marks == [InlineMark(start=3, end=7, kind=MarkKind.BOLD)]
    assert doc.blocks[3].provenance.marks == [InlineMark(start=15, end=19, kind=MarkKind.ITALIC)]
    assert all(b.provenance.cell is None for b in doc.blocks)  # a sheet is no table to rebuild
    # the validation message, the hidden footer and the code "00123" are not named
    assert doc.notices == [UNREAD + "1 chart, 1 text box or shape and 1 page header or footer."]


def test_a_presentation_is_read_slide_by_slide(tmp_path):
    doc = registry.ingest_file(presentation(tmp_path))
    assert doc.format == "odp"
    assert [(b.kind, b.provenance.locator, b.text) for b in doc.blocks] == [
        (BlockKind.HEADING, "slide 1, paragraph 1", "Rapport annuel"),
        (BlockKind.PARAGRAPH, "slide 1, paragraph 2", "Édition 2026"),
        (BlockKind.HEADING, "slide 2, paragraph 4", "Les résultats"),
        (BlockKind.LIST_ITEM, "slide 2, paragraph 5", "Le chat voit ici."),
        (BlockKind.PARAGRAPH, "slide 2, paragraph 6", "Une forme."),  # a shape in a group
        (BlockKind.TABLE_CELL, "slide 2, table 1 row 1 col 1, paragraph 7", "Région"),
        (BlockKind.TABLE_CELL, "slide 2, table 1 row 2 col 1, paragraph 8", "Nord"),
        (BlockKind.TABLE_CELL, "slide 2, table 1 row 2 col 2, paragraph 9", "Sud"),
        (BlockKind.PARAGRAPH, "slide 2 notes, paragraph 11", "Parler lentement."),
        (BlockKind.COMMENT, "slide 2, comment 1", "À revoir."),  # CGL-202
    ]
    assert doc.blocks[0].provenance.level == 1
    assert doc.blocks[3].provenance.marks == [
        InlineMark(start=3, end=7, kind=MarkKind.BOLD),
        InlineMark(start=13, end=16, kind=MarkKind.LINK, href="https://example.org/ici"),
    ]
    assert doc.blocks[5].provenance.cell.col_span == 2
    assert doc.notices == [
        UNREAD + "1 chart, 1 embedded object, 1 slide footer and "
        "1 paragraph with a field (such as a page number or date)."
    ]


def test_every_kind_of_formatting_and_heading(tmp_path):
    body = (
        '<text:p text:style-name="Titre">Le titre</text:p>'
        '<text:h text:outline-level="x">Un titre sans niveau</text:h>'
        '<text:p>H<text:span text:style-name="T5">2</text:span>O x'
        '<text:span text:style-name="T4">2</text:span> <text:span text:style-name="T3">fort'
        '<text:span text:style-name="T7"> mais </text:span></text:span>'
        '<text:span text:style-name="T2">vite</text:span> '
        '<text:a xlink:href="mailto:a@example.org">ici</text:a></text:p>'
        '<text:p>   <text:s text:c="zz"/>a<text:s text:c="99999"/>b </text:p>'
        '<text:p><text:span text:style-name="Gras">gras</text:span> '
        '<text:span text:style-name="Lourd">lourd</text:span> '
        '<text:span text:style-name="Boucle">boucle</text:span></text:p>'
    )
    styles = (
        '<style:style style:name="Gras" style:family="text"><style:text-properties '
        'fo:font-weight="700" style:text-position="sub"/></style:style>'
        '<style:style style:name="Lourd" style:family="text"><style:text-properties '
        'fo:font-weight="300" style:text-position="super"/></style:style>'
        # styles based on each other end the chain
        '<style:style style:name="Boucle" style:family="text" style:parent-style-name="Boucle2">'
        '<style:text-properties style:text-position="x% 58%"/></style:style>'
        '<style:style style:name="Boucle2" style:family="text" '
        'style:parent-style-name="Boucle"/>'
        '<style:style style:name="Titre" style:family="paragraph" '
        'style:parent-style-name="Title"/>'
        '<style:style style:name="Heading_20_x" style:family="paragraph" '
        'style:default-outline-level=""/>'
        '<style:style style:name="Title" style:family="paragraph"/>'
    )
    path = _write(tmp_path, "formats.odt", package("odt", body, common=styles))
    doc = OdtIngestor().ingest(path)
    assert [(b.kind, b.provenance.level) for b in doc.blocks[:2]] == [
        (BlockKind.HEADING, 0),
        (BlockKind.HEADING, 1),
    ]
    first, spaces, styled = doc.blocks[2:]
    assert first.text == "H2O x2 fort mais vite ici"
    assert first.provenance.marks == [
        InlineMark(start=1, end=2, kind=MarkKind.SUBSCRIPT),
        InlineMark(start=5, end=6, kind=MarkKind.SUPERSCRIPT),
        InlineMark(start=7, end=16, kind=MarkKind.UNDERLINE),  # " mais " is only not bold
        InlineMark(start=17, end=21, kind=MarkKind.ITALIC),
        InlineMark(start=22, end=25, kind=MarkKind.LINK, href="mailto:a@example.org"),
    ]
    assert spaces.text == "a" + " " * 100 + "b"  # a bogus or huge count is bounded
    assert styled.provenance.marks == [
        InlineMark(start=0, end=4, kind=MarkKind.BOLD),
        InlineMark(start=0, end=4, kind=MarkKind.SUBSCRIPT),
        InlineMark(start=5, end=10, kind=MarkKind.SUPERSCRIPT),
    ]


def test_a_heading_style_with_a_level_that_is_no_number(tmp_path):
    styles = (
        '<style:style style:name="Chapitre" style:family="paragraph" '
        'style:default-outline-level="un"/>'
    )
    body = '<text:p text:style-name="Chapitre">Chapitre</text:p><text:p>Texte</text:p>'
    doc = OdtIngestor().ingest(_write(tmp_path, "h.odt", package("odt", body, common=styles)))
    assert [(b.kind, b.provenance.level) for b in doc.blocks] == [
        (BlockKind.HEADING, 1),
        (BlockKind.PARAGRAPH, None),
    ]


def test_fields_internal_links_and_endnotes(tmp_path):
    body = (
        '<text:p>Voir <text:a xlink:href="#chapitre">le chapitre</text:a>.</text:p>'
        '<text:p>Lancer <text:a xlink:href="javascript:alert(1)">ceci</text:a>.</text:p>'
        "<text:p><text:date>1 décembre</text:date></text:p>"  # a field and no other words
        '<text:p>Fin<text:note text:note-class="endnote"><text:note-citation>i</text:note-citation>'
        "<text:note-body><text:p>Une note de fin.</text:p></text:note-body></text:note>"
        "<text:note><text:note-body><text:p>Sans marque.</text:p></text:note-body></text:note>"
        "<text:note><text:note-citation>2</text:note-citation></text:note>"
        "<?pi ignorée?><!-- un commentaire XML --></text:p>"
        "<text:section><!-- --><?pi?><text:p>Dans une section.</text:p></text:section>"
    )
    doc = OdtIngestor().ingest(_write(tmp_path, "f.odt", package("odt", body)))
    assert [(b.kind, b.text, b.provenance.region, b.provenance.note) for b in doc.blocks] == [
        (BlockKind.PARAGRAPH, "Fin", None, None),
        (BlockKind.PARAGRAPH, "Dans une section.", None, None),
        (BlockKind.FOOTNOTE, "Une note de fin.", Region.ENDNOTE, "i"),
        (BlockKind.FOOTNOTE, "Sans marque.", Region.FOOTNOTE, None),
    ]
    assert doc.blocks[0].provenance.note_refs == ["i", "2"]  # a note with no text adds none
    assert doc.blocks[3].provenance.locator == "footnote, paragraph 7"
    assert doc.notices == [UNREAD + "2 paragraphs with a field (such as a page number or date)."]


def test_nested_and_large_tables(tmp_path):
    body = (
        "<table:table><table:table-row-group><table:table-row><table:table-cell>"
        "<text:p>Dehors</text:p><table:table><table:table-row><!-- --><table:table-cell>"
        "<text:p>Dedans</text:p></table:table-cell></table:table-row></table:table>"
        "</table:table-cell></table:table-row></table:table-row-group></table:table>"
        '<table:table><table:table-row table:number-rows-repeated="60000">'
        '<table:table-cell table:number-rows-spanned="2"><text:p>Grande</text:p>'
        "</table:table-cell></table:table-row></table:table>"
    )
    doc = OdtIngestor().ingest(_write(tmp_path, "t.odt", package("odt", body)))
    outside, inside, big = doc.blocks
    assert inside.provenance.cell.parent == outside.provenance.cell
    assert inside.provenance.cell.table == 2
    assert big.kind is BlockKind.TABLE_CELL
    assert big.provenance.cell is None  # too large to rebuild in a Word file


def test_column_letters():
    assert [column_letters(n) for n in (1, 26, 27, 702, 703, 16384)] == [
        "A",
        "Z",
        "AA",
        "ZZ",
        "AAA",
        "XFD",
    ]


def test_a_spreadsheet_cell_with_a_field_is_named(tmp_path):
    body = (
        '<table:table table:name="Feuille"><table:table-row>'
        "<table:table-cell><text:p>Feuille <text:sheet-name>?</text:sheet-name></text:p>"
        "</table:table-cell><table:table-cell><text:p>Oui</text:p></table:table-cell>"
        "</table:table-row></table:table>"
    )
    doc = registry.ingest_file(_write(tmp_path, "f.ods", package("ods", body, masters="")))
    assert [b.text for b in doc.blocks] == ["Oui"]
    assert doc.notices == [UNREAD + "1 paragraph with a field (such as a page number or date)."]


def test_a_paragraph_with_tracked_changes_keeps_its_text_and_is_named(tmp_path):
    """Moving a change's marks out of its words would change what accepting or rejecting it
    does (rejecting the insertion could delete original text), so such a paragraph is left as it
    is and the notices say so."""
    doc = OdtIngestor().ingest(_write(tmp_path, "t.odt", package("odt", TRACKED_BODY)))
    assert [b.text for b in doc.blocks] == ["Un paragraphe ajouté.", "Sans changement."]
    assert doc.notices == [
        UNREAD + "3 paragraphs with tracked changes (accept or reject them first)."
    ]

    cell = (
        '<table:table table:name="F"><table:table-row><table:table-cell><text:p>Avec '
        '<text:change-start text:change-id="ct1"/>ajout<text:change-end text:change-id="ct1"/>'
        "</text:p></table:table-cell><table:table-cell><text:p>Oui</text:p></table:table-cell>"
        "</table:table-row></table:table>"
    )
    doc = registry.ingest_file(_write(tmp_path, "t.ods", package("ods", cell)))
    assert [b.text for b in doc.blocks] == ["Oui"]
    assert doc.notices == [
        UNREAD + "1 paragraph with tracked changes (accept or reject them first)."
    ]


def test_page_headers_of_used_master_pages(tmp_path):
    masters = (
        '<style:master-page style:name="Standard"/>'
        '<style:master-page style:name="Annexe"><style:footer-left>'
        "<text:p>Annexe</text:p></style:footer-left></style:master-page>"
    )
    automatic = (
        '<style:style style:name="P9" style:family="paragraph" style:master-page-name="Annexe"/>'
    )
    body = '<text:p text:style-name="P9">Texte</text:p>'
    data = package("odt", body, masters=masters, automatic=automatic)
    doc = OdtIngestor().ingest(_write(tmp_path, "m.odt", data))
    assert doc.notices == [UNREAD + "1 page header or footer."]
    plain = package("odt", body, automatic=automatic)  # no master pages at all
    assert OdtIngestor().ingest(_write(tmp_path, "n.odt", plain)).notices == []


def test_a_password_protected_file_says_so(tmp_path):
    for name, fmt in (("secret.odt", "odt"), ("secret.ods", "ods"), ("secret.odp", "odp")):
        path = _write(tmp_path, name, package(fmt, "", encrypted=True))
        with pytest.raises(IngestError) as e:
            registry.ingest_file(path)
        assert str(e.value) == (
            f"{name} is password-protected, so it can't be read; open it in LibreOffice, remove "
            f"the password, save it as a .{fmt} file and try again"
        )
    path = _write(tmp_path, "old.odt", OLE_HEADER)
    with pytest.raises(IngestError, match="old.odt is password-protected or saved in an older"):
        registry.ingest_file(path)


def test_a_file_that_is_not_the_kind_its_name_says_is_refused(tmp_path):
    path = _write(tmp_path, "plain.odt", b"just some text")
    with pytest.raises(IngestError, match=r"^plain.odt is not a readable OpenDocument text file$"):
        registry.ingest_file(path)
    sheet = _write(tmp_path, "sheet.odp", package("ods", "<table:table/>"))
    with pytest.raises(
        IngestError, match=r"^sheet.odp is not a readable OpenDocument presentation"
    ):
        registry.ingest_file(sheet)
    other = tmp_path / "other.ods"
    with zipfile.ZipFile(other, "w") as z:
        z.writestr("hello.txt", "hi")
    with pytest.raises(IngestError, match=r"other.ods is not a readable OpenDocument spreadsheet "):
        registry.ingest_file(other)
    broken = _write(tmp_path, "broken.odt", package("odt", "", content="<office:document"))
    with pytest.raises(
        IngestError, match=r"broken.odt is not a readable OpenDocument text file \("
    ):
        registry.ingest_file(broken)


def test_a_damaged_file_is_refused(tmp_path, monkeypatch):
    path = text_document(tmp_path)

    def broken(self, body):
        raise ValueError("bad table")

    monkeypatch.setattr("coglossa.ingest.odf._Walker.body", broken)
    with pytest.raises(IngestError, match=r"part of it is damaged \(bad table\)"):
        registry.ingest_file(path)


def test_files_that_unpack_to_too_much_or_hold_too_many_parts_are_refused(tmp_path, monkeypatch):
    """The zip bomb guard of the Office formats (CGL-132) covers OpenDocument files too."""
    path = text_document(tmp_path)
    with zipfile.ZipFile(path, "a") as z:
        for n in range(MAX_OFFICE_MEMBERS):
            z.writestr(f"filler/part{n}.xml", "")
    with pytest.raises(IngestError, match=r"rapport.odt holds too many parts to translate"):
        registry.ingest_file(path)
    path = spreadsheet(tmp_path)
    monkeypatch.setattr("coglossa.ingest.base.MAX_OFFICE_UNCOMPRESSED_BYTES", 1024)
    with pytest.raises(IngestError, match="ventes.ods is too large to translate once unpacked"):
        registry.ingest_file(path)


TOO_LARGE = "is too large to translate once unpacked"


@pytest.mark.parametrize(
    ("fmt", "body"),
    [
        # one paragraph of spaces written as counts (QC's file had 100,000 claiming 1,000 each)
        ("odt", "<text:p>a" + '<text:s text:c="100"/>' * 12_000 + "b</text:p>"),
        # the same spread over many paragraphs, none of them large
        ("odt", '<text:p>a<text:s text:c="100"/>b</text:p>' * 12_000),
        # and over a spreadsheet's cells
        (
            "ods",
            "<table:table><table:table-row>"
            + '<table:table-cell><text:p>a<text:s text:c="100"/>b</text:p></table:table-cell>'
            * 12_000
            + "</table:table-row></table:table>",
        ),
        # one paragraph of plain text longer than any real one, which packs into a small file
        ("odp", "<draw:page><draw:frame><draw:text-box><text:p>" + "a" * 1_000_001
                + "</text:p></draw:text-box></draw:frame></draw:page>"),
    ],
)  # fmt: skip
def test_text_that_expands_past_what_any_real_file_holds_is_refused(tmp_path, fmt, body):
    """A small file whose spaces, written as counts (text:s), or whose paragraph unpack to
    millions of characters is refused before reading it takes minutes and gigabytes."""
    path = _write(tmp_path, f"bombe.{fmt}", package(fmt, body))
    assert path.stat().st_size < 200_000  # the unpacked size guard lets it through
    with pytest.raises(IngestError, match=f"bombe.{fmt} {TOO_LARGE}"):
        registry.ingest_file(path)


def test_many_spaces_written_as_counts_within_the_limits_are_read(tmp_path):
    body = '<text:p>a<text:s text:c="99"/>b</text:p>' * 9_000
    doc = registry.ingest_file(_write(tmp_path, "espaces.odt", package("odt", body)))
    assert len(doc.blocks) == 9_000
    assert doc.blocks[0].text == "a" + " " * 99 + "b"


def test_a_cell_span_past_the_edge_of_its_table_ends_at_the_edge(tmp_path):
    body = (
        '<table:table><table:table-row><table:table-cell table:number-rows-spanned="5" '
        'table:number-columns-spanned="9"><text:p>Grande</text:p></table:table-cell>'
        "<table:table-cell><text:p>Autre</text:p></table:table-cell></table:table-row>"
        "</table:table>"
    )
    doc = OdtIngestor().ingest(_write(tmp_path, "t.odt", package("odt", body)))
    cell = doc.blocks[0].provenance.cell
    assert (cell.rows, cell.cols, cell.row_span, cell.col_span) == (1, 2, 1, 2)


@pytest.mark.parametrize(
    ("fmt", "body"),
    [
        ("odp", "<draw:page><draw:frame><draw:text-box><text:p>Bonjour</text:p>"
                "</draw:text-box></draw:frame></draw:page>"),
        ("odt", "<text:p>Bonjour</text:p>"),
    ],
)  # fmt: skip
def test_a_file_without_a_manifest_or_styles_is_read(tmp_path, fmt, body):
    data = package(fmt, body)
    path = tmp_path / f"bare.{fmt}"
    with (
        zipfile.ZipFile(path, "w") as out,
        zipfile.ZipFile(_write(tmp_path, f"x.{fmt}", data)) as z,
    ):
        out.writestr("content.xml", z.read("content.xml"))
    doc = registry.ingest_file(path)
    assert [b.text for b in doc.blocks] == ["Bonjour"]
    assert doc.notices == []


def test_alt_text_is_read_as_passages_of_its_own(tmp_path):
    """CGL-197: a picture's or shape's svg:title and svg:desc are blocks of their own after the
    paragraph the picture is in, or after a sheet's cells; never a decorative picture's, a file
    name, deleted text kept by tracked changes or a comment's. Paragraph numbers stay as they
    were."""
    files = alt_text_files(tmp_path)
    text = registry.ingest_file(files["odt"])
    assert [(b.kind, b.text, b.provenance.locator) for b in text.blocks] == [
        (BlockKind.PARAGRAPH, "Avant.", "paragraph 1"),
        (BlockKind.PARAGRAPH, "Le chat dort.", "paragraph 2"),
        (BlockKind.ALT_TEXT, "Le chat", "text box 1, alt title 1"),
        (BlockKind.ALT_TEXT, "Un chat dort sur un toit.", "text box 1, alt text 2"),
        (BlockKind.ALT_TEXT, "Le soleil se lève.", "text box 2, alt text 3"),
        (BlockKind.PARAGRAPH, "Voir.", "paragraph 6"),
        (BlockKind.PARAGRAPH, "Fin.", "paragraph 7"),
        (BlockKind.FOOTNOTE, "Une note.", "footnote 1, paragraph 8"),
        (BlockKind.ALT_TEXT, "Un schéma", "footnote 1, text box 5, alt text 4"),
    ]
    alt = [b for b in text.blocks if b.kind is BlockKind.ALT_TEXT]
    assert all(b.provenance.separate and b.provenance.region is None for b in alt)
    sheet = registry.ingest_file(files["ods"])
    assert [(b.kind, b.text, b.provenance.locator) for b in sheet.blocks] == [
        (BlockKind.TABLE_CELL, "Région", "sheet 'Ventes', cell A1"),
        (BlockKind.ALT_TEXT, "Le graphique des ventes", "sheet 'Ventes', alt title 1"),
        (BlockKind.ALT_TEXT, "Le logo", "sheet 'Ventes', alt text 2"),
        (BlockKind.TABLE_CELL, "Fin", "sheet 'Notes', cell A1"),
    ]
    slides = registry.ingest_file(files["odp"])
    assert [(b.kind, b.text) for b in slides.blocks] == [
        (BlockKind.HEADING, "Le bilan"),
        (BlockKind.ALT_TEXT, "La mairie"),
        (BlockKind.ALT_TEXT, "Une photo de la mairie."),
        (BlockKind.ALT_TEXT, "Deux logos"),
        (BlockKind.ALT_TEXT, "Le logo de la ville"),
        (BlockKind.PARAGRAPH, "Parler lentement."),
    ]
    assert slides.blocks[1].provenance.locator == "slide 1, alt title 1"


def test_a_comments_paragraphs_are_one_passage_and_what_it_cannot_hold_is_named(tmp_path):
    """CGL-202: a comment's paragraphs are its lines; its author and date stay as written; a
    comment holding a list is left as written and named."""
    body = (
        "<text:p>Début<office:annotation><dc:creator>Marie</dc:creator>"
        "<dc:date>2026-12-01T10:00:00</dc:date><text:p>Première ligne.</text:p>"
        '<text:p>Deuxième <text:span text:style-name="T2">ligne</text:span>.</text:p>'
        "</office:annotation> du texte.</text:p>"
        "<text:p>Suite<office:annotation><text:list><text:list-item><text:p>Un point"
        "</text:p></text:list-item></text:list></office:annotation>.</text:p>"
    )
    doc = OdtIngestor().ingest(_write(tmp_path, "c.odt", package("odt", body)))
    assert [(b.kind, b.provenance.locator, b.text) for b in doc.blocks] == [
        (BlockKind.PARAGRAPH, "paragraph 1", "Début du texte."),
        (BlockKind.COMMENT, "comment 1", "Première ligne.\nDeuxième ligne."),
        (BlockKind.PARAGRAPH, "paragraph 2", "Suite."),
    ]
    assert doc.blocks[1].provenance.separate
    assert doc.notices == [UNREAD + "1 comment."]
