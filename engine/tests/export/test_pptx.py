"""The PowerPoint download (CGL-110): the translation written back into a copy of the deck."""

import io
import re
import zipfile
from datetime import UTC, datetime

import pytest
from lxml import etree
from pptx import Presentation
from pptx.enum.shapes import MSO_SHAPE_TYPE
from pptx.oxml.ns import qn

from coglossa.export.kept import kept_notices
from coglossa.export.office import ExportError
from coglossa.export.pptx import translated_pptx
from coglossa.ingest import registry
from coglossa.pipeline import RunOptions, run_document
from coglossa.schema import (
    BlockKind,
    FlagCode,
    InlineMark,
    MarkKind,
    Report,
    Segment,
    SpanFormatting,
)
from tests.export.conftest import halved, make_span, translated_report
from tests.ingest.office_files import (
    BROKEN_CHARTS,
    OLE_HEADER,
    alt_deck,
    broken_chart_deck,
    chart_comments_deck,
    chart_deck,
    comments_deck,
    deck,
    odd_deck,
)


async def _no_sleep(_):
    return None


async def _translate(path, cfg, fake_backend) -> Report:
    report = await run_document(
        path,
        cfg,
        {"fake": fake_backend},
        RunOptions(target_lang="en", source_lang="fr"),
        sleep=_no_sleep,
        now=lambda: datetime(2026, 11, 25, tzinfo=UTC),
    )
    assert isinstance(report, Report)
    return report


def _layout(prs) -> list:
    """Every slide's layout and each shape's id, kind, place and size."""
    return [
        (
            slide.slide_layout.name,
            [(s.shape_id, s.shape_type, s.left, s.top, s.width, s.height) for s in slide.shapes],
        )
        for slide in prs.slides
    ]


def _texts(prs) -> list[str]:
    out = []
    for slide in prs.slides:
        for shape in slide.shapes:
            if shape.has_text_frame:
                out += [p.text for p in shape.text_frame.paragraphs]
            if shape.has_table:
                out += [c.text for row in shape.table.rows for c in row.cells]
        out.append(slide.notes_slide.notes_text_frame.text)
    return out


async def test_a_deck_comes_back_as_the_same_deck_translated(tmp_path, make_config, fake_backend):
    """Acceptance 1: titles, body text, a table and speaker notes are translated; slides,
    layouts, the picture and the chart stay."""
    path = deck(tmp_path)
    original = path.read_bytes()
    report = await _translate(path, make_config(), fake_backend)
    data = translated_pptx(report, original)
    source, out = Presentation(io.BytesIO(original)), Presentation(io.BytesIO(data))
    assert _layout(out) == _layout(source)
    assert _texts(out) == [
        "[en] Rapport annuel",
        "[en] Édition 2026",
        "",
        "[en] Les résultats",
        "[en] Le chiffre d'affaires augmente.",
        "[en] Le chat voit ici\vDeuxième ligne.",
        "",  # an empty paragraph stays as it was
        "[en] Une note à côté.",
        "[en] Région",
        "",  # the cell the merged one covers
        "[en] Ventes",
        "[en] Nord",
        "[en] 12",
        "[en] Sud",
        "[en] Parler lentement.",
    ]
    slide = out.slides[1]
    picture = next(s for s in slide.shapes if s.shape_type == MSO_SHAPE_TYPE.PICTURE)
    source_picture = next(
        s for s in source.slides[1].shapes if s.shape_type == MSO_SHAPE_TYPE.PICTURE
    )
    assert picture.image.blob == source_picture.image.blob
    chart = next(s for s in slide.shapes if s.has_chart).chart
    assert list(chart.plots[0].categories) == ["[en] Nord", "[en] Sud"]  # CGL-201
    assert [s.values for s in chart.plots[0].series] == [(12.0, 7.0)]  # the numbers stay
    body = slide.placeholders[1].text_frame.paragraphs
    assert body[1].level == 1  # the paragraph keeps its own settings
    runs = [(r.text, r.font.bold, r.hyperlink.address) for r in body[1].runs]
    assert ("chat", True, None) in runs
    assert ("ici", None, "https://example.org/ici") in runs
    box = next(s for s in slide.shapes if s.shape_type == MSO_SHAPE_TYPE.TEXT_BOX)
    assert {r.font.size.pt for r in box.text_frame.paragraphs[0].runs} == {28}


def _report_of(data: bytes, tmp_path, target_lang: str = "en") -> Report:
    path = tmp_path / "source.pptx"
    path.write_bytes(data)
    blocks = registry.ingest_file(path).blocks
    return translated_report(blocks, data, fmt="pptx", target_lang=target_lang)


def _body(data: bytes):
    """The paragraphs of the second slide's body."""
    return Presentation(io.BytesIO(data)).slides[1].placeholders[1].text_frame.paragraphs


def _edited_deck(tmp_path) -> bytes:
    """The deck, with the formatted paragraph's first run saying itself that it is not bold,
    and in French."""
    prs = Presentation(deck(tmp_path))
    rpr = prs.slides[1].placeholders[1].text_frame.paragraphs[1].runs[0]._r.get_or_add_rPr()
    rpr.set("b", "0")
    rpr.set("lang", "fr-FR")
    out = io.BytesIO()
    prs.save(out)
    return out.getvalue()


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


def test_formatting_comes_back_on_the_translated_words(tmp_path):
    original = _edited_deck(tmp_path)
    text = "The bold cat\nsees x2 H2O here"
    marks = [
        InlineMark(start=0, end=3, kind=MarkKind.LINK, href="javascript:alert(1)"),
        InlineMark(start=4, end=8, kind=MarkKind.BOLD),
        InlineMark(start=9, end=12, kind=MarkKind.ITALIC),
        InlineMark(start=9, end=12, kind=MarkKind.UNDERLINE),
        InlineMark(start=19, end=20, kind=MarkKind.SUPERSCRIPT),
        InlineMark(start=22, end=23, kind=MarkKind.SUBSCRIPT),
        InlineMark(start=25, end=29, kind=MarkKind.LINK, href="https://example.org/en"),
    ]
    report = _with_text(
        _report_of(original, tmp_path), "Le chat voit ici\nDeuxième ligne.", text, marks
    )
    paragraph = _body(translated_pptx(report, original))[1]
    assert paragraph.text == "The bold cat\vsees x2 H2O here"
    runs = paragraph.runs
    assert [r.text for r in runs] == [
        "The",
        " ",
        "bold",
        " ",
        "cat",
        "sees x",
        "2",
        " H",
        "2",
        "O ",
        "here",
    ]
    assert runs[0].hyperlink.address is None  # no link to a script
    assert not runs[0].font.underline  # nor the look of one (CGL-282)
    # the source's runs said "not bold" themselves, so the plain words still do
    assert [r.font.bold for r in runs[1:5]] == [False, True, False, False]
    assert (runs[4].font.italic, runs[4].font.underline) == (True, True)
    baselines = [r._r.find(qn("a:rPr")).get("baseline") for r in runs[5:10]]
    assert baselines == [None, "30000", None, "-25000", None]
    assert runs[10].hyperlink.address == "https://example.org/en"
    assert runs[10].font.underline is True
    assert {r._r.find(qn("a:rPr")).get("lang") for r in paragraph.runs} == {"en"}
    assert paragraph._p.find(qn("a:br")).find(qn("a:rPr")).get("lang") == "en"


def test_a_runs_look_comes_back(tmp_path):
    original = deck(tmp_path).read_bytes()
    marks = [InlineMark(start=1, end=2, kind=MarkKind.SUBSCRIPT)]
    report = _with_text(_report_of(original, tmp_path), "Une note à côté.", "H2O", marks)
    data = translated_pptx(report, original)
    box = next(
        s
        for s in Presentation(io.BytesIO(data)).slides[1].shapes
        if s.shape_type == MSO_SHAPE_TYPE.TEXT_BOX
    )
    runs = box.text_frame.paragraphs[0].runs
    assert [(r.text, r._r.find(qn("a:rPr")).get("baseline")) for r in runs] == [
        ("H", None),
        ("2", "-25000"),
        ("O", None),
    ]
    assert {r.font.size.pt for r in runs} == {28}


def test_a_paragraph_translated_with_the_one_before_is_left_empty(tmp_path):
    original = deck(tmp_path).read_bytes()
    report = _report_of(original, tmp_path)
    first = next(s for s in report.spans if s.text == "[en] Le chiffre d'affaires augmente.")
    second = report.spans[report.spans.index(first) + 1]
    merged = first.model_copy(update={"end": second.end, "text": "[en] Both together."})
    spans = [merged if s is first else s for s in report.spans if s is not second]
    data = translated_pptx(report.model_copy(update={"spans": spans}), original)
    assert [p.text for p in _body(data)] == ["[en] Both together.", "", ""]


def test_a_right_to_left_translation_marks_its_paragraphs(tmp_path):
    original = deck(tmp_path).read_bytes()
    data = translated_pptx(_report_of(original, tmp_path, target_lang="ar"), original)
    assert {p._p.pPr.get("rtl") for p in _body(data)[:2]} == {"1"}
    assert _body(data)[2]._p.pPr is None  # the empty paragraph was not read


def test_only_the_file_that_was_translated_can_be_written_back(tmp_path):
    original = deck(tmp_path).read_bytes()
    report = _report_of(original, tmp_path)
    as_word = report.model_copy(
        update={"document": report.document.model_copy(update={"format": "docx"})}
    )
    with pytest.raises(ExportError, match="only a translation of a PowerPoint file"):
        translated_pptx(as_word, original)
    with pytest.raises(ExportError, match="stored copy of source.pptx is not the file"):
        translated_pptx(report, original + b"x")
    fewer = report.model_copy(update={"blocks": report.blocks[1:]})
    with pytest.raises(ExportError, match="does not match the text that was translated"):
        translated_pptx(fewer, original)


def test_a_file_that_cannot_be_read_back_says_so(tmp_path):
    for data, message in (
        (OLE_HEADER, "source.pptx is password-protected"),
        (b"text", "source.pptx is not a readable PowerPoint file"),
        (_zip_of({"hello.txt": "hi"}), r"source.pptx is not a readable PowerPoint file \("),
    ):
        report = translated_report([], data, fmt="pptx")
        with pytest.raises(ExportError, match=message):
            translated_pptx(report, data)


def _zip_of(files: dict[str, str]) -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as z:
        for name, text in files.items():
            z.writestr(name, text)
    return out.getvalue()


def test_untyped_shapes_ink_and_fields_come_back(tmp_path):
    original = odd_deck(tmp_path).read_bytes()
    data = translated_pptx(_report_of(original, tmp_path), original)
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        slide = z.read("ppt/slides/slide1.xml").decode("utf-8")
    assert "[en] Bonjour" in slide and "[en] Fin" in slide
    assert "<p:contentPart" in slide
    assert slide.count("<a:fld ") == 2
    assert "<a:t>Page </a:t>" in slide  # the paragraph with the field is as it was


def _xml_parts(data: bytes) -> dict[str, bytes]:
    """Every part of a package: XML canonicalized (python-pptx writes it again), the rest as
    it is."""
    out = {}
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        for name in z.namelist():
            raw = z.read(name)
            is_xml = name.endswith((".xml", ".rels"))
            out[name] = etree.tostring(etree.fromstring(raw), method="c14n") if is_xml else raw
    return out


def _alt_of(data: bytes) -> list[tuple[str | None, str | None]]:
    """Every shape's (title, description), slide by slide."""
    prs = Presentation(io.BytesIO(data))
    return [
        (c.get("title"), c.get("descr"))
        for slide in prs.slides
        for c in slide.shapes._spTree.iter(qn("p:cNvPr"))
    ]


def test_alt_text_is_written_back_in_place_and_nothing_else_changes(tmp_path):
    """CGL-197: each picture's translated description and title replace the original ones;
    every other part of the deck, and everything else on its slides, stays as it was."""
    original = alt_deck(tmp_path).read_bytes()
    data = translated_pptx(_report_of(original, tmp_path), original)
    assert _alt_of(data) == [
        (None, None),  # the slide's shape tree
        (None, None),  # the text box
        ("[en] Le chat", "[en] Un chat dort\nsur un toit rouge."),
        (None, "image.png"),  # a file name is no description
        (None, "Une bordure"),  # decorative
        (None, "  "),
        (None, "[en] Deux logos"),
        (None, "[en] Le logo de la ville"),
        (None, None),
        (None, "[en] Une photo de la mairie"),
    ]
    before, after = _xml_parts(original), _xml_parts(data)
    assert before.keys() == after.keys()
    slides = {"ppt/slides/slide1.xml", "ppt/slides/slide2.xml"}
    notes = {n for n in before if n.startswith("ppt/notesSlides/notesSlide")}
    assert {n for n in before if before[n] != after[n]} == slides | notes
    # on the slides, only the alt text and the text box's words changed
    for name in sorted(slides):
        tree = etree.fromstring(zipfile.ZipFile(io.BytesIO(original)).read(name))
        out = etree.fromstring(zipfile.ZipFile(io.BytesIO(data)).read(name))
        for c, translated in zip(tree.iter(qn("p:cNvPr")), out.iter(qn("p:cNvPr")), strict=True):
            for attr in ("title", "descr"):
                if translated.get(attr) is not None:
                    c.set(attr, translated.get(attr))
        for t, translated in zip(tree.iter(qn("a:t")), out.iter(qn("a:t")), strict=True):
            t.text = translated.text
        assert etree.tostring(tree, method="c14n") == etree.tostring(out, method="c14n")


def test_alt_text_without_a_translation_keeps_its_original_words(tmp_path):
    """An alt text whose passage has no translation is never left empty."""
    original = alt_deck(tmp_path).read_bytes()
    report = _report_of(original, tmp_path)
    spans = [s for s in report.spans if s.text != "[en] Le logo de la ville"]
    blank = [
        s.model_copy(update={"text": " "}) if s.text == "[en] Deux logos" else s for s in spans
    ]
    data = translated_pptx(report.model_copy(update={"spans": blank}), original)
    descriptions = [d for _, d in _alt_of(data)]
    assert "Le logo de la ville" in descriptions
    assert "Deux logos" in descriptions


def test_a_run_from_before_alt_text_was_read_still_downloads(tmp_path):
    """A deck translated before CGL-197 has no alt text blocks: its download still works, and
    the alt text stays as written. A missing paragraph, or an alt text block the deck does not
    have, is still refused."""
    original = alt_deck(tmp_path).read_bytes()
    report = _report_of(original, tmp_path)
    old_blocks = [b for b in report.blocks if b.kind is not BlockKind.ALT_TEXT]
    old = report.model_copy(update={"blocks": old_blocks})
    data = translated_pptx(old, original)
    assert _alt_of(data)[2] == ("Le chat", "Un chat dort\nsur un toit rouge.")
    assert Presentation(io.BytesIO(data)).slides[0].shapes[0].text_frame.text == "[en] Bonjour"
    with pytest.raises(ExportError, match="does not match the text that was translated"):
        translated_pptx(report.model_copy(update={"blocks": report.blocks[1:]}), original)
    stray = report.blocks[1].model_copy(
        update={
            "provenance": report.blocks[1].provenance.model_copy(
                update={"locator": "slide 1, shape 99, alt text"}
            )
        }
    )
    with pytest.raises(ExportError, match="does not match the text that was translated"):
        translated_pptx(
            report.model_copy(
                update={"blocks": [stray if b is report.blocks[1] else b for b in report.blocks]}
            ),
            original,
        )


async def test_a_run_translates_alt_text_as_passages_of_its_own(
    tmp_path, make_config, fake_backend
):
    """CGL-197, end to end: each alt text is a passage of its own, never joined with the
    slide's text, and comes back translated in place."""
    path = alt_deck(tmp_path)
    original = path.read_bytes()
    report = await _translate(path, make_config(), fake_backend)
    alt = {b.id for b in report.blocks if b.kind is BlockKind.ALT_TEXT}
    block_of = {s.id: s.block_id for s in report.segments}
    for span in report.spans:
        blocks = {block_of[span.start], block_of[span.end]}
        assert len(blocks) == 1 or not blocks & alt  # never joined with another block
    data = translated_pptx(report, original)
    assert _alt_of(data)[2] == ("[en] Le chat", "[en] Un chat dort\nsur un toit rouge.")


_C = "{http://schemas.openxmlformats.org/drawingml/2006/chart}"
_A = "{http://schemas.openxmlformats.org/drawingml/2006/main}"


def _chart_strings(xml: bytes) -> list[str]:
    """Every text of a chart or a diagram, paragraph by paragraph, then every value it caches."""
    root = etree.fromstring(xml)
    paragraphs = ["".join(t.text or "" for t in p.iter(f"{_A}t")) for p in root.iter(f"{_A}p")]
    return [p for p in paragraphs if p] + [v.text for v in root.iter(f"{_C}v")]


def _skeleton(xml: bytes) -> bytes:
    """A chart or diagram part without its words: no runs or line breaks, and no text in a
    cache of words (numbers stay)."""
    root = etree.fromstring(xml)
    for p in root.iter(f"{_A}p"):
        for child in list(p):
            if child.tag in (f"{_A}r", f"{_A}br"):
                p.remove(child)
    for v in root.iter(f"{_C}v"):
        if v.getparent().getparent().tag != f"{_C}numCache":
            v.text = ""
    return etree.tostring(root, method="c14n")


def test_chart_and_diagram_text_is_written_back_and_nothing_else_changes(tmp_path):
    """CGL-201: a chart's titles, data label, series names and categories (in every series that
    repeats them) and a diagram's text, in its data model and in the drawing PowerPoint caches,
    come back translated; numbers, number formats and every other part stay as they were."""
    original = chart_deck(tmp_path).read_bytes()
    data = translated_pptx(_report_of(original, tmp_path), original)
    before, after = _xml_parts(original), _xml_parts(data)
    assert before.keys() == after.keys()
    changed = {n for n in before if before[n] != after[n]}
    assert changed == {
        "ppt/slides/slide1.xml",
        "ppt/charts/chart1.xml",
        "ppt/charts/chart2.xml",
        "ppt/diagrams/data20.xml",
        "ppt/diagrams/drawing20.xml",
    }
    with zipfile.ZipFile(io.BytesIO(original)) as a, zipfile.ZipFile(io.BytesIO(data)) as b:
        parts = {n: (a.read(n), b.read(n)) for n in changed}
    for name in changed - {"ppt/slides/slide1.xml"}:
        assert _skeleton(parts[name][0]) == _skeleton(parts[name][1])
    assert _chart_strings(parts["ppt/charts/chart1.xml"][1]) == [
        "[en] Ventes par région",
        "[en] Record",
        "[en] Région",
        "[en] Part",
        "[en] Ventes",
        *("[en] Nord", "[en] Sud", "2026"),
        *("0.1", "0.2", "0.3"),
        "[en] Coûts",
        *("[en] Nord", "[en] Sud", "2026"),
        *("0.05", "0.1", "0.2"),
    ]
    assert _chart_strings(parts["ppt/charts/chart2.xml"][1]) == [
        "[en] Habitants",
        *("[en] Lille", "[en] Amiens", "[en] Nice", "[en] Nord", "[en] Sud"),
        *("1", "2", "3"),
    ]
    assert _chart_strings(parts["ppt/diagrams/data20.xml"][1]) == [
        "[en] Planifier",
        "[en] Agir vite",
        "[en] 2026",
    ]
    assert _chart_strings(parts["ppt/diagrams/drawing20.xml"][1]) == [
        "[en] Planifier",
        "[en] Agir vite",
        "[en] 2026",
    ]
    chart = next(s for s in Presentation(io.BytesIO(data)).slides[0].shapes if s.has_chart).chart
    assert chart.chart_title.text_frame.text == "[en] Ventes par région"
    assert chart.plots[0].series[0].values == (0.1, 0.2, 0.3)
    assert chart.plots[0].series[0].name == "[en] Ventes"


def test_chart_and_diagram_text_keep_their_formatting(tmp_path):
    """A bold word of a data label or of a diagram's point stays bold in the translation, in
    the drawing PowerPoint caches of the diagram too, which keeps its own size."""
    original = chart_deck(tmp_path).read_bytes()
    report = _report_of(original, tmp_path)
    bold = [InlineMark(start=0, end=3, kind=MarkKind.BOLD)]
    spans = [
        s.model_copy(
            update={"text": "Act fast", "formatting": SpanFormatting(text="Act fast", marks=bold)}
        )
        if s.text == "[en] Agir vite"
        else s
        for s in report.spans
    ]
    data = translated_pptx(report.model_copy(update={"spans": spans}), original)
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        drawing = etree.fromstring(z.read("ppt/diagrams/drawing20.xml"))
        model = etree.fromstring(z.read("ppt/diagrams/data20.xml"))
    for root in (model, drawing):
        runs = [
            (r.findtext(f"{_A}t"), r.find(f"{_A}rPr").get("b"))
            for p in root.iter(f"{_A}p")
            for r in p.iter(f"{_A}r")
            if r.findtext(f"{_A}t") in ("Act", " fast")
        ]
        assert runs == [("Act", "1"), (" fast", None)]
    sizes = {r.get("sz") for r in drawing.iter(f"{_A}rPr")}
    assert sizes == {"2400"}


def test_a_paragraph_with_a_field_in_a_diagrams_drawing_keeps_it(tmp_path):
    """A paragraph of the drawing PowerPoint caches of a diagram that holds a field is left as
    it is, even when its other words are a translated paragraph's (CGL-201)."""
    source = chart_deck(tmp_path).read_bytes()
    name = "ppt/diagrams/drawing20.xml"
    field = (
        '<a:fld id="{B6F15528-21DE-4FAA-801E-634DDDAF4B2B}" type="slidenum"><a:t>1</a:t></a:fld>'
    )
    out = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(source)) as a, zipfile.ZipFile(out, "w") as b:
        for info in a.infolist():
            raw = a.read(info)
            if info.filename == name:
                raw = raw.replace(b"<a:p><a:r>", f"<a:p>{field}<a:r>".encode(), 1)
            b.writestr(info, raw)
    original = out.getvalue()
    data = translated_pptx(_report_of(original, tmp_path), original)
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        drawing = z.read(name).decode("utf-8")
    assert drawing.count("<a:fld ") == 1
    assert "<a:t>Planifier</a:t>" in drawing  # its words stay with their field
    assert "<a:t>[en] 2026</a:t>" in drawing  # the other shapes take their translation


def test_chart_and_diagram_text_without_a_translation_keep_their_words(tmp_path):
    original = chart_deck(tmp_path).read_bytes()
    report = _report_of(original, tmp_path)
    keep = {"[en] Ventes par région", "[en] Coûts", "[en] Planifier"}
    spans = [s for s in report.spans if s.text not in keep]
    data = translated_pptx(report.model_copy(update={"spans": spans}), original)
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        chart = _chart_strings(z.read("ppt/charts/chart1.xml"))
        drawing = _chart_strings(z.read("ppt/diagrams/drawing20.xml"))
    assert chart[0] == "Ventes par région"
    assert "Coûts" in chart
    assert drawing[:2] == ["Planifier", "[en] Agir vite"]


def test_a_run_from_before_chart_text_was_read_still_downloads(tmp_path):
    """A deck translated before CGL-201 has no chart or diagram blocks: its download works and
    the charts and diagrams keep their words; a chart block the deck does not have is refused."""
    original = chart_deck(tmp_path).read_bytes()
    report = _report_of(original, tmp_path)
    own = (BlockKind.CHART_TEXT, BlockKind.DIAGRAM_TEXT)
    old = report.model_copy(update={"blocks": [b for b in report.blocks if b.kind not in own]})
    data = translated_pptx(old, original)
    before, after = _xml_parts(original), _xml_parts(data)
    assert {n for n in before if before[n] != after[n]} == {"ppt/slides/slide1.xml"}
    stray = report.blocks[1].model_copy(
        update={
            "provenance": report.blocks[1].provenance.model_copy(
                update={"locator": "slide 1, shape 3, chart text 9, paragraph 1"}
            )
        }
    )
    blocks = [stray if b is report.blocks[1] else b for b in report.blocks]
    with pytest.raises(ExportError, match="does not match the text that was translated"):
        translated_pptx(report.model_copy(update={"blocks": blocks}), original)


@pytest.mark.parametrize("how", sorted(BROKEN_CHARTS))
def test_a_deck_with_a_chart_it_does_not_hold_still_downloads(tmp_path, how):
    """CGL-201: a chart whose frame names a part the deck does not hold is passed over in the
    download as in the reading; the rest is written back, and so is a run of the deck from
    before charts and diagrams were read."""
    original = broken_chart_deck(tmp_path, how).read_bytes()
    report = _report_of(original, tmp_path)
    data = translated_pptx(report, original)
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        assert "[en] Bonjour" in z.read("ppt/slides/slide1.xml").decode("utf-8")
        assert "[en] Habitants" in z.read("ppt/charts/chart2.xml").decode("utf-8")
        assert "[en] Planifier" in z.read("ppt/diagrams/data20.xml").decode("utf-8")
    own = (BlockKind.CHART_TEXT, BlockKind.DIAGRAM_TEXT)
    old = report.model_copy(update={"blocks": [b for b in report.blocks if b.kind not in own]})
    data = translated_pptx(old, original)
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        assert "[en] Bonjour" in z.read("ppt/slides/slide1.xml").decode("utf-8")
        assert "[en] Habitants" not in z.read("ppt/charts/chart2.xml").decode("utf-8")


def _a_texts(data: bytes, name: str) -> list[str]:
    root = etree.fromstring(zipfile.ZipFile(io.BytesIO(data)).read(name))
    return [t.text for t in root.iter(qn("a:t"), qn("p:text"))]


def _entries(data: bytes, name: str) -> set[bytes]:
    root = etree.fromstring(zipfile.ZipFile(io.BytesIO(data)).read(name))
    return {etree.tostring(e, method="c14n") for e in root}


_COMMENTS = "ppt/comments/comment1.xml"
_MODERN = "ppt/comments/modernComment_100_1.xml"


def test_comments_and_footers_are_written_back_and_nothing_else_changes(tmp_path):
    """CGL-202: comments and replies, the master's and layout's footers and a slide's date with
    words get their translation in place; every other part, and everything else in the parts
    that change, stays as it was."""
    original = comments_deck(tmp_path).read_bytes()
    data = translated_pptx(_report_of(original, tmp_path), original)
    assert _a_texts(data, _COMMENTS) == ["[en] Vérifier le titre.", "42"]
    assert _a_texts(data, _MODERN) == [
        "[en] D'accord.",
        "[en] Le chiffre est faux.",
        "Voir page 3.",  # now the second line of the first paragraph
        "@Paul tu peux voir ?",  # mentions someone
    ]
    modern = etree.fromstring(zipfile.ZipFile(io.BytesIO(data)).read(_MODERN))
    body = modern.find(".//{*}cm/{*}txBody")
    assert len(body.findall(qn("a:p"))) == 1 and len(body.find(qn("a:p")).findall(qn("a:br"))) == 1
    assert body.find(f"{qn('a:p')}/{qn('a:r')}/{qn('a:rPr')}").get("lang") == "fr-FR"
    before, after = _xml_parts(original), _xml_parts(data)
    assert before.keys() == after.keys()
    changed = {n for n in before if before[n] != after[n]}
    types = "[Content_Types].xml"  # python-pptx writes its entries again, in its own order
    assert _entries(original, types) == _entries(data, types)
    assert changed - {types} == {
        "ppt/slides/slide1.xml",
        "ppt/slideMasters/slideMaster1.xml",
        "ppt/slideLayouts/slideLayout7.xml",
        _COMMENTS,
        _MODERN,
    }
    for name in ("ppt/slideMasters/slideMaster1.xml", "ppt/slideLayouts/slideLayout7.xml"):
        texts = [t for t in _a_texts(data, name) if t.startswith("[en]")]
        assert texts == ["[en] Confidentiel" if "Master" in name else "[en] Usage interne"]
        tree = etree.fromstring(zipfile.ZipFile(io.BytesIO(original)).read(name))
        out = etree.fromstring(zipfile.ZipFile(io.BytesIO(data)).read(name))
        for t, translated in zip(tree.iter(qn("a:t")), out.iter(qn("a:t")), strict=True):
            t.text = translated.text
        assert etree.tostring(tree, method="c14n") == etree.tostring(out, method="c14n")
    slide = Presentation(io.BytesIO(data)).slides[0]
    assert [s.text_frame.text for s in slide.shapes] == [
        "[en] Bonjour",
        "[en] Brouillon de décembre",
        "7",  # no words
    ]


def test_a_comment_without_a_translation_keeps_its_words(tmp_path):
    original = comments_deck(tmp_path).read_bytes()
    report = _report_of(original, tmp_path)
    spans = [s for s in report.spans if s.text != "[en] D'accord."]
    data = translated_pptx(report.model_copy(update={"spans": spans}), original)
    assert _a_texts(data, _MODERN)[0] == "D'accord."


def test_a_run_from_before_comments_and_footers_were_read_still_downloads(tmp_path):
    """A deck translated before CGL-202 has no blocks for its comments, footers or a slide's
    date: its download still works and leaves them as written."""
    original = comments_deck(tmp_path).read_bytes()
    report = _report_of(original, tmp_path)
    old = report.model_copy(update={"blocks": report.blocks[:1]})
    data = translated_pptx(old, original)
    for name in (_COMMENTS, _MODERN):
        assert _a_texts(data, name) == _a_texts(original, name)
    slide = Presentation(io.BytesIO(data)).slides[0]
    assert slide.shapes[1].text_frame.text == "Brouillon de décembre"
    assert "Confidentiel" in _a_texts(data, "ppt/slideMasters/slideMaster1.xml")


def test_a_slide_with_a_chart_a_diagram_and_comments_writes_each_part_once(tmp_path):
    """CGL-201 with CGL-202: the charts and the diagram (saved by python-pptx) and the comments
    (written after it) all come back translated, and no other part changes."""
    original = chart_comments_deck(tmp_path).read_bytes()
    report = _report_of(original, tmp_path)
    kinds = [b.kind for b in report.blocks]
    assert kinds.index(BlockKind.COMMENT) > max(
        i for i, k in enumerate(kinds) if k in (BlockKind.CHART_TEXT, BlockKind.DIAGRAM_TEXT)
    )
    data = translated_pptx(report, original)
    before, after = _xml_parts(original), _xml_parts(data)
    assert before.keys() == after.keys()
    types = "[Content_Types].xml"
    assert _entries(original, types) == _entries(data, types)
    changed = {n for n in before if before[n] != after[n]} - {types}
    assert changed == {
        "ppt/slides/slide1.xml",
        "ppt/charts/chart1.xml",
        "ppt/charts/chart2.xml",
        "ppt/diagrams/data20.xml",
        "ppt/diagrams/drawing20.xml",
        _COMMENTS,
        _MODERN,
    }
    assert _a_texts(data, _COMMENTS) == ["[en] Vérifier le titre.", "42"]
    assert _a_texts(data, _MODERN)[:2] == ["[en] D'accord.", "[en] Le chiffre est faux."]
    assert _chart_strings(after["ppt/charts/chart1.xml"])[0] == "[en] Ventes par région"
    assert _chart_strings(after["ppt/diagrams/drawing20.xml"])[0] == "[en] Planifier"
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        assert len(z.namelist()) == len(set(z.namelist()))  # no part written twice


def test_a_run_with_comments_but_from_before_chart_text_was_read_still_downloads(tmp_path):
    """A deck translated after CGL-202 but before CGL-201 has comment blocks and none for its
    charts or diagram: the comments come back translated and the charts keep their words."""
    original = chart_comments_deck(tmp_path).read_bytes()
    report = _report_of(original, tmp_path)
    drawn = (BlockKind.CHART_TEXT, BlockKind.DIAGRAM_TEXT)
    old = report.model_copy(update={"blocks": [b for b in report.blocks if b.kind not in drawn]})
    data = translated_pptx(old, original)
    assert _a_texts(data, _COMMENTS)[0] == "[en] Vérifier le titre."
    before, after = _xml_parts(original), _xml_parts(data)
    for name in ("ppt/charts/chart1.xml", "ppt/diagrams/data20.xml"):
        assert before[name] == after[name]


def test_a_paragraph_without_a_translation_keeps_its_words(tmp_path):
    """CGL-273: it is not left empty, and nothing about it changes."""
    original = deck(tmp_path).read_bytes()
    report = _report_of(original, tmp_path, target_lang="ar")
    spans = [
        s.model_copy(update={"text": " "}) if "Le chiffre d'affaires" in s.text else s
        for s in report.spans
    ]
    report = report.model_copy(update={"spans": spans})
    body, before = _body(translated_pptx(report, original)), _body(original)
    assert etree.tostring(body[0]._p) == etree.tostring(before[0]._p)
    assert body[1].text.startswith("[en] ")
    [notice] = kept_notices("pptx", report.blocks, report.segments, report.spans)
    assert notice.code is FlagCode.KEPT_IN_SAME_FILE
    where = notice.explanation.split("words: ")[1].split(". It has")[0]
    assert where.startswith('"Le chiffre d\'affaires augmente." (slide 2')
    assert notice.explanation == (
        f"In the PowerPoint file download, 1 paragraph keeps its original words: {where}. It has "
        "a part that was not translated. The other downloads have what was translated."
    )


def test_a_paragraph_that_shares_a_passage_with_an_untranslated_one_keeps_its_words(tmp_path):
    original = deck(tmp_path).read_bytes()
    report = _report_of(original, tmp_path)
    first = next(s for s in report.spans if s.text == "[en] Le chiffre d'affaires augmente.")
    second = report.spans[report.spans.index(first) + 1]
    merged = first.model_copy(update={"end": second.end, "text": ""})
    spans = [merged if s is first else s for s in report.spans if s is not second]
    report = report.model_copy(update={"spans": spans})
    data = translated_pptx(report, original)
    assert [p.text for p in _body(data)] == [p.text for p in _body(original)]
    [notice] = kept_notices("pptx", report.blocks, report.segments, report.spans)
    assert "2 paragraphs keep their original words" in notice.explanation


def test_two_lines_of_a_paragraph_stay_two_lines(tmp_path):
    """CGL-273: the break between two passages comes back as a line break."""
    original = deck(tmp_path).read_bytes()
    report = _report_of(original, tmp_path)
    block = next(b for b in report.blocks if b.text == "Le chat voit ici\nDeuxième ligne.")
    segment = next(s for s in report.segments if s.block_id == block.id)
    lines = [
        Segment(id=f"{segment.id}{x}", block_id=block.id, start=a, end=a + len(t), text=t)
        for x, a, t in (("a", 0, "Le chat voit ici"), ("b", 17, "Deuxième ligne."))
    ]
    at, n = report.segments.index(segment), 0
    segments = [*report.segments[:at], *lines, *report.segments[at + 1 :]]
    n = next(i for i, s in enumerate(report.spans) if s.start == segment.id)
    two = [make_span(f"q{s.id}", s.id, s.id, f"[en] {s.text}") for s in lines]
    spans = [*report.spans[:n], *two, *report.spans[n + 1 :]]
    report = report.model_copy(update={"segments": segments, "spans": spans})
    paragraph = _body(translated_pptx(report, original))[1]
    assert paragraph.text == "[en] Le chat voit ici\v[en] Deuxième ligne."


def test_text_with_a_part_not_translated_is_not_cut_short(tmp_path):
    """CGL-273: a comment and a picture's description."""
    for builder, text, first in (
        (alt_deck, "Le logo de la ville", "Le logo"),
        (chart_deck, "Agir vite", "Agir"),
    ):
        folder = tmp_path / builder.__name__
        folder.mkdir()
        original = builder(folder).read_bytes()
        report = halved(_report_of(original, folder), text, first)
        with zipfile.ZipFile(io.BytesIO(translated_pptx(report, original))) as z:
            written = b"".join(z.read(n) for n in z.namelist() if n.endswith(".xml")).decode()
        if builder is chart_deck:
            written = re.sub("<[^>]+>", "", written)
        assert text in written and f"[en] {first}" not in written
        [notice] = kept_notices("pptx", report.blocks, report.segments, report.spans)
        assert f'"{text}"' in notice.explanation
