"""PDF ingestion for PDFs with a text layer (spec §4.1). Each text box pdfminer finds becomes
a paragraph with its page number. A page that shows an image but has no text is a scanned
page: ingest stops with needs_ocr. With an ocr role, a model reads those pages from their
pictures instead (CGL-160, coglossa.stages.ocr), using the text the error carries for the other
pages. Bare page numbers are dropped; blank pages are skipped."""

import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from pdfminer.high_level import extract_pages
from pdfminer.layout import LAParams, LTFigure, LTImage, LTTextContainer
from pdfminer.pdfdocument import PDFPasswordIncorrect

from coglossa.ingest.base import IngestError, error_reason, file_sha256, strip_nul
from coglossa.schema import Block, BlockKind, Provenance, SourceDocument

_HYPHENATED = re.compile(r"(\w)-\n(\w)")
_WHITESPACE = re.compile(r"\s+")
_PAGE_NUMBER = re.compile(r"^\d{1,4}$")


class NeedsOCRError(IngestError):
    """`pages`: the scanned pages; `blocks`: the text of every other page (CGL-160)."""

    retryable = True  # a model that reads pictures can be set up, and a retry then reads them

    def __init__(self, filename: str, pages: list[int], blocks: list[Block] | None = None) -> None:
        self.pages = pages
        self.blocks = blocks or []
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


def _page_content(page: Any) -> tuple[list[str], bool]:
    texts: list[str] = []
    has_image = False
    for element in _walk(page):
        if isinstance(element, LTTextContainer):
            text = clean_paragraph(element.get_text())
            if text and not _PAGE_NUMBER.match(text):
                texts.append(text)
        elif isinstance(element, LTImage):
            has_image = True
    return texts, has_image


class PdfIngestor:
    format = "pdf"
    extensions = (".pdf",)

    def ingest(self, path: Path) -> SourceDocument:
        blocks: list[Block] = []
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
                for text in texts:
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
            raise NeedsOCRError(path.name, scanned, blocks)
        return SourceDocument(
            source_path=str(path), format=self.format, sha256=file_sha256(path), blocks=blocks
        )
