"""Builds small PDFs for tests: text pages (Helvetica, WinAnsi encoding), image-only
"scanned" pages and blank pages; a Scan page (coglossa.testing.pictures) shows a real picture
for a model that reads pictures (CGL-160). Paragraphs are drawn 40 points apart, so pdfminer
sees each one as its own text box; "\\n" inside a paragraph starts a new line 14 points down.
A Pictured page (CGL-241) is a text page that shows pictures too."""

from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from coglossa.testing.pictures import Scan


def _escape(text: str) -> bytes:
    raw = text.encode("cp1252")
    return raw.replace(b"\\", b"\\\\").replace(b"(", b"\\(").replace(b")", b"\\)")


def _text_stream(paragraphs: list[str]) -> bytes:
    out = [b"BT /F1 12 Tf 14 TL"]
    y = 760
    for paragraph in paragraphs:
        lines = paragraph.split("\n")
        out.append(b"1 0 0 1 72 %d Tm" % y)
        for i, line in enumerate(lines):
            if i:
                out.append(b"T*")
            out.append(b"(" + _escape(line) + b") Tj")
        y -= 14 * len(lines) + 40
    out.append(b"ET")
    return b"\n".join(out)


_IMAGE_PAGE = b"q 200 0 0 200 100 400 cm /Im1 Do Q"


@dataclass(frozen=True)
class Pictured:
    """A text page with pictures (CGL-241): its paragraphs, then each Scan drawn by its
    matrix. The first paragraph's baseline is at 760 points, each next one 54 points down."""

    paragraphs: list[str]
    scans: list["Scan"] = field(default_factory=list)


def make_pdf(pages: Sequence["list[str] | str | Scan | Pictured"], *, rotate: int = 0) -> bytes:
    """pages: per page, a list of paragraphs, [] for a blank page, "image" for a page that
    shows a 1-pixel picture and has no text (a scanned page), a Scan, or a Pictured text page.
    `rotate`: every page's /Rotate."""
    from coglossa.testing.pictures import Scan, draw, image_object

    objects: list[bytes] = [b"", b""]  # 1: catalog, 2: page tree (filled in at the end)
    objects.append(
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>"
    )
    font = len(objects)
    objects.append(
        b"<< /Type /XObject /Subtype /Image /Width 1 /Height 1 /ColorSpace /DeviceGray "
        b"/BitsPerComponent 8 /Length 1 >>\nstream\n\x80\nendstream"
    )
    image = len(objects)
    kids = []
    for page in pages:
        scan = b""
        if isinstance(page, Scan):
            objects.append(image_object(page))
            scan = b" /Scan %d 0 R" % len(objects)
            content = draw(page)
        elif isinstance(page, Pictured):
            content = _text_stream(page.paragraphs)
            for n, picture in enumerate(page.scans, 1):
                objects.append(image_object(picture))
                scan += b" /P%d %d 0 R" % (n, len(objects))
                content += b"\n" + draw(picture, b"/P%d" % n)
        else:
            content = _IMAGE_PAGE if page == "image" else _text_stream(list(page))
        objects.append(b"<< /Length %d >>\nstream\n" % len(content) + content + b"\nendstream")
        stream = len(objects)
        objects.append(
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Rotate %d /Resources << "
            b"/Font << /F1 %d 0 R >> /XObject << /Im1 %d 0 R%s >> >> /Contents %d 0 R >>"
            % (rotate, font, image, scan, stream)
        )
        kids.append(len(objects))
    objects[0] = b"<< /Type /Catalog /Pages 2 0 R >>"
    objects[1] = b"<< /Type /Pages /Kids [%s] /Count %d >>" % (
        b" ".join(b"%d 0 R" % k for k in kids),
        len(kids),
    )
    out = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
    offsets = []
    for number, body in enumerate(objects, start=1):
        offsets.append(len(out))
        out += b"%d 0 obj\n" % number + body + b"\nendobj\n"
    xref = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1)
    for offset in offsets:
        out += b"%010d 00000 n \n" % offset
    out += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (
        len(objects) + 1,
        xref,
    )
    return bytes(out)
