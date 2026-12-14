"""Reading pictures of text with the customer's own vision model (CGL-160).

With an `ocr` role, a picture file (PNG, JPEG, TIFF) and the scanned pages of a PDF are drawn
locally (coglossa.ingest.pictures) and read by that model, on a configured backend, page by
page; the pages with text are read as before. Each block read this way is marked
`from_picture`, and every passage made from one carries a plain note to check it against the
original. A page the model can't read is never skipped silently: the document lists it by page
number (a notice of content left out), and a file with no page that could be read is refused.
Without an `ocr` role nothing changes: ingest_file refuses those files as needing OCR."""

import asyncio
import re
from collections.abc import Callable
from pathlib import Path

from coglossa.config import RoleConfig
from coglossa.ingest.audio import is_audio
from coglossa.ingest.base import UNREAD_PREFIX, IngestError, file_sha256, split_paragraphs
from coglossa.ingest.pdf import NeedsOCRError, clean_paragraph
from coglossa.ingest.pictures import (
    MAX_PAGES,
    PictureError,
    is_picture,
    picture_pages,
    render_pdf_page,
    render_picture,
)
from coglossa.ingest.registry import check_supported, finish_document, ingest_file
from coglossa.llm.agent import AGENT_FAILURES
from coglossa.llm.types import TransientBackendError
from coglossa.schema import Block, BlockKind, Flag, FlagCode, Provenance, SourceDocument
from coglossa.stages.context import StageContext
from coglossa.stages.transcribe import transcribe_file

OCR_ROLE = "ocr"
OCR_PROMPT = "ocr"
# What the prompt asks the model to answer for a page with no text it can read
UNREADABLE = "NO READABLE TEXT"
READ_FROM_PICTURE = "Read from a picture of the page; check it against the original."
# Why a page wasn't read when the model failed on it: a model that is set up again, or answers
# better another time, may read it, so a file none of whose pages were read can be retried
MODEL_FAILED = "the model couldn't read it: "

_FENCE = re.compile(r"^\s*```[\w-]*\s*$")
_MARKER = re.compile(r"[^A-Z]+")

Render = Callable[[Path, int], bytes]
# Pages drawn at once: drawing a page can take some hundreds of MB (a picture of up to MAX_PIXELS
# decoded), so it is not done as many times at once as the backend takes requests
DRAWING_AT_ONCE = 2


def picture_flag() -> Flag:
    return Flag(code=FlagCode.READ_FROM_PICTURE, explanation=READ_FROM_PICTURE)


def ocr_vars(page: int) -> dict[str, object]:
    return {"page": page, "unreadable": UNREADABLE}


def _is_marker(line: str) -> bool:
    return _MARKER.sub("", line.upper()) == _MARKER.sub("", UNREADABLE)


def page_paragraphs(answer: str) -> list[str]:
    """The paragraphs of a model's answer for one page; none when it says it read nothing."""
    lines = [
        line for line in answer.splitlines() if not _FENCE.match(line) and not _is_marker(line)
    ]
    paragraphs = (clean_paragraph(p) for p in split_paragraphs("\n".join(lines)))
    return [p for p in paragraphs if p]


def pages_text(numbers: list[int]) -> str:
    """ "page 3", "pages 3 and 7", "pages 2, 4 and 9"."""
    if len(numbers) == 1:
        return f"page {numbers[0]}"
    listed = ", ".join(map(str, numbers[:-1]))
    return f"pages {listed} and {numbers[-1]}"


async def read_file(path: Path, ctx: StageContext) -> SourceDocument:
    """ingest_file; with an ocr role, also the pictures of text it refuses as needing OCR, and
    with a transcribe role (CGL-198), the recordings it refuses as needing a speech model."""
    if is_audio(path.name) and ctx.cfg.roles.transcribe is not None:
        return await transcribe_file(path, ctx)
    role = ctx.cfg.roles.ocr
    if role is None:
        return ingest_file(path)
    check_supported(path, pictures=True)
    if is_picture(path.name):
        try:
            count = await asyncio.to_thread(picture_pages, path)
        except PictureError as e:
            raise IngestError(f"{path.name} can't be read: {e}") from e
        pages, blocks, render = list(range(1, count + 1)), [], render_picture
        fmt = path.suffix.lower().lstrip(".")
    else:
        try:
            return ingest_file(path)
        except NeedsOCRError as e:
            pages, blocks, render, fmt = e.pages, e.blocks, render_pdf_page, "pdf"
    if len(pages) > MAX_PAGES:
        raise IngestError(
            f"{path.name} has {len(pages)} pages to read from pictures, and at most {MAX_PAGES} "
            "can be read in one file; split it into smaller files and try again"
        )
    read = await _read_pages(path, pages, render, ctx, role)
    for number in pages:
        for text in read[number] if isinstance(read[number], list) else []:
            provenance = Provenance(
                source_path=str(path),
                index=0,
                page=number,
                locator=f"page {number}",
                from_picture=True,
            )
            blocks.append(Block(id="", kind=BlockKind.PARAGRAPH, text=text, provenance=provenance))
    unread = [n for n in pages if not isinstance(read[n], list)]
    if unread and not blocks:
        reason = read[unread[0]]
        model_failed = any(str(read[n]).startswith(MODEL_FAILED) for n in unread)  # CGL-170
        raise IngestError(
            f"{path.name} contains no text that could be read: {pages_text(unread)} couldn't be "
            f"read from {'its picture' if len(unread) == 1 else 'their pictures'} ({reason})",
            retryable=model_failed,
        )
    ordered = sorted(blocks, key=lambda b: b.provenance.page or 0)  # stable: a page's own order
    numbered = [
        b.model_copy(
            update={
                "id": f"b{i + 1}",
                "provenance": b.provenance.model_copy(update={"index": i}),
            }
        )
        for i, b in enumerate(ordered)
    ]
    notices = []
    if unread:
        its = "its picture" if len(unread) == 1 else "their pictures"
        notices.append(f"{UNREAD_PREFIX}{pages_text(unread)}, which couldn't be read from {its}.")
    doc = SourceDocument(
        source_path=str(path),
        format=fmt,
        sha256=file_sha256(path),
        blocks=numbered,
        notices=notices,
    )
    return finish_document(path, doc)


async def _read_pages(
    path: Path, pages: list[int], render: Render, ctx: StageContext, role: RoleConfig
) -> dict[int, list[str] | str]:
    """Each page's paragraphs, or why it couldn't be read. As many pages at once as the
    backend takes requests, so few drawn pages wait in memory."""
    model = ctx.cfg.models[role.model]
    limit = asyncio.Semaphore(ctx.cfg.backends[model.backend].max_concurrency)
    drawing = asyncio.Semaphore(DRAWING_AT_ONCE)
    read: dict[int, list[str] | str] = {}

    async def one(number: int) -> None:
        async with limit:
            try:
                async with drawing:
                    png = await asyncio.to_thread(render, path, number)
            except PictureError as e:
                read[number] = str(e)
                return
            try:
                answer = await ctx.runner.run_picture(
                    role=OCR_ROLE,
                    model_key=role.model,
                    prompt_id=OCR_PROMPT,
                    prompt_vars=ocr_vars(number),
                    png=png,
                    max_output_tokens=ctx.cfg.output_limit(role),
                )
            except TransientBackendError as e:
                raise IngestError(
                    f"{path.name}: the model that reads pictures of pages didn't answer, so "
                    f"page {number} couldn't be read; try again later ({e})",
                    retryable=True,
                ) from e
            except AGENT_FAILURES as e:
                read[number] = f"{MODEL_FAILED}{e}"
                return
            read[number] = page_paragraphs(answer) or "the model found no text it could read"

    tasks = [asyncio.create_task(one(n)) for n in pages]
    try:
        await asyncio.gather(*tasks)
    except BaseException:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        raise
    return read
