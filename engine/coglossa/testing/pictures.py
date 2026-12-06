"""Pictures of pages for tests (CGL-160), and a stand-in for a model that reads them.

A test page is one solid colour; the fake model "reads" a picture by the colour at its centre
(`read_colour`), looking it up in PAGE_TEXTS, and answers UNREADABLE for any other colour. So a
test can tell which page a passage came from, and whether the page was drawn where it belongs,
without a real vision model."""

import io
import zlib
from collections.abc import Mapping
from dataclasses import dataclass

from PIL import Image

from coglossa.stages.ocr import UNREADABLE

RED, BLUE, GREEN, GREY = (200, 30, 30), (30, 30, 200), (30, 160, 30), (128, 128, 128)
PAGE_TEXTS: dict[tuple[int, int, int], str] = {
    RED: "Le chat dort sur le tapis.",
    BLUE: "Il pleut depuis ce matin.\n\nNous partirons demain.",
    GREEN: "La lettre est arrivée hier.",
}
_TOLERANCE = 40  # JPEG shifts a solid colour a little


def solid(
    colour: tuple[int, int, int], size: tuple[int, int] = (200, 280), fmt: str = "PNG"
) -> bytes:
    out = io.BytesIO()
    Image.new("RGB", size, colour).save(out, fmt)
    return out.getvalue()


def read_colour(png: bytes, texts: Mapping[tuple[int, int, int], str] = PAGE_TEXTS) -> str:
    """What the fake model reads in a picture: the text of the colour at its centre."""
    with Image.open(io.BytesIO(png)) as image:
        rgb = image.convert("RGB")
        pixel = rgb.getpixel((rgb.width // 2, rgb.height // 2))
    assert isinstance(pixel, tuple)
    for colour, text in texts.items():
        if all(abs(a - b) <= _TOLERANCE for a, b in zip(colour, pixel, strict=True)):
            return text
    return UNREADABLE


@dataclass(frozen=True)
class Scan:
    """A scanned PDF page: one picture XObject drawn by `matrix` (a, b, c, d, e, f)."""

    data: bytes
    width: int
    height: int
    filter: str | None = "DCTDecode"
    colorspace: bytes = b"/DeviceRGB"
    bits: int = 8
    extra: bytes = b""  # more image dictionary entries, e.g. b"/DecodeParms << ... >>"
    matrix: tuple[float, ...] = (612, 0, 0, 792, 0, 0)  # the whole Letter page


def jpeg_scan(colour: tuple[int, int, int], **kwargs: object) -> Scan:
    return Scan(solid(colour, fmt="JPEG"), 200, 280, **kwargs)  # type: ignore[arg-type]


def flate_scan(colour: tuple[int, int, int], size: tuple[int, int] = (20, 28)) -> Scan:
    w, h = size
    return Scan(zlib.compress(bytes(colour) * (w * h)), w, h, "FlateDecode")


def ccitt_scan(black: bool, *, k: int = -1, black_is_1: bool = False) -> Scan:
    """A 1-bit fax picture, all black or all white, as Pillow's libtiff encodes it. libtiff codes
    1 bits as black runs, whatever the TIFF's photometric says, so a black picture is all 1s
    (white in Pillow's mode "1"); poppler draws these as scanners' fax PDFs, black as black."""
    image = Image.new("1", (64, 32), 1 if black else 0)
    out = io.BytesIO()
    image.save(out, "TIFF", compression="group4" if k < 0 else "group3")
    with Image.open(io.BytesIO(out.getvalue())) as tiff:
        offset = tiff.tag_v2[273][0]
        length = tiff.tag_v2[279][0]
    data = out.getvalue()[offset : offset + length]
    params = b"/DecodeParms << /K %d /Columns 64 /Rows 32 /BlackIs1 %s >>" % (
        k,
        b"true" if black_is_1 else b"false",
    )
    return Scan(data, 64, 32, "CCITTFaxDecode", b"/DeviceGray", 1, params)


def tiff_pages(*colours: tuple[int, int, int]) -> bytes:
    frames = [Image.new("RGB", (60, 80), c) for c in colours]
    out = io.BytesIO()
    frames[0].save(out, "TIFF", save_all=True, append_images=frames[1:])
    return out.getvalue()


def image_object(scan: Scan) -> bytes:
    entries = b"/Type /XObject /Subtype /Image /Width %d /Height %d /ColorSpace %s " % (
        scan.width,
        scan.height,
        scan.colorspace,
    )
    entries += b"/BitsPerComponent %d " % scan.bits
    if scan.filter:
        entries += b"/Filter /" + scan.filter.encode() + b" "
    entries += scan.extra + b" /Length %d" % len(scan.data)
    return b"<< " + entries + b" >>\nstream\n" + scan.data + b"\nendstream"


def draw(scan: Scan, name: bytes = b"/Scan") -> bytes:
    return b"q " + b" ".join(b"%g" % v for v in scan.matrix) + b" cm " + name + b" Do Q"
