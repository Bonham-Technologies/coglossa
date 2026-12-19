"""Reading pictures of text with the customer's own vision model (CGL-160).

With an `ocr` role, a picture file (PNG, JPEG, TIFF) and the scanned pages of a PDF are drawn
locally (coglossa.ingest.pictures) and read by that model, on a configured backend, page by
page; the pages with text are read as before. Each block read this way is marked
`from_picture`, and every passage made from one carries a plain note to check it against the
original. A page the model can't read is never skipped silently: the document lists it by page
number (a notice of content left out), and a file with no page that could be read is refused.
Without an `ocr` role nothing changes: ingest_file refuses those files as needing OCR.

With an `ocr` role the pictures inside Word, PowerPoint and PDF files are read too (CGL-241),
with the prompt `ocr_picture`, each where its file's ingestor found it (EmbeddedPicture). The
text read in a picture is one block of its own (`picture_text`, `from_picture`), so it carries
the same note. Decorative pictures and those too small to hold text (MIN_SIDE, MIN_PIXELS) are
passed over; a file's pictures are read up to MAX_FILE_PICTURES and MAX_FILE_PIXELS. A picture
read in the same form on three or more pages or slides (a logo) gives one block, where it is
first. Every picture that isn't read for another reason is named in the document's notices:
one the model finds no text in or fails on, one too large to decode (MAX_PIXELS), one that
can't be decoded, one in old-style markup or linked from another file, and those past a
file's limits. Text is never made up: only the model's answer is used."""

import asyncio
import re
from collections.abc import Callable, Hashable, Sequence
from pathlib import Path

from coglossa.config import RoleConfig
from coglossa.ingest.audio import is_audio
from coglossa.ingest.base import UNREAD_PREFIX, IngestError, file_sha256, split_paragraphs
from coglossa.ingest.pdf import NeedsOCRError, clean_paragraph
from coglossa.ingest.pictures import (
    MAX_FILE_PICTURES,
    MAX_FILE_PIXELS,
    MAX_PAGES,
    MAX_PIXELS,
    MIN_PIXELS,
    MIN_SIDE,
    EmbeddedPicture,
    PictureError,
    PictureTooLarge,
    is_picture,
    picture_pages,
    picture_size,
    render_embedded,
    render_pdf_page,
    render_picture,
)
from coglossa.ingest.registry import (
    check_supported,
    finish_document,
    holds_pictures,
    ingest_file,
    ingest_with_pictures,
)
from coglossa.llm.agent import AGENT_FAILURES
from coglossa.llm.types import TransientBackendError
from coglossa.schema import Block, BlockKind, Flag, FlagCode, Provenance, SourceDocument
from coglossa.stages.context import StageContext
from coglossa.stages.transcribe import transcribe_file

OCR_ROLE = "ocr"
OCR_PROMPT = "ocr"
OCR_PICTURE_PROMPT = "ocr_picture"  # CGL-241: a picture inside a document
# What the prompt asks the model to answer for a page with no text it can read
UNREADABLE = "NO READABLE TEXT"
READ_FROM_PICTURE = "Read from a picture of the page; check it against the original."
# Why a page wasn't read when the model failed on it: a model that is set up again, or answers
# better another time, may read it, so a file none of whose pages were read can be retried
MODEL_FAILED = "the model couldn't read it: "
NO_TEXT = "the model found no text it could read"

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


def picture_vars(where: str) -> dict[str, object]:
    """The ocr_picture prompt's variables (CGL-241): where in the document the picture is."""
    return {"where": where, "unreadable": UNREADABLE}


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
    extra: list[str] = []  # CGL-241: notices about the pictures inside the file
    if is_picture(path.name):
        try:
            count = await asyncio.to_thread(picture_pages, path)
        except PictureError as e:
            raise IngestError(f"{path.name} can't be read: {e}") from e
        pages, blocks, render = list(range(1, count + 1)), [], render_picture
        failed = False
        fmt = path.suffix.lower().lstrip(".")
    elif not holds_pictures(path.name):
        return ingest_file(path)
    else:
        try:
            doc, found = ingest_with_pictures(path)
        except NeedsOCRError as e:
            _check_pages(path, e.pages)  # before any picture is sent to the model
            blocks, extra, failed = await add_picture_text(path, e.blocks, e.pictures, ctx, role)
            pages, render, fmt = e.pages, render_pdf_page, "pdf"
        else:
            blocks, extra, failed = await add_picture_text(path, doc.blocks, found, ctx, role)
            update = {"blocks": numbered(blocks), "notices": [*doc.notices, *extra]}
            try:
                return finish_document(path, doc.model_copy(update=update))
            except IngestError as e:
                if not extra:
                    raise
                # nothing to translate: say which pictures weren't read; one the model failed
                # on may be read on a retry, as a scanned page (CGL-170)
                raise IngestError(f"{e}. {' '.join(extra)}", retryable=failed) from e
    _check_pages(path, pages)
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
        model_failed = failed or any(str(read[n]).startswith(MODEL_FAILED) for n in unread)
        raise IngestError(
            f"{path.name} contains no text that could be read: {pages_text(unread)} couldn't be "
            f"read from {'its picture' if len(unread) == 1 else 'their pictures'} ({reason})",
            retryable=model_failed,
        )
    ordered = sorted(blocks, key=lambda b: b.provenance.page or 0)  # stable: a page's own order
    notices = []
    if unread:
        its = "its picture" if len(unread) == 1 else "their pictures"
        notices.append(f"{UNREAD_PREFIX}{pages_text(unread)}, which couldn't be read from {its}.")
    notices += extra
    doc = SourceDocument(
        source_path=str(path),
        format=fmt,
        sha256=file_sha256(path),
        blocks=numbered(ordered),
        notices=notices,
    )
    return finish_document(path, doc)


def _check_pages(path: Path, pages: list[int]) -> None:
    if len(pages) > MAX_PAGES:
        raise IngestError(
            f"{path.name} has {len(pages)} pages to read from pictures, and at most {MAX_PAGES} "
            "can be read in one file; split it into smaller files and try again"
        )


def numbered(blocks: Sequence[Block]) -> list[Block]:
    """`blocks` with their ids and indexes in their order."""
    return [
        b.model_copy(
            update={
                "id": f"b{i + 1}",
                "provenance": b.provenance.model_copy(update={"index": i}),
            }
        )
        for i, b in enumerate(blocks)
    ]


async def _read_pages(
    path: Path, pages: list[int], render: Render, ctx: StageContext, role: RoleConfig
) -> dict[int, list[str] | str | PictureError]:
    """Each page's paragraphs, or why it couldn't be read."""

    def unanswered(number: int) -> str:
        return (
            f"{path.name}: the model that reads pictures of pages didn't answer, so page "
            f"{number} couldn't be read"
        )

    return await read_pictures(
        pages,
        lambda number: render(path, number),
        lambda number: (OCR_PROMPT, ocr_vars(number)),
        unanswered,
        ctx,
        role,
    )


async def read_pictures[K: Hashable](
    keys: Sequence[K],
    draw: Callable[[K], bytes],
    prompt: Callable[[K], tuple[str, dict[str, object]]],
    unanswered: Callable[[K], str],
    ctx: StageContext,
    role: RoleConfig,
) -> dict[K, list[str] | str | PictureError]:
    """Each picture's paragraphs; or why it couldn't be read: the PictureError that kept it from
    being drawn, or what the model answered. As many at once as the backend takes requests, so
    few drawn pictures wait in memory. A model that doesn't answer fails the file, which may be
    retried (`unanswered`: what the error says couldn't be read)."""
    model = ctx.cfg.models[role.model]
    limit = asyncio.Semaphore(ctx.cfg.backends[model.backend].max_concurrency)
    drawing = asyncio.Semaphore(DRAWING_AT_ONCE)
    read: dict[K, list[str] | str | PictureError] = {}

    async def one(key: K) -> None:
        async with limit:
            try:
                async with drawing:
                    png = await asyncio.to_thread(draw, key)
            except PictureError as e:
                read[key] = e
                return
            prompt_id, prompt_vars = prompt(key)
            try:
                answer = await ctx.runner.run_picture(
                    role=OCR_ROLE,
                    model_key=role.model,
                    prompt_id=prompt_id,
                    prompt_vars=prompt_vars,
                    png=png,
                    max_output_tokens=ctx.cfg.output_limit(role),
                )
            except TransientBackendError as e:
                raise IngestError(
                    f"{unanswered(key)}; try again later ({e})", retryable=True
                ) from e
            except AGENT_FAILURES as e:
                read[key] = f"{MODEL_FAILED}{e}"
                return
            read[key] = page_paragraphs(answer) or NO_TEXT

    tasks = [asyncio.create_task(one(k)) for k in keys]
    try:
        await asyncio.gather(*tasks)
    except BaseException:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        raise
    return read


# ------------------------------------------------------------------ pictures inside documents

# Why a picture inside a document isn't read, in the order the notices name them (CGL-241)
_NO_TEXT, _TOO_LARGE, _UNDECODABLE, _NOT_STORED = "no text", "too large", "undecodable", "linked"
_PAST_COUNT, _PAST_PIXELS = "past count", "past pixels"
_READ, _TINY = "read", "tiny"


def _phrase(why: str) -> str:
    """How a notice names the pictures not read for `why`, with the file's limits as set."""
    return {
        _NO_TEXT: "in which no text could be read",
        _TOO_LARGE: f"too large to read (more than {MAX_PIXELS // 1_000_000} million pixels)",
        _UNDECODABLE: "in a form Coglossa can't decode",
        _NOT_STORED: "in old-style markup or linked from another file",
        _PAST_COUNT: f"beyond the {MAX_FILE_PICTURES} read in one file",
        _PAST_PIXELS: (
            f"beyond the {MAX_FILE_PIXELS // 1_000_000} million pixels of pictures read in one file"
        ),
    }[why]


LISTED = 10  # the pictures a notice names; it counts the rest
REPEATED = 3  # the pages or slides a picture is on that make it a logo, read in one place


def _sorted_out(pictures: list[EmbeddedPicture]) -> dict[str, str]:
    """Which of the pictures (by key, from the first place each is found) are read, and why
    each other one isn't, within the file's limits. Reads only the pictures' headers."""
    outcome: dict[str, str] = {}
    count = pixels = 0
    for p in pictures:
        if p.key is None or p.source is None or p.key in outcome:
            continue
        try:
            width, height = picture_size(p.source)
        except PictureTooLarge:
            outcome[p.key] = _TOO_LARGE
            continue
        except PictureError:
            outcome[p.key] = _UNDECODABLE
            continue
        if min(width, height) < MIN_SIDE or width * height < MIN_PIXELS:
            outcome[p.key] = _TINY
        elif count >= MAX_FILE_PICTURES:
            outcome[p.key] = _PAST_COUNT
        elif pixels + width * height > MAX_FILE_PIXELS:
            outcome[p.key] = _PAST_PIXELS
        else:
            outcome[p.key] = _READ
            count, pixels = count + 1, pixels + width * height
    return outcome


def _why(result: list[str] | str | PictureError) -> str:
    if isinstance(result, PictureTooLarge):
        return _TOO_LARGE
    return _UNDECODABLE if isinstance(result, PictureError) else _NO_TEXT


def _listed(where: list[str]) -> str:
    shown = "; ".join(where[:LISTED])
    return shown if len(where) <= LISTED else f"{shown} and {len(where) - LISTED} more"


async def add_picture_text(
    path: Path,
    blocks: list[Block],
    pictures: list[EmbeddedPicture],
    ctx: StageContext,
    role: RoleConfig,
) -> tuple[list[Block], list[str], bool]:
    """`blocks` with the text read in each of `pictures` where it is (CGL-241), not yet
    numbered; the notices naming the pictures that weren't read; and whether the model failed
    on any of them (it may read them another time)."""
    pictures = sorted(pictures, key=lambda p: p.after)  # stable: a place's own order
    outcome = await asyncio.to_thread(_sorted_out, pictures)
    first: dict[str, EmbeddedPicture] = {}
    places: dict[str, set[int]] = {}
    for p in pictures:
        if p.key is not None:
            first.setdefault(p.key, p)
            places.setdefault(p.key, set()).add(p.place if p.place is not None else -1)
    sources = {k: p.source for k, p in first.items()}

    def draw(key: str) -> bytes:
        source = sources[key]
        assert source is not None  # only stored pictures are read
        return render_embedded(source)

    def unanswered(key: str) -> str:
        return (
            f"{path.name}: the model that reads pictures didn't answer, so the picture at "
            f"{first[key].locator} couldn't be read"
        )

    read = await read_pictures(
        [k for k, o in outcome.items() if o == _READ],
        draw,
        lambda key: (OCR_PICTURE_PROMPT, picture_vars(first[key].locator)),
        unanswered,
        ctx,
        role,
    )
    failed = False
    for key, result in read.items():
        if not isinstance(result, list):
            outcome[key] = _why(result)
            failed = failed or (isinstance(result, str) and result.startswith(MODEL_FAILED))
    added: dict[int, list[Block]] = {}
    left_out: dict[str, list[str]] = {}
    for p in pictures:
        if p.key is None or p.source is None:
            left_out.setdefault(_NOT_STORED, []).append(p.locator)
            continue
        if outcome[p.key] != _READ:
            if p is first[p.key] and outcome[p.key] != _TINY:
                left_out.setdefault(outcome[p.key], []).append(p.locator)
            continue
        if p is not first[p.key] and len(places[p.key]) >= REPEATED:
            continue  # a logo: read where it is first
        text = "\n".join(read[p.key])  # a list: the picture was read
        provenance = Provenance(
            source_path=str(path),
            index=0,
            locator=p.locator,
            page=p.page,
            region=p.region,
            cell=p.cell,
            note=p.note,
            separate=True,
            from_picture=True,
        )
        block = Block(id="", kind=BlockKind.PICTURE_TEXT, text=text, provenance=provenance)
        added.setdefault(min(p.after, len(blocks)), []).append(block)
    out: list[Block] = []
    for i, block in enumerate(blocks):
        out += added.get(i, [])
        out.append(block)
    out += added.get(len(blocks), [])
    notices = []
    for why in (_NO_TEXT, _TOO_LARGE, _UNDECODABLE, _NOT_STORED, _PAST_COUNT, _PAST_PIXELS):
        where = left_out.get(why, [])
        if where:
            what = "1 picture" if len(where) == 1 else f"{len(where)} pictures"
            notices.append(f"{UNREAD_PREFIX}{what} {_phrase(why)} ({_listed(where)}).")
    return out, notices, failed
