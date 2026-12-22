"""CGL-241: text in pictures inside Word, PowerPoint and PDF files, read by the ocr role's
model."""

import io
import struct
import zipfile
import zlib
from datetime import UTC, datetime
from types import SimpleNamespace

import docx
import pytest
from docx.oxml import parse_xml
from docx.oxml.ns import nsdecls, qn
from lxml import etree
from PIL import Image
from pptx import Presentation
from pptx.util import Inches

from coglossa.export.docx import bilingual_docx, clean_docx
from coglossa.export.html import render_html
from coglossa.export.pptx import translated_pptx
from coglossa.ingest import docx as docx_ingest
from coglossa.ingest import pdf as pdf_ingest
from coglossa.ingest import pptx as pptx_ingest
from coglossa.ingest import registry
from coglossa.ingest.base import UNREAD_PREFIX, IngestError
from coglossa.ingest.docx import DocxIngestor
from coglossa.ingest.pdf import NeedsOCRError, PdfIngestor
from coglossa.ingest.pictures import (
    PdfPicture,
    PictureError,
    PictureTooLarge,
    picture_key,
    picture_size,
    render_embedded,
)
from coglossa.ingest.pptx import PptxIngestor
from coglossa.ingest.registry import ingest_file, ingest_with_pictures
from coglossa.llm.types import PermanentBackendError, TransientBackendError
from coglossa.pipeline import RunOptions, run_document
from coglossa.schema import BlockKind, FlagCode, Region, Report
from coglossa.stages.context import StageContext
from coglossa.stages.ocr import READ_FROM_PICTURE, UNREADABLE, read_file
from coglossa.testing.pdf import Pictured, make_pdf
from coglossa.testing.pictures import BLUE, GREEN, GREY, PAGE_TEXTS, RED, jpeg_scan, solid
from tests.conftest import BASE_CONFIG, build_config
from tests.ingest.docx_parts import (
    add_run_xml,
    drawing_xml,
    member_group_xml,
    member_picture_xml,
    member_shape_xml,
)

OCR_MODELS = {**BASE_CONFIG["models"], "vision": {"backend": "fake", "context_window": 32768}}
OCR_ROLES = {**BASE_CONFIG["roles"], "ocr": {"model": "vision"}}
BLUE_READ = "Il pleut depuis ce matin.\nNous partirons demain."  # its paragraphs, one passage
_DECORATIVE = (
    '<a:extLst xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main">'
    '<a:ext uri="{C183D7F6-B498-43B3-948B-1728B52AA6E4}">'
    '<adec:decorative xmlns:adec="http://schemas.microsoft.com/office/drawing/2017/decorative" '
    'val="1"/></a:ext></a:extLst>'
)


def ocr_config(**overrides):
    return build_config(models=OCR_MODELS, roles=OCR_ROLES, **overrides)


@pytest.fixture
def ctx(make_runner):
    cfg = ocr_config()
    return StageContext(cfg=cfg, runner=make_runner(cfg), target_lang="en")


def _requests(fake_backend):
    return [r for r in fake_backend.requests if any(m.images for m in r.messages)]


def _kinds(doc):
    return [(b.id, str(b.kind), b.text, b.provenance.from_picture) for b in doc.blocks]


def _docx(tmp_path, build, name="rapport.docx"):
    d = docx.Document()
    build(d)
    path = tmp_path / name
    d.save(str(path))
    return path


def _picture(paragraph, colour, size=(200, 280)):
    paragraph.add_run().add_picture(io.BytesIO(solid(colour, size)))
    return paragraph._p.xpath(".//pic:pic")[-1]


def _png_claiming(width: int, height: int) -> bytes:
    """A PNG whose header says it is `width` x `height` pixels; it holds one row."""

    def chunk(kind: bytes, data: bytes) -> bytes:
        return (
            struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))
        )

    header = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    rows = zlib.compress(b"\x00" + b"\x00" * 3 * width)
    return (
        b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) + chunk(b"IDAT", rows) + chunk(b"IEND", b"")
    )


def _ppm() -> bytes:
    out = io.BytesIO()
    Image.new("RGB", (200, 280), RED).save(out, "PPM")
    return out.getvalue()


def _set_blob(paragraph, data: bytes) -> None:
    """The picture `paragraph` shows holds `data` instead (a format Word may store)."""
    rid = paragraph._p.xpath(".//a:blip/@r:embed")[0]
    paragraph.part.related_parts[rid]._blob = data


# ------------------------------------------------------------------ Word


async def test_a_picture_in_a_word_file_is_read_in_place(tmp_path, ctx, fake_backend):
    def build(d):
        d.add_paragraph("Avant.")
        d.add_picture(io.BytesIO(solid(RED)))
        d.add_paragraph("Après.")

    doc = await read_file(_docx(tmp_path, build), ctx)
    assert _kinds(doc) == [
        ("b1", "paragraph", "Avant.", False),
        ("b2", "picture_text", "Le chat dort sur le tapis.", True),
        ("b3", "paragraph", "Après.", False),
    ]
    picture = doc.blocks[1].provenance
    assert (picture.index, picture.locator, picture.separate) == (1, "image 1", True)
    assert doc.notices == []
    requests = _requests(fake_backend)
    assert len(requests) == 1
    prompt = requests[0].messages[0].content
    assert "a picture inside a document (image 1)" in prompt and UNREADABLE in prompt
    record = ctx.runner.log.records[0]
    assert (record.role, record.prompt_id) == ("ocr", "ocr_picture")


async def test_a_pictures_text_comes_after_its_alt_text_and_keeps_its_cell(tmp_path, ctx):
    def build(d):
        cell = d.add_table(rows=1, cols=2).cell(0, 1)
        cell.paragraphs[0].text = "Dans la table."
        _picture(cell.add_paragraph(), BLUE)
        doc_pr = cell._tc.xpath(".//wp:docPr")[0]
        doc_pr.set("descr", "Une affiche")

    doc = await read_file(_docx(tmp_path, build), ctx)
    assert [(str(b.kind), b.text, b.provenance.locator) for b in doc.blocks] == [
        ("table_cell", "Dans la table.", "table 1 row 1 col 2"),
        ("alt_text", "Une affiche", "table 1 row 1 col 2, picture 1, alt text"),
        ("picture_text", BLUE_READ, "table 1 row 1 col 2, image 1"),
    ]
    cell = doc.blocks[2].provenance.cell
    assert cell is not None and (cell.row, cell.col) == (1, 2)


async def test_a_word_file_whose_only_text_is_in_a_picture_is_read(tmp_path, ctx):
    doc = await read_file(_docx(tmp_path, lambda d: d.add_picture(io.BytesIO(solid(GREEN)))), ctx)
    assert _kinds(doc) == [("b1", "picture_text", PAGE_TEXTS[GREEN], True)]


async def test_a_word_file_with_no_text_anywhere_is_still_refused(tmp_path, ctx):
    path = _docx(tmp_path, lambda d: d.add_picture(io.BytesIO(solid(GREY))))
    with pytest.raises(IngestError) as e:
        await read_file(path, ctx)
    assert str(e.value) == (
        f"rapport.docx contains no translatable text. {UNREAD_PREFIX}1 picture in which no "
        "text could be read (image 1)."
    )
    assert not e.value.retryable


async def test_a_file_whose_only_picture_the_model_failed_on_may_be_retried(
    tmp_path, ctx, fake_backend
):
    # as a scanned page the model failed on (CGL-170): a model set up again may read it
    fake_backend.script("picture", PermanentBackendError("fake: HTTP 400: bad image"))
    path = _docx(tmp_path, lambda d: d.add_picture(io.BytesIO(solid(GREEN))))
    with pytest.raises(IngestError, match="contains no translatable text. ") as e:
        await read_file(path, ctx)
    assert e.value.retryable


async def test_decorative_tiny_and_unreadable_pictures(tmp_path, ctx, fake_backend):
    def build(d):
        d.add_paragraph("Texte.")
        decorative = _picture(d.add_paragraph(), RED)
        doc_pr = decorative.getparent().getparent().getparent().find(qn("wp:docPr"))
        doc_pr.append(etree.fromstring(_DECORATIVE))
        _picture(d.add_paragraph(), RED, (20, 280))  # too narrow to hold text
        _picture(d.add_paragraph(), RED, (90, 100))  # too few pixels
        _picture(d.add_paragraph(), GREY)  # a photo without words

    doc = await read_file(_docx(tmp_path, build), ctx)
    assert [b.text for b in doc.blocks] == ["Texte."]
    assert doc.notices == [f"{UNREAD_PREFIX}1 picture in which no text could be read (image 3)."]
    assert len(_requests(fake_backend)) == 1  # only the grey one is sent


async def test_old_style_and_linked_pictures_are_named(tmp_path, ctx, fake_backend):
    def build(d):
        p = d.add_paragraph("Texte.")
        p._p.append(
            parse_xml(
                f"<w:r {nsdecls('w', 'r')} xmlns:v='urn:schemas-microsoft-com:vml'><w:pict>"
                "<v:shape><v:imagedata r:id='rId99'/></v:shape></w:pict></w:r>"
            )
        )
        _picture(d.add_paragraph(), RED)
        blip = d.paragraphs[-1]._p.xpath(".//a:blip")[0]
        blip.set(qn("r:link"), blip.get(qn("r:embed")))
        del blip.attrib[qn("r:embed")]

    doc = await read_file(_docx(tmp_path, build), ctx)
    assert [b.text for b in doc.blocks] == ["Texte."]
    assert doc.notices == [
        f"{UNREAD_PREFIX}2 pictures in old-style markup or linked from another file "
        "(image 1; image 2)."
    ]
    assert _requests(fake_backend) == []


def _stored(paragraph, colour) -> str:
    """The relationship of a picture stored in the file, for markup that shows it."""
    return paragraph.part.get_or_add_image(io.BytesIO(solid(colour)))[0]


def _found(path):
    """What each picture found is (its colour), and where."""
    colours = {picture_key(solid(c)): c for c in (RED, BLUE, GREEN, GREY)}
    doc, found = docx_ingest.read_with_pictures(path)
    assert doc == DocxIngestor().ingest(path)  # the blocks are the same without an ocr role
    return [(None if p.key is None else colours[p.key], p.locator, p.after) for p in found]


async def test_pictures_in_a_word_group_and_canvas_are_read(tmp_path, ctx, fake_backend):
    def build(d):
        p = d.add_paragraph("Avant.")
        red, blue = _stored(p, RED), _stored(p, BLUE)
        group = member_group_xml(
            member_picture_xml(red) + member_group_xml(member_picture_xml(blue)), tag="wgp"
        )
        add_run_xml(p, drawing_xml(group, descr="Deux affiches", old=red))
        p = d.add_paragraph("Entre.")
        green = member_picture_xml(_stored(p, GREEN))
        add_run_xml(p, drawing_xml(f"<wpc:wpc><wpc:bg/><wpc:whole/>{green}</wpc:wpc>"))
        d.add_paragraph("Après.")

    doc = await read_file(_docx(tmp_path, build), ctx)
    assert [(str(b.kind), b.text, b.provenance.locator) for b in doc.blocks] == [
        ("paragraph", "Avant.", None),
        ("alt_text", "Deux affiches", "picture 1, alt text"),
        ("picture_text", PAGE_TEXTS[RED], "image 1"),
        ("picture_text", BLUE_READ, "image 2"),
        ("paragraph", "Entre.", None),
        ("picture_text", PAGE_TEXTS[GREEN], "image 3"),
        ("paragraph", "Après.", None),
    ]
    assert doc.notices == []
    assert len(_requests(fake_backend)) == 3


def test_a_word_shapes_picture_fill_is_found(tmp_path):
    def build(d):
        p = d.add_paragraph("Texte.")
        add_run_xml(p, drawing_xml(member_shape_xml(_stored(p, RED))))  # a shape on its own
        filled = member_shape_xml(_stored(p, BLUE)) + member_shape_xml()  # one has no fill
        add_run_xml(p, drawing_xml(member_group_xml(filled, tag="wgp")))
        fill = f'<a:blipFill><a:blip r:embed="{_stored(p, GREEN)}"/></a:blipFill>'
        add_run_xml(p, drawing_xml(f"<wpc:wpc><wpc:bg>{fill}</wpc:bg></wpc:wpc>"))
        # a fill Office keeps for a shape that is set to show none
        hidden = (
            '<wps:wsp><wps:spPr><a:noFill/><a:extLst><a:ext uri="{909E8E84}"><a14:hiddenFill '
            f'xmlns:a14="http://schemas.microsoft.com/office/drawing/2010/main">{fill}'
            "</a14:hiddenFill></a:ext></a:extLst></wps:spPr></wps:wsp>"
        )
        add_run_xml(p, drawing_xml(hidden))

    assert _found(_docx(tmp_path, build)) == [
        (RED, "image 1", 1),
        (BLUE, "image 2", 1),
        (GREEN, "image 3", 1),
    ]


def test_decorative_deleted_and_fallback_pictures_in_a_word_group_are_passed_over(tmp_path):
    def build(d):
        p = d.add_paragraph("Texte.")
        red, grey = _stored(p, RED), _stored(p, GREY)
        passed_over = (
            member_picture_xml(grey, decorative=True)
            + member_shape_xml(grey, decorative=True)
            + member_group_xml(member_picture_xml(grey), decorative=True)
            + '<mc:AlternateContent><mc:Choice Requires="wpi"/>'
            f"<mc:Fallback>{member_picture_xml(grey)}</mc:Fallback></mc:AlternateContent>"
        )
        linked = member_picture_xml(red, attr="link")
        members = passed_over + linked + "<!-- a comment -->" + member_picture_xml(red)
        group = member_group_xml(members, tag="wgp")
        add_run_xml(p, drawing_xml(group, old=red))
        grey_group = member_group_xml(member_picture_xml(grey), tag="wgp")
        add_run_xml(p, drawing_xml(grey_group, decorative=True))
        add_run_xml(p, drawing_xml(grey_group), change="del")
        add_run_xml(p, drawing_xml(grey_group), change="moveFrom")

    # the linked one is named, not read
    assert _found(_docx(tmp_path, build)) == [(None, "image 1", 1), (RED, "image 2", 1)]


def test_a_picture_in_a_text_box_in_a_word_group_belongs_to_the_box(tmp_path):
    def build(d):
        p = d.add_paragraph("Texte.")
        inline = drawing_xml(member_picture_xml(_stored(p, BLUE)))
        in_group = drawing_xml(member_group_xml(member_picture_xml(_stored(p, GREEN)), tag="wgp"))
        box = f"<w:p><w:r><w:t>Encadré.</w:t>{inline}{in_group}</w:r></w:p>"
        members = member_shape_xml(box=box) + member_picture_xml(_stored(p, RED))
        add_run_xml(p, drawing_xml(member_group_xml(members, tag="wgp")))

    assert _found(_docx(tmp_path, build)) == [
        (RED, "image 1", 1),
        (BLUE, "text box 1, image 2", 2),
        (GREEN, "text box 1, image 3", 2),
    ]


def test_an_old_style_shapes_picture_fill_is_named(tmp_path):
    def build(d):
        p = d.add_paragraph("Texte.")
        for fill in ('type="frame" r:id="rId99"', 'type="pattern" r:id="rId99"', 'color="red"'):
            add_run_xml(p, f"<w:pict><v:rect><v:fill {fill}/></v:rect></w:pict>")

    assert _found(_docx(tmp_path, build)) == [(None, "image 1", 1)]  # not the pattern or colour


def test_a_picture_in_an_old_style_text_box_is_found_once(tmp_path):
    def build(d):
        p = d.add_paragraph("Texte.")
        red = _stored(p, RED)
        old = f'<w:pict><v:shape><v:imagedata r:id="{red}"/></v:shape></w:pict>'
        box = f"<w:p><w:r>{old}{drawing_xml(member_picture_xml(red), old=red)}</w:r></w:p>"
        content = f"<v:textbox><w:txbxContent>{box}</w:txbxContent></v:textbox>"
        add_run_xml(p, f"<w:pict><v:rect>{content}</v:rect></w:pict>")

    # each is the box's own: the box itself shows no picture
    assert _found(_docx(tmp_path, build)) == [
        (RED, "text box 1, image 1", 1),
        (None, "text box 1, image 2", 1),
    ]


async def test_a_header_repeated_in_every_section_is_read_once(tmp_path, ctx, fake_backend):
    def build(d):
        _picture(d.sections[0].header.paragraphs[0], RED)
        d.add_paragraph("Première partie.")
        second = d.add_section()
        second.header.is_linked_to_previous = False
        _picture(second.header.paragraphs[0], RED)  # the same header again
        d.add_paragraph("Deuxième partie.")
        third = d.add_section()
        third.header.is_linked_to_previous = False
        _picture(third.header.paragraphs[0], BLUE)  # a header that differs only in its picture

    doc = await read_file(_docx(tmp_path, build), ctx)
    assert [(b.text, b.provenance.locator, b.provenance.region) for b in doc.blocks] == [
        (PAGE_TEXTS[RED], "header, image 1", Region.HEADER),
        (BLUE_READ, "section 3 header, image 2", Region.HEADER),
        ("Première partie.", None, None),
        ("Deuxième partie.", None, None),
    ]
    assert len(_requests(fake_backend)) == 2


def test_without_pictures_a_word_files_headers_are_compared_as_before(tmp_path):
    def build(d):
        _picture(d.sections[0].header.paragraphs[0], RED)
        d.add_paragraph("Texte.")
        second = d.add_section()
        second.header.is_linked_to_previous = False
        _picture(second.header.paragraphs[0], BLUE)

    path = _docx(tmp_path, build)
    doc = DocxIngestor().ingest(path)
    assert [b.text for b in doc.blocks] == ["Texte."]
    with_pictures, found = docx_ingest.read_with_pictures(path)
    assert with_pictures == doc
    assert [p.locator for p in found] == ["header, image 1", "section 2 header, image 2"]


async def test_a_picture_in_an_unlisted_format_or_too_large_is_named_not_decoded(
    tmp_path, ctx, fake_backend
):
    def build(d):
        d.add_paragraph("Texte.")
        _set_blob(_paragraph_with(d, RED), _ppm())
        _set_blob(_paragraph_with(d, RED), _png_claiming(8000, 6000))
        _set_blob(_paragraph_with(d, RED), b"\x01\x00\x00\x00 EMF")

    doc = await read_file(_docx(tmp_path, build), ctx)
    assert [b.text for b in doc.blocks] == ["Texte."]
    assert doc.notices == [
        f"{UNREAD_PREFIX}1 picture too large to read (more than 40 million pixels) (image 2).",
        f"{UNREAD_PREFIX}2 pictures in a form Coglossa can't decode (image 1; image 3).",
    ]
    assert _requests(fake_backend) == []


def _paragraph_with(d, colour):
    p = d.add_paragraph()
    _picture(p, colour)
    return p


def test_embedded_pictures_open_only_as_the_listed_formats():
    with pytest.raises(PictureError, match="not a picture Coglossa can open"):
        picture_size(_ppm())
    with pytest.raises(PictureTooLarge):
        picture_size(_png_claiming(8000, 6000))
    with pytest.raises(PictureTooLarge):
        render_embedded(_png_claiming(8000, 6000))
    with pytest.raises(PictureTooLarge):  # past Pillow's own bomb limit: refused as it opens
        picture_size(_png_claiming(20000, 20000))
    with pytest.raises(PictureError):
        picture_size(solid(RED)[:30])
    with pytest.raises(PictureError, match="damaged"):
        render_embedded(solid(RED)[:200])
    with pytest.raises(PictureError, match="no size"):
        picture_size(PdfPicture(path=None, page=1, nth=0, width=0, height=10))  # type: ignore[arg-type]
    gif = io.BytesIO()
    Image.new("P", (60, 60)).save(gif, "GIF")
    assert picture_size(gif.getvalue()) == (60, 60)
    assert render_embedded(gif.getvalue()).startswith(b"\x89PNG")


async def test_a_files_limits_are_named(tmp_path, ctx, monkeypatch, fake_backend):
    def build(d):
        d.add_paragraph("Texte.")
        for colour in (RED, BLUE, GREEN):
            _picture(d.add_paragraph(), colour)

    path = _docx(tmp_path, build)
    monkeypatch.setattr("coglossa.stages.ocr.MAX_FILE_PICTURES", 1)
    doc = await read_file(path, ctx)
    assert [b.text for b in doc.blocks] == ["Texte.", PAGE_TEXTS[RED]]
    assert doc.notices == [
        f"{UNREAD_PREFIX}2 pictures beyond the 1 read in one file (image 2; image 3)."
    ]
    monkeypatch.setattr("coglossa.stages.ocr.MAX_FILE_PICTURES", 100)
    monkeypatch.setattr("coglossa.stages.ocr.MAX_FILE_PIXELS", 2_000_000)
    monkeypatch.setattr("coglossa.stages.ocr.MIN_PIXELS", 1)
    doc = await read_file(path, ctx)
    assert len(doc.blocks) == 4  # each picture is 56,000 pixels: all fit
    monkeypatch.setattr("coglossa.stages.ocr.MAX_FILE_PIXELS", 120_000)
    doc = await read_file(path, ctx)
    assert [b.text for b in doc.blocks] == ["Texte.", PAGE_TEXTS[RED], BLUE_READ]
    assert doc.notices == [
        f"{UNREAD_PREFIX}1 picture beyond the 0 million pixels of pictures read in one file "
        "(image 3)."
    ]


async def test_a_notice_names_ten_pictures_and_counts_the_rest(tmp_path, ctx):
    def build(d):
        d.add_paragraph("Texte.")
        for n in range(12):
            _picture(d.add_paragraph(), (120 + n * 5, 120, 120))  # grey: no text

    doc = await read_file(_docx(tmp_path, build), ctx)
    listed = "; ".join(f"image {n}" for n in range(1, 11))
    assert doc.notices == [
        f"{UNREAD_PREFIX}12 pictures in which no text could be read ({listed} and 2 more)."
    ]


async def test_a_model_that_fails_on_a_picture_lists_it(tmp_path, ctx, fake_backend):
    fake_backend.script("picture", PermanentBackendError("fake: HTTP 400: bad image"))

    def build(d):
        d.add_paragraph("Texte.")
        d.add_picture(io.BytesIO(solid(RED)))

    doc = await read_file(_docx(tmp_path, build), ctx)
    assert [b.text for b in doc.blocks] == ["Texte."]
    assert doc.notices == [f"{UNREAD_PREFIX}1 picture in which no text could be read (image 1)."]


async def test_a_model_that_cannot_be_reached_fails_the_file(tmp_path, ctx, fake_backend):
    fake_backend.script("picture", *[TransientBackendError("fake: timeout")] * 3)

    def build(d):
        d.add_paragraph("Texte.")
        d.add_picture(io.BytesIO(solid(RED)))

    with pytest.raises(IngestError) as e:
        await read_file(_docx(tmp_path, build), ctx)
    assert str(e.value).startswith(
        "rapport.docx: the model that reads pictures didn't answer, so the picture at image 1 "
        "couldn't be read; try again later"
    )
    assert e.value.retryable


@pytest.mark.parametrize(
    ("error", "phrase"),
    [
        (PictureTooLarge("too big"), "too large to read (more than 40 million pixels)"),
        (PictureError("JBIG2"), "in a form Coglossa can't decode"),
    ],
)
async def test_a_picture_that_cannot_be_drawn_is_named(tmp_path, ctx, monkeypatch, error, phrase):
    def draw(_source):
        raise error

    monkeypatch.setattr("coglossa.stages.ocr.render_embedded", draw)

    def build(d):
        d.add_paragraph("Texte.")
        d.add_picture(io.BytesIO(solid(RED)))

    doc = await read_file(_docx(tmp_path, build), ctx)
    assert doc.notices == [f"{UNREAD_PREFIX}1 picture {phrase} (image 1)."]


async def test_without_an_ocr_role_nothing_changes(tmp_path, make_runner, fake_backend):
    cfg = build_config()
    ctx = StageContext(cfg=cfg, runner=make_runner(cfg), target_lang="en")

    def build(d):
        d.add_paragraph("Avant.")
        d.add_picture(io.BytesIO(solid(RED)))

    path = _docx(tmp_path, build)
    doc = await read_file(path, ctx)
    assert doc == ingest_file(path)
    assert [b.text for b in doc.blocks] == ["Avant."]
    assert fake_backend.requests == []


async def test_a_file_that_cannot_be_opened_may_be_retried(tmp_path, ctx, monkeypatch):
    def build(d):
        d.add_paragraph("Texte.")

    path = _docx(tmp_path, build)

    def broken(_path):
        raise PermissionError(13, "Permission denied")

    monkeypatch.setitem(registry._PICTURE_READERS, ".docx", broken)
    with pytest.raises(IngestError) as e:
        ingest_with_pictures(path)
    assert str(e.value) == "rapport.docx cannot be read: Permission denied"
    assert e.value.retryable


# ------------------------------------------------------------------ PowerPoint


def _deck(tmp_path, slides, name="deck.pptx"):
    """slides: per slide, a list of ("text", words), ("picture", colour), ("group", colour),
    ("decorative", colour) or ("video", colour)."""
    prs = Presentation()
    for items in slides:
        slide = prs.slides.add_slide(prs.slide_layouts[6])
        for kind, value in items:
            box = (Inches(1), Inches(1), Inches(2), Inches(2))
            if kind == "text":
                slide.shapes.add_textbox(*box).text_frame.text = value
            elif kind == "picture":
                slide.shapes.add_picture(io.BytesIO(solid(value)), *box)
            elif kind == "group":
                slide.shapes.add_group_shape().shapes.add_picture(io.BytesIO(solid(value)), *box)
            elif kind == "decorative":
                picture = slide.shapes.add_picture(io.BytesIO(solid(value)), *box)
                picture._element[0][0].append(etree.fromstring(_DECORATIVE))
            else:
                slide.shapes.add_movie(
                    io.BytesIO(b"not a film"),
                    *box,
                    poster_frame_image=io.BytesIO(solid(value)),
                    mime_type="video/mp4",
                )
    path = tmp_path / name
    prs.save(str(path))
    return path


async def test_pictures_on_slides_are_read_in_shape_order(tmp_path, ctx, fake_backend):
    path = _deck(
        tmp_path,
        [
            [("text", "Titre"), ("picture", RED), ("text", "Fin")],
            [("group", BLUE), ("decorative", GREEN), ("video", GREEN)],
        ],
    )
    doc = await read_file(path, ctx)
    assert [(str(b.kind), b.text, b.provenance.locator) for b in doc.blocks] == [
        ("paragraph", "Titre", "slide 1, shape 2, paragraph 1"),
        ("picture_text", PAGE_TEXTS[RED], "slide 1, shape 3, text in picture"),
        ("paragraph", "Fin", "slide 1, shape 4, paragraph 1"),
        ("picture_text", BLUE_READ, "slide 2, shape 3, text in picture"),
    ]
    assert len(_requests(fake_backend)) == 2  # not the decorative picture, nor the video's


async def test_a_logo_on_many_slides_is_read_and_placed_once(tmp_path, ctx, fake_backend):
    three = [[("text", f"Page {n}"), ("picture", RED)] for n in range(1, 4)]
    doc = await read_file(_deck(tmp_path, three), ctx)
    assert [b.text for b in doc.blocks] == ["Page 1", PAGE_TEXTS[RED], "Page 2", "Page 3"]
    assert len(_requests(fake_backend)) == 1
    two = [[("text", f"Page {n}"), ("picture", RED)] for n in range(1, 3)]
    doc = await read_file(_deck(tmp_path, two, "two.pptx"), ctx)
    assert [b.text for b in doc.blocks] == ["Page 1", PAGE_TEXTS[RED], "Page 2", PAGE_TEXTS[RED]]
    assert len(_requests(fake_backend)) == 2  # read once for each deck


def test_without_pictures_a_deck_is_read_as_before(tmp_path):
    path = _deck(tmp_path, [[("text", "Titre"), ("picture", RED)]])
    doc, found = pptx_ingest.read_with_pictures(path)
    assert doc == PptxIngestor().ingest(path)
    assert [(p.after, p.locator, p.place) for p in found] == [
        (1, "slide 1, shape 3, text in picture", 1)
    ]


async def test_a_linked_picture_on_a_slide_is_named(tmp_path, ctx):
    path = _deck(tmp_path, [[("text", "Titre"), ("picture", RED)]])
    with zipfile.ZipFile(path) as z:
        parts = {n: z.read(n) for n in z.namelist()}
    slide = parts["ppt/slides/slide1.xml"].replace(b"r:embed=", b"r:link=")
    parts["ppt/slides/slide1.xml"] = slide
    with zipfile.ZipFile(path, "w") as z:
        for n, data in parts.items():
            z.writestr(n, data)
    doc = await read_file(path, ctx)
    assert doc.notices == [
        f"{UNREAD_PREFIX}1 picture in old-style markup or linked from another file "
        "(slide 1, shape 3, text in picture)."
    ]


# ------------------------------------------------------------------ PDF


def _pdf(tmp_path, *pages, name="rapport.pdf"):
    path = tmp_path / name
    path.write_bytes(make_pdf(list(pages)))
    return path


def _placed(colour, x0, y0, x1, y1):
    return jpeg_scan(colour, matrix=(x1 - x0, 0, 0, y1 - y0, x0, y0))


async def test_a_picture_on_a_pdf_text_page_is_read_where_it_stands(tmp_path, ctx):
    page = Pictured(
        ["Premier paragraphe.", "Second paragraphe."], [_placed(RED, 72, 722, 272, 752)]
    )
    doc = await read_file(_pdf(tmp_path, page, ["Page deux."]), ctx)
    assert [(str(b.kind), b.text, b.provenance.locator, b.provenance.page) for b in doc.blocks] == [
        ("paragraph", "Premier paragraphe.", "page 1", 1),
        ("picture_text", PAGE_TEXTS[RED], "page 1, picture 1", 1),
        ("paragraph", "Second paragraphe.", "page 1", 1),
        ("paragraph", "Page deux.", "page 2", 2),
    ]


async def test_a_picture_below_a_pages_text_comes_after_it(tmp_path, ctx):
    page = Pictured(["Texte."], [_placed(BLUE, 72, 100, 272, 300)])
    doc = await read_file(_pdf(tmp_path, page), ctx)
    assert [b.text for b in doc.blocks] == ["Texte.", BLUE_READ]


@pytest.mark.parametrize(
    "scans",
    [
        [jpeg_scan(GREY)],  # one picture of the whole page under its text
        [_placed(GREY, 0, 198 * n, 612, 198 * (n + 1)) for n in range(4)],  # in strips
    ],
)
async def test_a_scan_with_a_text_layer_is_read_from_its_text(tmp_path, ctx, fake_backend, scans):
    doc = await read_file(_pdf(tmp_path, Pictured(["Texte caché."], scans)), ctx)
    assert [b.text for b in doc.blocks] == ["Texte caché."]
    assert doc.notices == []
    assert _requests(fake_backend) == []


async def test_a_large_screenshot_beside_a_pages_text_is_read(tmp_path, ctx):
    # three quarters of the page, but the text is above it, not over it
    page = Pictured(["Légende."], [_placed(GREEN, 0, 0, 612, 640)])
    doc = await read_file(_pdf(tmp_path, page), ctx)
    assert [b.text for b in doc.blocks] == ["Légende.", PAGE_TEXTS[GREEN]]


async def test_a_logo_on_every_pdf_page_is_read_once(tmp_path, ctx, fake_backend):
    pages = [Pictured([f"Page {n}."], [_placed(RED, 72, 100, 272, 300)]) for n in range(1, 4)]
    doc = await read_file(_pdf(tmp_path, *pages), ctx)
    assert [b.text for b in doc.blocks] == ["Page 1.", PAGE_TEXTS[RED], "Page 2.", "Page 3."]
    assert len(_requests(fake_backend)) == 1


async def test_a_pdf_with_scanned_pages_and_pictures_on_its_text_pages(tmp_path, ctx):
    path = _pdf(tmp_path, jpeg_scan(BLUE), Pictured(["Texte."], [_placed(RED, 72, 100, 272, 300)]))
    doc = await read_file(path, ctx)
    assert [(b.provenance.page, b.text, str(b.kind)) for b in doc.blocks] == [
        (1, "Il pleut depuis ce matin.", "paragraph"),
        (1, "Nous partirons demain.", "paragraph"),
        (2, "Texte.", "paragraph"),
        (2, PAGE_TEXTS[RED], "picture_text"),
    ]
    assert [b.provenance.index for b in doc.blocks] == [0, 1, 2, 3]


async def test_a_text_page_drawn_from_too_many_pictures_is_read_from_its_text(
    tmp_path, ctx, monkeypatch, fake_backend
):
    # strips, tiles or a pattern: never a page with pictures of text of its own, and the
    # coverage check would grow with the square of the pictures' number
    monkeypatch.setattr("coglossa.ingest.pdf.MAX_PAGE_PICTURES", 1)
    scans = [_placed(RED, 72, 100, 272, 300), _placed(BLUE, 300, 100, 500, 300)]
    doc = await read_file(_pdf(tmp_path, Pictured(["Texte."], scans), ["Page deux."]), ctx)
    assert [b.text for b in doc.blocks] == ["Texte.", "Page deux."]
    assert doc.notices == []
    assert _requests(fake_backend) == []


def test_a_picture_drawn_on_many_pages_is_hashed_once(tmp_path, monkeypatch):
    calls = []

    def key(picture):
        calls.append(picture)
        return "k"

    monkeypatch.setattr("coglossa.ingest.pdf.pdf_picture_key", key)
    stored, inline = (SimpleNamespace(stream=SimpleNamespace(objid=i, genno=0)) for i in (7, None))
    keys: dict = {}
    assert [pdf_ingest._key(p, keys) for p in (stored, stored, inline, inline)] == ["k"] * 4
    assert calls == [stored, inline, inline]  # a stored object once; inline ones each time
    calls.clear()
    path = _deck(tmp_path, [[("picture", RED)], [("picture", RED)], [("picture", RED)]])
    monkeypatch.setattr("coglossa.ingest.pptx.picture_key", key)
    _, found = pptx_ingest.read_with_pictures(path)
    assert len(found) == 3
    assert len(calls) == 1  # python-pptx stores the same picture once


async def test_too_many_scanned_pages_are_refused_before_any_picture_is_read(
    tmp_path, ctx, monkeypatch, fake_backend
):
    monkeypatch.setattr("coglossa.stages.ocr.MAX_PAGES", 1)
    text_page = Pictured(["Texte."], [_placed(RED, 72, 100, 272, 300)])
    path = _pdf(tmp_path, jpeg_scan(BLUE), jpeg_scan(GREEN), text_page)
    with pytest.raises(IngestError, match="has 2 pages to read from pictures, and at most 1"):
        await read_file(path, ctx)
    assert fake_backend.requests == []


async def test_a_pdf_picture_that_cannot_be_found_again_is_named(tmp_path, ctx, monkeypatch):
    page = Pictured(["Texte."], [_placed(RED, 72, 100, 272, 300)])
    path = _pdf(tmp_path, page)
    monkeypatch.setattr("coglossa.ingest.pictures.pdf_pictures", lambda _page: [])
    doc = await read_file(path, ctx)
    assert doc.notices == [
        f"{UNREAD_PREFIX}1 picture in a form Coglossa can't decode (page 1, picture 1)."
    ]


def test_without_pictures_a_pdf_is_read_as_before(tmp_path):
    path = _pdf(tmp_path, Pictured(["Texte."], [_placed(RED, 72, 100, 272, 300)]))
    doc, found = pdf_ingest.read_with_pictures(path)
    assert doc == PdfIngestor().ingest(path)
    assert [(p.after, p.locator, p.page, p.source.width) for p in found] == [
        (1, "page 1, picture 1", 1, 200)
    ]
    with pytest.raises(NeedsOCRError) as e:
        pdf_ingest.read_with_pictures(_pdf(tmp_path, "image", name="scan.pdf"))
    assert e.value.pictures == []


# ------------------------------------------------------------------ a run and its downloads


async def _no_sleep(_):
    return None


async def _run(path, fake_backend) -> Report:
    report = await run_document(
        path,
        ocr_config(),
        {"fake": fake_backend},
        RunOptions(target_lang="en", source_lang="fr"),
        sleep=_no_sleep,
        now=lambda: datetime(2026, 12, 19, tzinfo=UTC),
    )
    assert isinstance(report, Report)
    return report


async def test_a_decks_picture_text_is_translated_and_its_picture_kept(tmp_path, fake_backend):
    path = _deck(tmp_path, [[("text", "Bonjour tout le monde."), ("picture", RED)]])
    report = await _run(path, fake_backend)
    by_text = {s.text: s for s in report.spans}
    read = by_text[f"[en] {PAGE_TEXTS[RED]}"]
    assert [f.explanation for f in read.flags if f.code is FlagCode.READ_FROM_PICTURE] == [
        READ_FROM_PICTURE
    ]
    assert not any(
        f.code is FlagCode.READ_FROM_PICTURE for f in by_text["[en] Bonjour tout le monde."].flags
    )
    assert "ocr_picture" in report.config.prompt_versions
    assert report.config.roles["ocr"] == "vision"
    original = path.read_bytes()
    deck = Presentation(io.BytesIO(translated_pptx(report, original)))
    shapes = list(deck.slides[0].shapes)
    assert shapes[0].text_frame.text == "[en] Bonjour tout le monde."
    assert shapes[1].image.blob == solid(RED)  # the picture as it was
    bilingual = docx.Document(io.BytesIO(bilingual_docx(report)))
    cells = [c.text for t in bilingual.tables for row in t.rows for c in row.cells]
    assert any("Text in a picture" in c for c in cells)
    assert "Text in a picture" in render_html(report)
    clean = docx.Document(io.BytesIO(clean_docx(report)))
    assert [p.text for p in clean.paragraphs if p.text] == ["[en] Bonjour tout le monde."]
    assert any(b.kind is BlockKind.PICTURE_TEXT for b in report.blocks)


def test_damaged_data_is_refused_in_plain_words(tmp_path, monkeypatch):
    from coglossa.ingest import pictures

    path = _pdf(tmp_path, Pictured(["Texte."], [_placed(RED, 72, 100, 272, 300)]))
    _, found = pdf_ingest.read_with_pictures(path)

    def broken(*_args):
        raise KeyError("bad")

    monkeypatch.setattr(pictures, "_decode", broken)
    with pytest.raises(PictureError, match="damaged"):
        render_embedded(found[0].source)
    monkeypatch.setattr(pictures, "_check_size", broken)
    with pytest.raises(PictureError, match="damaged"):
        picture_size(solid(RED))


async def test_a_picture_shape_without_a_picture_is_passed_over(tmp_path, ctx, fake_backend):
    path = _deck(tmp_path, [[("text", "Titre"), ("picture", RED)]])
    with zipfile.ZipFile(path) as z:
        parts = {n: z.read(n) for n in z.namelist()}
    slide = etree.fromstring(parts["ppt/slides/slide1.xml"])
    for blip in slide.iter("{http://schemas.openxmlformats.org/drawingml/2006/main}blip"):
        blip.getparent().remove(blip)
    parts["ppt/slides/slide1.xml"] = etree.tostring(slide)
    with zipfile.ZipFile(path, "w") as z:
        for n, data in parts.items():
            z.writestr(n, data)
    doc = await read_file(path, ctx)
    assert [b.text for b in doc.blocks] == ["Titre"]
    assert doc.notices == []
    assert _requests(fake_backend) == []


async def test_other_formats_are_read_as_before_with_an_ocr_role(tmp_path, ctx, fake_backend):
    path = tmp_path / "notes.txt"
    path.write_text("Bonjour.", encoding="utf-8")
    assert await read_file(path, ctx) == ingest_file(path)
    assert fake_backend.requests == []
