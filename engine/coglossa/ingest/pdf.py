"""PDF ingestion for PDFs with a text layer (spec §4.1). Each text box pdfminer finds becomes
a paragraph with its page number. A page that shows an image but has no text is a scanned
page: ingest stops with needs_ocr. With an ocr role, a model reads those pages from their
pictures instead (CGL-160, coglossa.stages.ocr), using the text the error carries for the other
pages. Bare page numbers are dropped; blank pages are skipped.

With an ocr role the pictures on the pages with text are found too (CGL-241,
`read_with_pictures`), each where its top edge falls among the page's paragraphs (pdfminer
lists a page's pictures after all of its text). A page whose pictures cover three quarters of
it with most of its text over them is a scan with a text layer: its text is read, its pictures
are not. So is a page drawn from more than MAX_PAGE_PICTURES pictures (strips, tiles or a
pattern), as a scanned page is never drawn from more."""

import re
from collections.abc import Iterator
from itertools import pairwise
from pathlib import Path
from typing import Any

from pdfminer.high_level import extract_pages
from pdfminer.layout import LAParams, LTFigure, LTImage, LTTextContainer
from pdfminer.pdfdocument import PDFPasswordIncorrect
from pdfminer.pdftypes import resolve1

from coglossa.ingest.base import IngestError, error_reason, file_sha256, strip_nul
from coglossa.ingest.pictures import (
    MAX_PAGE_PICTURES,
    EmbeddedPicture,
    PdfPicture,
    pdf_picture_key,
    pdf_pictures,
)
from coglossa.schema import Block, BlockKind, Provenance, SourceDocument

Box = tuple[float, float, float, float]  # x0, y0, x1, y1
# CGL-241: a text page this much covered by pictures, most of its text over them, is a scan
# with a text layer
SCAN_COVER = 0.75

_HYPHENATED = re.compile(r"(\w)-\n(\w)")
_WHITESPACE = re.compile(r"\s+")
_PAGE_NUMBER = re.compile(r"^\d{1,4}$")


class NeedsOCRError(IngestError):
    """`pages`: the scanned pages; `blocks`: the text of every other page (CGL-160);
    `pictures`: the pictures on those pages, when they were looked for (CGL-241)."""

    retryable = True  # a model that reads pictures can be set up, and a retry then reads them

    def __init__(
        self,
        filename: str,
        pages: list[int],
        blocks: list[Block] | None = None,
        pictures: list[EmbeddedPicture] | None = None,
    ) -> None:
        self.pages = pages
        self.blocks = blocks or []
        self.pictures = pictures or []
        super().__init__(
            f"{filename} needs OCR (needs_ocr): page(s) {', '.join(map(str, pages))} have no "
            "text layer; scanned pages are not supported yet, use a PDF with a text layer"
        )


def _join_hyphenated(match: re.Match[str]) -> str:
    before, after = match.group(1), match.group(2)
    return before + after if after.islower() else match.group(0)


def clean_paragraph(raw: str) -> str:
    """A paragraph on one line: hyphenated line breaks joined, whitespace collapsed."""
    text = _HYPHENATED.sub(_join_hyphenated, strip_nul(raw))
    return _WHITESPACE.sub(" ", text).strip()


def _walk(elements: Any) -> Iterator[Any]:
    for element in elements:
        yield element
        if isinstance(element, LTFigure):
            yield from _walk(element)


def _page_content(page: Any) -> tuple[list[tuple[str, Box]], bool]:
    texts: list[tuple[str, Box]] = []
    has_image = False
    for element in _walk(page):
        if isinstance(element, LTTextContainer):
            text = clean_paragraph(element.get_text())
            if text and not _PAGE_NUMBER.match(text):
                texts.append((text, element.bbox))
        elif isinstance(element, LTImage):
            has_image = True
    return texts, has_image


def _clip(box: Box, page: Box) -> Box:
    return (max(box[0], page[0]), max(box[1], page[1]), min(box[2], page[2]), min(box[3], page[3]))


def _union_area(boxes: list[Box]) -> float:
    """The area the boxes cover together, overlaps counted once."""
    xs = sorted({x for b in boxes for x in (b[0], b[2])})
    area = 0.0
    for left, right in pairwise(xs):
        spans = sorted((b[1], b[3]) for b in boxes if b[0] <= left and b[2] >= right)
        covered, top = 0.0, float("-inf")
        for bottom, upper in spans:
            covered += max(0.0, upper - max(bottom, top))
            top = max(top, upper)
        area += covered * (right - left)
    return area


def _inside(point: tuple[float, float], box: Box) -> bool:
    return box[0] <= point[0] <= box[2] and box[1] <= point[1] <= box[3]


def _is_scan(page: Box, pictures: list[Box], texts: list[Box]) -> bool:
    """A scan with a text layer: its pictures cover most of the page and most of its text lies
    over them. A page with one large screenshot and its text beside it is not one."""
    boxes = [b for b in (_clip(p, page) for p in pictures) if b[2] > b[0] and b[3] > b[1]]
    page_area = (page[2] - page[0]) * (page[3] - page[1])
    if not boxes or _union_area(boxes) < SCAN_COVER * page_area:
        return False
    over = sum(
        any(_inside(((t[0] + t[2]) / 2, (t[1] + t[3]) / 2), b) for b in boxes) for t in texts
    )
    return over * 2 > len(texts)


def _size(value: Any) -> int:
    value = resolve1(value)
    return value if isinstance(value, int) else 0


def _key(picture: Any, keys: dict[tuple[int, int], str]) -> str:
    """pdf_picture_key, once for each picture the file stores, however often it is drawn."""
    stream = picture.stream
    if stream.objid is None:  # an inline picture, part of the page's own content
        return pdf_picture_key(picture)
    ident = (stream.objid, stream.genno or 0)
    if ident not in keys:
        keys[ident] = pdf_picture_key(picture)
    return keys[ident]


def _pictures(
    path: Path,
    page: Any,
    number: int,
    start: int,
    texts: list[Box],
    keys: dict[tuple[int, int], str],
) -> list[EmbeddedPicture]:
    """The pictures on a page with text, each after the page's paragraphs above it (CGL-241);
    none on a scan with a text layer. `start`: the page's first block; `keys`: the pictures'
    keys found so far, by stored object."""
    found = pdf_pictures(page)
    # past MAX_PAGE_PICTURES the page is tiled or striped, and the coverage check below would
    # take time that grows with the square of the pictures' number
    if len(found) > MAX_PAGE_PICTURES or _is_scan(page.bbox, [p.bbox for p in found], texts):
        return []
    out = []
    for nth, picture in enumerate(found):
        top = picture.bbox[3]
        before = next((k for k, t in enumerate(texts) if t[3] < top), len(texts))
        width, height = (_size(v) for v in picture.srcsize)
        out.append(
            EmbeddedPicture(
                after=start + before,
                locator=f"page {number}, picture {nth + 1}",
                key=_key(picture, keys),
                source=PdfPicture(path, number, nth, width, height),
                place=number,
                page=number,
            )
        )
    return out


def read_with_pictures(path: Path) -> tuple[SourceDocument, list[EmbeddedPicture]]:
    """The document, and the pictures on its pages with text (CGL-241). A PDF with scanned
    pages raises NeedsOCRError, carrying both."""
    return _read(path, pictures=True)


def _read(path: Path, *, pictures: bool) -> tuple[SourceDocument, list[EmbeddedPicture]]:
    blocks: list[Block] = []
    found: list[EmbeddedPicture] = []
    keys: dict[tuple[int, int], str] = {}
    scanned: list[int] = []
    pages = 0
    try:
        for number, page in enumerate(
            extract_pages(path, laparams=LAParams(all_texts=True)), start=1
        ):
            pages = number
            texts, has_image = _page_content(page)
            if not texts and has_image:
                scanned.append(number)
            if pictures and texts:
                boxes = [box for _, box in texts]
                found += _pictures(path, page, number, len(blocks), boxes, keys)
            for text, _ in texts:
                index = len(blocks)
                blocks.append(
                    Block(
                        id=f"b{index + 1}",
                        kind=BlockKind.PARAGRAPH,
                        text=text,
                        provenance=Provenance(
                            source_path=str(path),
                            index=index,
                            page=number,
                            locator=f"page {number}",
                        ),
                    )
                )
    except PDFPasswordIncorrect as e:
        raise IngestError(
            f"{path.name} is password-protected; remove the password and try again"
        ) from e
    except OSError:
        raise  # the registry reports "cannot be read"
    except Exception as e:  # pdfminer raises many unrelated types for damaged files
        raise IngestError(
            f"{path.name} is not a readable PDF file ({type(e).__name__}: {error_reason(e)})"
        ) from e
    if not pages:
        raise IngestError(f"{path.name} is not a readable PDF file (it has no pages)")
    if scanned:
        raise NeedsOCRError(path.name, scanned, blocks, found)
    doc = SourceDocument(
        source_path=str(path), format="pdf", sha256=file_sha256(path), blocks=blocks
    )
    return doc, found


class PdfIngestor:
    format = "pdf"
    extensions = (".pdf",)

    def ingest(self, path: Path) -> SourceDocument:
        return _read(path, pictures=False)[0]
