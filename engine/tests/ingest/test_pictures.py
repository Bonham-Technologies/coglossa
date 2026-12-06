"""CGL-160: pages drawn locally as pictures for the ocr role's model."""

import io
import zlib

import pytest
from PIL import Image

from coglossa.ingest import pictures
from coglossa.ingest.pictures import (
    MAX_SIDE,
    PictureError,
    is_picture,
    picture_pages,
    render_pdf_page,
    render_picture,
)
from coglossa.testing.pdf import make_pdf
from coglossa.testing.pictures import (
    BLUE,
    GREEN,
    PAGE_TEXTS,
    RED,
    Scan,
    ccitt_scan,
    flate_scan,
    jpeg_scan,
    read_colour,
    solid,
    tiff_pages,
)


def _pixel(png: bytes, x: float = 0.5, y: float = 0.5) -> tuple[int, ...]:
    with Image.open(io.BytesIO(png)) as image:
        rgb = image.convert("RGB")
        return rgb.getpixel((int(rgb.width * x), int(rgb.height * y)))  # type: ignore[return-value]


def _size(png: bytes) -> tuple[int, int]:
    with Image.open(io.BytesIO(png)) as image:
        return image.size


def _pdf(tmp_path, *pages, rotate=0):
    path = tmp_path / "scan.pdf"
    path.write_bytes(make_pdf(list(pages), rotate=rotate))
    return path


def test_picture_extensions():
    assert all(is_picture(n) for n in ("a.png", "B.JPG", "c.jpeg", "d.tif", "e.TIFF"))
    assert not any(is_picture(n) for n in ("a.pdf", "b.gif", "png"))


@pytest.mark.parametrize("fmt", ["PNG", "JPEG", "TIFF"])
def test_a_picture_file_is_one_page_scaled_to_the_model(tmp_path, fmt):
    path = tmp_path / f"page.{fmt.lower()}"
    path.write_bytes(solid(RED, size=(2400, 3200), fmt=fmt))
    assert picture_pages(path) == 1
    png = render_picture(path, 1)
    assert max(_size(png)) == MAX_SIDE
    assert read_colour(png) == PAGE_TEXTS[RED]


def test_a_small_picture_is_not_enlarged(tmp_path):
    path = tmp_path / "small.png"
    path.write_bytes(solid(GREEN, size=(120, 90)))
    assert _size(render_picture(path, 1)) == (120, 90)


def test_each_page_of_a_tiff_is_read_on_its_own(tmp_path):
    path = tmp_path / "pages.tif"
    path.write_bytes(tiff_pages(RED, BLUE, GREEN))
    assert picture_pages(path) == 3
    assert [read_colour(render_picture(path, n)) for n in (1, 2, 3)] == [
        PAGE_TEXTS[RED],
        PAGE_TEXTS[BLUE],
        PAGE_TEXTS[GREEN],
    ]


def test_a_photo_taken_sideways_is_turned_upright(tmp_path):
    image = Image.new("RGB", (40, 20), RED)
    exif = Image.Exif()
    exif[0x0112] = 6  # orientation: rotate 90 degrees to view
    path = tmp_path / "photo.jpg"
    image.save(path, "JPEG", exif=exif.tobytes())
    assert _size(render_picture(path, 1)) == (20, 40)


def test_a_picture_too_large_to_decode_is_refused(tmp_path):
    path = tmp_path / "huge.png"
    Image.new("1", (8000, 6000), 1).save(path)  # 48 million pixels, a few KB on disk
    with pytest.raises(PictureError, match="too large to read"):
        render_picture(path, 1)


def test_a_decompression_bomb_is_refused_before_it_is_decoded(tmp_path, monkeypatch):
    monkeypatch.setattr(Image, "MAX_IMAGE_PIXELS", 1000)
    path = tmp_path / "bomb.png"
    Image.new("1", (100, 100), 1).save(path)  # over twice Pillow's limit: it refuses to open
    with pytest.raises(PictureError, match="too large to read"):
        picture_pages(path)


@pytest.mark.parametrize(
    ("content", "message"),
    [
        (b"not a picture at all", "not a picture Coglossa can open"),
        (solid(RED)[:60], "damaged"),
    ],
)
def test_a_file_that_is_not_a_readable_picture_is_refused(tmp_path, content, message):
    path = tmp_path / "bad.png"
    path.write_bytes(content)
    with pytest.raises(PictureError, match=message):
        render_picture(path, 1)


@pytest.mark.parametrize(
    "error",
    [OSError("Truncated File Read"), TypeError("Missing dimensions"), KeyError(7)],
    ids=["os", "type", "key"],
)
def test_any_error_pillow_raises_for_a_damaged_file_is_a_picture_error(
    tmp_path, monkeypatch, error
):
    # found by mutating PNG, JPEG and TIFF files: Pillow raises many types, and none may stop
    # the run instead of refusing the file or listing the page
    path = tmp_path / "bad.tif"
    path.write_bytes(tiff_pages(RED))

    def broken(*args, **kwargs):
        raise error

    monkeypatch.setattr(pictures.Image, "open", broken)
    with pytest.raises(PictureError, match="not a picture Coglossa can open"):
        picture_pages(path)
    monkeypatch.undo()
    monkeypatch.setattr(pictures.ImageOps, "exif_transpose", broken)
    with pytest.raises(PictureError, match="damaged"):
        render_picture(path, 1)


def test_a_gif_renamed_png_is_not_opened(tmp_path):
    path = tmp_path / "anim.png"
    Image.new("RGB", (10, 10), RED).save(path, "GIF")
    with pytest.raises(PictureError, match="not a picture Coglossa can open"):
        picture_pages(path)


def test_a_broken_tiff_page_count_is_refused(tmp_path, monkeypatch):
    path = tmp_path / "pages.tif"
    path.write_bytes(tiff_pages(RED))

    class Broken:
        format = "TIFF"

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return None

        @property
        def n_frames(self):
            raise OSError("bad IFD")

    monkeypatch.setattr(pictures, "_open_file", lambda _: Broken())
    with pytest.raises(PictureError, match="not a picture Coglossa can open"):
        picture_pages(path)


# ------------------------------------------------------------------ scanned PDF pages


@pytest.mark.parametrize("scan", [jpeg_scan(RED), flate_scan(BLUE)], ids=["jpeg", "flate"])
def test_a_scanned_page_is_drawn_from_its_picture(tmp_path, scan):
    path = _pdf(tmp_path, ["Une page de texte."], scan)
    png = render_pdf_page(path, 2)
    assert max(_size(png)) == MAX_SIDE
    assert _size(png)[0] < _size(png)[1]  # a Letter page, upright
    colour = RED if scan.filter == "DCTDecode" else BLUE
    assert read_colour(png) == PAGE_TEXTS[colour]


def test_a_picture_is_drawn_where_the_page_puts_it(tmp_path):
    half = jpeg_scan(RED, matrix=(612, 0, 0, 396, 0, 396))  # the top half of the page
    png = render_pdf_page(_pdf(tmp_path, half), 1)
    assert _pixel(png, y=0.25)[0] > 150
    assert _pixel(png, y=0.75) == (255, 255, 255)


def test_a_picture_drawn_upside_down_comes_out_upright(tmp_path):
    # top half red, bottom half blue, drawn with the page's y axis flipped
    image = Image.new("RGB", (40, 40), BLUE)
    image.paste(Image.new("RGB", (40, 20), RED), (0, 0))
    raw = zlib.compress(image.tobytes())
    flipped = Scan(raw, 40, 40, "FlateDecode", matrix=(612, 0, 0, -792, 0, 792))
    png = render_pdf_page(_pdf(tmp_path, flipped), 1)
    assert _pixel(png, y=0.25)[2] > 150  # blue on top now
    assert _pixel(png, y=0.75)[0] > 150


def test_a_rotated_page_is_drawn_turned(tmp_path):
    png = render_pdf_page(_pdf(tmp_path, jpeg_scan(GREEN), rotate=90), 1)
    width, height = _size(png)
    assert width > height
    assert read_colour(png) == PAGE_TEXTS[GREEN]


@pytest.mark.parametrize(
    ("scan", "colour"),
    [
        (ccitt_scan(True), (0, 0, 0)),
        (ccitt_scan(False), (255, 255, 255)),
        (ccitt_scan(True, k=0), (0, 0, 0)),
        (ccitt_scan(True, black_is_1=True), (255, 255, 255)),  # black runs are 1s: white
    ],
    ids=["g4-black", "g4-white", "g3-black", "black-is-1"],
)
def test_fax_pictures_are_decoded(tmp_path, scan, colour):
    assert _pixel(render_pdf_page(_pdf(tmp_path, scan), 1)) == colour


# A 16 x 4 fax picture whose left half is black, as ImageMagick writes it into a PDF (the usual
# /K -1 /BlackIs1 false). poppler draws its left half black: a libtiff-made test picture can't
# tell a decoder that inverts every fax page from a right one.
_HALF_BLACK_G4 = b"&\xa2\xff\xe0\x02\x00 "


def test_a_fax_scan_keeps_black_text_black(tmp_path):
    params = b"/DecodeParms << /K -1 /BlackIs1 false /Columns 16 /Rows 4 >>"
    scan = Scan(_HALF_BLACK_G4, 16, 4, "CCITTFaxDecode", b"/DeviceGray", 1, params)
    png = render_pdf_page(_pdf(tmp_path, scan), 1)
    assert _pixel(png, 0.25) == (0, 0, 0)
    assert _pixel(png, 0.75) == (255, 255, 255)


# The same picture the other way round: a white run on its left, a black run on its right. Its
# text is dark only when /Decode [1 0] turns the samples over, as a scanner may write it.
_HALF_WHITE_G4 = b"3\x17\xf0\x01\x00\x10"


def _fax(data: bytes, extra: bytes = b"", *, black_is_1: bool = False, stencil: bool = False):
    params = b"/DecodeParms << /K -1 /BlackIs1 %s /Columns 16 /Rows 4 >> " % (
        b"true" if black_is_1 else b"false"
    )
    extra = params + (b"/ImageMask true " if stencil else b"") + extra
    return Scan(data, 16, 4, "CCITTFaxDecode", b"/DeviceGray", 1, extra)


def _half_black_jpeg(left: int, right: int) -> bytes:
    image = Image.new("L", (16, 4), right)
    image.paste(left, (0, 0, 8, 4))
    out = io.BytesIO()
    image.save(out, "JPEG", quality=95)
    return out.getvalue()


def _half_black_jpx16() -> bytes:
    """A 16-bit gray JPEG 2000 picture, white on its left half: Pillow opens it as "I;16"."""
    image = Image.new("I;16", (16, 4), 0)
    image.paste(65535, (0, 0, 8, 4))
    out = io.BytesIO()
    image.save(out, "JPEG2000")
    return out.getvalue()


# Each draws dark text on its left half, white paper on its right half, as poppler draws them
@pytest.mark.parametrize(
    "scan",
    [
        _fax(_HALF_BLACK_G4),
        _fax(_HALF_WHITE_G4, b"/Decode [1 0]"),
        # BlackIs1 makes the black runs 1s, which DeviceGray shows white; Decode turns them back
        _fax(_HALF_BLACK_G4, b"/Decode [1 0]", black_is_1=True),
        _fax(_HALF_WHITE_G4, b"/Decode [1 0]", stencil=True),  # its 1 samples are painted
        _fax(_HALF_BLACK_G4, b"/Decode [1 0]", black_is_1=True, stencil=True),
        Scan(_half_black_jpeg(255, 0), 16, 4, "DCTDecode", b"/DeviceGray", 8, b"/Decode [1 0]"),
        Scan(_half_black_jpx16(), 16, 4, "JPXDecode", b"/DeviceGray", 16, b"/Decode [1 0]"),
    ],
    ids=[
        "fax",
        "fax-decode-inverted",
        "fax-black-is-1-decode-inverted",
        "fax-stencil-decode-inverted",
        "fax-stencil-black-is-1-decode-inverted",
        "jpeg-gray-decode-inverted",
        "jpeg-2000-16-bit-decode-inverted",
    ],
)
def test_a_decode_array_turns_fax_and_jpeg_pictures_over(tmp_path, scan):
    png = render_pdf_page(_pdf(tmp_path, scan), 1)
    assert _pixel(png, 0.25) == (0, 0, 0)
    assert _pixel(png, 0.75) == (255, 255, 255)


def test_an_adobe_cmyk_jpeg_is_not_turned_over_twice(tmp_path):
    # Photoshop stores CMYK JPEGs inverted, and a PDF carries them with /Decode [1 0 1 0 1 0 1 0];
    # Pillow inverts every CMYK JPEG as it loads it, so that is undone before the Decode array
    image = Image.new("CMYK", (16, 4), (0, 0, 0, 0))
    image.paste((0, 0, 0, 255), (0, 0, 8, 4))
    out = io.BytesIO()
    image.save(out, "JPEG", quality=95)
    decode = b"/Decode [1 0 1 0 1 0 1 0]"
    scan = Scan(out.getvalue(), 16, 4, "DCTDecode", b"/DeviceCMYK", 8, decode)
    png = render_pdf_page(_pdf(tmp_path, scan), 1)
    assert _pixel(png, 0.25) == (0, 0, 0)
    assert _pixel(png, 0.75) == (255, 255, 255)


def _without_adobe_marker(jpeg: bytes) -> bytes:
    """The JPEG with its Adobe (APP14) segments left out; the picture data is unchanged."""
    out, i = bytearray(jpeg[:2]), 2
    while i < len(jpeg):
        if jpeg[i + 1] == 0xDA:  # start of scan: the rest is picture data
            return bytes(out + jpeg[i:])
        length = int.from_bytes(jpeg[i + 2 : i + 4], "big")
        if jpeg[i + 1] != 0xEE:
            out += jpeg[i : i + 2 + length]
        i += 2 + length
    return bytes(out)


def _cmyk_text_jpeg(*, adobe: bool, inverted: bool) -> bytes:
    """Black (K) text on the left half, white paper on the right, as CMYK JPEG samples; stored
    turned over when `inverted`, as Photoshop stores them, else as they are."""
    page = Image.new("CMYK", (16, 4), (0, 0, 0, 0))
    page.paste((0, 0, 0, 255), (0, 0, 8, 4))
    out = io.BytesIO()
    # Pillow stores CMYK turned over, so a page saved turned over is stored as it is
    (page if inverted else page.point(lambda v: 255 - v)).save(out, "JPEG", quality=95)
    return out.getvalue() if adobe else _without_adobe_marker(out.getvalue())


# A PDF reader draws a CMYK JPEG's stored samples as they are, with or without an Adobe marker,
# and turns them over only for a /Decode array that says so: each is dark text on white
@pytest.mark.parametrize(
    ("adobe", "decode"),
    [(True, False), (False, False), (True, True), (False, True)],
    ids=["adobe", "no-adobe-marker", "adobe-decode-inverted", "no-adobe-marker-decode-inverted"],
)
def test_a_cmyk_jpeg_is_drawn_as_a_pdf_reader_draws_it(tmp_path, adobe, decode):
    jpeg = _cmyk_text_jpeg(adobe=adobe, inverted=decode)
    assert ("adobe" in Image.open(io.BytesIO(jpeg)).info) is adobe
    extra = b"/Decode [1 0 1 0 1 0 1 0]" if decode else b""
    scan = Scan(jpeg, 16, 4, "DCTDecode", b"/DeviceCMYK", 8, extra)
    png = render_pdf_page(_pdf(tmp_path, scan), 1)
    assert _pixel(png, 0.25) == (0, 0, 0)
    assert _pixel(png, 0.75) == (255, 255, 255)


def _gray(value: int, size=(8, 8), **kwargs) -> Scan:
    return Scan(bytes([value]) * (size[0] * size[1]), *size, None, b"/DeviceGray", **kwargs)


@pytest.mark.parametrize(
    ("scan", "colour"),
    [
        (_gray(40), (40, 40, 40)),
        (_gray(40, extra=b"/Decode [1 0]"), (215, 215, 215)),
        (Scan(b"\xff" * 32, 8, 8, None, b"/DeviceGray", 4), (255, 255, 255)),  # 4-bit
        (Scan(b"\x00" * 8, 8, 8, None, b"/DeviceGray", 1, b"/ImageMask true"), (0, 0, 0)),
        (Scan(bytes([0, 255, 0, 0]) * 64, 8, 8, None, b"/DeviceCMYK"), (255, 0, 255)),
        # black ink (K) turned over is full C, M and Y with no K: still black, as poppler draws it
        (
            Scan(
                bytes([0, 0, 0, 255]) * 64,
                8,
                8,
                None,
                b"/DeviceCMYK",
                8,
                b"/Decode [1 0 1 0 1 0 1 0]",
            ),
            (0, 0, 0),
        ),
        (
            Scan(b"\x01" * 64, 8, 8, None, b"[/Indexed /DeviceRGB 1 <000000C81E1E>]"),
            RED,
        ),
        (
            Scan(b"\x00" * 64, 8, 8, None, b"[/Indexed /DeviceGray 1 <80FF>]"),
            (128, 128, 128),
        ),
        (Scan(bytes(RED) * 64, 8, 8, None, b"/CalRGB"), RED),
    ],
    ids=[
        "gray",
        "decode-inverted",
        "gray-4-bit",
        "stencil",
        "cmyk",
        "cmyk-decode-inverted",
        "indexed",
        "indexed-gray",
        "rgb",
    ],
)
def test_uncompressed_pictures_in_any_common_colour_space(tmp_path, scan, colour):
    assert _pixel(render_pdf_page(_pdf(tmp_path, scan), 1)) == colour


def test_an_icc_based_picture_uses_its_component_count(tmp_path):
    # the colour space names an ICC profile stream by reference: built by hand
    profile = b"<< /N 3 /Alternate /DeviceRGB /Length 0 >>\nstream\n\nendstream"
    image = (
        b"<< /Type /XObject /Subtype /Image /Width 2 /Height 2 /ColorSpace [/ICCBased 4 0 R] "
        b"/BitsPerComponent 8 /Length 12 >>\nstream\n" + bytes(GREEN) * 4 + b"\nendstream"
    )
    path = tmp_path / "icc.pdf"
    path.write_bytes(_hand_pdf([profile, image], b"q 612 0 0 792 0 0 cm /Scan Do Q"))
    assert read_colour(render_pdf_page(path, 1)) == PAGE_TEXTS[GREEN]


def _hand_pdf(extra: list[bytes], content: bytes) -> bytes:
    """A one-page PDF: objects 1-3 are the catalog, the page tree and the page; `extra` objects
    follow from 4, the content stream last. `content` draws /Scan, the last extra object."""
    scan = 3 + len(extra)
    stream = scan + 1
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Resources << /XObject "
        b"<< /Scan %d 0 R >> >> /Contents %d 0 R >>" % (scan, stream),
        *extra,
        b"<< /Length %d >>\nstream\n" % len(content) + content + b"\nendstream",
    ]
    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for number, body in enumerate(objects, start=1):
        offsets.append(len(out))
        out += b"%d 0 obj\n" % number + body + b"\nendobj\n"
    xref = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1)
    out += b"".join(b"%010d 00000 n \n" % o for o in offsets)
    out += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (
        len(objects) + 1,
        xref,
    )
    return bytes(out)


@pytest.mark.parametrize(
    ("scan", "message"),
    [
        (Scan(b"\x00" * 16, 8, 8, "JBIG2Decode", b"/DeviceGray", 1), "JBIG2"),
        (Scan(b"\x00" * 16, 8, 8, "LZWDecode"), "can't decode \\(LZWDecode\\)"),
        (Scan(b"\x00" * 16, 8, 8, "RunLengthDecode"), "can't decode \\(RunLengthDecode\\)"),
        (Scan(solid(RED, fmt="JPEG"), 200, 280, "FlateDecode"), "damaged"),
        (Scan(b"\x00" * 10, 8, 8, None), "damaged"),  # fewer bytes than its size needs
        (Scan(b"\x00" * 64, 8, 8, None, b"/DeviceN"), "colours Coglossa can't decode"),
        (Scan(b"\x00" * 128, 8, 8, None, b"/DeviceGray", 16), "16-bit"),
        (Scan(b"", 0, 8, None), "no size"),
        (Scan(b"", 10_000, 10_000, None), "too large to read"),
        (Scan(b"garbage", 8, 8, "DCTDecode"), "damaged"),
    ],
    ids=[
        "jbig2",
        "lzw",
        "runlength",
        "not-flate",
        "short",
        "devicen",
        "16-bit",
        "no-size",
        "huge",
        "bad-jpeg",
    ],
)
def test_pictures_that_cannot_be_decoded_make_the_page_unreadable(tmp_path, scan, message):
    with pytest.raises(PictureError, match=message):
        render_pdf_page(_pdf(tmp_path, scan), 1)


def test_two_filters_before_a_jpeg_are_not_decoded(tmp_path):
    scan = Scan(b"\x00" * 16, 8, 8, None, extra=b"/Filter [/FlateDecode /DCTDecode]")
    with pytest.raises(PictureError, match="can't decode \\(FlateDecode\\)"):
        render_pdf_page(_pdf(tmp_path, scan), 1)


def test_a_flate_bomb_is_refused_before_it_is_unpacked(tmp_path):
    bomb = Scan(zlib.compress(b"\x00" * 5_000_000), 8, 8, "FlateDecode", b"/DeviceGray")
    with pytest.raises(PictureError, match="unpacks to more data than its size allows"):
        render_pdf_page(_pdf(tmp_path, bomb), 1)


def test_a_flate_bomb_in_a_palette_is_refused_before_it_is_unpacked(tmp_path):
    bomb = zlib.compress(b"\x00" * 5_000_000)
    lookup = b"<< /Filter /FlateDecode /Length %d >>\nstream\n" % len(bomb) + bomb + b"\nendstream"
    image = (
        b"<< /Type /XObject /Subtype /Image /Width 2 /Height 2 "
        b"/ColorSpace [/Indexed /DeviceRGB 255 4 0 R] /BitsPerComponent 8 /Length 4 >>\n"
        b"stream\n\x00\x00\x00\x00\nendstream"
    )
    path = tmp_path / "palette.pdf"
    path.write_bytes(_hand_pdf([lookup, image], b"q 612 0 0 792 0 0 cm /Scan Do Q"))
    with pytest.raises(PictureError, match="unpacks to more data than its size allows"):
        render_pdf_page(path, 1)


def test_a_palette_stored_in_another_way_is_refused(tmp_path):
    lookup = b"<< /Filter /LZWDecode /Length 3 >>\nstream\nabc\nendstream"
    image = (
        b"<< /Type /XObject /Subtype /Image /Width 1 /Height 1 "
        b"/ColorSpace [/Indexed /DeviceRGB 0 4 0 R] /BitsPerComponent 8 /Length 1 >>\n"
        b"stream\n\x00\nendstream"
    )
    path = tmp_path / "palette.pdf"
    path.write_bytes(_hand_pdf([lookup, image], b"q 612 0 0 792 0 0 cm /Scan Do Q"))
    with pytest.raises(PictureError, match="can't decode \\(LZWDecode\\)"):
        render_pdf_page(path, 1)


def test_a_damaged_flate_stream_is_refused(tmp_path):
    scan = Scan(b"not zlib", 8, 8, "FlateDecode", b"/DeviceGray")
    with pytest.raises(PictureError, match="damaged"):
        render_pdf_page(_pdf(tmp_path, scan), 1)


def test_a_page_with_no_picture_or_too_many(tmp_path, monkeypatch):
    with pytest.raises(PictureError, match="no picture"):
        render_pdf_page(_pdf(tmp_path, ["Du texte."]), 1)
    with pytest.raises(PictureError, match="missing"):
        render_pdf_page(_pdf(tmp_path, ["Du texte."]), 4)
    monkeypatch.setattr(pictures, "MAX_PAGE_PICTURES", 0)
    with pytest.raises(PictureError, match="more than 0 pictures"):
        render_pdf_page(_pdf(tmp_path, jpeg_scan(RED)), 1)


def test_a_picture_drawn_with_no_area_is_skipped(tmp_path):
    flat = jpeg_scan(RED, matrix=(612, 0, 0, 0, 0, 0))
    assert _pixel(render_pdf_page(_pdf(tmp_path, flat), 1)) == (255, 255, 255)


def test_a_picture_with_a_size_that_is_not_a_number(tmp_path):
    scan = Scan(b"\x00" * 64, 8, 8, None, extra=b"/Width (eight)")
    with pytest.raises(PictureError, match="no size"):
        render_pdf_page(_pdf(tmp_path, scan), 1)


def test_an_encrypted_pdf_picture_is_decrypted_first(tmp_path, monkeypatch):
    # pdfminer decrypts a stream with its decipher; the bounded inflate must do the same
    from pdfminer.pdftypes import PDFStream

    calls = []

    def decipher(objid, genno, data, attrs):
        calls.append(objid)
        return data

    original = PDFStream.__init__

    def init(self, attrs, rawdata, decipher_=None):
        original(self, attrs, rawdata, decipher)

    monkeypatch.setattr(PDFStream, "__init__", init)
    png = render_pdf_page(_pdf(tmp_path, flate_scan(BLUE)), 1)
    assert read_colour(png) == PAGE_TEXTS[BLUE]
    assert calls


@pytest.mark.parametrize("mode", ["P", "RGBA", "1"])
def test_pictures_in_other_modes_are_sent_as_rgb(tmp_path, mode):
    path = tmp_path / "page.png"
    Image.new("RGB", (30, 40), RED).convert(mode).save(path)
    with Image.open(io.BytesIO(render_picture(path, 1))) as image:
        assert image.mode == "RGB"


def test_jpeg_2000_and_cmyk_jpeg_pictures(tmp_path):
    jp2, cmyk = io.BytesIO(), io.BytesIO()
    Image.new("RGB", (40, 56), GREEN).save(jp2, "JPEG2000")
    Image.new("RGB", (40, 56), RED).convert("CMYK").save(cmyk, "JPEG")
    path = _pdf(
        tmp_path,
        Scan(jp2.getvalue(), 40, 56, "JPXDecode"),
        Scan(cmyk.getvalue(), 40, 56, "DCTDecode", b"/DeviceCMYK"),
    )
    assert read_colour(render_pdf_page(path, 1)) == PAGE_TEXTS[GREEN]
    assert _pixel(render_pdf_page(path, 2)) != (255, 255, 255)


def test_a_picture_with_no_colour_space_is_gray(tmp_path):
    scan = Scan(bytes([90]) * 64, 8, 8, None, b"[]")
    assert _pixel(render_pdf_page(_pdf(tmp_path, scan), 1)) == (90, 90, 90)


def test_a_picture_inside_a_form_is_drawn(tmp_path):
    image = (
        b"<< /Type /XObject /Subtype /Image /Width 2 /Height 2 /ColorSpace /DeviceRGB "
        b"/BitsPerComponent 8 /Length 12 >>\nstream\n" + bytes(BLUE) * 4 + b"\nendstream"
    )
    draw = b"1 0 0 1 0 0 cm /Im Do"
    form = (
        b"<< /Type /XObject /Subtype /Form /BBox [0 0 1 1] /Resources << /XObject "
        b"<< /Im 4 0 R >> >> /Length %d >>\nstream\n" % len(draw) + draw + b"\nendstream"
    )
    path = tmp_path / "form.pdf"
    path.write_bytes(_hand_pdf([image, form], b"q 612 0 0 792 0 0 cm /Scan Do Q"))
    assert read_colour(render_pdf_page(path, 1)) == PAGE_TEXTS[BLUE]


def test_an_icc_profile_with_an_odd_component_count_is_refused(tmp_path):
    profile = b"<< /N 2 /Length 0 >>\nstream\n\nendstream"
    image = (
        b"<< /Type /XObject /Subtype /Image /Width 2 /Height 2 /ColorSpace [/ICCBased 4 0 R] "
        b"/BitsPerComponent 8 /Length 8 >>\nstream\n" + b"\x00" * 8 + b"\nendstream"
    )
    path = tmp_path / "icc.pdf"
    path.write_bytes(_hand_pdf([profile, image], b"q 612 0 0 792 0 0 cm /Scan Do Q"))
    with pytest.raises(PictureError, match="colours Coglossa can't decode \\(ICCBased\\)"):
        render_pdf_page(path, 1)


def test_a_colour_space_given_by_reference_is_followed(tmp_path):
    profile = b"<< /N 3 /Length 0 >>\nstream\n\nendstream"
    space = b"[/ICCBased 4 0 R]"
    image = (
        b"<< /Type /XObject /Subtype /Image /Width 2 /Height 2 /ColorSpace 5 0 R "
        b"/BitsPerComponent 8 /Length 12 >>\nstream\n" + bytes(RED) * 4 + b"\nendstream"
    )
    path = tmp_path / "ref.pdf"
    path.write_bytes(_hand_pdf([profile, space, image], b"q 612 0 0 792 0 0 cm /Scan Do Q"))
    assert read_colour(render_pdf_page(path, 1)) == PAGE_TEXTS[RED]


# ------------------------------------------------------------------ one page per photo


def test_a_photo_with_pictures_inside_is_one_page(tmp_path):
    # Ultra HDR phone photos and many camera JPEGs carry a gain map, a depth map or a preview
    # after the photo: Pillow opens them as MPO, with a frame for each
    path = tmp_path / "photo.jpg"
    gain_map = Image.new("RGB", (30, 40), BLUE)
    Image.new("RGB", (60, 80), RED).save(path, "MPO", save_all=True, append_images=[gain_map])
    with Image.open(path) as image:
        assert (image.format, image.n_frames) == ("MPO", 2)
    assert picture_pages(path) == 1
    assert read_colour(render_picture(path, 1)) == PAGE_TEXTS[RED]
    with pytest.raises(PictureError, match="no page 2"):
        render_picture(path, 2)


def test_an_animated_png_is_one_page(tmp_path):
    path = tmp_path / "anim.png"
    frames = [Image.new("RGB", (60, 80), c) for c in (RED, BLUE, GREEN)]
    frames[0].save(path, save_all=True, append_images=frames[1:])
    with Image.open(path) as image:
        assert image.n_frames == 3
    assert picture_pages(path) == 1
    assert read_colour(render_picture(path, 1)) == PAGE_TEXTS[RED]


# ------------------------------------------------------------------ transparent pictures


def _text_on_clear(mode: str) -> Image.Image:
    """A 40 x 20 picture: black "text" on its left half, nothing on its right half; the clear
    half's colour is black too, as most editors store it."""
    if mode == "P":
        image = Image.new("P", (40, 20), 1)
        image.putpalette([0, 0, 0, 0, 0, 0])  # 0: the text, 1: clear
        image.paste(0, (0, 0, 20, 20))
        return image
    image = Image.new(mode, (40, 20), (0,) * len(mode))  # black, and clear everywhere
    alpha = Image.new("L", (40, 20), 0)
    alpha.paste(255, (0, 0, 20, 20))
    image.putalpha(alpha)
    return image


@pytest.mark.parametrize(
    ("mode", "fmt"), [("RGBA", "PNG"), ("LA", "PNG"), ("P", "PNG"), ("RGBA", "TIFF")]
)
def test_a_transparent_picture_is_drawn_on_white(tmp_path, mode, fmt):
    path = tmp_path / f"text.{fmt.lower()}"
    image = _text_on_clear(mode)
    image.save(path, fmt, **({"transparency": 1} if mode == "P" else {}))
    png = render_picture(path, 1)
    assert _pixel(png, 0.25) == (0, 0, 0)  # the text stays black
    assert _pixel(png, 0.75) == (255, 255, 255)  # what was clear is white paper


def _image(width: int, height: int, space: bytes, data: bytes, extra: bytes = b"") -> bytes:
    return (
        b"<< /Type /XObject /Subtype /Image /Width %d /Height %d %s /BitsPerComponent %d "
        % (width, height, space, 1 if b"ImageMask" in space else 8)
        + extra
        + b" /Length %d >>\nstream\n" % len(data)
        + data
        + b"\nendstream"
    )


def test_a_pdf_picture_with_a_soft_mask_is_drawn_on_the_white_page(tmp_path):
    # black "text" whose soft mask shows only its left half: the right half is the page
    smask = _image(2, 1, b"/ColorSpace /DeviceGray", b"\xff\x00")
    image = _image(2, 1, b"/ColorSpace /DeviceRGB", b"\x00" * 6, b"/SMask 4 0 R")
    path = tmp_path / "smask.pdf"
    path.write_bytes(_hand_pdf([smask, image], b"q 612 0 0 792 0 0 cm /Scan Do Q"))
    png = render_pdf_page(path, 1)
    assert _pixel(png, 0.25) == (0, 0, 0)
    assert _pixel(png, 0.75) == (255, 255, 255)


def test_a_pdf_picture_with_a_stencil_mask_shows_the_page_where_it_is_masked(tmp_path):
    # a blue picture whose mask paints its top row (0) and masks its bottom row (1)
    mask = _image(1, 2, b"/ImageMask true", b"\x00\x80")
    image = _image(1, 2, b"/ColorSpace /DeviceRGB", bytes(BLUE) * 2, b"/Mask 4 0 R")
    path = tmp_path / "mask.pdf"
    path.write_bytes(_hand_pdf([mask, image], b"q 612 0 0 792 0 0 cm /Scan Do Q"))
    png = render_pdf_page(path, 1)
    assert _pixel(png, y=0.25) == BLUE
    assert _pixel(png, y=0.75) == (255, 255, 255)


def test_a_stencil_paints_only_its_marks_over_the_pictures_below(tmp_path):
    # a scanned page's red background, then black "text" as a stencil over all of it: the
    # stencil's top row is painted (0), its bottom row is not (1), so the red shows there
    background = _image(1, 1, b"/ColorSpace /DeviceRGB", bytes(RED))
    stencil = _image(1, 2, b"/ImageMask true", b"\x00\x80")
    draw = b"/Bg Do /St Do"
    form = (
        b"<< /Type /XObject /Subtype /Form /BBox [0 0 1 1] /Resources << /XObject "
        b"<< /Bg 4 0 R /St 5 0 R >> >> /Length %d >>\nstream\n" % len(draw) + draw + b"\nendstream"
    )
    path = tmp_path / "stencil.pdf"
    path.write_bytes(_hand_pdf([background, stencil, form], b"q 612 0 0 792 0 0 cm /Scan Do Q"))
    png = render_pdf_page(path, 1)
    assert _pixel(png, y=0.25) == (0, 0, 0)
    assert _pixel(png, y=0.75) == RED


def test_a_jpeg_2000_picture_with_transparency_is_drawn_on_the_white_page(tmp_path):
    jp2 = io.BytesIO()
    _text_on_clear("RGBA").save(jp2, "JPEG2000")
    path = _pdf(tmp_path, Scan(jp2.getvalue(), 40, 20, "JPXDecode"))
    png = render_pdf_page(path, 1)
    assert _pixel(png, 0.25) == (0, 0, 0)
    assert _pixel(png, 0.75) == (255, 255, 255)
