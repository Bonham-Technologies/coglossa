"""Pictures of pages for a model that reads them (CGL-160): the pages of a picture file (PNG,
JPEG, TIFF), and the scanned pages of a PDF, drawn from the pictures the page shows. Everything
is local: Pillow (shipped with the engine) decodes and draws, pdfminer finds a page's pictures.

A scanned page has no text, only pictures, so drawing those pictures where the page puts them
is drawing the page. Pictures stored in a way Pillow cannot decode (JBIG2, or LZW and other rare
encodings) make the page unreadable, and it is listed as such: never skipped silently.

Pictures are untrusted input. A picture is decoded only if it is at most MAX_PIXELS pixels, a
compressed one only up to the size its dimensions allow (a "decompression bomb" is refused
before it is unpacked), and a file is read from pictures only up to MAX_PAGES pages.

Pictures inside a Word, PowerPoint or PDF file (CGL-241) are found by the file's ingestor
(`EmbeddedPicture`) and drawn here: a picture stored in a Word or PowerPoint file only if it is
a PNG, JPEG, GIF, BMP or TIFF picture (no other parser sees it), a PDF's picture as a scanned
page's is decoded. coglossa.stages.picture_text reads them."""

import hashlib
import io
import math
import struct
import warnings
import zlib
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any

from pdfminer.high_level import extract_pages
from pdfminer.layout import LAParams, LTFigure, LTImage, LTPage
from pdfminer.pdftypes import (
    LITERALS_CCITTFAX_DECODE,
    LITERALS_DCT_DECODE,
    LITERALS_FLATE_DECODE,
    LITERALS_JBIG2_DECODE,
    LITERALS_JPX_DECODE,
    PDFStream,
    resolve1,
)
from pdfminer.psparser import PSLiteral
from PIL import Image, ImageOps, UnidentifiedImageError

from coglossa.schema import Region, TableCellPosition

PICTURE_EXTENSIONS = (".png", ".jpg", ".jpeg", ".tif", ".tiff")
# The formats Pillow may open a picture file as: no other parser sees an upload
_FILE_FORMATS = ["PNG", "JPEG", "TIFF"]  # a multi-picture JPEG opens as JPEG (MPO)
MAX_SIDE = 1600  # the longest side of a picture sent to the model, in pixels
MAX_PIXELS = 40_000_000  # the largest picture decoded: an A4 page scanned at 600 dpi is 35 million
MAX_PAGE_PICTURES = 200  # pictures drawn on one scanned page (some scanners store strips)
MAX_PAGES = 500  # pages read from pictures in one file
# CGL-241: pictures inside a document. Smaller than either of the first two, a picture holds no
# text worth reading (an icon, a bullet, a rule); past either of the last two, a file's other
# pictures are not read
MIN_SIDE = 24  # pixels on its shorter side
MIN_PIXELS = 10_000
MAX_FILE_PICTURES = 100
MAX_FILE_PIXELS = 400_000_000
# The formats a picture stored in a Word or PowerPoint file may be opened as
_EMBEDDED_FORMATS = ["PNG", "JPEG", "GIF", "BMP", "TIFF"]


class PictureError(Exception):
    """A page's picture cannot be made; the message says why, in plain words."""


class PictureTooLarge(PictureError):
    """A picture of more than MAX_PIXELS pixels, which is never decoded (CGL-241)."""


def is_picture(name: str) -> bool:
    return PurePosixPath(name).suffix.lower() in PICTURE_EXTENSIONS


def _png(image: Image.Image) -> bytes:
    """`image` scaled down to MAX_SIDE at most, as a PNG; a transparent picture is drawn on
    white, as on paper (its clear parts often hold black, which would hide black text)."""
    if image.has_transparency_data:
        image = image.convert("RGBA")
    elif image.mode not in ("L", "RGB"):
        image = image.convert("RGB")
    image.thumbnail((MAX_SIDE, MAX_SIDE), Image.Resampling.LANCZOS)
    if image.mode == "RGBA":
        image = Image.alpha_composite(Image.new("RGBA", image.size, "white"), image)
        image = image.convert("RGB")
    out = io.BytesIO()
    image.save(out, "PNG")
    return out.getvalue()


def _check_size(width: int, height: int) -> None:
    if width <= 0 or height <= 0:
        raise PictureError("its picture has no size")
    if width * height > MAX_PIXELS:
        raise PictureTooLarge(
            f"its picture is too large to read ({width} x {height} pixels; the most is "
            f"{MAX_PIXELS // 1_000_000} million)"
        )


def _open_file(path: Path) -> Image.Image:
    """A picture file, opened without decoding it (only its header is read)."""
    try:
        with warnings.catch_warnings():
            # sizes are checked here, page by page, against MAX_PIXELS
            warnings.simplefilter("ignore", Image.DecompressionBombWarning)
            return Image.open(path, formats=_FILE_FORMATS)
    except Image.DecompressionBombError as e:
        raise PictureTooLarge("its picture is too large to read") from e
    except (UnidentifiedImageError, ValueError, SyntaxError, struct.error) as e:
        raise PictureError("it is not a picture Coglossa can open (PNG, JPEG or TIFF)") from e


def _page_count(image: Image.Image) -> int:
    """A TIFF can hold several pages. Every other picture is one page, though a JPEG may carry
    more pictures (a phone's gain map, depth map or preview, opened as MPO) and a PNG may be
    animated: those are not pages."""
    return getattr(image, "n_frames", 1) if image.format == "TIFF" else 1


def picture_pages(path: Path) -> int:
    """How many pages a picture file has."""
    try:
        with _open_file(path) as image:
            return _page_count(image)
    except PictureError:
        raise
    except Exception as e:  # Pillow raises many unrelated types for damaged files
        raise PictureError("it is not a picture Coglossa can open (PNG, JPEG or TIFF)") from e


def render_picture(path: Path, number: int) -> bytes:
    """Page `number` (from 1) of a picture file, as a PNG for the model."""
    try:
        with _open_file(path) as image:
            if not 1 <= number <= _page_count(image):
                raise PictureError(f"the picture has no page {number}")
            image.seek(number - 1)
            return _render(image)
    except PictureError:
        raise
    except Exception as e:  # Pillow raises many unrelated types for damaged files
        raise PictureError("its picture is damaged and can't be decoded") from e


def _render(image: Image.Image) -> bytes:
    """An opened, not yet decoded picture as a PNG for the model; its size is checked first."""
    _check_size(*image.size)
    if image.format in ("JPEG", "MPO"):
        image.draft("RGB", (MAX_SIDE, MAX_SIDE))  # decode at a smaller scale
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", Image.DecompressionBombWarning)
        image.load()
        upright = ImageOps.exif_transpose(image)  # a phone photo taken sideways
    return _png(upright)


# ------------------------------------------------------------------ pictures inside documents


@dataclass(frozen=True)
class PdfPicture:
    """A picture on a PDF page with text (CGL-241): the `nth` (from 0) that pdf_pictures finds on
    page `page` (from 1), of `width` x `height` stored pixels (0 when the file gives none)."""

    path: Path
    page: int
    nth: int
    width: int
    height: int


@dataclass(frozen=True)
class EmbeddedPicture:
    """A picture inside a Word, PowerPoint or PDF file (CGL-241), where its ingestor found it.
    `after`: how many of the document's blocks come before it, so its text goes where it is
    read; `key`: the sha256 of what the file stores of it (identical pictures are read once),
    None for one the file does not hold (old-style VML markup, or a link to another file), which
    is named and never read; `source`: the stored bytes of a Word or PowerPoint picture, or
    where a PDF's is; `place`: its page or slide, for a picture repeated on many of them."""

    after: int
    locator: str
    key: str | None
    source: bytes | PdfPicture | None
    place: int | None = None
    page: int | None = None
    region: Region | None = None
    cell: TableCellPosition | None = None
    note: str | None = None


def picture_key(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _open_bytes(data: bytes) -> Image.Image:
    """A picture stored in a document, opened without decoding it, only as one of
    _EMBEDDED_FORMATS: never by guessing its format."""
    try:
        with warnings.catch_warnings():
            # sizes are checked against MAX_PIXELS before anything is decoded
            warnings.simplefilter("ignore", Image.DecompressionBombWarning)
            return Image.open(io.BytesIO(data), formats=_EMBEDDED_FORMATS)
    except Image.DecompressionBombError as e:
        raise PictureTooLarge("its picture is too large to read") from e
    except (UnidentifiedImageError, ValueError, SyntaxError, struct.error) as e:
        raise PictureError("it is not a picture Coglossa can open") from e


def picture_size(source: bytes | PdfPicture) -> tuple[int, int]:
    """A picture's stored size in pixels, from its header only; PictureTooLarge past
    MAX_PIXELS, PictureError when it can't be opened."""
    if isinstance(source, PdfPicture):
        _check_size(source.width, source.height)
        return source.width, source.height
    try:
        with _open_bytes(source) as image:
            _check_size(*image.size)
            return image.size
    except PictureError:
        raise
    except Exception as e:  # Pillow raises many unrelated types for damaged files
        raise PictureError("its picture is damaged and can't be decoded") from e


def render_embedded(source: bytes | PdfPicture) -> bytes:
    """A picture inside a document as a PNG for the model."""
    if isinstance(source, PdfPicture):
        return render_pdf_picture(source)
    try:
        with _open_bytes(source) as image:
            return _render(image)
    except PictureError:
        raise
    except Exception as e:  # Pillow raises many unrelated types for damaged files
        raise PictureError("its picture is damaged and can't be decoded") from e


# ------------------------------------------------------------------ scanned PDF pages


def _page_pictures(container: Any) -> Iterator[tuple[LTFigure, LTImage]]:
    """Each picture on a page, with the figure whose matrix places it."""
    for element in container:
        if isinstance(element, LTFigure):
            for child in element:
                if isinstance(child, LTImage):
                    yield element, child
            yield from _page_pictures(element)


def pdf_pictures(page: Any) -> list[LTImage]:
    """The pictures on a PDF page in one order, which both finding them (coglossa.ingest.pdf)
    and drawing one (render_pdf_picture) count by (CGL-241)."""
    return [picture for _, picture in _page_pictures(page)]


def pdf_picture_key(picture: LTImage) -> str:
    """What a PDF stores of a picture, hashed: the same picture on many pages has one key."""
    width, height = (resolve1(v) for v in picture.srcsize)
    return picture_key(_raw(picture.stream) + f"{width}x{height}".encode())


def render_pdf_picture(picture: PdfPicture) -> bytes:
    """A picture on a PDF page, its masks drawn on white, as a PNG for the model (CGL-241)."""
    # read as the PDF ingestor reads the page, so pdf_pictures counts its pictures alike
    pages = extract_pages(
        picture.path, page_numbers=[picture.page - 1], laparams=LAParams(all_texts=True)
    )
    try:
        page = next(pages, None)
        found = pdf_pictures(page) if page is not None else []
        if picture.nth >= len(found):
            raise PictureError("the picture is missing from its page")
        shown = (float(MAX_SIDE), float(MAX_SIDE))
        image = _decode(found[picture.nth], shown)
        cover = _cover(found[picture.nth], image, shown)
        canvas = Image.new("RGB", image.size, "white")
        canvas.paste(image.convert("RGB"), (0, 0), cover)
        return _png(canvas)
    except PictureError:
        raise
    except Exception as e:  # pdfminer and Pillow raise many unrelated types for damaged data
        raise PictureError("its picture is damaged and can't be decoded") from e
    finally:
        pages.close()


def render_pdf_page(path: Path, number: int) -> bytes:
    """Scanned page `number` (from 1) of a PDF, drawn from its pictures, as a PNG."""
    # the generator keeps the file open while the page's objects are read from it
    pages = extract_pages(path, page_numbers=[number - 1])
    try:
        page = next(pages, None)
        if page is None:
            raise PictureError("the page is missing")
        return _png(_draw(page))
    except PictureError:
        raise
    except Exception as e:  # pdfminer and Pillow raise many unrelated types for damaged data
        raise PictureError("its picture is damaged and can't be decoded") from e
    finally:
        pages.close()


def _draw(page: LTPage) -> Image.Image:
    """The page's pictures, drawn where its matrices put them on a white page."""
    x0, _, x1, y1 = page.bbox
    width, height = x1 - x0, page.height
    scale = MAX_SIDE / max(width, height, 1)
    size = (max(1, round(width * scale)), max(1, round(height * scale)))
    canvas = Image.new("RGB", size, "white")
    pictures = list(_page_pictures(page))
    if not pictures:
        raise PictureError("the page has no picture")
    if len(pictures) > MAX_PAGE_PICTURES:
        raise PictureError(f"the page is made of more than {MAX_PAGE_PICTURES} pictures")
    for figure, picture in pictures:
        a, b, c, d, e, f = (float(v) for v in figure.matrix)
        det = a * d - b * c
        if abs(det) < 1e-9:
            continue  # drawn with no area
        # the picture's own size on the page, in canvas pixels: no need to decode more
        shown = (math.hypot(a, b) * scale, math.hypot(c, d) * scale)
        image = _decode(picture, shown)
        w, h = image.size
        # canvas pixel (X, Y) is page point (x0 + X/scale, y1 - Y/scale); the matrix's inverse
        # takes a page point to (u, v) on the picture's unit square, v going up from its bottom
        # row; picture pixel (u * w, (1 - v) * h)
        dx, dy = x0 - e, y1 - f
        u0, ux, uy = (d * dx - c * dy) / det, d / (scale * det), c / (scale * det)
        v0, vx, vy = (a * dy - b * dx) / det, -b / (scale * det), -a / (scale * det)
        data = (w * ux, w * uy, w * u0, -h * vx, -h * vy, h * (1 - v0))
        rgb = image.convert("RGB")
        placed = rgb.transform(size, Image.Transform.AFFINE, data, Image.Resampling.BILINEAR)
        cover = _cover(picture, image, shown)
        if cover is None:
            cover = Image.new("L", image.size, 255)
        mask = cover.transform(
            size, Image.Transform.AFFINE, data, Image.Resampling.NEAREST, fillcolor=0
        )
        canvas.paste(placed, (0, 0), mask)
    return canvas


def _cover(picture: LTImage, image: Image.Image, shown: tuple[float, float]) -> Image.Image | None:
    """How much of the page under each of the picture's pixels it covers (255: all of it, 0:
    none, so the page shows), or None for a picture that covers all of its square."""
    # `image` is decoded, its /Decode array applied, so for a stencil 0 is always painted
    if picture.imagemask:  # a stencil: its dark samples are painted, the rest shows the page
        return ImageOps.invert(image.convert("L"))
    for key in ("SMask", "Mask"):  # a soft mask (how much), or a stencil (0, decoded: painted)
        mask = resolve1(picture.stream.get(key))
        if isinstance(mask, PDFStream):
            cover = _decode(LTImage(key, mask, (0, 0, 1, 1)), shown).convert("L")
            if key == "Mask":
                cover = ImageOps.invert(cover)
            return cover.resize(image.size, Image.Resampling.BILINEAR)
    if image.has_transparency_data:  # a JPEG 2000 picture with its own transparency
        return image.convert("RGBA").getchannel("A")
    return None


def _names(stream: PDFStream) -> list[str]:
    return [f.name if isinstance(f, PSLiteral) else str(f) for f, _ in stream.get_filters()]


def _is(name: str, literals: tuple[PSLiteral, ...]) -> bool:
    return any(name == lit.name for lit in literals)


def _decode(picture: LTImage, shown: tuple[float, float]) -> Image.Image:
    stream = picture.stream
    width, height = (resolve1(v) for v in picture.srcsize)
    if not isinstance(width, int) or not isinstance(height, int):
        raise PictureError("its picture has no size")
    _check_size(width, height)
    names = _names(stream)
    if any(_is(n, LITERALS_JBIG2_DECODE) for n in names):
        raise PictureError("its picture is stored as JBIG2, which Coglossa can't decode")
    last = names[-1] if names else ""
    if _is(last, LITERALS_DCT_DECODE) or _is(last, LITERALS_JPX_DECODE):
        image = _compressed(stream, names, shown)
    elif names and _is(names[0], LITERALS_CCITTFAX_DECODE) and len(names) == 1:
        image = _ccitt(stream, width, height)
    elif names and not (len(names) == 1 and _is(names[0], LITERALS_FLATE_DECODE)):
        raise PictureError(f"its picture is stored in a way Coglossa can't decode ({names[0]})")
    else:
        image = _samples(picture, width, height)
    image = _apply_decode(picture, image)
    return image.convert("RGB") if image.mode == "CMYK" else image


def _apply_decode(picture: LTImage, image: Image.Image) -> Image.Image:
    """The samples as the picture's /Decode array maps them: [1 0] turns them over, so a 1 reads
    as 0 (for a stencil: its 1 samples are painted). This comes after the decoder's own reading,
    such as a fax picture's BlackIs1, so the two compose as a PDF reader composes them."""
    decode = resolve1(picture.stream.get_any(("D", "Decode")))
    if not (isinstance(decode, list) and len(decode) >= 2 and resolve1(decode[0]) == 1):
        return image
    if image.mode in ("1", "P"):
        image = image.convert("L")
    elif image.mode not in ("L", "LA", "RGB", "RGBA", "CMYK"):
        image = image.convert("RGBA" if image.has_transparency_data else "RGB")
    # every colour channel turned over (CMYK in its own space); transparency is kept
    return image.point(
        [255 - v if band != "A" else v for band in image.getbands() for v in range(256)]
    )


def _raw(stream: PDFStream) -> bytes:
    """The stream's bytes before its filters, decrypted as pdfminer would."""
    data = stream.rawdata if stream.rawdata is not None else b""
    if stream.decipher and stream.objid is not None and stream.genno is not None:
        data = stream.decipher(stream.objid, stream.genno, data, stream.attrs)
    return data


def _compressed(stream: PDFStream, names: list[str], shown: tuple[float, float]) -> Image.Image:
    """A JPEG or JPEG 2000 picture; its size is checked before it is decoded."""
    if len(names) != 1:
        raise PictureError(f"its picture is stored in a way Coglossa can't decode ({names[0]})")
    jpeg = _is(names[0], LITERALS_DCT_DECODE)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", Image.DecompressionBombWarning)
        image = Image.open(io.BytesIO(_raw(stream)), formats=["JPEG" if jpeg else "JPEG2000"])
        _check_size(*image.size)
        if jpeg:
            image.draft("RGB", (max(1, round(shown[0])), max(1, round(shown[1]))))
        image.load()
    if jpeg and image.mode == "CMYK":
        # Pillow turns every CMYK JPEG over as it loads it, assuming Photoshop's inverted
        # samples; a PDF reader draws the stored samples as they are and leaves turning them
        # over to the picture's /Decode array (Photoshop's come with [1 0 1 0 1 0 1 0])
        image = image.point(lambda v: 255 - v)
    return image


# CCITT fax pictures are wrapped in a one-strip TIFF for Pillow's libtiff, which decodes no more
# rows than the TIFF says.
def _ccitt(stream: PDFStream, width: int, height: int) -> Image.Image:
    params = resolve1(stream.get_filters()[0][1]) or {}
    k = int(resolve1(params.get("K", 0)))
    rows = int(resolve1(params.get("Rows", height))) or height
    columns = int(resolve1(params.get("Columns", 1728)))
    black_is_1 = bool(resolve1(params.get("BlackIs1", False)))
    _check_size(columns, rows)
    data = _raw(stream)
    compression = 4 if k < 0 else 3  # group 4, or group 3 (1D for K = 0, 2D for K > 0)
    tags = [
        (256, 4, columns),  # width
        (257, 4, rows),  # height
        (258, 3, 1),  # bits per sample
        (259, 3, compression),
        # libtiff gives black runs as 1 bits; photometric 0 (WhiteIsZero) shows them black, as
        # PDF draws them when BlackIs1 is false; with BlackIs1 true, PDF makes black runs 1 bits
        # and DeviceGray shows 1 as white, so photometric 1 (BlackIsZero)
        (262, 3, 1 if black_is_1 else 0),
        (273, 4, 0),  # strip offset, filled in below
        (277, 3, 1),  # samples per pixel
        (278, 4, rows),  # rows per strip
        (279, 4, len(data)),  # strip byte count
    ]
    if compression == 3:
        tags.append((292, 4, 1 if k > 0 else 0))  # T4 options: 2D coding when K > 0
    header = 8 + 2 + 12 * len(tags) + 4
    out = bytearray(b"II*\x00" + struct.pack("<I", 8) + struct.pack("<H", len(tags)))
    for tag, kind, value in tags:
        value = header if tag == 273 else value
        packed = struct.pack("<HH", value, 0) if kind == 3 else struct.pack("<I", value)
        out += struct.pack("<HHI", tag, kind, 1) + packed
    out += struct.pack("<I", 0) + data
    image = Image.open(io.BytesIO(bytes(out)), formats=["TIFF"])
    image.load()
    return image


def _components(picture: LTImage) -> tuple[int, Image.Image | None]:
    """How many samples a pixel has, and, for an indexed picture, its palette as a 1-pixel-high
    RGB image."""
    space = [resolve1(c) for c in picture.colorspace if c is not None]
    head = space[0] if space else None
    if isinstance(head, list) and head:  # [/ICCBased stream], [/Indexed base hival lookup], ...
        space, head = [resolve1(c) for c in head], resolve1(head[0])
    name = head.name if isinstance(head, PSLiteral) else ""
    if picture.imagemask or name in ("DeviceGray", "CalGray", "G", ""):
        return 1, None
    if name in ("DeviceRGB", "CalRGB", "RGB", "Lab"):
        return 3, None
    if name in ("DeviceCMYK", "CMYK"):
        return 4, None
    if name == "ICCBased" and len(space) > 1 and isinstance(space[1], PDFStream):
        n = resolve1(space[1].get("N"))
        if n in (1, 3, 4):
            return n, None
    if name in ("Indexed", "I") and len(space) == 4:
        return 1, _palette(space[1], space[3])
    raise PictureError(f"its picture uses colours Coglossa can't decode ({name or 'unknown'})")


def _palette(base: Any, lookup: Any) -> Image.Image:
    base = resolve1(base)
    base_name = (resolve1(base[0]) if isinstance(base, list) else base).name
    n = {"DeviceGray": 1, "CalGray": 1, "G": 1, "DeviceCMYK": 4, "CMYK": 4}.get(base_name, 3)
    if isinstance(lookup, PDFStream):
        _refuse_bomb(lookup, 256 * 4 + 1024)  # at most 256 colours of 4 samples
        table = lookup.get_data()
    else:
        table = bytes(lookup)
    count = len(table) // n
    mode = {1: "L", 3: "RGB", 4: "CMYK"}[n]
    return Image.frombytes(mode, (count, 1), table[: count * n]).convert("RGB")


def _refuse_bomb(stream: PDFStream, limit: int) -> None:
    """Inflate a Flate stream once with a limit, so one that unpacks to more than `limit` bytes
    is refused before pdfminer unpacks all of it. A stream with no filter passes; one with any
    other filter is refused."""
    names = _names(stream)
    if not names:
        return
    if len(names) != 1 or not _is(names[0], LITERALS_FLATE_DECODE):
        raise PictureError(f"its picture is stored in a way Coglossa can't decode ({names[0]})")
    try:
        inflated = zlib.decompressobj().decompress(_raw(stream), limit + 1)
    except zlib.error as e:
        raise PictureError("its picture is damaged and can't be decoded") from e
    if len(inflated) > limit:
        raise PictureError("its picture unpacks to more data than its size allows")


def _samples(picture: LTImage, width: int, height: int) -> Image.Image:
    """An uncompressed or Flate-compressed picture: its samples as written."""
    stream = picture.stream
    bits = resolve1(picture.bits) if not picture.imagemask else 1
    components, palette = _components(picture)
    if bits not in (1, 2, 4, 8) or (components > 1 and bits != 8):
        raise PictureError(f"its picture uses {bits}-bit colours, which Coglossa can't decode")
    expected = math.ceil(width * bits * components / 8) * height
    _refuse_bomb(stream, expected + height + 1024)  # row filter bytes allowed
    data = stream.get_data()
    if len(data) < expected:
        raise PictureError("its picture is damaged and can't be decoded")
    if palette is not None:
        image = Image.frombytes("P", (width, height), data, "raw", f"P;{bits}" if bits < 8 else "P")
        image.putpalette(palette.tobytes())
    elif components == 1:
        raw = {1: "1", 2: "L;2", 4: "L;4", 8: "L"}[bits]
        image = Image.frombytes("1" if bits == 1 else "L", (width, height), data, "raw", raw)
        if picture.imagemask:  # a stencil: 0 is painted (black), 1 shows the page (white),
            # unless its Decode array turns them over (_apply_decode)
            image = image.convert("L")
    else:
        image = Image.frombytes({3: "RGB", 4: "CMYK"}[components], (width, height), data)
    return image
