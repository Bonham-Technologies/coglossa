"""PowerPoint ingestion (CGL-110)."""

import io
import zipfile

import pytest
from lxml import etree
from pptx import Presentation
from pptx.oxml import parse_xml
from pptx.oxml.ns import nsdecls
from pptx.util import Inches

from coglossa.ingest import registry
from coglossa.ingest.base import IngestError
from coglossa.ingest.pptx import PptxIngestor, _mentions, chart_text
from coglossa.schema import BlockKind, InlineMark, MarkKind
from tests.ingest.office_files import (
    BROKEN_CHARTS,
    OLE_HEADER,
    alt_deck,
    broken_chart_deck,
    chart_deck,
    chartex_deck,
    comments_deck,
    deck,
    odd_deck,
)


def test_slides_tables_and_notes_are_read_in_order(tmp_path):
    doc = registry.ingest_file(deck(tmp_path))
    assert doc.format == "pptx"
    assert [(b.kind, b.text) for b in doc.blocks] == [
        (BlockKind.HEADING, "Rapport annuel"),
        (BlockKind.PARAGRAPH, "Édition 2026"),
        (BlockKind.HEADING, "Les résultats"),
        (BlockKind.PARAGRAPH, "Le chiffre d'affaires augmente."),
        (BlockKind.PARAGRAPH, "Le chat voit ici\nDeuxième ligne."),
        (BlockKind.PARAGRAPH, "Une note à côté."),
        (BlockKind.TABLE_CELL, "Région"),
        (BlockKind.TABLE_CELL, "Ventes"),
        (BlockKind.TABLE_CELL, "Nord"),
        (BlockKind.TABLE_CELL, "12"),
        (BlockKind.TABLE_CELL, "Sud"),
        (BlockKind.CHART_TEXT, "Ventes"),  # the chart's series name and categories (CGL-201)
        (BlockKind.CHART_TEXT, "Nord"),
        (BlockKind.CHART_TEXT, "Sud"),
        (BlockKind.PARAGRAPH, "Parler lentement."),
    ]
    by_text = {b.text: b.provenance for b in doc.blocks if b.kind is not BlockKind.CHART_TEXT}
    assert by_text["Rapport annuel"].level == 0  # a title slide's title
    assert by_text["Les résultats"].level == 1
    assert by_text["Parler lentement."].locator == "slide 2 notes, paragraph 1"
    region = by_text["Région"].cell
    assert (region.table, region.rows, region.cols, region.row, region.col) == (1, 2, 3, 1, 1)
    assert (region.row_span, region.col_span) == (1, 2)
    assert by_text["Ventes"].locator == "slide 2, table 1 row 1 col 3, paragraph 1"
    assert by_text["Le chat voit ici\nDeuxième ligne."].marks == [
        InlineMark(start=3, end=7, kind=MarkKind.BOLD),
        InlineMark(start=13, end=16, kind=MarkKind.LINK, href="https://example.org/ici"),
    ]
    assert doc.notices == []  # the chart is read (CGL-201)


def test_groups_formatting_and_what_cannot_be_read(tmp_path):
    prs = Presentation()
    slide = prs.slides.add_slide(prs.slide_layouts[6])
    group = slide.shapes.add_group_shape()
    box = group.shapes.add_textbox(Inches(1), Inches(1), Inches(2), Inches(1))
    p = box.text_frame.paragraphs[0]
    for text, attr, value in (
        ("H", None, None),
        ("2", "baseline", "-25000"),
        ("O x", None, None),
        ("2", "baseline", "30000"),
        (" ", None, None),
        ("vite", "i", "1"),
        (" ", None, None),
        ("fort", "u", "sng"),
        (" ", None, None),
        ("ici", None, None),
    ):
        run = p.add_run()
        run.text = text
        if attr:
            run._r.get_or_add_rPr().set(attr, value)
    p.runs[-1].hyperlink.address = "javascript:alert(1)"  # no link a file may hold
    number = slide.shapes.add_textbox(Inches(1), Inches(3), Inches(1), Inches(1))
    number.text_frame.text = "   "
    frame = slide.shapes.add_textbox(Inches(1), Inches(4), Inches(1), Inches(1))
    frame._element.getparent().replace(frame._element, _diagram_frame())
    path = tmp_path / "group.pptx"
    prs.save(path)
    doc = PptxIngestor().ingest(path)
    assert [b.text for b in doc.blocks] == ["H2O x2 vite fort ici"]
    assert doc.blocks[0].provenance.marks == [
        InlineMark(start=1, end=2, kind=MarkKind.SUBSCRIPT),
        InlineMark(start=5, end=6, kind=MarkKind.SUPERSCRIPT),
        InlineMark(start=7, end=11, kind=MarkKind.ITALIC),
        InlineMark(start=12, end=16, kind=MarkKind.UNDERLINE),
    ]
    assert doc.notices == [
        "Some parts of this file couldn't be read, so they aren't translated: 1 diagram."
    ]


def _diagram_frame():
    return parse_xml(
        '<p:graphicFrame xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main"'
        ' xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main">'
        '<p:nvGraphicFramePr><p:cNvPr id="9" name="Diagram"/><p:cNvGraphicFramePr/><p:nvPr/>'
        '</p:nvGraphicFramePr><p:xfrm><a:off x="0" y="0"/><a:ext cx="1" cy="1"/></p:xfrm>'
        '<a:graphic><a:graphicData uri="http://schemas.openxmlformats.org/drawingml/2006/diagram"/>'
        "</a:graphic></p:graphicFrame>"
    )


def test_slide_numbers_and_dates_are_left_out(tmp_path):
    prs = Presentation()
    slide = prs.slides.add_slide(prs.slide_layouts[5])
    slide.shapes.title.text = "Titre"
    for kind, text in (("sldNum", "7"), ("dt", "25/11/2026"), ("ftr", "Confidentiel")):
        box = slide.shapes.add_textbox(Inches(1), Inches(6), Inches(1), Inches(1))
        box.text_frame.text = text
        nv_pr = box._element.nvSpPr.nvPr
        nv_pr.append(parse_xml(f'<p:ph {nsdecls("p")} type="{kind}"/>'))
    path = tmp_path / "numbers.pptx"
    prs.save(path)
    assert [b.text for b in PptxIngestor().ingest(path).blocks] == ["Titre", "Confidentiel"]


def test_an_embedded_object_is_named(tmp_path):
    prs = Presentation()
    slide = prs.slides.add_slide(prs.slide_layouts[6])
    slide.shapes.add_ole_object(
        io.BytesIO(b"not really a workbook"),
        "Excel.Sheet.12",
        Inches(1),
        Inches(1),
        Inches(1),
        Inches(1),
    )
    slide.shapes.add_textbox(Inches(3), Inches(3), Inches(1), Inches(1)).text_frame.text = "Oui"
    path = tmp_path / "ole.pptx"
    prs.save(path)
    assert PptxIngestor().ingest(path).notices == [
        "Some parts of this file couldn't be read, so they aren't translated: 1 embedded object."
    ]


def test_a_password_protected_deck_says_so(tmp_path):
    path = tmp_path / "secret.pptx"
    path.write_bytes(OLE_HEADER)
    with pytest.raises(IngestError, match="secret.pptx is password-protected") as e:
        registry.ingest_file(path)
    assert "remove the password" in str(e.value) and "PowerPoint" in str(e.value)


def test_a_file_that_is_no_deck_is_refused(tmp_path):
    path = tmp_path / "plain.pptx"
    path.write_bytes(b"just some text")
    with pytest.raises(IngestError, match=r"^plain.pptx is not a readable PowerPoint file$"):
        registry.ingest_file(path)
    path = tmp_path / "other.pptx"
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("hello.txt", "hi")
    with pytest.raises(IngestError, match=r"other.pptx is not a readable PowerPoint file \("):
        registry.ingest_file(path)


def test_a_damaged_deck_is_refused(tmp_path, monkeypatch):
    path = deck(tmp_path)

    def broken(self, presentation):
        raise KeyError("rId9")

    monkeypatch.setattr("coglossa.ingest.pptx._Walker.deck", broken)
    with pytest.raises(IngestError, match=r"part of it is damaged \(rId9\)"):
        registry.ingest_file(path)


def test_untyped_shapes_ink_and_fields(tmp_path):
    """A shape python-pptx has no type for is read for its text and ink is passed over, instead
    of the deck being refused; a paragraph with a slide number or date field keeps its text (the
    download could not put the field back), and is named when it has words besides it."""
    doc = PptxIngestor().ingest(odd_deck(tmp_path))
    assert [b.text for b in doc.blocks] == ["Bonjour", "Fin"]
    assert doc.notices == [
        "Some parts of this file couldn't be read, so they aren't translated: "
        "1 paragraph with a slide number or date."
    ]


def test_picture_descriptions_and_titles_are_read_as_their_own_passages(tmp_path):
    """CGL-197: a drawing object's description and title (its alt text) are blocks of their
    own, after the object's text; a file name, a decorative picture and an empty description
    are not."""
    doc = PptxIngestor().ingest(alt_deck(tmp_path))
    assert [(b.kind, b.text, b.provenance.locator) for b in doc.blocks] == [
        (BlockKind.PARAGRAPH, "Bonjour", "slide 1, shape 2, paragraph 1"),
        (BlockKind.ALT_TEXT, "Le chat", "slide 1, shape 3, alt title"),
        (BlockKind.ALT_TEXT, "Un chat dort\nsur un toit rouge.", "slide 1, shape 3, alt text"),
        (BlockKind.ALT_TEXT, "Deux logos", "slide 1, shape 7, alt text"),
        (BlockKind.ALT_TEXT, "Le logo de la ville", "slide 1, shape 8, alt text"),
        (BlockKind.ALT_TEXT, "Une photo de la mairie", "slide 2, shape 2, alt text"),
        (BlockKind.PARAGRAPH, "Parler lentement.", "slide 2 notes, paragraph 1"),
    ]
    # each is translated on its own, never joined with the text around it
    assert [b.provenance.separate for b in doc.blocks] == [False] + [True] * 5 + [False]
    assert all(b.provenance.marks == [] for b in doc.blocks if b.kind is BlockKind.ALT_TEXT)


def test_chart_and_diagram_text_are_read_as_their_own_passages(tmp_path):
    """CGL-201: a chart's titles, its own data labels, its series names and its categories
    (each once, however many series repeat them; never one without letters), and the text of
    a SmartArt diagram's points, are blocks of their own after the slide's other text."""
    doc = PptxIngestor().ingest(chart_deck(tmp_path))
    chart, levels, diagram = "slide 1, shape 3", "slide 1, shape 4", "slide 1, shape 20"
    assert [(b.kind, b.text, b.provenance.locator) for b in doc.blocks] == [
        (BlockKind.PARAGRAPH, "Bonjour", "slide 1, shape 2, paragraph 1"),
        (BlockKind.CHART_TEXT, "Ventes par région", f"{chart}, chart text 1, paragraph 1"),
        (BlockKind.CHART_TEXT, "Ventes", f"{chart}, chart label 1"),
        (BlockKind.CHART_TEXT, "Record", f"{chart}, chart text 2, paragraph 1"),
        (BlockKind.CHART_TEXT, "Nord", f"{chart}, chart label 2"),
        (BlockKind.CHART_TEXT, "Sud", f"{chart}, chart label 3"),
        (BlockKind.CHART_TEXT, "Coûts", f"{chart}, chart label 4"),
        (BlockKind.CHART_TEXT, "Région", f"{chart}, chart text 3, paragraph 1"),
        (BlockKind.CHART_TEXT, "Part", f"{chart}, chart text 4, paragraph 1"),
        (BlockKind.CHART_TEXT, "Habitants", f"{levels}, chart label 1"),
        (BlockKind.CHART_TEXT, "Lille", f"{levels}, chart label 2"),
        (BlockKind.CHART_TEXT, "Amiens", f"{levels}, chart label 3"),
        (BlockKind.CHART_TEXT, "Nice", f"{levels}, chart label 4"),
        (BlockKind.CHART_TEXT, "Nord", f"{levels}, chart label 5"),
        (BlockKind.CHART_TEXT, "Sud", f"{levels}, chart label 6"),
        (BlockKind.DIAGRAM_TEXT, "Planifier", f"{diagram}, diagram text 2, paragraph 1"),
        (BlockKind.DIAGRAM_TEXT, "Agir vite", f"{diagram}, diagram text 4, paragraph 1"),
        (BlockKind.DIAGRAM_TEXT, "2026", f"{diagram}, diagram text 5, paragraph 1"),
    ]
    assert all(b.provenance.separate for b in doc.blocks[1:])
    assert not doc.blocks[0].provenance.separate
    by_text = {b.text: b.provenance.marks for b in doc.blocks}
    assert by_text["Record"] == [InlineMark(start=0, end=6, kind=MarkKind.BOLD)]
    assert by_text["Agir vite"] == [InlineMark(start=0, end=4, kind=MarkKind.BOLD)]
    assert doc.notices == []


def test_what_a_chart_holds_that_is_not_read(tmp_path):
    """CGL-201: a data label's field (the value it shows), a number, a fallback copy and a label
    without letters are not read; a category typed in the chart (c:strLit) is, and a series
    whose categories repeat it gives one block, as do categories taken from cells."""
    root = parse_xml(
        '<c:chartSpace xmlns:c="http://schemas.openxmlformats.org/drawingml/2006/chart" '
        'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
        'xmlns:mc="http://schemas.openxmlformats.org/markup-compatibility/2006"><c:chart>'
        '<c:ser><c:dLbls><c:dLbl><c:tx><c:rich><a:p><a:fld type="VALUE"><a:t>[VALEUR]</a:t>'
        "</a:fld></a:p><a:p><a:r><a:t>Total</a:t></a:r></a:p></c:rich></c:tx></c:dLbl></c:dLbls>"
        '<c:cat><c:strLit><c:pt idx="0"><c:v>Est</c:v></c:pt><c:pt idx="1"><c:v>12</c:v></c:pt>'
        '</c:strLit></c:cat><c:val><c:numLit><c:pt idx="0"><c:v>4</c:v></c:pt></c:numLit>'
        '</c:val></c:ser><c:ser><c:cat><c:strLit><c:pt idx="0"><c:v>Est</c:v></c:pt></c:strLit>'
        "</c:cat></c:ser><mc:AlternateContent><mc:Fallback><c:title><c:tx><c:rich><a:p><a:r>"
        "<a:t>Copie</a:t></a:r></a:p></c:rich></c:tx></c:title></mc:Fallback>"
        "</mc:AlternateContent></c:chart></c:chartSpace>"
    )
    items = chart_text(root, None)
    assert [(type(i).__name__, i.text) for i in items] == [
        ("DrawingParagraph", "Total"),
        ("ChartLabel", "Est"),
    ]
    assert items[0].paragraph == 2 and items[1].formula is None and len(items[1].values) == 2


@pytest.mark.parametrize("how", sorted(BROKEN_CHARTS))
def test_a_chart_the_deck_does_not_hold_is_named_in_the_notices(tmp_path, how):
    """CGL-201: a chart whose frame names a part the deck does not hold is passed over and
    named, as before charts were read; the deck's other text, other chart included, is read."""
    doc = registry.ingest_file(broken_chart_deck(tmp_path, how))
    assert doc.notices == [
        "Some parts of this file couldn't be read, so they aren't translated: 1 chart."
    ]
    texts = [b.text for b in doc.blocks]
    assert "Bonjour" in texts and "Habitants" in texts and "Planifier" in texts
    assert "Ventes par région" not in texts


def test_a_newer_kind_of_chart_is_named_in_the_notices(tmp_path):
    """CGL-234: a waterfall, treemap or other newer chart (chartEx) is not read, and the
    notices name it, as they do for a workbook; the slide's other text is read, and the
    fallback shape PowerPoint keeps for older versions is not taken for a text of the deck."""
    doc = registry.ingest_file(chartex_deck(tmp_path))
    assert doc.notices == [
        "Some parts of this file couldn't be read, so they aren't translated: 1 chart."
    ]
    assert [b.text for b in doc.blocks] == ["Bonjour"]


def test_comments_and_the_decks_footers_are_read(tmp_path):
    """CGL-202: each comment and reply is a passage of its own after the slide's notes; the
    footer, header and date of the master and layouts come after the slides; a slide's date
    or slide number is read when it has words. A comment that mentions someone and the
    handout pages' footer are named."""
    doc = registry.ingest_file(comments_deck(tmp_path))
    found = [(b.kind, b.provenance.locator, b.text, b.provenance.separate) for b in doc.blocks]
    assert [(k, t, sep) for k, _, t, sep in found] == [
        (BlockKind.PARAGRAPH, "Bonjour", False),
        (BlockKind.PARAGRAPH, "Brouillon de décembre", True),
        (BlockKind.COMMENT, "Vérifier le titre.", True),
        (BlockKind.COMMENT, "Le chiffre est faux.\nVoir page 3.", True),
        (BlockKind.COMMENT, "D'accord.", True),
        (BlockKind.PARAGRAPH, "Confidentiel", True),
        (BlockKind.PARAGRAPH, "Usage interne", True),
    ]
    locators = [loc for _, loc, _, _ in found]
    assert locators[2:5] == [
        "slide 1, comment 1",
        "slide 1, comment 3",
        "slide 1, comment 3 reply 1",
    ]
    assert locators[5].startswith("master 1, shape ")
    assert locators[6].startswith("master 1 layout 7, shape ")
    assert doc.notices == [
        "Some parts of this file couldn't be read, so they aren't translated: "
        "1 comment that mentions someone and 1 header or footer of the handout pages."
    ]


def test_a_reply_that_mentions_someone_leaves_its_comment_readable():
    """CGL-202: a mention in a reply names that reply only, not the comment it answers."""
    p188 = "http://schemas.microsoft.com/office/powerpoint/2018/8/main"
    cm = etree.fromstring(
        f'<p188:cm xmlns:p188="{p188}"><p188:replyLst><p188:reply><p188:txBody/>'
        "<p188:extLst><p188:ext><x:userMention xmlns:x='urn:x'/></p188:ext></p188:extLst>"
        "</p188:reply></p188:replyLst><p188:txBody/></p188:cm>"
    )
    assert not _mentions(cm)
    assert _mentions(cm.find(f"{{{p188}}}replyLst/{{{p188}}}reply"))
