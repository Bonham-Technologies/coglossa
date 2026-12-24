"""The OpenDocument download (CGL-146): the translation written back into a copy of the file."""

import hashlib
import io
import json
import zipfile
from datetime import UTC, datetime

import pytest
from lxml import etree

from coglossa.export.kept import kept_notices
from coglossa.export.odf import translated_odf
from coglossa.export.office import ExportError
from coglossa.ingest import registry
from coglossa.ingest.odf import CELL, FORMATS, NS, STYLE_NAME, P, q, read_package, walk
from coglossa.pipeline import RunOptions, run_document
from coglossa.schema import BlockKind, FlagCode, InlineMark, MarkKind, Report, SpanFormatting
from tests.export.conftest import translated_report
from tests.ingest.odf_files import (
    AUTOMATIC_STYLES,
    COMMON_STYLES,
    MIMETYPES,
    TRACKED_BODY,
    alt_text_files,
    package,
    presentation,
    spreadsheet,
    text_document,
)
from tests.ingest.office_files import OLE_HEADER

BUILDERS = {"odt": text_document, "ods": spreadsheet, "odp": presentation}


async def _no_sleep(_):
    return None


def _report_of(data: bytes, tmp_path, fmt: str, target_lang: str = "en") -> Report:
    path = tmp_path / f"source.{fmt}"
    path.write_bytes(data)
    blocks = registry.ingest_file(path).blocks
    return translated_report(blocks, data, fmt=fmt, target_lang=target_lang)


def _units(data: bytes, fmt: str):
    odf = FORMATS[fmt]
    document = read_package(data, f"x.{fmt}", odf)
    return document, walk(document, f"x.{fmt}", odf)[0]


def _untouched(element, units: set) -> list[bytes]:
    """Every part of `element` outside the units, as written in the file."""
    out: list[bytes] = []
    for child in element:
        if child in units:
            continue
        if any(d in units for d in child.iter()):
            out += _untouched(child, units)
        else:
            out.append(etree.tostring(child))
    return out


def _body(document, fmt):
    return document.content.find(q("office:body")).find(q(FORMATS[fmt].body))


@pytest.mark.parametrize("fmt", ["odt", "ods", "odp"])
def test_a_file_comes_back_as_the_same_file_translated(tmp_path, fmt):
    """Acceptance 2: a copy of the original with the translated text in place; every other part
    of the package and of content.xml is byte for byte as it was, and the package is still one
    an office program opens (mimetype first and uncompressed, manifest intact, XML
    well-formed)."""
    _check_round_trip(BUILDERS[fmt](tmp_path).read_bytes(), tmp_path, fmt)


@pytest.mark.parametrize("fmt", ["odt", "ods", "odp"])
def test_alt_text_comes_back_translated_in_place(tmp_path, fmt):
    """CGL-197: pictures' titles and descriptions are translated in place, and nothing outside
    the translated text changes."""
    _check_round_trip(alt_text_files(tmp_path)[fmt].read_bytes(), tmp_path, fmt)


def _check_round_trip(original: bytes, tmp_path, fmt: str) -> None:
    report = _report_of(original, tmp_path, fmt)
    data = translated_odf(report, original, fmt)

    with zipfile.ZipFile(io.BytesIO(original)) as src, zipfile.ZipFile(io.BytesIO(data)) as out:
        assert [i.filename for i in out.infolist()] == [i.filename for i in src.infolist()]
        first = out.infolist()[0]
        assert (first.filename, first.compress_type) == ("mimetype", zipfile.ZIP_STORED)
        assert out.read("mimetype") == MIMETYPES[fmt].encode()
        for info in src.infolist():
            if info.filename != "content.xml":  # styles, pictures, charts, the manifest
                assert out.read(info.filename) == src.read(info.filename), info.filename
        assert out.testzip() is None
        etree.fromstring(out.read("content.xml"))  # well-formed

    before, units = _units(original, fmt)
    after, translated = _units(data, fmt)
    assert [u.inline.text for u in translated] == [f"[en] {u.inline.text}" for u in units]
    assert [u.locator for u in translated] == [u.locator for u in units]
    old = _untouched(_body(before, fmt), {u.element for u in units})
    new = _untouched(_body(after, fmt), {u.element for u in translated})
    assert new == old  # formulas, numbers, dates, fields, comments, pictures, charts
    styles = before.content.find(q("office:automatic-styles"))
    assert [etree.tostring(s) for s in after.content.find(q("office:automatic-styles"))] == [
        etree.tostring(s) for s in styles
    ]


def test_numbers_dates_and_formulas_keep_their_values(tmp_path):
    original = spreadsheet(tmp_path).read_bytes()
    data = translated_odf(_report_of(original, tmp_path, "ods"), original, "ods")
    document, _ = _units(data, "ods")
    cells = document.content.xpath(
        "//table:table[@table:name='Ventes']//table:table-cell", namespaces=NS
    )
    values = [
        (c.get(q("office:value-type")), c.get(q("office:value")), c.get(q("table:formula")))
        for c in cells[:3]
    ]
    assert values == [("string", None, None), ("float", "42", None), ("float", "84", "of:=[.B1]*2")]
    assert cells[5].get(q("office:date-value")) == "2026-12-01"
    assert "".join(cells[6].itertext()) == "oui"  # a formula's text result stays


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


def _paragraph(data: bytes, fmt: str, n: int):
    document, units = _units(data, fmt)
    return document, units[n].element


def _style(document, name: str) -> dict[str, str]:
    """A style's parent and text properties, with short names."""
    style = document.content.find(
        f"{q('office:automatic-styles')}/{q('style:style')}[@{q('style:name')}='{name}']"
    )
    props = style.find(q("style:text-properties"))
    out = {
        etree.QName(k).localname: v for k, v in (props.attrib if props is not None else {}).items()
    }
    if style.get(q("style:parent-style-name")):
        out["parent"] = style.get(q("style:parent-style-name"))
    return out


def _runs(p) -> list[tuple[str, str | None, str | None]]:
    """Each piece of a paragraph's text: its text, its span's style and its link."""
    out = []
    for element in p.iter(q("text:span"), q("text:a")):
        if element.tag == q("text:span"):
            link = element.find(q("text:a"))
            href = link.get(q("xlink:href")) if link is not None else None
            out.append(("".join(element.itertext()), element.get(q("text:style-name")), href))
        elif element.getparent().tag != q("text:span"):
            out.append(("".join(element.itertext()), None, element.get(q("xlink:href"))))
    return out


def test_formatting_comes_back_on_the_translated_words(tmp_path):
    """Acceptance 3: bold, italic, underline, superscript, subscript and links."""
    original = text_document(tmp_path).read_bytes()
    text = "The bold cat sees x2 H2O here"
    marks = [
        InlineMark(start=0, end=3, kind=MarkKind.LINK, href="javascript:alert(1)"),
        InlineMark(start=4, end=8, kind=MarkKind.BOLD),
        InlineMark(start=9, end=12, kind=MarkKind.ITALIC),
        InlineMark(start=13, end=17, kind=MarkKind.UNDERLINE),
        InlineMark(start=19, end=20, kind=MarkKind.SUPERSCRIPT),
        InlineMark(start=22, end=23, kind=MarkKind.SUBSCRIPT),
        InlineMark(start=25, end=29, kind=MarkKind.LINK, href="https://example.org/en"),
    ]
    source = "Le chat voit vite ici.\nDeuxième  ligne\tfin."
    report = _with_text(_report_of(original, tmp_path, "odt"), source, text, marks)
    document, p = _paragraph(translated_odf(report, original, "odt"), "odt", 2)
    assert "".join(p.itertext()) == text
    runs = _runs(p)
    assert [(t, href) for t, _, href in runs] == [
        ("bold", None),
        ("cat", None),
        ("sees", None),
        ("2", None),
        ("2", None),
        ("here", "https://example.org/en"),  # no link to a script
    ]
    styles = [_style(document, name) for _, name, _ in runs]
    bold = {"font-weight": "bold", "font-weight-asian": "bold", "font-weight-complex": "bold"}
    italic = {"font-style": "italic", "font-style-asian": "italic", "font-style-complex": "italic"}
    underline = {
        "text-underline-style": "solid",
        "text-underline-width": "auto",
        "text-underline-color": "font-color",
    }
    assert styles == [
        bold,
        italic,
        underline,
        {"text-position": "super 58%"},
        {"text-position": "sub 58%"},
        underline,  # a link is underlined
    ]
    assert p.text == "The "  # plain words need no span


def test_a_paragraphs_look_and_language_come_back(tmp_path):
    """The look of the span the first word was in, in the target language; a span that turned
    bold off keeps it off for the words that are not bold."""
    body = (
        '<text:p><text:span text:style-name="T2">Bonjour</text:span> '
        '<text:span text:style-name="T7">le</text:span> monde</text:p>'
        '<text:p><text:span text:style-name="Emphasis">Mise</text:span> en avant</text:p>'
        '<text:p><text:span text:style-name="Inconnu">Sans</text:span> style</text:p>'
        '<text:p><text:span text:style-name="Plat">Droit</text:span> et plat</text:p>'
    )
    automatic = AUTOMATIC_STYLES + (
        '<style:style style:name="Plat" style:family="text"><style:text-properties '
        'style:text-underline-style="none" style:text-position="0% 100%" fo:color="#111111"/>'
        "</style:style>"
    )
    original = package("odt", body, automatic=automatic)
    report = _report_of(original, tmp_path, "odt", target_lang="en-GB")
    report = _with_text(
        report,
        "Bonjour le monde",
        "Hello big world",
        [InlineMark(start=6, end=9, kind=MarkKind.BOLD)],
    )
    data = translated_odf(report, original, "odt")
    document, units = _units(data, "odt")
    first, emphasis, unknown, flat = (u.element for u in units)
    runs = _runs(first)
    assert [t for t, _, _ in runs] == ["Hello ", "big", " world"]
    plain = {
        "font-size": "14pt",
        "language": "en",
        "country": "GB",
        "font-weight": "normal",
        "font-weight-asian": "normal",
        "font-weight-complex": "normal",
    }
    assert _style(document, runs[0][1]) == plain
    assert runs[2][1] == runs[0][1]  # one style for one look
    bold = {**plain, "font-weight": "bold", "font-weight-asian": "bold"}
    assert _style(document, runs[1][1]) == {**bold, "font-weight-complex": "bold"}
    # a common style is the parent of the new run's style
    assert [(t, _style(document, s)) for t, s, _ in _runs(emphasis)] == [
        ("[en] Mise en avant", {"parent": "Emphasis"})
    ]
    assert _runs(unknown) == [] and unknown.text == "[en] Sans style"
    [(_, name, _)] = _runs(flat)
    assert _style(document, name) == {
        "color": "#111111",
        "text-underline-style": "none",
        "text-position": "0% 100%",
    }


def test_the_language_without_a_region_and_a_file_with_no_automatic_styles(tmp_path):
    automatic = (
        '<style:style style:name="CgT1" style:family="text"><style:text-properties '
        'fo:language="fr" fo:country="FR"/></style:style>'
    )
    body = '<text:p><text:span text:style-name="CgT1">Bonjour</text:span></text:p>'
    original = package("odt", body, automatic=automatic)
    data = translated_odf(_report_of(original, tmp_path, "odt", "de"), original, "odt")
    document, units = _units(data, "odt")
    [(_, name, _)] = _runs(units[0].element)
    assert name == "CgT2"  # the file's own CgT1 is not reused
    assert _style(document, name) == {"language": "de"}

    content = package("odt", "", automatic="")  # its content.xml, without automatic styles
    with zipfile.ZipFile(io.BytesIO(content)) as z:
        xml = z.read("content.xml").decode()
    xml = xml.replace("<office:automatic-styles></office:automatic-styles>", "")
    xml = xml.replace("<office:text></office:text>", "<office:text><text:p>Le <text:span "
                      'text:style-name="T1">chat</text:span></text:p></office:text>')  # fmt: skip
    original = package("odt", "", content=xml)
    report = _with_text(
        _report_of(original, tmp_path, "odt"),
        "Le chat",
        "The cat",
        [InlineMark(start=4, end=7, kind=MarkKind.BOLD)],
    )
    document, units = _units(translated_odf(report, original, "odt"), "odt")
    root = document.content
    assert (
        root.index(root.find(q("office:automatic-styles")))
        == root.index(root.find(q("office:body"))) - 1
    )
    [(text, name, _)] = _runs(units[0].element)
    assert text == "cat" and _style(document, name)["font-weight"] == "bold"


def test_spaces_tabs_and_line_breaks_are_written_as_the_office_programs_read_them(tmp_path):
    original = text_document(tmp_path).read_bytes()
    source = "Le chat voit vite ici.\nDeuxième  ligne\tfin."
    report = _with_text(
        _report_of(original, tmp_path, "odt"), source, " Two   spaces\tand\n line ", []
    )
    data = translated_odf(report, original, "odt")
    _, p = _paragraph(data, "odt", 2)
    xml = etree.tostring(p, encoding="unicode")
    assert xml.endswith(
        '<text:s/>Two <text:s text:c="2"/>spaces<text:tab/>and<text:line-break/>'
        "<text:s/>line </text:p>"
    )
    _, units = _units(data, "odt")
    assert units[2].inline.text == "Two   spaces\tand\n line"  # read back as written


def test_what_a_paragraph_holds_besides_text_stays_in_it(tmp_path):
    """Pictures, text boxes and comments at its start, notes at its end."""
    original = text_document(tmp_path).read_bytes()
    data = translated_odf(_report_of(original, tmp_path, "odt"), original, "odt")
    document, units = _units(data, "odt")
    by_text = {u.inline.text: u.element for u in units}
    noted = by_text["[en] Voir la note ici."]
    assert noted[-1].tag == q("text:note") and noted[-1].tail is None
    pictured = by_text["[en] Sous l'image."]
    assert [etree.QName(c).localname for c in pictured] == ["frame", "frame"]
    assert pictured[-1].tail == "[en] Sous l'image."
    commented = by_text["[en] Texte commenté."]
    assert [etree.QName(c).localname for c in commented] == ["annotation", "annotation-end"]
    assert by_text["[en] Une note à côté."].getparent().getparent() is pictured[1]


def test_a_paragraph_with_tracked_changes_is_left_as_it_was(tmp_path):
    """The change's marks stay among the words they mark, so accepting or rejecting it in
    LibreOffice does what it did in the original."""
    original = package("odt", TRACKED_BODY)
    data = translated_odf(_report_of(original, tmp_path, "odt"), original, "odt")
    before = [etree.tostring(p) for p in _units(original, "odt")[0].content.iter(q("text:p"))]
    after = [etree.tostring(p) for p in _units(data, "odt")[0].content.iter(q("text:p"))]
    changed = [n for n, (a, b) in enumerate(zip(before, after, strict=True)) if a != b]
    assert changed == [2, 5]  # the paragraph inside the insertion, and the one with no change
    assert b"[en] Un paragraphe ajout" in after[2] and b"[en] Sans changement." in after[5]


def test_a_paragraph_or_cell_translated_with_the_one_before_is_left_empty(tmp_path):
    original = text_document(tmp_path).read_bytes()
    report = _report_of(original, tmp_path, "odt")
    first = next(s for s in report.spans if s.text == "[en] Voir la note ici.")
    second = report.spans[report.spans.index(first) + 1]
    merged = first.model_copy(update={"end": second.end, "text": "[en] Both together."})
    spans = [merged if s is first else s for s in report.spans if s is not second]
    data = translated_odf(report.model_copy(update={"spans": spans}), original, "odt")
    document, _ = _units(data, "odt")
    pictured = next(
        p for p in document.content.iter(q("text:p")) if p.find(q("draw:frame")) is not None
    )
    assert pictured[-1].tail is None and pictured.text is None  # its pictures stay

    original = spreadsheet(tmp_path).read_bytes()
    report = _report_of(original, tmp_path, "ods")
    spans = [report.spans[0].model_copy(update={"end": report.spans[1].end}), *report.spans[2:]]
    data = translated_odf(report.model_copy(update={"spans": spans}), original, "ods")
    document, units = _units(data, "ods")
    d1 = document.content.xpath("//table:table-row[1]/table:table-cell[4]", namespaces=NS)[0]
    assert d1.find(q("text:p")) is None and d1.get(q("office:value-type")) is None
    assert d1.find(q("office:annotation")) is not None  # its comment stays
    assert [u.locator for u in units] == [
        "sheet 'Ventes', cell A1",
        "sheet 'Ventes', cell A2",
        "sheet 'Ventes', cell C5",
        "sheet 'Ventes', cell D1, comment 1",  # CGL-202
        "sheet 'Résumé', cell A1",
    ]


def test_a_cells_lines_are_its_paragraphs(tmp_path):
    original = spreadsheet(tmp_path).read_bytes()
    report = _with_text(
        _report_of(original, tmp_path, "ods"),
        "Ligne un\nLigne deux",
        "Line one\nLine two\nLine three",
        [InlineMark(start=14, end=17, kind=MarkKind.ITALIC)],
    )
    document, units = _units(translated_odf(report, original, "ods"), "ods")
    cell = units[3].element
    paragraphs = cell.findall(q("text:p"))
    assert ["".join(p.itertext()) for p in paragraphs] == ["Line one", "Line two", "Line three"]
    assert [t for t, _, _ in _runs(paragraphs[1])] == ["two"]
    assert units[3].inline.marks == [InlineMark(start=14, end=17, kind=MarkKind.ITALIC)]


def test_only_the_file_that_was_translated_can_be_written_back(tmp_path):
    original = text_document(tmp_path).read_bytes()
    report = _report_of(original, tmp_path, "odt")
    with pytest.raises(ExportError, match="only a translation of an OpenDocument spreadsheet file"):
        translated_odf(report, original, "ods")
    with pytest.raises(ExportError, match="stored copy of source.odt is not the file"):
        translated_odf(report, original + b"x", "odt")
    fewer = report.model_copy(update={"blocks": report.blocks[1:]})
    with pytest.raises(ExportError, match="does not match the text that was translated"):
        translated_odf(fewer, original, "odt")


def test_a_file_that_cannot_be_read_back_says_so(tmp_path):
    for data, message in (
        (OLE_HEADER, "source.odp is password-protected or saved in an older"),
        (b"text", "source.odp is not a readable OpenDocument presentation file"),
        (package("odp", "", encrypted=True), "source.odp is password-protected, so it can't"),
    ):
        report = translated_report([], data, fmt="odp")
        with pytest.raises(ExportError, match=message):
            translated_odf(report, data, "odp")


def test_a_file_whose_text_expands_past_the_limits_is_not_written_back(tmp_path):
    """The download walks the file as the reading does, so the same limits hold there."""
    data = package("odt", '<text:p>a<text:s text:c="100"/>b</text:p>' * 12_000)
    report = translated_report([], data, fmt="odt")
    with pytest.raises(ExportError, match="source.odt is too large to translate once unpacked"):
        translated_odf(report, data, "odt")


def test_a_file_damaged_where_the_reading_did_not_look_says_so(tmp_path, monkeypatch):
    original = text_document(tmp_path).read_bytes()
    report = _report_of(original, tmp_path, "odt")

    def broken(self, unit, text, marks):
        raise ValueError("odd markup")

    monkeypatch.setattr("coglossa.export.odf._Writer.write", broken)
    with pytest.raises(
        ExportError, match="source.odt could not be written back as an OpenDocument text file"
    ):
        translated_odf(report, original, "odt")


async def _translate(path, cfg, fake_backend) -> Report:
    report = await run_document(
        path,
        cfg,
        {"fake": fake_backend},
        RunOptions(target_lang="en", source_lang="fr"),
        sleep=_no_sleep,
        now=lambda: datetime(2026, 12, 6, tzinfo=UTC),
    )
    assert isinstance(report, Report)
    return report


async def test_a_run_keeps_the_formatting_or_flags_the_passage(tmp_path, make_config, fake_backend):
    """Acceptance 3 end to end: the models give the markers back, and the bold word is bold in
    the download; a passage whose markers came back broken is plain and flagged
    formatting_lost, as for Word."""
    body = (
        '<text:p>Le <text:span text:style-name="T1">chat</text:span> dort.</text:p>'
        '<text:p>Il <text:span text:style-name="T2">pleut</text:span>.</text:p>'
    )
    path = tmp_path / "page.odt"
    path.write_bytes(package("odt", body))
    original = path.read_bytes()
    report = await _translate(path, make_config(), fake_backend)
    document, units = _units(translated_odf(report, original, "odt"), "odt")
    assert [(t, _style(document, s).get("font-weight")) for t, s, _ in _runs(units[0].element)] == [
        ("chat", "bold")
    ]

    review = {
        "spans": [
            {"start": "s1", "end": "s1", "text": "The cat sleeps.", "agreement": "agree",
             "chosen_from": "literal"},
            {"start": "s2", "end": "s2", "text": "It <2>rains</2>.", "agreement": "agree",
             "chosen_from": "literal"},
        ]
    }  # fmt: skip
    fake_backend.script("reconcile", json.dumps(review))
    report = await _translate(path, make_config(), fake_backend)
    first, second = report.spans
    assert [f.code for f in first.flags] == [FlagCode.FORMATTING_LOST]
    assert second.flags == []
    document, units = _units(translated_odf(report, original, "odt"), "odt")
    assert units[0].element.text == "The cat sleeps." and len(units[0].element) == 0
    assert [t for t, _, _ in _runs(units[1].element)] == ["rains"]


def _alt(data: bytes, fmt: str) -> list[str]:
    """The text of every svg:title and svg:desc in content.xml, in order."""
    content = etree.fromstring(zipfile.ZipFile(io.BytesIO(data)).read("content.xml"))
    return ["".join(e.itertext()) for e in content.iter(q("svg:title"), q("svg:desc"))]


def test_a_picture_in_a_translated_paragraph_keeps_its_place_and_alt_text(tmp_path):
    original = alt_text_files(tmp_path)["odt"].read_bytes()
    data = translated_odf(_report_of(original, tmp_path, "odt"), original, "odt")
    _, units = _units(data, "odt")
    p = next(u.element for u in units if u.inline.text == "[en] Le chat dort.")
    frame = p[0]
    assert etree.QName(frame).localname == "frame" and frame.tail == "[en] Le chat dort."
    assert [etree.QName(c).localname for c in frame] == ["image", "title", "desc"]
    assert _alt(data, "odt") == [
        "Une image supprimée",  # deleted text kept by tracked changes
        "[en] Le chat",
        "[en] Un chat dort sur un toit.",
        "[en] Le soleil se lève.",
        "chat.png",
        "Une bordure",  # decorative
        "[en] Un schéma",
    ]


def test_alt_text_without_a_translation_keeps_its_original_words(tmp_path):
    original = alt_text_files(tmp_path)["odp"].read_bytes()
    report = _report_of(original, tmp_path, "odp")
    spans = [
        s.model_copy(update={"text": "  "}) if s.text == "[en] Deux logos" else s
        for s in report.spans
        if s.text != "[en] La mairie"
    ]
    data = translated_odf(report.model_copy(update={"spans": spans}), original, "odp")
    assert _alt(data, "odp") == [
        "La mairie",
        "[en] Une photo de la mairie.",
        "Deux logos",
        "[en] Le logo de la ville",
    ]


@pytest.mark.parametrize("fmt", ["odt", "ods", "odp"])
def test_a_run_from_before_alt_text_was_read_still_downloads(tmp_path, fmt):
    """A file translated before CGL-197 has no alt text blocks: it downloads with its alt text
    as written. A missing paragraph, or an alt text block the file does not have, is refused."""
    original = alt_text_files(tmp_path)[fmt].read_bytes()
    report = _report_of(original, tmp_path, fmt)
    old = [b for b in report.blocks if b.kind is not BlockKind.ALT_TEXT]
    data = translated_odf(report.model_copy(update={"blocks": old}), original, fmt)
    assert _alt(data, fmt) == _alt(original, fmt)
    text = next(b for b in report.blocks if b.kind is not BlockKind.ALT_TEXT)
    alt = next(b for b in report.blocks if b.kind is BlockKind.ALT_TEXT)
    stray = alt.model_copy(
        update={"provenance": alt.provenance.model_copy(update={"locator": "alt text 99"})}
    )
    for blocks in (
        [b for b in report.blocks if b is not text],
        [stray if b is alt else b for b in report.blocks],
    ):
        with pytest.raises(ExportError, match="does not match the text that was translated"):
            translated_odf(report.model_copy(update={"blocks": blocks}), original, fmt)


def _comments(data: bytes, fmt: str) -> list[str]:
    document = read_package(data, f"x.{fmt}", FORMATS[fmt])
    return [
        "\n".join("".join(p.itertext()) for p in a.iter(q("text:p")))
        for a in document.content.iter(q("office:annotation"), q("officeooo:annotation"))
    ]


@pytest.mark.parametrize("fmt", ["odt", "ods", "odp"])
def test_comments_come_back_translated_and_a_run_from_before_keeps_them(tmp_path, fmt):
    """CGL-202: each comment takes its translation in place, its author kept; a file
    translated before comments were read downloads with them as written."""
    original = BUILDERS[fmt](tmp_path).read_bytes()
    report = _report_of(original, tmp_path, fmt)
    translated = _comments(translated_odf(report, original, fmt), fmt)
    assert translated and all(c.startswith("[en] ") for c in translated)
    old = [b for b in report.blocks if b.kind is not BlockKind.COMMENT]
    data = translated_odf(report.model_copy(update={"blocks": old}), original, fmt)
    assert _comments(data, fmt) == _comments(original, fmt)
    document = read_package(data, f"x.{fmt}", FORMATS[fmt])
    creators = document.content.iter("{http://purl.org/dc/elements/1.1/}creator")
    assert {c.text for c in creators} == {"A"}


def test_a_comment_without_a_translation_keeps_its_words_and_lines_become_paragraphs(tmp_path):
    original = text_document(tmp_path).read_bytes()
    report = _report_of(original, tmp_path, "odt")
    blank = [
        s.model_copy(update={"text": " "}) if s.text == "[en] Un commentaire." else s
        for s in report.spans
    ]
    data = translated_odf(report.model_copy(update={"spans": blank}), original, "odt")
    assert _comments(data, "odt") == ["Un commentaire."]
    two = [
        s.model_copy(update={"text": "[en] Un\ncommentaire."})
        if s.text == "[en] Un commentaire."
        else s
        for s in report.spans
    ]
    data = translated_odf(report.model_copy(update={"spans": two}), original, "odt")
    assert _comments(data, "odt") == ["[en] Un\ncommentaire."]


def _fixed_time(data: bytes) -> bytes:
    """The package with every part dated the same, so its bytes are the same on every run."""
    out = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(data)) as src, zipfile.ZipFile(out, "w") as z:
        for info in src.infolist():
            fixed = zipfile.ZipInfo(info.filename, (2026, 1, 1, 0, 0, 0))
            fixed.compress_type = info.compress_type
            z.writestr(fixed, src.read(info))
    return out.getvalue()


def _members(data: bytes) -> str:
    """A digest of the package's parts: their names, order, compression, dates and unpacked
    bytes. The packed bytes are left out: they are whatever the zlib build deflates them to,
    which differs between builds (zlib-ng's from zlib's) for the same parts."""
    digest = hashlib.sha256()
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        for info in z.infolist():
            part = hashlib.sha256(z.read(info)).hexdigest()
            fields = (info.filename, info.compress_type, info.date_time, info.external_attr, part)
            digest.update(repr(fields).encode())
    return digest.hexdigest()


# The French downloads of the three files, as made before right-to-left targets were marked
LTR_DOWNLOADS = {
    "odt": "1ff42432bbd267818db15784f5b18f2e71998fb70b79f81ae815b61db362245c",
    "ods": "aa097c3374f29b9eb2406bacd94bedaa50dde313b6d57607a07bc47e11a092be",
    "odp": "c5fd4a4af9173187beb0acf79bbaafc8599a6f68e11bdd7a791b2eb85756b53c",
}


@pytest.mark.parametrize("fmt", ["odt", "ods", "odp"])
def test_a_left_to_right_target_downloads_as_before(tmp_path, fmt):
    """CGL-205, acceptance 3: a left-to-right target's download is the one made before
    right-to-left targets were marked: the same parts, in the same order, compressed the same
    way, with the same bytes once unpacked."""
    original = _fixed_time(BUILDERS[fmt](tmp_path).read_bytes())
    data = translated_odf(_report_of(original, tmp_path, fmt, "fr"), original, fmt)
    assert _members(data) == LTR_DOWNLOADS[fmt]
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        content = z.read("content.xml")
    assert b"writing-mode" not in content and b"CgP" not in content and b"CgC" not in content


def _rtl_language(lang: str) -> dict[str, str]:
    language, _, country = lang.partition("-")
    country = country or "none"
    return {
        "language": language,
        "country": country,
        "language-complex": language,
        "country-complex": country,
    }


def _any_style(document, family: str, name: str):
    return document.content.find(
        f"{q('office:automatic-styles')}/{q('style:style')}"
        f"[@{q('style:name')}='{name}'][@{q('style:family')}='{family}']"
    )


def _props(style, kind: str) -> dict[str, str]:
    """A style's paragraph or text properties, with short names."""
    props = style.find(q(f"style:{kind}-properties"))
    attrib = props.attrib if props is not None else {}
    return {etree.QName(k).localname: v for k, v in attrib.items()}


def _direction(document, family: str, name: str | None) -> tuple[str | None, str | None, dict]:
    """The writing mode, parent and language of an automatic style."""
    style = _any_style(document, family, name)
    text = _props(style, "text")
    language = {k: text[k] for k in _rtl_language("x") if k in text}
    return (
        _props(style, "paragraph").get("writing-mode"),
        style.get(q("style:parent-style-name")),
        language,
    )


RTL_AUTOMATIC = AUTOMATIC_STYLES + (
    '<style:style style:name="P2" style:family="paragraph" style:parent-style-name="Heading_20_2" '
    'style:list-style-name="L1" style:master-page-name="Standard">'
    '<style:paragraph-properties fo:text-align="center" style:page-number="auto"/>'
    '<style:text-properties fo:font-size="18pt" fo:language="fr" fo:country="FR"/></style:style>'
    '<style:style style:name="T8" style:family="text"><style:text-properties fo:font-size="9pt" '
    'fo:language="fr" fo:country="FR" style:language-complex="fr" style:country-complex="FR"/>'
    "</style:style>"
)


@pytest.mark.parametrize("lang", ["ar", "he-IL"])
def test_a_right_to_left_text_documents_paragraphs_are_marked_right_to_left(tmp_path, lang):
    """CGL-205, acceptance 1 and 2: each translated paragraph takes an automatic paragraph style
    based on its own, written right to left in the target language; a paragraph left as it was
    keeps its style."""
    body = (
        '<text:h text:style-name="P2" text:outline-level="2">Le titre</text:h>'
        '<text:p text:style-name="P2">Le même style</text:p>'
        '<text:p text:style-name="Title">Le grand titre</text:p>'
        "<text:p>Un paragraphe "
        '<text:span text:style-name="T8">petit</text:span></text:p>'
        '<text:p text:style-name="P1">Page <text:page-number>1</text:page-number></text:p>'
        '<text:p text:style-name="P1">Une note <office:annotation><dc:creator>A</dc:creator>'
        "<text:p>À voir.</text:p></office:annotation> ici.</text:p>"
    )
    original = package("odt", body, automatic=RTL_AUTOMATIC)
    report = _report_of(original, tmp_path, "odt", lang)
    report = _with_text(
        report,
        "Un paragraphe petit",
        "A small paragraph",
        [InlineMark(start=2, end=7, kind=MarkKind.BOLD)],
    )
    document, units = _units(translated_odf(report, original, "odt"), "odt")
    heading, same, title, plain, note, comment = (u.element for u in units)
    names = [p.get(STYLE_NAME) for p in (heading, same, title, plain, note, *comment.iter(P))]
    assert names == ["CgP1", "CgP1", "CgP2", "CgP3", "CgP4", "CgP3"]
    language = _rtl_language(lang)
    assert _direction(document, "paragraph", "CgP2") == ("rl-tb", "Title", language)
    assert _direction(document, "paragraph", "CgP3") == ("rl-tb", None, language)
    assert _direction(document, "paragraph", "CgP4") == ("rl-tb", "Heading_20_2", language)
    # an automatic style is copied whole: its parent, list, page and other settings stay
    copied = _any_style(document, "paragraph", "CgP1")
    assert {etree.QName(k).localname: v for k, v in copied.attrib.items()} == {
        "name": "CgP1",
        "family": "paragraph",
        "parent-style-name": "Heading_20_2",
        "list-style-name": "L1",
        "master-page-name": "Standard",
    }
    assert [etree.QName(c).localname for c in copied] == [
        "paragraph-properties",
        "text-properties",
    ]
    assert _props(copied, "paragraph") == {
        "text-align": "center",
        "page-number": "auto",
        "writing-mode": "rl-tb",
    }
    assert _props(copied, "text") == {"font-size": "18pt", **language}
    # a run's own language, complex script's included, is the target's too
    [(text, run, _)] = _runs(plain)
    assert text == "small"
    assert {k: v for k, v in _style(document, run).items() if k in language} == language
    # the original styles stay, and so does a paragraph that was not translated
    assert _any_style(document, "paragraph", "P2") is not None
    page = next(p for p in document.content.iter(P) if p.find(q("text:page-number")) is not None)
    assert page.get(STYLE_NAME) == "P1"


@pytest.mark.parametrize("lang", ["ar", "he-IL"])
def test_a_right_to_left_presentations_paragraphs_are_marked_right_to_left(tmp_path, lang):
    original = presentation(tmp_path).read_bytes()
    report = _report_of(original, tmp_path, "odp", lang)
    document, units = _units(translated_odf(report, original, "odp"), "odp")
    language = _rtl_language(lang)
    styles = {p.get(STYLE_NAME) for u in units for p in u.element.iter(P)}
    assert styles == {"CgP1"}  # no paragraph named a style: one without a parent
    assert _direction(document, "paragraph", "CgP1") == ("rl-tb", None, language)
    title = next(p for p in document.content.iter(P) if "Diapositive" in "".join(p.itertext()))
    assert title.get(STYLE_NAME) is None  # a slide number's paragraph is not translated


SHEET_COMMON = COMMON_STYLES + (
    '<style:style style:name="Default" style:family="table-cell"/>'
    '<style:style style:name="Accent" style:family="table-cell" style:parent-style-name="Default">'
    '<style:text-properties fo:font-weight="bold"/></style:style>'
)
SHEET_AUTOMATIC = AUTOMATIC_STYLES + "".join(
    f'<style:style style:name="{name}" style:family="table-cell" style:parent-style-name="Default"'
    f' style:data-style-name="N{n}"><style:table-cell-properties fo:background-color="#ffff00"/>'
    "</style:style>"
    for n, name in enumerate(["ce1", "ce2", "ce3", "ce4"])
)
RTL_SHEET = (
    '<table:table table:name="Feuille">'
    '<table:table-column table:number-columns-repeated="2" table:default-cell-style-name="ce3"/>'
    '<table:table-columns><table:table-column table:default-cell-style-name="ce4"/>'
    "</table:table-columns>"
    '<table:table-column table:number-columns-repeated="3"/>'
    '<table:table-row table:default-cell-style-name="ce2">'
    '<table:table-cell table:style-name="ce1" office:value-type="string"><text:p>Mot un</text:p>'
    "</table:table-cell>"
    '<table:table-cell office:value-type="string"><text:p>Mot deux</text:p></table:table-cell>'
    '<table:table-cell table:style-name="ce1" office:value-type="float" office:value="3">'
    "<text:p>3</text:p></table:table-cell>"
    "</table:table-row>"
    "<table:table-row>"
    '<table:table-cell table:number-columns-spanned="2" office:value-type="string">'
    "<text:p>Mot trois</text:p></table:table-cell><table:covered-table-cell/>"
    '<table:table-cell office:value-type="string"><text:p>Mot quatre</text:p>'
    "<office:annotation><dc:creator>A</dc:creator><text:p>Avis.</text:p></office:annotation>"
    "</table:table-cell>"
    '<table:table-cell table:style-name="Accent" office:value-type="string">'
    "<text:p>Mot cinq</text:p></table:table-cell>"
    '<table:table-cell office:value-type="string"><text:p>Mot six</text:p></table:table-cell>'
    "</table:table-row>"
    "</table:table>"
)


@pytest.mark.parametrize("lang", ["ar", "he-IL"])
def test_a_right_to_left_spreadsheets_text_cells_are_marked_right_to_left(tmp_path, lang):
    """CGL-205: Calc reads a cell's direction from its cell style, so a translated text cell
    takes an automatic cell style based on the one it shows (its own, else its row's, else its
    column's, else Default), written right to left in the target language; its paragraphs take
    none, a comment's do, and a cell left as it was keeps its style."""
    original = package("ods", RTL_SHEET, automatic=SHEET_AUTOMATIC, common=SHEET_COMMON)
    report = _report_of(original, tmp_path, "ods", lang)
    document, units = _units(translated_odf(report, original, "ods"), "ods")
    one, two, three, four, five, six, comment = units
    assert [u.element.get(q("table:style-name")) for u in units[:6]] == [
        "CgC1",  # its own style, ce1
        "CgC2",  # its row's, ce2
        "CgC3",  # its column's: column 1, ce3
        "CgC4",  # column 3 (the merged cell and the one it covers come first), ce4
        "CgC5",  # a common style: the parent
        "CgC6",  # column 5: no style, so Default
    ]
    language = _rtl_language(lang)
    for name, source in (("CgC1", "ce1"), ("CgC2", "ce2"), ("CgC3", "ce3"), ("CgC4", "ce4")):
        copied, original_style = (_any_style(document, "table-cell", n) for n in (name, source))
        assert copied.get(q("style:data-style-name")) == original_style.get(
            q("style:data-style-name")
        )
        assert _props(copied, "table-cell") == {"background-color": "#ffff00"}
        assert [etree.QName(c).localname for c in copied] == [
            "table-cell-properties",
            "paragraph-properties",
            "text-properties",
        ]
        assert _direction(document, "table-cell", name) == ("rl-tb", "Default", language)
    assert _direction(document, "table-cell", "CgC5") == ("rl-tb", "Accent", language)
    assert _direction(document, "table-cell", "CgC6") == ("rl-tb", "Default", language)
    assert {p.get(STYLE_NAME) for u in units[:6] for p in u.element.iter(P)} - {"CgP1"} == {None}
    assert [p.get(STYLE_NAME) for p in comment.paragraphs] == ["CgP1"]
    assert _direction(document, "paragraph", "CgP1") == ("rl-tb", None, language)
    number = document.content.xpath("//table:table-cell[@office:value='3']", namespaces=NS)[0]
    assert number.get(q("table:style-name")) == "ce1"


def test_a_right_to_left_cell_without_a_default_style_has_no_parent(tmp_path):
    original = spreadsheet(tmp_path).read_bytes()  # its styles.xml has no Default cell style
    report = _report_of(original, tmp_path, "ods", "ar")
    document, units = _units(translated_odf(report, original, "ods"), "ods")
    assert {u.element.get(q("table:style-name")) for u in units if u.element.tag == CELL} == {
        "CgC1"
    }
    assert _direction(document, "table-cell", "CgC1") == ("rl-tb", None, _rtl_language("ar"))


def test_a_right_to_left_cell_styles_conditions_stay_after_its_properties(tmp_path):
    """The properties a right-to-left cell style adds go before a conditional style's
    style:map, where the schema puts them."""
    automatic = AUTOMATIC_STYLES + (
        '<style:style style:name="ce1" style:family="table-cell" style:parent-style-name="Default">'
        '<style:table-cell-properties fo:background-color="#ffff00"/>'
        '<style:map style:condition="cell-content()=1" style:apply-style-name="Accent" '
        'style:base-cell-address="Feuille.A1"/></style:style>'
        '<style:style style:name="ce2" style:family="table-cell" style:parent-style-name="Default">'
        '<style:map style:condition="cell-content()=2" style:apply-style-name="Accent" '
        'style:base-cell-address="Feuille.A1"/></style:style>'
    )
    sheet = (
        '<table:table table:name="Feuille"><table:table-column table:number-columns-repeated="2"/>'
        '<table:table-row><table:table-cell table:style-name="ce1" office:value-type="string">'
        '<text:p>Mot un</text:p></table:table-cell><table:table-cell table:style-name="ce2" '
        'office:value-type="string"><text:p>Mot deux</text:p></table:table-cell></table:table-row>'
        "</table:table>"
    )
    original = package("ods", sheet, automatic=automatic, common=SHEET_COMMON)
    report = _report_of(original, tmp_path, "ods", "ar")
    document, _ = _units(translated_odf(report, original, "ods"), "ods")
    order = {
        name: [etree.QName(c).localname for c in _any_style(document, "table-cell", name)]
        for name in ("CgC1", "CgC2")
    }
    assert order == {
        "CgC1": ["table-cell-properties", "paragraph-properties", "text-properties", "map"],
        "CgC2": ["paragraph-properties", "text-properties", "map"],
    }


@pytest.mark.parametrize("fmt", ["odt", "ods", "odp"])
def test_text_without_a_translation_keeps_its_words(tmp_path, fmt):
    """CGL-273: a paragraph or a cell is not left empty, and nothing about it changes."""
    original = BUILDERS[fmt](tmp_path).read_bytes()
    report = _report_of(original, tmp_path, fmt, target_lang="ar")
    n = next(
        i
        for i, b in enumerate(report.blocks)
        if b.kind is (BlockKind.TABLE_CELL if fmt == "ods" else BlockKind.PARAGRAPH)
    )
    blank = report.spans[n].model_copy(update={"text": " "})
    spans = [*report.spans[:n], blank, *report.spans[n + 1 :]]
    report = report.model_copy(update={"spans": spans})
    data = translated_odf(report, original, fmt)
    before, after = _units(original, fmt)[1], _units(data, fmt)[1]
    assert etree.tostring(after[n].element) == etree.tostring(before[n].element)
    assert "[en] " in "".join(after[n + 1].element.itertext())
    [notice] = kept_notices(fmt, report.blocks, report.segments, report.spans)
    assert notice.code is FlagCode.KEPT_IN_SAME_FILE
    assert notice.evidence == {"blocks": [report.blocks[n].id]}
    name, kind = {
        "odt": ("OpenDocument text", "paragraph"),
        "ods": ("OpenDocument spreadsheet", "cell"),
        "odp": ("OpenDocument presentation", "paragraph"),
    }[fmt]
    assert notice.explanation.startswith(
        f"In the {name} download, 1 {kind} keeps its original words: "
    )
