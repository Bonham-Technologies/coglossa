"""The same-file Word download (CGL-240): the translation written back into a copy of the
original .docx."""

import io
import zipfile
from datetime import UTC, datetime

import docx
import pytest
from docx.enum.section import WD_ORIENT
from docx.enum.style import WD_STYLE_TYPE
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Pt
from lxml import etree

from coglossa.export import docx_file
from coglossa.export.docx import bilingual_docx
from coglossa.export.docx_file import translated_docx
from coglossa.export.kept import kept_blocks, kept_notices
from coglossa.export.office import ExportError
from coglossa.ingest import registry
from coglossa.ingest.docx import read_with_pictures
from coglossa.pipeline import RunOptions, run_document
from coglossa.schema import (
    Block,
    BlockKind,
    FlagCode,
    InlineMark,
    MarkKind,
    Provenance,
    Report,
    SpanFormatting,
)
from coglossa.testing.pictures import BLUE, GREEN, PAGE_TEXTS, RED, solid
from tests.conftest import BASE_CONFIG, build_config
from tests.export.conftest import halved, make_span, translated_report
from tests.ingest.docx_parts import (
    add_body,
    add_character_style,
    add_complex_field_link,
    add_equation,
    add_field_link,
    add_hyperlink,
    add_inline,
    add_note_reference,
    add_notes,
    add_picture,
    add_real_chart,
    add_run_xml,
    add_text_box,
    add_tracked_insertion,
    drawing_xml,
    member_group_xml,
    member_picture_xml,
    member_shape_xml,
)
from tests.ingest.office_files import OLE_HEADER

W = {"w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main"}
_MC = {**W, "mc": "http://schemas.openxmlformats.org/markup-compatibility/2006"}


async def _no_sleep(_):
    return None


async def _translate(path, cfg, fake_backend) -> Report:
    report = await run_document(
        path,
        cfg,
        {"fake": fake_backend},
        RunOptions(target_lang="en", source_lang="fr"),
        sleep=_no_sleep,
        now=lambda: datetime(2026, 12, 22, tzinfo=UTC),
    )
    assert isinstance(report, Report)
    return report


def _bytes(document) -> bytes:
    out = io.BytesIO()
    document.save(out)
    return out.getvalue()


def _report_of(data: bytes, tmp_path, target_lang: str = "en") -> Report:
    path = tmp_path / "source.docx"
    path.write_bytes(data)
    blocks = registry.ingest_file(path).blocks
    return translated_report(blocks, data, fmt="docx", target_lang=target_lang)


def _read(data: bytes, tmp_path) -> list[tuple[str, str | None]]:
    """What the file says when it is uploaded again: each text and where it is."""
    path = tmp_path / "again.docx"
    path.write_bytes(data)
    return [(b.text, b.provenance.locator) for b in registry.ingest_file(path).blocks]


def _parts(data: bytes) -> dict[str, bytes]:
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        assert len(set(z.namelist())) == len(z.namelist())
        return {name: z.read(name) for name in z.namelist()}


def _changed(before: bytes, after: bytes) -> set[str]:
    a, b = _parts(before), _parts(after)
    assert set(a) <= set(b)
    return {name for name in b if a.get(name) != b[name]}


def _with_text(
    report: Report, block_text: str, text: str, marks: tuple[InlineMark, ...] = ()
) -> Report:
    block = next(b for b in report.blocks if b.text == block_text)
    segment = next(s for s in report.segments if s.block_id == block.id)
    formatting = SpanFormatting(text=text, marks=list(marks))
    spans = [
        s.model_copy(update={"text": text, "formatting": formatting})
        if s.start == segment.id
        else s
        for s in report.spans
    ]
    return report.model_copy(update={"spans": spans})


def _merged(report: Report, *pairs: tuple[str, str, str]) -> Report:
    """The report with its passages replaced by `pairs`: (first segment, last segment, text)."""
    spans = [make_span(f"p{n}", a, b, text) for n, (a, b, text) in enumerate(pairs, start=1)]
    return report.model_copy(update={"spans": spans})


def _words(element) -> str:
    return "".join(t.text or "" for t in element.iter(qn("w:t")))


def _runs(p) -> list[tuple[str, dict[str, str | None], str | None]]:
    """A paragraph's runs with words: the words, their settings, and the id of their link."""
    out = []
    for r in p.iter(qn("w:r")):
        if not r.text:
            continue
        rpr = r.find(qn("w:rPr"))
        settings = {
            etree.QName(c).localname: c.get(qn("w:val")) for c in (rpr if rpr is not None else [])
        }
        link = r.getparent() if r.getparent().tag == qn("w:hyperlink") else None
        out.append((r.text, settings, link.get(qn("r:id")) if link is not None else None))
    return out


def _drawings(p) -> list[str]:
    """The runs of a paragraph that hold a drawing with its copy for older readers."""
    runs = etree.XPath("./w:r[mc:AlternateContent]", namespaces=_MC)(p)
    return [etree.canonicalize(etree.tostring(r, encoding="unicode")) for r in runs]


def _rich() -> bytes:
    """A Word file with text everywhere it is read, a picture and a chart, lists, and a second
    section with its own page setup and a first-page header."""
    d = docx.Document()
    first = d.sections[0]
    first.different_first_page_header_footer = True
    first.first_page_header.paragraphs[0].text = "Première page"
    first.header.paragraphs[0].text = "En-tête"
    first.footer.paragraphs[0].text = "Pied"
    d.add_heading("Rapport", level=1)
    d.add_paragraph("Un point", style="List Number")
    d.add_paragraph("Un autre", style="List Number")
    add_note_reference(d.add_paragraph("Avec une note"), 1)
    add_note_reference(d.add_paragraph("Avec une autre"), 2, kind="endnote")
    add_notes(d, {1: "La note"})
    add_notes(d, {2: "La fin"}, kind="endnote")
    pictured = d.add_paragraph("Une image")
    pictured.add_run().add_picture(io.BytesIO(solid(GREEN)))
    pictured._p.xpath(".//wp:docPr")[0].set("descr", "Un carré vert")
    add_real_chart(d, d.add_paragraph("Un graphique"), "Ventes")
    add_text_box(d.add_paragraph("Un cadre"), ["Dans le cadre"], fallback=True)
    table = d.add_table(rows=1, cols=2)
    table.cell(0, 0).text = "Nord"
    inner = table.cell(0, 1).add_table(rows=1, cols=1)
    inner.cell(0, 0).text = "Dedans"
    second = d.add_section()
    second.orientation = WD_ORIENT.LANDSCAPE
    second.page_width, second.page_height = second.page_height, second.page_width
    second.header.is_linked_to_previous = False
    second.header.paragraphs[0].text = "Autre en-tête"
    d.add_paragraph("***")
    d.add_paragraph("La fin du texte")
    return _bytes(d)


def _untouched(root) -> list[bytes]:
    """What a translation leaves alone: page setup, paragraph settings and drawings."""
    kept = root.xpath("//w:sectPr | //w:pPr | //w:tblPr | //w:tblGrid", namespaces=W)
    return [etree.tostring(e, with_tail=False) for e in kept]


def test_a_word_file_comes_back_as_the_same_file_translated(tmp_path):
    original = _rich()
    report = _report_of(original, tmp_path)
    data = translated_docx(report, original)
    # uploaded again, every place that was read holds its translation
    assert _read(data, tmp_path) == [
        (b.text if b.kind is BlockKind.BREAK else f"[en] {b.text}", b.provenance.locator)
        for b in report.blocks
    ]
    assert {b.kind for b in report.blocks} >= {BlockKind.ALT_TEXT, BlockKind.BREAK}
    # only the parts holding text changed: pictures, charts, styles, numbering, settings and
    # every relationship are the original's bytes
    changed = _changed(original, data)
    assert changed == {
        "word/document.xml",
        "word/footnotes.xml",
        "word/endnotes.xml",
        *(n for n in _parts(original) if n.startswith(("word/header", "word/footer"))),
    }
    assert "word/media/image1.png" in _parts(data) and "word/charts/chart1.xml" in _parts(data)
    before, after = _parts(original), _parts(data)
    for name in changed:
        assert _untouched(etree.fromstring(before[name])) == _untouched(
            etree.fromstring(after[name])
        )
    then, now = docx.Document(io.BytesIO(original)), docx.Document(io.BytesIO(data))
    for section, was in zip(now.sections, then.sections, strict=True):
        assert (section.orientation, section.page_width) == (was.orientation, was.page_width)
    assert [p.style.name for p in now.paragraphs] == [p.style.name for p in then.paragraphs]
    drawings = [
        [etree.tostring(g) for g in d.element.body.iter(qn("a:graphic")) if "Dans" not in _words(g)]
        for d in (then, now)
    ]
    assert drawings[0] == drawings[1] and len(drawings[0]) == 2


def test_formatting_comes_back_on_the_translated_words(tmp_path):
    d = docx.Document()
    p = d.add_paragraph()
    p.add_run("Le chat")
    d.save(tmp_path / "source.docx")
    original = (tmp_path / "source.docx").read_bytes()
    text = "The bold cat\nsees x2 H2O\there"
    marks = (
        InlineMark(start=0, end=3, kind=MarkKind.LINK, href="javascript:alert(1)"),
        InlineMark(start=4, end=8, kind=MarkKind.BOLD),
        InlineMark(start=9, end=12, kind=MarkKind.ITALIC),
        InlineMark(start=9, end=12, kind=MarkKind.UNDERLINE),
        InlineMark(start=19, end=20, kind=MarkKind.SUPERSCRIPT),
        InlineMark(start=22, end=23, kind=MarkKind.SUBSCRIPT),
    )
    report = _with_text(_report_of(original, tmp_path), "Le chat", text, marks)
    data = translated_docx(report, original)
    [p] = docx.Document(io.BytesIO(data)).paragraphs
    assert p.text == text
    assert _runs(p._p) == [
        ("The", {}, None),
        (" ", {}, None),
        ("bold", {"b": None, "bCs": None}, None),
        (" ", {}, None),
        ("cat", {"i": None, "iCs": None, "u": "single"}, None),
        ("\nsees x", {}, None),
        ("2", {"vertAlign": "superscript"}, None),
        (" H", {}, None),
        ("2", {"vertAlign": "subscript"}, None),
        ("O\there", {}, None),
    ]
    assert _changed(original, data) == {"word/document.xml"}


def test_the_first_words_look_is_kept_without_their_formatting(tmp_path):
    d = docx.Document()
    add_character_style(d, "Fort", "Default Paragraph Font", bold=True)
    add_character_style(d, "Code", "Default Paragraph Font", bold=None)
    strong = d.add_paragraph()
    strong.add_run("Fort", style="Fort").font.name = "Arial"
    strong.add_run(" et normal")
    d.add_paragraph().add_run("code", style="Code")
    heading = d.add_heading(level=1)  # its style is bold
    heading.add_run("Titre ")
    heading.add_run("gras").bold = True
    light = d.add_heading(level=1)
    off = '<w:b w:val="0"/><w:i w:val="0"/><w:u w:val="none"/><w:vertAlign w:val="baseline"/>'
    add_inline(
        light,
        f'<w:r><w:rPr>{off}<w:lang w:val="fr-FR"/></w:rPr><w:t xml:space="preserve">Tout </w:t>'
        f"</w:r><w:r><w:rPr>{off}</w:rPr><w:t>léger</w:t></w:r>",
    )
    original = _bytes(d)
    data = translated_docx(_report_of(original, tmp_path), original)
    runs = [_runs(p._p) for p in docx.Document(io.BytesIO(data)).paragraphs]
    assert runs[0] == [("[en] Fort et normal", {"rFonts": None}, None)]
    assert runs[1] == [("[en] code", {"rStyle": "Code"}, None)]
    # the words without a mark take the heading's own bold, unless the original turned it off
    assert runs[2] == [("[en] Titre gras", {}, None)]
    unset = {"b": "0", "bCs": "0", "i": "0", "iCs": "0", "u": "none", "vertAlign": "baseline"}
    assert runs[3] == [("[en] Tout léger", {**unset, "lang": "en"}, None)]


def _link_rels(data: bytes, name: str) -> dict[str, str]:
    root = etree.fromstring(_parts(data)[name])
    return {r.get("Id"): r.get("Target") for r in root if r.get("TargetMode") == "External"}


def test_links_come_back_with_their_look_and_a_new_one_is_added(tmp_path):
    """Owner term 5: a changed and a new relationships file are both saved."""
    d = docx.Document()
    p = d.add_paragraph("Voir ")
    add_hyperlink(p, d.part, "ici", "https://example.org/ici")
    p._p[-1].set(qn("w:tooltip"), "Astuce")
    add_inline(p, "<w:r><w:t>!</w:t></w:r>")
    add_note_reference(d.add_paragraph("Une note"), 1)
    add_notes(d, {1: "La source"})
    original = _bytes(d)
    assert "word/_rels/footnotes.xml.rels" not in _parts(original)

    # the passage kept its link: the same relationship, and no relationships file changes
    kept = (InlineMark(start=4, end=8, kind=MarkKind.LINK, href="https://example.org/ici"),)
    report = _report_of(original, tmp_path)
    data = translated_docx(_with_text(report, "Voir ici!", "See here!", kept), original)
    assert _changed(original, data) == {"word/document.xml", "word/footnotes.xml"}
    [link] = docx.Document(io.BytesIO(data)).element.body.iter(qn("w:hyperlink"))
    assert (_words(link), link.get(qn("w:tooltip"))) == ("here", "Astuce")

    # other addresses: one in a part with relationships, one in a part with none
    new = (InlineMark(start=0, end=3, kind=MarkKind.LINK, href="https://example.org/a?b=1&c=2"),)
    report = _with_text(report, "Voir ici!", "See it", new)
    report = _with_text(report, "La source", "The source", new)
    data = translated_docx(report, original)
    assert _changed(original, data) == {
        "word/document.xml",
        "word/_rels/document.xml.rels",
        "word/footnotes.xml",
        "word/_rels/footnotes.xml.rels",
    }
    was = _parts(original)["word/_rels/document.xml.rels"]
    now = _parts(data)["word/_rels/document.xml.rels"]
    assert len(etree.fromstring(now)) == len(etree.fromstring(was)) + 1
    again = docx.Document(io.BytesIO(data))  # and python-docx reads them back
    [link] = again.element.body.iter(qn("w:hyperlink"))
    assert again.part.rels[link.get(qn("r:id"))].target_ref == "https://example.org/a?b=1&c=2"
    [(rid, target)] = _link_rels(data, "word/_rels/footnotes.xml.rels").items()
    assert target == "https://example.org/a?b=1&c=2"
    notes = etree.fromstring(_parts(data)["word/footnotes.xml"])
    assert [e.get(qn("r:id")) for e in notes.iter(qn("w:hyperlink"))] == [rid]
    path = tmp_path / "again.docx"
    path.write_bytes(data)
    note = registry.ingest_file(path).blocks[-1]
    assert note.text == "The source"
    assert [m.href for m in note.provenance.marks if m.href] == ["https://example.org/a?b=1&c=2"]


def test_a_links_own_style_is_kept_and_a_link_used_twice_is_added_once(tmp_path):
    d = docx.Document()
    add_character_style(d, "Hyperlink", "Default Paragraph Font", bold=None)
    p = d.add_paragraph("Voir ")
    add_hyperlink(p, d.part, "ici", "https://example.org/a")
    p._p.xpath("./w:hyperlink/w:r")[0].style = "Hyperlink"
    original = _bytes(d)
    marks = tuple(
        InlineMark(start=a, end=a + 1, kind=MarkKind.LINK, href=f"https://example.org/{href}")
        for a, href in ((0, "a"), (2, "new"), (4, "new"))
    )
    report = _with_text(_report_of(original, tmp_path), "Voir ici", "a b c", marks)
    data = translated_docx(report, original)
    [p] = docx.Document(io.BytesIO(data)).paragraphs
    styled, _, new, _, again = _runs(p._p)
    assert styled[1] == {"rStyle": "Hyperlink", "u": "single"}
    assert new[1] == {"u": "single"} and new[2] == again[2] != styled[2]
    links = _link_rels(data, "word/_rels/document.xml.rels")
    assert sorted(links.values()) == ["https://example.org/a", "https://example.org/new"]


def test_a_link_made_with_a_field_is_written_as_a_link(tmp_path):
    d = docx.Document()
    add_complex_field_link(d.add_paragraph("Voir "), ["la ", "page"], 'HYPERLINK "https://a.org"')
    p = d.add_paragraph()
    add_field_link(p, "Tout", 'HYPERLINK "https://b.org"')
    add_inline(p, '<w:proofErr w:type="spellStart"/>')
    original = _bytes(d)
    report = _report_of(original, tmp_path)
    assert not any(b.provenance.word_kept for b in report.blocks)
    link = (InlineMark(start=4, end=8, kind=MarkKind.LINK, href="https://a.org"),)
    report = _with_text(report, "Voir la page", "See page", link)
    document = docx.Document(io.BytesIO(translated_docx(report, original)))
    first, second = document.paragraphs
    [(_, _, none), (text, settings, rid)] = _runs(first._p)
    assert (none, text, settings) == (None, "page", {"u": "single"})
    assert document.part.rels[rid].target_ref == "https://a.org"
    assert [c.tag for c in second._p] == [qn("w:r")]  # no field, no spelling mark
    assert not list(document.element.body.iter(qn("w:fldChar"), qn("w:instrText")))


def test_what_a_paragraph_holds_besides_words_stays_in_it(tmp_path):
    """Nothing is copied or dropped: what stood before the first word stays before it, the rest
    follows the translation."""
    d = docx.Document()
    p = d.add_paragraph()
    add_inline(
        p,
        '<w:bookmarkStart w:id="1" w:name="a"/><w:commentRangeStart w:id="0"/>'
        '<w:r><w:tab/><w:t xml:space="preserve">Un </w:t><w:br w:type="page"/><w:t>mot</w:t></w:r>'
        '<w:commentRangeEnd w:id="0"/><w:r><w:commentReference w:id="0"/></w:r>'
        '<w:bookmarkEnd w:id="1"/>',
    )
    q = d.add_paragraph()
    add_inline(q, '<w:r><w:footnoteRef/><w:t xml:space="preserve"> Après la marque</w:t></w:r>')
    linked = d.add_paragraph("Avec ")
    add_hyperlink(linked, d.part, "lien", "https://example.org/x")
    add_inline(linked, '<w:bookmarkStart w:id="2" w:name="b"/><w:bookmarkEnd w:id="2"/>')
    linked._p[-3].extend([linked._p[-2], linked._p[-1]])  # a bookmark inside the link
    original = _bytes(d)
    data = translated_docx(_report_of(original, tmp_path), original)
    p, q, linked = docx.Document(io.BytesIO(data)).element.body.iter(qn("w:p"))
    names = ["bookmarkStart", "commentRangeStart", "r", "r", "commentRangeEnd", "r", "bookmarkEnd"]
    assert [etree.QName(c).localname for c in p] == names
    assert p[2].text == "\t[en] Un mot"
    assert [etree.QName(c).localname for c in p[3]] == ["br"]
    assert [r.text for r in q] == ["", " [en] Après la marque"]
    assert [etree.QName(c).localname for c in q[0]] == ["footnoteRef"]
    assert [etree.QName(c).localname for c in linked] == ["r", "bookmarkStart", "bookmarkEnd"]


_LOGO = '<w:r><w:drawing><wp:inline><wp:docPr id="1" name="Logo"/></wp:inline></w:drawing></w:r>'


@pytest.mark.parametrize(
    ("held", "name"), [(_LOGO, "drawing"), ('<w:r><w:br w:type="page"/></w:r>', "br")]
)
def test_what_stands_between_a_space_and_the_first_word_stays_before_it(tmp_path, held, name):
    """A letterhead's logo between two tabs, or a page break after a space: neither changes
    places with the words, and each tab stays on its side."""
    d = docx.Document()
    tab = "<w:r><w:tab/></w:r>"
    bookmark = '<w:bookmarkStart w:id="1" w:name="a"/>{}<w:bookmarkEnd w:id="1"/>'
    p = d.add_paragraph()
    add_inline(p, f"{tab}{held}{tab}{bookmark.format('<w:r><w:t>Société</w:t></w:r>')}")
    original = _bytes(d)
    data = translated_docx(_report_of(original, tmp_path), original)
    [p] = docx.Document(io.BytesIO(data)).element.body.iter(qn("w:p"))
    assert [etree.QName(c).localname for r in p.iter(qn("w:r")) for c in r] == [
        *("tab", name, "tab", "t")
    ]
    assert p.xpath("string(./w:bookmarkStart/following-sibling::w:r)") == "[en] Société"


def test_passages_on_lines_of_their_own_stay_on_them(tmp_path):
    """The line breaks between two passages of a paragraph are the original's, not theirs."""
    d = docx.Document()
    d.add_paragraph("Un.\nDeux. Trois.\n\nQuatre.")
    original = _bytes(d)
    report = _report_of(original, tmp_path)
    [whole] = report.segments
    segments = [
        whole.model_copy(
            update={"id": f"s{n}", "start": a, "end": b, "text": report.blocks[0].text[a:b]}
        )
        for n, (a, b) in enumerate(((0, 3), (4, 9), (10, 16), (18, 25)), start=1)
    ]
    report = report.model_copy(update={"segments": segments})
    words = ("One.", "Two.", "Three.", "Four.")
    apart = _merged(report, *((f"s{n}", f"s{n}", w) for n, w in enumerate(words, start=1)))
    [p] = docx.Document(io.BytesIO(translated_docx(apart, original))).paragraphs
    assert p.text == "One.\nTwo. Three.\n\nFour."
    merged = _merged(report, ("s1", "s2", "One, two."), ("s3", "s3", "Three."), ("s4", "s4", "4."))
    [p] = docx.Document(io.BytesIO(translated_docx(merged, original))).paragraphs
    assert p.text == "One, two. Three.\n\n4."


_FIELD = (
    '<w:r><w:fldChar w:fldCharType="begin"/></w:r><w:r><w:instrText>{}</w:instrText></w:r>'
    '<w:r><w:fldChar w:fldCharType="separate"/></w:r>{}<w:r><w:fldChar w:fldCharType="end"/></w:r>'
)
_SEVEN = "<w:r><w:t>7</w:t></w:r>"
_CHANGE = 'w:id="9" w:author="A" w:date="2026-01-01T00:00:00Z"'


@pytest.mark.parametrize(
    "xml",
    [
        f'<w:fldSimple w:instr=" PAGE ">{_SEVEN}</w:fldSimple>',
        _FIELD.format(" PAGE ", _SEVEN),
        _FIELD.format('HYPERLINK "https://a.org" \\l "ici"', _SEVEN),
        _FIELD.format('HYPERLINK "https://a.org"', "<w:r><w:object/></w:r>"),
        _FIELD.format('HYPERLINK "https://a.org"', _FIELD.format(" PAGE ", _SEVEN)),
        '<w:r><w:fldChar w:fldCharType="end"/></w:r>',
        f'<w:hyperlink w:anchor="ici">{_SEVEN}</w:hyperlink>',
        f"<w:hyperlink>{_SEVEN}</w:hyperlink>",
        f"<w:ins {_CHANGE}>{_SEVEN}</w:ins>",
        f"<w:del {_CHANGE}><w:r><w:delText>7</w:delText></w:r></w:del>",
        f"<w:moveFrom {_CHANGE}>{_SEVEN}</w:moveFrom>",
        f"<w:moveTo {_CHANGE}>{_SEVEN}</w:moveTo>",
        f"<w:r><w:rPr><w:rPrChange {_CHANGE}><w:rPr/></w:rPrChange></w:rPr><w:t>7</w:t></w:r>",
        f"<w:sdt><w:sdtPr/><w:sdtContent>{_SEVEN}</w:sdtContent></w:sdt>",
        f'<w:smartTag w:element="place">{_SEVEN}</w:smartTag>',
        f'<w:customXml w:element="place">{_SEVEN}</w:customXml>',
        "<m:oMath><m:r><m:t>x</m:t></m:r></m:oMath>",
        '<w:r><w:sym w:font="Wingdings" w:char="F04A"/></w:r>',
        "<w:r><w:t>\uf0fe</w:t></w:r>",  # a symbol font's character, and letters it draws as signs
        '<w:r><w:rPr><w:rFonts w:ascii="Wingdings" w:hAnsi="Wingdings"/></w:rPr><w:t>q</w:t></w:r>',
        '<w:r><w:ptab w:relativeTo="margin" w:alignment="right" w:leader="none"/></w:r>',
        f"<w:r><w:ruby><w:rt>{_SEVEN}</w:rt><w:rubyBase>{_SEVEN}</w:rubyBase></w:ruby></w:r>",
        "<w:r><w:rPr><w:vanish/></w:rPr><w:t>secret</w:t></w:r>",
        f'<mc:AlternateContent><mc:Choice Requires="wps">{_SEVEN}</mc:Choice>'
        f"<mc:Fallback>{_SEVEN}</mc:Fallback></mc:AlternateContent>",
    ],
)
def test_a_paragraph_that_cannot_be_written_back_keeps_its_original_words(tmp_path, xml):
    """AC2: it stays exactly as it was, ingest marks it, and the notice names it."""
    d = docx.Document()
    d.add_paragraph("Avant")
    add_inline(d.add_paragraph("Le mot "), xml)
    d.add_paragraph("Après")
    original = _bytes(d)
    report = _report_of(original, tmp_path)
    assert [b.provenance.word_kept for b in report.blocks] == [False, True, False]
    data = translated_docx(report, original)
    before, after = (list(docx.Document(io.BytesIO(x)).element.body) for x in (original, data))
    assert etree.tostring(after[1]) == etree.tostring(before[1])
    assert [_words(after[n]) for n in (0, 2)] == ["[en] Avant", "[en] Après"]
    [notice] = kept_notices("docx", report.blocks, report.segments, report.spans)
    assert notice.evidence == {"blocks": ["b2"]}
    assert f'"{report.blocks[1].text}"' in notice.explanation


def test_a_link_to_a_file_keeps_its_paragraph_and_a_picture_alone_does_not(tmp_path):
    d = docx.Document()
    add_hyperlink(d.add_paragraph("Voir "), d.part, "le dossier", "../dossier.docx")
    pictured = d.add_paragraph("Une image")
    add_inline(pictured, '<w:hyperlink w:anchor="ici"><w:r><w:object/></w:r></w:hyperlink>')
    add_equation(d.add_paragraph())  # no words: nothing to keep, nothing to name
    original = _bytes(d)
    report = _report_of(original, tmp_path)
    assert [b.provenance.word_kept for b in report.blocks] == [True, False]
    document = docx.Document(io.BytesIO(translated_docx(report, original)))
    pictured = document.paragraphs[1]._p
    assert _words(pictured) == "[en] Une image"
    assert [etree.QName(c).localname for c in pictured] == ["r", "hyperlink"]


def test_a_table_of_contents_and_a_bound_control_keep_their_words(tmp_path):
    """A field over several paragraphs keeps those in its middle too, and so does a content
    control Word fills in from the file's data; a plain one around paragraphs is written."""
    d = docx.Document()
    begin = '<w:r><w:fldChar w:fldCharType="{}"/></w:r>'
    entry = "<w:p>{}<w:r><w:t>{}</w:t></w:r>{}</w:p>"
    toc = "<w:r><w:instrText> TOC </w:instrText></w:r>"
    add_body(
        d,
        entry.format(begin.format("begin") + toc + begin.format("separate"), "Un", "")
        + entry.format("", "Deux", "")
        + entry.format("", "Trois", begin.format("end"))
        + entry.format("", "Quatre", "")
        + '<w:sdt><w:sdtPr><w:dataBinding w:xpath="/a" w:storeItemID="{1}"/></w:sdtPr>'
        f"<w:sdtContent>{entry.format('', 'Lié', '')}</w:sdtContent></w:sdt>"
        f"<w:sdt><w:sdtPr/><w:sdtContent>{entry.format('', 'Libre', '')}</w:sdtContent></w:sdt>",
    )
    original = _bytes(d)
    data = translated_docx(_report_of(original, tmp_path), original)
    texts = [t for t, _ in _read(data, tmp_path)]
    assert texts == ["Un", "Deux", "Trois", "[en] Quatre", "Lié", "[en] Libre"]


def _chain(tmp_path) -> tuple[bytes, Report]:
    """Four paragraphs, the third with a page number; one passage over the first two, one over
    the second and the third, and one in the fourth."""
    d = docx.Document()
    d.add_paragraph("Un.")
    d.add_paragraph("Deux. Et deux.")
    add_field_link(d.add_paragraph("Trois "), "7", " PAGE ")
    d.add_paragraph("Quatre.")
    original = _bytes(d)
    report = _report_of(original, tmp_path)
    one, two, three, four = report.segments
    halves = [
        two.model_copy(update={"id": "s2a", "end": 5, "text": "Deux."}),
        two.model_copy(update={"id": "s2b", "start": 6, "text": "Et deux."}),
    ]
    report = report.model_copy(update={"segments": [one, *halves, three, four]})
    return original, _merged(
        report, ("s1", "s2a", "One and two."), ("s2b", "s3", "Two, three."), ("s4", "s4", "Four.")
    )


def test_a_chain_of_merged_passages_keeps_every_paragraph_in_it(tmp_path):
    """Owner term 3: the third paragraph can't be written, the second shares a passage with it
    and the first with the second, so all three keep their words, none lost or said twice."""
    original, report = _chain(tmp_path)
    assert [b.provenance.word_kept for b in report.blocks] == [False, False, True, False]
    assert kept_blocks(report.blocks, report.segments, report.spans) == {"b1", "b2", "b3"}
    data = translated_docx(report, original)
    assert [t for t, _ in _read(data, tmp_path)] == ["Un.", "Deux. Et deux.", "Trois 7", "Four."]
    [notice] = kept_notices("docx", report.blocks, report.segments, report.spans)
    assert notice.evidence == {"blocks": ["b1", "b2", "b3"]}


def test_a_file_uploaded_before_paragraphs_were_marked_downloads_the_same(tmp_path):
    """CGL-240: its stored blocks have no `word_kept`, so there is no notice, but the download
    finds the same paragraphs itself, the chain included."""
    original, report = _chain(tmp_path)
    blocks = [
        b.model_copy(update={"provenance": b.provenance.model_copy(update={"word_kept": False})})
        for b in report.blocks
    ]
    older = report.model_copy(update={"blocks": blocks})
    assert kept_notices("docx", older.blocks, older.segments, older.spans) == []
    assert _parts(translated_docx(older, original)) == _parts(translated_docx(report, original))


def test_the_notice_names_ten_paragraphs_and_counts_the_rest(tmp_path):
    """Owner term 4: it says that it is about this download only."""
    d = docx.Document()
    for n in range(12):
        add_field_link(d.add_paragraph(f"Article {n} " + "long " * 20), "7", " PAGE ")
    add_field_link(d.sections[0].footer.paragraphs[0], "1", " PAGE ")
    report = _report_of(_bytes(d), tmp_path)
    [notice] = kept_notices("docx", report.blocks, report.segments, report.spans)
    assert notice.code is FlagCode.KEPT_IN_WORD_FILE
    assert notice.explanation.startswith(
        "In the Same file (Word) download, 13 paragraphs keep their original words: "
        '"Article 0 long long long long long long long long long long…"; "Article 1 '
    )
    assert '"Article 9 ' in notice.explanation and '"Article 10 ' not in notice.explanation
    assert "; and 3 more. " in notice.explanation
    assert notice.explanation.endswith("The other downloads have their translation.")
    [footer] = kept_notices("docx", report.blocks[-1:], report.segments[-1:], report.spans[-1:])
    assert footer.explanation.startswith(
        'In the Same file (Word) download, 1 paragraph keeps its original words: "1" (footer). '
    )
    assert footer.explanation.endswith("The other downloads have its translation.")
    assert kept_notices("html", report.blocks, report.segments, report.spans) == []
    whole = report.model_copy(update={"notices": [footer]})
    side = docx.Document(io.BytesIO(bilingual_docx(whole)))
    assert side.paragraphs[1].text == footer.explanation


def test_a_picture_block_is_no_part_of_a_chain():
    def block(n: int, **extra: bool) -> Block:
        provenance = Provenance(source_path="a.docx", index=n, **extra)
        return Block(id=f"b{n}", kind=BlockKind.PARAGRAPH, text="x", provenance=provenance)

    blocks = [block(1, word_kept=True), block(2, from_picture=True), block(3)]
    report = translated_report(blocks, b"", fmt="docx")
    spans = [make_span("p1", "s1", "s2", "a"), make_span("p2", "s2", "s3", "b")]
    assert kept_blocks(blocks, report.segments, spans) == {"b1"}


def _headers(d, colours) -> None:
    """A section for each colour, each with its own header: the same words, another logo."""
    for n, colour in enumerate(colours):
        section = d.sections[0] if n == 0 else d.add_section()
        section.header.is_linked_to_previous = False
        header = section.header.paragraphs[0]
        header.text = "Société"
        header.add_run().add_picture(io.BytesIO(solid(colour, (200, 280))))
        d.add_paragraph(f"Partie {n + 1}")


def _reads_pictures():
    return build_config(
        models={**BASE_CONFIG["models"], "vision": {"backend": "fake", "context_window": 32768}},
        roles={**BASE_CONFIG["roles"], "ocr": {"model": "vision"}},
    )


async def test_a_file_whose_pictures_were_read_downloads_with_them_as_they_were(
    tmp_path, fake_backend
):
    """CGL-241: a picture's text is a block with no paragraph; the picture keeps its bytes, and
    two headers told apart only by their logos are both written."""
    d = docx.Document()
    _headers(d, (RED, BLUE))
    add_field_link(d.add_paragraph("Page "), "7", " PAGE ")
    path = tmp_path / "source.docx"
    d.save(path)
    original = path.read_bytes()
    report = await _translate(path, _reads_pictures(), fake_backend)
    pictures = {b.id for b in report.blocks if b.provenance.from_picture}
    assert PAGE_TEXTS[RED] in [b.text for b in report.blocks if b.id in pictures]
    # a picture's text is a passage of its own: none crosses it
    order = [s.id for s in report.segments]
    block_of = {s.id: s.block_id for s in report.segments}
    for span in report.spans:
        covered = {block_of[i] for i in order[order.index(span.start) : order.index(span.end) + 1]}
        assert len(covered) == 1 or not covered & pictures
    data = translated_docx(report, original)
    headers = [n for n in _parts(original) if n.startswith("word/header")]
    assert len(headers) == 2
    assert _changed(original, data) == {"word/document.xml", *headers}
    sections = docx.Document(io.BytesIO(data)).sections
    assert [s.header.paragraphs[0].text for s in sections] == ["[en] Société", "[en] Société"]
    texts = [t for t, _ in _read(data, tmp_path)]
    assert texts == ["[en] Société", "[en] Partie 1", "[en] Partie 2", "Page 7"]


async def test_pictures_in_groups_canvases_and_shape_fills_stay_as_they_were(
    tmp_path, fake_backend
):
    """CGL-259: such pictures are read too. The drawing is left alone but for its description
    and the words of its text boxes, whose copy for older readers keeps the original's."""

    def drawings(descr: str, words: str) -> list[str]:
        box = f"<w:p><w:r><w:t>{words}</w:t></w:r></w:p>"
        members = member_picture_xml(red) + member_group_xml(member_picture_xml(blue))
        group = member_group_xml(members + member_shape_xml(green, box=box), tag="wgp")
        canvas = f"<wpc:wpc><wpc:bg/><wpc:whole/>{member_picture_xml(blue)}</wpc:wpc>"
        return [
            drawing_xml(group, descr=descr, old=red),
            drawing_xml(canvas),
            drawing_xml(member_shape_xml(green)),
        ]

    d = docx.Document()
    p = d.add_paragraph("Avant")
    red, blue, green = (
        d.part.get_or_add_image(io.BytesIO(solid(c)))[0] for c in (RED, BLUE, GREEN)
    )
    for xml in drawings("Deux affiches", "Encadré"):
        add_run_xml(p, xml)
    d.add_paragraph("Après")
    path = tmp_path / "source.docx"
    d.save(path)
    original = path.read_bytes()
    report = await _translate(path, _reads_pictures(), fake_backend)
    assert sum(b.provenance.from_picture for b in report.blocks) == 5  # one by one
    assert not [n for n in report.notices if n.code is FlagCode.KEPT_IN_WORD_FILE]

    data = translated_docx(report, original)
    assert _changed(original, data) == {"word/document.xml"}
    assert [t for t, _ in _read(data, tmp_path)] == [
        "[en] Avant",
        "[en] Deux affiches",
        "[en] Encadré",
        "[en] Après",
    ]
    expected = docx.Document().add_paragraph()
    for xml in drawings("[en] Deux affiches", "[en] Encadré"):
        add_run_xml(expected, xml)
    written = docx.Document(io.BytesIO(data)).paragraphs[0]
    assert _drawings(written._p) == _drawings(expected._p)


def test_a_header_that_sections_repeat_is_written_in_each(tmp_path):
    """It is read once; every copy takes the translation, the same part used twice only once."""
    d = docx.Document()
    _headers(d, (RED, BLUE, GREEN))
    add_picture(d.sections[0].footer.paragraphs[0], "Un logo")
    d.sections[1].footer.is_linked_to_previous = False
    add_picture(d.sections[1].footer.paragraphs[0], "Un logo")
    # the third section uses the first one's header part
    refs = [s._sectPr.find(qn("w:headerReference")) for s in d.sections]
    refs[2].set(qn("r:id"), refs[0].get(qn("r:id")))
    original = _bytes(d)
    path = tmp_path / "source.docx"
    path.write_bytes(original)
    assert len(read_with_pictures(path)[0].blocks) == 6  # told apart by their logos
    report = _report_of(original, tmp_path)
    assert [b.text for b in report.blocks] == ["Société", "Partie 1", "Partie 2", "Partie 3"] + [
        "Un logo"
    ]
    sections = docx.Document(io.BytesIO(translated_docx(report, original))).sections
    assert [s.header.paragraphs[0].text for s in sections] == ["[en] Société"] * 3
    for section in list(sections)[:2]:
        [doc_pr] = section.footer._element.iter(qn("wp:docPr"))
        assert doc_pr.get("descr") == "[en] Un logo"


def test_a_header_with_a_field_in_one_copy_keeps_both(tmp_path):
    d = docx.Document()
    d.sections[0].header.paragraphs[0].text = "Page 7"
    d.add_paragraph("Texte")
    second = d.add_section()
    second.header.is_linked_to_previous = False
    second.header.paragraphs[0].text = "Page "
    add_field_link(second.header.paragraphs[0], "7", " PAGE ")
    original = _bytes(d)
    report = _report_of(original, tmp_path)
    assert [(b.text, b.provenance.word_kept) for b in report.blocks] == [
        ("Page 7", True),
        ("Texte", False),
    ]
    assert _changed(original, translated_docx(report, original)) == {"word/document.xml"}


def _cell(*paragraphs: str) -> bytes:
    d = docx.Document()
    cell = d.add_table(rows=1, cols=1).cell(0, 0)
    cell.text = paragraphs[0]
    for text in paragraphs[1:]:
        cell.add_paragraph(text)
    return _bytes(d)


def _cell_texts(data: bytes) -> list[str]:
    [table] = docx.Document(io.BytesIO(data)).tables
    return [p.text for p in table.cell(0, 0).paragraphs]


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("One\n\nTwo\nlines", ["", "One", "", "Two\nlines"]),  # as many lines as the original
        ("One Two", ["", "One Two", "", ""]),  # fewer: all in the first with words
        ("One\nTwo\n\nThree\nFour", ["", "One\nTwo\n\nThree\nFour", "", ""]),
    ],
)
def test_a_cells_lines_go_back_to_its_paragraphs(tmp_path, text, expected):
    original = _cell("", "Un", "", "Deux\nlignes")
    report = _with_text(_report_of(original, tmp_path), "Un\n\nDeux\nlignes", text)
    assert _cell_texts(translated_docx(report, original)) == expected


def test_a_cells_passages_go_back_to_the_paragraphs_they_started_in(tmp_path):
    """The passages of a block are joined with a space elsewhere; here each stays in the
    paragraph its sentence is in, formatting and all."""
    original = _cell("Un.", "Deux. Trois.")
    report = _report_of(original, tmp_path)
    [cell] = report.blocks
    [whole] = report.segments
    assert cell.text == "Un.\nDeux. Trois."
    parts = {"s1": (0, 3), "s2": (4, 9), "s3": (10, 16)}
    segments = [
        whole.model_copy(update={"id": i, "start": a, "end": b, "text": cell.text[a:b]})
        for i, (a, b) in parts.items()
    ]
    report = report.model_copy(update={"segments": segments})
    apart = _merged(report, ("s1", "s1", "One."), ("s2", "s2", "Two."), ("s3", "s3", "Three."))
    assert _cell_texts(translated_docx(apart, original)) == ["One.", "Two. Three."]
    joined = _merged(report, ("s1", "s2", "One,\ntwo."), ("s3", "s3", "Three."))
    assert _cell_texts(translated_docx(joined, original)) == ["One,", "two. Three."]


def test_one_unsafe_paragraph_keeps_its_whole_cell(tmp_path):
    d = docx.Document()
    cell = d.add_table(rows=1, cols=2).cell(0, 0)
    cell.text = "Un"
    add_tracked_insertion(cell.add_paragraph("Deux"), " ajouté")
    d.tables[0].cell(0, 1).text = "Trois"
    original = _bytes(d)
    data = translated_docx(_report_of(original, tmp_path), original)
    assert [t for t, _ in _read(data, tmp_path)] == ["Un\nDeux ajouté", "[en] Trois"]


def test_a_paragraph_translated_with_the_one_before_is_left_empty(tmp_path):
    d = docx.Document()
    d.add_paragraph("Le chat")
    d.add_paragraph("dort.", style="List Bullet")
    d.add_paragraph("Fin.")
    original = _bytes(d)
    report = _merged(
        _report_of(original, tmp_path), ("s1", "s2", "The cat sleeps."), ("s3", "s3", "End.")
    )
    paragraphs = docx.Document(io.BytesIO(translated_docx(report, original))).paragraphs
    assert [p.text for p in paragraphs] == ["The cat sleeps.", "", "End."]
    assert paragraphs[1].style.name == "List Bullet"


def test_a_right_to_left_translation_marks_its_runs(tmp_path):
    """AC3: every run written, as the clean Word download does; a kept paragraph is left."""
    d = docx.Document()
    p = d.add_paragraph()
    p.add_run("Le chat")
    add_inline(p, '<w:r><w:rPr><w:lang w:val="fr-FR"/></w:rPr><w:t>.</w:t></w:r>')
    p._p.remove(p._p[0])
    add_field_link(d.add_paragraph("Page "), "7", " PAGE ")
    original = _bytes(d)
    bold = (InlineMark(start=0, end=3, kind=MarkKind.BOLD),)
    report = _with_text(_report_of(original, tmp_path, "ar"), ".", "قطة هنا", bold)
    first, kept = docx.Document(io.BytesIO(translated_docx(report, original))).paragraphs
    assert _runs(first._p) == [
        ("قطة", {"b": None, "bCs": None, "rtl": None, "lang": "ar"}, None),
        (" هنا", {"rtl": None, "lang": "ar"}, None),
    ]
    assert first._p.xpath(".//w:lang/@w:bidi") == ["ar", "ar"]
    assert not kept._p.xpath(".//w:rtl")


def test_a_right_to_left_translation_keeps_the_size_of_the_words(tmp_path):
    """Word takes the size of right-to-left text from a setting of its own (w:szCs)."""
    d = docx.Document()
    d.add_paragraph().add_run("Grand").font.size = Pt(16)
    add_inline(
        d.add_paragraph(),
        '<w:r><w:rPr><w:sz w:val="32"/><w:szCs w:val="30"/></w:rPr><w:t>Moyen</w:t></w:r>',
    )
    original = _bytes(d)
    sizes = {}
    for lang in ("ar", "en"):
        data = translated_docx(_report_of(original, tmp_path, lang), original)
        body = docx.Document(io.BytesIO(data)).element.body
        sizes[lang] = [_runs(p)[0][1].get("szCs") for p in body.iter(qn("w:p"))]
    assert sizes == {"ar": ["32", "30"], "en": [None, "30"]}


def test_a_translation_out_of_a_right_to_left_language_is_not_marked(tmp_path):
    d = docx.Document()
    d.add_paragraph().add_run("قطة").font.rtl = True
    original = _bytes(d)
    [p] = docx.Document(
        io.BytesIO(translated_docx(_report_of(original, tmp_path), original))
    ).paragraphs
    assert _runs(p._p) == [("[en] قطة", {}, None)]


def _without_alt(report: Report) -> Report:
    blocks = [b for b in report.blocks if b.kind is not BlockKind.ALT_TEXT]
    ids = {b.id for b in blocks}
    segments = [s for s in report.segments if s.block_id in ids]
    known = {s.id for s in segments}
    spans = [s for s in report.spans if s.start in known]
    return report.model_copy(update={"blocks": blocks, "segments": segments, "spans": spans})


def test_alt_text_is_translated_in_place_or_keeps_its_words(tmp_path):
    d = docx.Document()
    add_picture(d.add_paragraph("Texte"), "Un chat", title="Le chat")
    original = _bytes(d)
    report = _report_of(original, tmp_path)

    def alt(r: Report) -> list[str | None]:
        document = docx.Document(io.BytesIO(translated_docx(r, original)))
        [doc_pr] = document.element.body.iter(qn("wp:docPr"))
        assert document.paragraphs[0].text == "[en] Texte"
        return [doc_pr.get("title"), doc_pr.get("descr")]

    assert alt(report) == ["[en] Le chat", "[en] Un chat"]
    assert alt(_with_text(report, "Un chat", " ")) == ["[en] Le chat", "Un chat"]
    partly = halved(report, "Un chat", "Un")  # not cut short (CGL-273)
    assert alt(partly) == ["[en] Le chat", "Un chat"]
    [notice] = kept_notices("docx", partly.blocks, partly.segments, partly.spans)
    assert '"Un chat"' in notice.explanation
    # a run from before alt text was read (CGL-197)
    assert alt(_without_alt(report)) == ["Le chat", "Un chat"]


def test_only_the_file_that_was_translated_can_be_written_back(tmp_path):
    """AC4, and a file that no longer reads as it did."""
    original = _rich()
    report = _report_of(original, tmp_path)
    with pytest.raises(ExportError, match="source.docx is not the file that was translated"):
        translated_docx(report, original + b" ")
    document = report.document.model_copy(update={"format": "odt"})
    with pytest.raises(ExportError, match="only a translation of a Word file"):
        translated_docx(report.model_copy(update={"document": document}), original)
    changed = report.blocks[0].model_copy(update={"text": "Autre chose"})
    other = report.model_copy(update={"blocks": [changed, *report.blocks[1:]]})
    with pytest.raises(ExportError, match="does not match the text that was translated"):
        translated_docx(other, original)


def test_a_file_that_cannot_be_read_back_says_so(tmp_path, monkeypatch):
    original = _rich()
    report = _report_of(original, tmp_path)
    for data, message in (
        (OLE_HEADER, "password"),
        (_bytes_without_document(original), "not a readable DOCX file"),
    ):
        broken = translated_report(report.blocks, data, fmt="docx")
        with pytest.raises(ExportError, match=message):
            translated_docx(broken, data)

    def damaged(*_):
        raise KeyError("rId1")

    monkeypatch.setattr(docx_file._Writer, "block", damaged)
    with pytest.raises(ExportError, match="as a Word file: part of it is damaged"):
        translated_docx(report, original)


def _bytes_without_document(data: bytes) -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as z:
        for name, content in _parts(data).items():
            if name != "word/document.xml":
                z.writestr(name, content)
    return out.getvalue()


async def test_the_command_line_report_names_the_kept_paragraphs(
    tmp_path, make_config, fake_backend
):
    """Owner term 2: a run without the queue says so in its report, and its file downloads."""
    d = docx.Document()
    d.add_paragraph("Le chat dort.")
    add_field_link(d.add_paragraph("Voir la page "), "7", " PAGE ")
    path = tmp_path / "source.docx"
    d.save(path)
    report = await _translate(path, make_config(), fake_backend)
    [notice] = [n for n in report.notices if n.code is FlagCode.KEPT_IN_WORD_FILE]
    assert notice.explanation.startswith("In the Same file (Word) download, 1 paragraph keeps")
    assert '"Voir la page 7"' in notice.explanation
    data = translated_docx(report, path.read_bytes())
    assert [t for t, _ in _read(data, tmp_path)] == [report.spans[0].text, "Voir la page 7"]


def _apart(report: Report, *words: str) -> Report:
    """The report of a one-paragraph file with a passage for each of its sentences."""
    [block] = report.blocks
    [whole] = report.segments
    segments, at = [], 0
    for n, sentence in enumerate(block.text.replace("\n", " ").split(". "), start=1):
        end = min(at + len(sentence) + 1, len(block.text))
        text = block.text[at:end]
        segments.append(
            whole.model_copy(update={"id": f"s{n}", "start": at, "end": end, "text": text})
        )
        at = end + 1
    report = report.model_copy(update={"segments": segments})
    pairs = zip(segments, words, strict=True)
    return _merged(report, *((s.id, s.id, w) for s, w in pairs))


def _shape_of(p) -> list[str]:
    """What a paragraph's runs hold, in order: the words, or the name of what is no word."""
    out = []
    for child in (c for r in p.iter(qn("w:r")) for c in r if c.tag != qn("w:rPr")):
        name = etree.QName(child).localname
        out.append(child.text if name == "t" else name)
    return out


_NOTE = '<w:r><w:footnoteReference w:id="1"/></w:r>'
_PAGE = '<w:r><w:br w:type="page"/></w:r>'
_T = '<w:r><w:t xml:space="preserve">{}</w:t></w:r>'


@pytest.mark.parametrize(
    ("xml", "expected"),
    [
        # a note's mark after a sentence stays there, the space after it too
        (
            _T.format("Un.") + _NOTE + _T.format(" Deux.") + _NOTE,
            ["One.", "footnoteReference", " Two.", "footnoteReference"],
        ),
        # one in the middle of a sentence goes after it
        (
            _T.format("Un") + _NOTE + _T.format(" . Deux."),
            ["One.", "footnoteReference", " Two."],
        ),
        # what stands right before a sentence stays before it, and the space before that
        (
            _T.format("Un. ") + _PAGE + _T.format("Deux."),
            ["One. ", "br", "Two."],
        ),
        # in the run of the second sentence's words
        (
            _T.format("Un. ") + '<w:r><w:br w:type="page"/><w:t>Deux.</w:t></w:r>',
            ["One. ", "br", "Two."],
        ),
        # a mark before the first sentence, one between and a picture after the last
        (
            _NOTE + _T.format(" Un.") + _NOTE + _T.format(" Deux. ") + _LOGO,
            [
                *("footnoteReference", " One.", "footnoteReference", " Two. ", "drawing"),
            ],
        ),
        # a tab or a line break is part of the words, not something between them
        (
            _T.format("Un.") + "<w:r><w:tab/></w:r>" + _T.format("Deux."),
            ["One. Two."],
        ),
    ],
)
def test_what_stands_between_two_passages_stays_between_them(tmp_path, xml, expected):
    """CGL-267: at the sentence boundary it was at, or the next one."""
    d = docx.Document()
    p = d.add_paragraph()
    add_inline(p, xml)
    add_notes(d, {1: "La note"})
    original = _bytes(d)
    report = _report_of(original, tmp_path)
    text = report.blocks[0].text
    split = text.index("Deux")
    [first, *rest] = report.segments
    segments = [
        first.model_copy(update={"id": "s1", "end": split - 1, "text": text[: split - 1]}),
        first.model_copy(update={"id": "s1b", "start": split, "text": text[split:]}),
        *rest,
    ]
    report = report.model_copy(update={"segments": segments})
    tail = [(s.id, s.id, "The note") for s in rest]
    report = _merged(report, ("s1", "s1", "One."), ("s1b", "s1b", "Two."), *tail)
    data = translated_docx(report, original)
    [p] = docx.Document(io.BytesIO(data)).paragraphs
    assert _shape_of(p._p) == expected


def test_a_mark_inside_a_link_over_two_passages_stays_in_the_paragraph(tmp_path):
    """The link is one place for both passages: their order is kept, and nothing is lost."""
    d = docx.Document()
    p = d.add_paragraph()
    add_hyperlink(p, d.part, "Un.", "https://example.org/x")
    add_inline(p, _NOTE + _T.format(" Deux.") + _T.format(" Trois."))
    p._p[0].extend([p._p[1], p._p[2]])
    original = _bytes(d)
    data = translated_docx(
        _apart(_report_of(original, tmp_path), "One.", "Two.", "Three."), original
    )
    [p] = docx.Document(io.BytesIO(data)).element.body.iter(qn("w:p"))
    assert _shape_of(p) == ["One.", "footnoteReference", " Two. Three."]


def test_a_page_break_stays_before_a_paragraph_s_first_passage(tmp_path):
    """CGL-267: when the sentence before it was translated with the paragraph above."""
    d = docx.Document()
    d.add_paragraph("Un.")
    add_inline(d.add_paragraph(), _T.format("Deux.") + _PAGE + _T.format("Trois."))
    original = _bytes(d)
    report = _report_of(original, tmp_path)
    one, two = report.segments
    segments = [
        one,
        two.model_copy(update={"end": 5, "text": "Deux."}),
        two.model_copy(update={"id": "s3", "start": 5, "text": "Trois."}),
    ]
    report = report.model_copy(update={"segments": segments})
    report = _merged(report, (one.id, two.id, "One two."), ("s3", "s3", "Three."))
    paragraphs = docx.Document(io.BytesIO(translated_docx(report, original))).paragraphs
    assert [_shape_of(p._p) for p in paragraphs] == [["One two."], ["br", "Three."]]


def test_a_paragraph_without_a_translation_keeps_its_words(tmp_path):
    """CGL-267: it isn't left empty, nor is one that shares a passage with it, and the notice
    names it; a picture's description without one keeps its words and isn't named."""
    d = docx.Document()
    d.add_paragraph("Un.")
    pictured = d.add_paragraph("Deux.")
    pictured.add_run().add_picture(io.BytesIO(solid(GREEN)))
    pictured._p.xpath(".//wp:docPr")[0].set("descr", "Un carré vert")
    d.add_table(rows=1, cols=1).cell(0, 0).text = "Trois."
    original = _bytes(d)
    report = _report_of(original, tmp_path)
    blank = _with_text(_with_text(report, "Deux.", ""), "Un carré vert", " ")
    data = translated_docx(blank, original)
    assert [t for t, _ in _read(data, tmp_path)] == [
        *("[en] Un.", "Deux.", "Un carré vert", "[en] Trois.")
    ]
    [notice] = kept_notices("docx", blank.blocks, blank.segments, blank.spans)
    assert notice.explanation == (
        'In the Same file (Word) download, 1 paragraph keeps its original words: "Deux.". It has '
        "a part that was not translated. The other downloads have what was translated."
    )
    blank = _with_text(_with_text(report, "Deux.", ""), "Trois.", "")
    [notice] = kept_notices("docx", blank.blocks, blank.segments, blank.spans)
    assert notice.explanation == (
        "In the Same file (Word) download, 2 paragraphs and table cells keep their original "
        'words: "Deux."; "Trois." (table 1 row 1 col 1). Each holds something a translation '
        "can't be written around, such as a page number, a cross-reference or a tracked change, "
        "has a part that was not translated, or shares a sentence with one like that. The other "
        "downloads have what was translated."
    )
    only = _with_text(report, "Un carré vert", "")
    assert kept_notices("docx", only.blocks, only.segments, only.spans) == []


def test_the_notice_calls_a_table_cell_a_table_cell(tmp_path):
    d = docx.Document()
    table = d.add_table(rows=1, cols=2)
    for n, cell in enumerate(table.rows[0].cells):
        add_field_link(cell.paragraphs[0], str(n), " PAGE ")
    report = _report_of(_bytes(d), tmp_path)
    [both] = kept_notices("docx", report.blocks, report.segments, report.spans)
    assert "2 table cells keep their original words: " in both.explanation
    assert "Each holds something" in both.explanation
    assert "or shares a sentence with one that does." in both.explanation
    [one] = kept_notices("docx", report.blocks[:1], report.segments[:1], report.spans[:1])
    assert one.explanation == (
        'In the Same file (Word) download, 1 table cell keeps its original words: "0" (table 1 '
        "row 1 col 1). It holds something a translation can't be written around, such as a page "
        "number, a cross-reference or a tracked change. The other downloads have its translation."
    )


def _bidi(p) -> list[str | None]:
    return [b.get(qn("w:val")) for b in p.iter(qn("w:bidi"))]


def test_a_paragraph_set_right_to_left_is_set_left_to_right(tmp_path):
    """CGL-267: by itself, by its style, or by the file's defaults; one that is not stays as it
    was. For another right-to-left language every one is right to left (CGL-274)."""
    d = docx.Document()
    bidi, off = "<w:bidi/>", '<w:bidi w:val="0"/>'
    style = d.styles.add_style("Droite", WD_STYLE_TYPE.PARAGRAPH)
    style.element.get_or_add_pPr().append(OxmlElement("w:bidi"))
    d.styles.add_style("Sous", WD_STYLE_TYPE.PARAGRAPH).base_style = style
    paragraph = "<w:p><w:pPr>{}</w:pPr><w:r><w:t>قطة</w:t></w:r></w:p>"
    styled = '<w:pStyle w:val="Sous"/>'
    settings = (bidi + '<w:jc w:val="left"/>', styled + '<w:jc w:val="right"/>', styled + off, "")
    add_body(d, "".join(map(paragraph.format, settings)))
    original = _bytes(d)
    found = {}
    for lang in ("en", "he"):
        data = translated_docx(_report_of(original, tmp_path, lang), original)
        body = docx.Document(io.BytesIO(data)).element.body
        found[lang] = [_bidi(p) for p in body.iter(qn("w:p"))]
        settings = [[etree.QName(c).localname for c in p.pPr] for p in body.iter(qn("w:p"))]
        if lang == "en":  # in the order Word needs
            assert settings == [["jc"], ["pStyle", "bidi", "jc"], ["pStyle", "bidi"], []]
    assert found == {"en": [[], ["0"], ["0"], []], "he": [[None], [], [], [None]]}

    defaults = d.styles.element.find(qn("w:docDefaults")).find(qn("w:pPrDefault"))
    if defaults.find(qn("w:pPr")) is None:
        defaults.append(OxmlElement("w:pPr"))
    defaults.find(qn("w:pPr")).append(OxmlElement("w:bidi"))
    original = _bytes(d)
    data = translated_docx(_report_of(original, tmp_path), original)
    last = docx.Document(io.BytesIO(data)).paragraphs[-1]
    assert _bidi(last._p) == ["0"]


def test_a_right_to_left_translation_sets_its_paragraphs(tmp_path):
    """CGL-274: in the body, a table and a header. Alignment and indents stay as they were: Word
    counts them from the side a line starts on, so left (or none) is now the right-hand side. A
    paragraph that keeps its words keeps its direction."""
    d = docx.Document()
    settings = ("", '<w:jc w:val="left"/>', '<w:spacing w:after="0"/><w:jc w:val="right"/>')
    paragraph = "<w:p><w:pPr>{}</w:pPr><w:r><w:t>Le chat</w:t></w:r></w:p>"
    add_body(d, "".join(map(paragraph.format, settings)))
    d.add_table(rows=1, cols=1).cell(0, 0).text = "Total"
    d.sections[0].header.paragraphs[0].text = "En-tête"
    add_field_link(d.add_paragraph("Page "), "7", " PAGE ")
    original = _bytes(d)
    report = _report_of(original, tmp_path, "ar")
    out = docx.Document(io.BytesIO(translated_docx(report, original)))
    *written, kept = out.paragraphs
    assert [[etree.QName(c).localname for c in p._p.pPr] for p in written] == [
        ["bidi"],
        ["bidi", "jc"],
        ["bidi", "spacing", "jc"],
    ]
    assert [p._p.pPr.jc_val for p in written] == [
        None,
        WD_ALIGN_PARAGRAPH.LEFT,
        WD_ALIGN_PARAGRAPH.RIGHT,
    ]
    cell = out.tables[0].cell(0, 0).paragraphs[0]
    for p in (*written, cell, out.sections[0].header.paragraphs[0]):
        assert _bidi(p._p) == [None]
    assert _bidi(kept._p) == []


def test_a_link_made_with_a_field_keeps_its_tooltip_and_frame(tmp_path):
    d = docx.Document()
    address = 'HYPERLINK "https://example.org/{}"'
    switches = r' \o "Une \"astuce\"" \t "_blank"'
    add_field_link(d.add_paragraph(), "un", address.format("a") + switches)
    add_complex_field_link(d.add_paragraph(), ["deux"], address.format("b") + switches)
    add_field_link(d.add_paragraph(), "trois", address.format("c"))
    original = _bytes(d)
    report = _report_of(original, tmp_path)
    for word, name in (("un", "a"), ("deux", "b"), ("trois", "c")):
        mark = InlineMark(start=0, end=4, kind=MarkKind.LINK, href=f"https://example.org/{name}")
        report = _with_text(report, word, "link", (mark,))
    document = docx.Document(io.BytesIO(translated_docx(report, original)))
    links = list(document.element.body.iter(qn("w:hyperlink")))
    assert [(k.get(qn("w:tooltip")), k.get(qn("w:tgtFrame"))) for k in links] == [
        *(('Une "astuce"', "_blank"), ('Une "astuce"', "_blank"), (None, None))
    ]
    targets = [document.part.rels[k.get(qn("r:id"))].target_ref for k in links]
    assert targets == [f"https://example.org/{name}" for name in "abc"]
