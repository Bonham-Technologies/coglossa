"""The canonical report and its exports (spec §7.5): HTML, a clean DOCX, a bilingual DOCX
with flags as comments, the report as a JSON download, (CGL-89) a TMX translation memory and
(CGL-110) a PowerPoint or Excel file and (CGL-146) an OpenDocument text, spreadsheet or
presentation file and (CGL-240) a Word file translated in place, for a run of one, and
(CGL-131) an SRT or WebVTT subtitle file with its cues translated and their times unchanged, and
(CGL-90) an XLIFF 2 file for a translator's CAT tool, whose edits come back as user revisions, and
(CGL-163) a JSON or RESX string file with each string translated in place, and (CGL-270) a web
page, (CGL-281) an EPUB book and (CGL-280) a Markdown file with its text translated in place. All of
them show the current revisions, except a TMX limited to the passages a person checked, which holds
the text the person approved."""

import asyncio
import re
import uuid
from enum import StrEnum
from urllib.parse import quote

from coglossa import review, service
from coglossa.export.docx import bilingual_docx, clean_docx
from coglossa.export.docx_file import translated_docx
from coglossa.export.epub_file import translated_epub
from coglossa.export.html import render_html
from coglossa.export.html_file import translated_html
from coglossa.export.md_file import translated_markdown
from coglossa.export.odf import translated_odf
from coglossa.export.pptx import translated_pptx
from coglossa.export.rows import export_basename, source_name
from coglossa.export.strings import translated_json, translated_resx
from coglossa.export.subtitles import translated_subtitles
from coglossa.export.tmx import tmx_bytes
from coglossa.export.xliff import MAX_XLIFF_MB, read_xliff, xliff_bytes
from coglossa.export.xliff_file import translated_xliff
from coglossa.export.xlsx import translated_xlsx
from coglossa.ingest.html import HTML_FORMATS
from coglossa.ingest.markdown import MARKDOWN_FORMATS
from coglossa.ingest.xliff import is_xliff_format
from coglossa.schema import Report
from coglossa.schema.views import XliffImport
from fastapi import APIRouter, Response, UploadFile

from coglossa_api.auth import User
from coglossa_api.context import Ctx
from coglossa_api.headers import EXPORT_CSP
from coglossa_api.models import ErrorBody
from coglossa_api.routes.projects import read_upload

router = APIRouter(tags=["exports"])
DOCX = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
TMX = "application/x-tmx+xml"
PPTX = "application/vnd.openxmlformats-officedocument.presentationml.presentation"
XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
SRT = "application/x-subrip"
VTT = "text/vtt"
XLIFF = "application/xliff+xml"
ODT = "application/vnd.oasis.opendocument.text"
ODS = "application/vnd.oasis.opendocument.spreadsheet"
ODP = "application/vnd.oasis.opendocument.presentation"
RESX = "application/xml"
EPUB = "application/epub+zip"
MD = "text/markdown"
_UNSAFE = re.compile(r"[^A-Za-z0-9._ -]")


class ExportKind(StrEnum):
    HTML = "html"
    DOCX = "docx"
    BILINGUAL_DOCX = "bilingual-docx"
    JSON = "json"
    TMX = "tmx"
    PPTX = "pptx"  # a PowerPoint file's own format, translated in place
    XLSX = "xlsx"  # an Excel file's own format, translated in place
    SRT = "srt"  # an SRT subtitle file, its cues translated (CGL-131)
    VTT = "vtt"  # a WebVTT subtitle file, its cues translated (CGL-131)
    XLIFF = "xliff"  # XLIFF 2 for a CAT tool, one unit per passage (CGL-90)
    ODT = "odt"  # an OpenDocument file's own format, translated in place (CGL-146)
    ODS = "ods"
    ODP = "odp"
    # CGL-163: a JSON or RESX string file, its strings translated in place; "json" is the report
    JSON_FILE = "json-file"
    RESX = "resx"
    # CGL-195: a translation tool's own XLIFF file with its targets filled in; "xliff" is
    # Coglossa's own XLIFF 2 for a translation tool (CGL-90)
    XLIFF_FILE = "xliff-file"
    # CGL-240: a Word file translated in place; "docx" is the clean document made new
    DOCX_FILE = "docx-file"
    # CGL-270: a web page translated in place; "html" is the web page made new from the report
    HTML_FILE = "html-file"
    EPUB = "epub"  # an EPUB book's own format, translated in place (CGL-281)
    MD_FILE = "md-file"  # a Markdown file translated in place (CGL-280)


_ODF_TYPES = {ExportKind.ODT: ODT, ExportKind.ODS: ODS, ExportKind.ODP: ODP}


def content_disposition(filename: str) -> str:
    """RFC 6266/5987: an ASCII fallback and the exact UTF-8 name."""
    fallback = _UNSAFE.sub("_", filename) or "download"
    return f"attachment; filename=\"{fallback}\"; filename*=UTF-8''{quote(filename, safe='')}"


@router.get("/runs/{run_id}/report")
async def get_report(run_id: uuid.UUID, ctx: Ctx) -> Report:
    return await service.build_report(ctx.db, run_id)


@router.get(
    "/runs/{run_id}/exports/{kind}",
    response_class=Response,
    responses={
        200: {
            "content": {
                "text/html": {},
                DOCX: {},
                "application/json": {},
                TMX: {},
                PPTX: {},
                XLSX: {},
                SRT: {},
                VTT: {},
                XLIFF: {},
                ODT: {},
                ODS: {},
                ODP: {},
                RESX: {},
                EPUB: {},
                MD: {},
            }
        },
        422: {
            "model": ErrorBody,
            "description": "pptx, xlsx, odt, ods, odp, srt, vtt, json-file, resx, xliff-file, "
            "docx-file, html-file, epub or md-file of a run of another format, or a file that "
            "can't be written back.",
        },
    },
)
async def export(
    run_id: uuid.UUID,
    kind: ExportKind,
    ctx: Ctx,
    comments: bool = True,
    reviewed_only: bool = False,
) -> Response:
    """`comments` applies to bilingual-docx: the flags as Word comments. `reviewed_only` applies
    to tmx: only the passages a person accepted or edited, with the text they approved. pptx and
    xlsx (CGL-110), and odt, ods and odp (CGL-146), are for a run of a PowerPoint, Excel or
    OpenDocument file: the original with its text translated; srt and vtt (CGL-131) for a run of
    a subtitle file: the same cues with their times unchanged, or (CGL-198) for a run of a
    recording heard by a speech model: its cues with the times they were heard; json-file and
    resx (CGL-163) for a run of a JSON or RESX string file: the same file with its strings
    translated (`json` is the report itself); xliff (CGL-90) is XLIFF 2.1 for a CAT tool, one
    unit per passage with its open flags as notes, to upload again with
    `POST /runs/{run_id}/imports/xliff`; xliff-file
    (CGL-195) is for a run of a CAT tool's own XLIFF file (.xlf or .xliff): the same file with
    the targets of what was translated filled in, named `<name>.<language>.translated.xlf`
    (or `.xliff`, as uploaded); docx-file (CGL-240) is for a run of a Word file: the original with
    its text translated, named `<name>.<language>.translated.docx`, in which a paragraph that
    can't be written back safely, or has a part that was not translated, keeps its original words
    (the run's `kept_in_word_file` notice names them), while docx is a clean document made new. In
    pptx, xlsx, odt, ods and odp a paragraph or cell with a part that was not translated keeps its
    original words too (`kept_in_same_file`, CGL-273). html-file (CGL-270) is for a run of an HTML
    file (.html, .htm or .xhtml): the original with its text translated and everything else as it
    was, named `<name>.<language>.translated.html` (or as uploaded), in which text that can't be
    written back safely or was not all translated keeps its original words (`kept_in_same_file`),
    while html is a web page made new. epub (CGL-281) is for a run of an EPUB book: the original
    with the text of its chapters and its language changed, keeping original words as html-file
    does, and those of a whole chapter that can't be changed safely. md-file (CGL-280) is for a
    run of a Markdown file (.md or .markdown): the original with its text translated, and the
    language its front matter names changed, named `<name>.<language>.translated.md` (or as
    uploaded), keeping original words as html-file does."""
    report = await service.build_report(ctx.db, run_id, include_llm_calls=kind is ExportKind.JSON)
    base = export_basename(report)
    headers: dict[str, str] = {}
    if kind is ExportKind.HTML:
        body: bytes = (await asyncio.to_thread(render_html, report)).encode("utf-8")
        filename, media_type = f"{base}.html", "text/html; charset=utf-8"
        headers["Content-Security-Policy"] = EXPORT_CSP  # its inline styles, nothing else
    elif kind is ExportKind.DOCX:
        body = await asyncio.to_thread(clean_docx, report)
        filename, media_type = f"{base}.docx", DOCX
    elif kind is ExportKind.BILINGUAL_DOCX:
        body = await asyncio.to_thread(bilingual_docx, report, comments=comments)
        filename, media_type = f"{base}.bilingual.docx", DOCX
    elif kind is ExportKind.TMX:
        approved = await review.approved_texts(ctx.db, run_id) if reviewed_only else None
        body = await asyncio.to_thread(tmx_bytes, report, approved=approved)
        filename, media_type = f"{base}.checked.tmx" if reviewed_only else f"{base}.tmx", TMX
    elif kind in (ExportKind.PPTX, ExportKind.XLSX):
        # a run of another format is refused by the writer before it looks at the file
        same = report.document.format == kind.value
        original = await service.original_file(ctx.db, ctx.storage, run_id) if same else b""
        write = translated_pptx if kind is ExportKind.PPTX else translated_xlsx
        body = await asyncio.to_thread(write, report, original)
        filename = f"{base}.{kind.value}"
        media_type = PPTX if kind is ExportKind.PPTX else XLSX
    elif kind in _ODF_TYPES:
        same = report.document.format == kind.value
        original = await service.original_file(ctx.db, ctx.storage, run_id) if same else b""
        body = await asyncio.to_thread(translated_odf, report, original, kind.value)
        filename, media_type = f"{base}.{kind.value}", _ODF_TYPES[kind]
    elif kind in (ExportKind.SRT, ExportKind.VTT):
        same = report.document.format == kind.value
        original = await service.original_file(ctx.db, ctx.storage, run_id) if same else b""
        body = await asyncio.to_thread(translated_subtitles, report, original, kind.value)
        filename = f"{base}.{kind.value}"
        media_type = SRT if kind is ExportKind.SRT else VTT
    elif kind in (ExportKind.JSON_FILE, ExportKind.RESX):
        fmt = "json" if kind is ExportKind.JSON_FILE else "resx"
        same = report.document.format == fmt
        original = await service.original_file(ctx.db, ctx.storage, run_id) if same else b""
        write = translated_json if kind is ExportKind.JSON_FILE else translated_resx
        body = await asyncio.to_thread(write, report, original)
        filename = f"{base}.{fmt}"
        media_type = "application/json" if kind is ExportKind.JSON_FILE else RESX
    elif kind is ExportKind.DOCX_FILE:
        same = report.document.format == "docx"
        original = await service.original_file(ctx.db, ctx.storage, run_id) if same else b""
        body = await asyncio.to_thread(translated_docx, report, original)
        filename, media_type = f"{base}.translated.docx", DOCX
    elif kind is ExportKind.HTML_FILE:
        same = report.document.format in HTML_FORMATS
        original = await service.original_file(ctx.db, ctx.storage, run_id) if same else b""
        body = await asyncio.to_thread(translated_html, report, original)
        filename, media_type = f"{base}.translated{source_name(report).suffix}", "text/html"
        # set here, or "; charset=utf-8" is added: the file may be in another encoding
        headers["Content-Type"] = media_type
        # keeps the file's own scripts from running if it is opened from this address
        headers["Content-Security-Policy"] = EXPORT_CSP
    elif kind is ExportKind.EPUB:
        same = report.document.format == "epub"
        original = await service.original_file(ctx.db, ctx.storage, run_id) if same else b""
        body = await asyncio.to_thread(translated_epub, report, original)
        filename, media_type = f"{base}.epub", EPUB
    elif kind is ExportKind.MD_FILE:
        same = report.document.format in MARKDOWN_FORMATS
        original = await service.original_file(ctx.db, ctx.storage, run_id) if same else b""
        body = await asyncio.to_thread(translated_markdown, report, original)
        filename = f"{base}.translated{source_name(report).suffix}"
        media_type = f"{MD}; charset=utf-8"
    elif kind is ExportKind.XLIFF_FILE:
        fmt = report.document.format
        same = is_xliff_format(fmt)
        original = await service.original_file(ctx.db, ctx.storage, run_id) if same else b""
        body = await asyncio.to_thread(translated_xliff, report, original)
        filename, media_type = f"{base}.translated.{fmt if same else 'xlf'}", XLIFF
    elif kind is ExportKind.XLIFF:
        checked = await review.approved_texts(ctx.db, run_id)
        body = await asyncio.to_thread(xliff_bytes, report, run_id=str(run_id), checked=checked)
        filename, media_type = f"{base}.xlf", XLIFF
    else:
        body = report.model_dump_json(indent=2).encode("utf-8")
        filename, media_type = f"{base}.report.json", "application/json"
    return Response(
        content=body,
        media_type=media_type,
        headers={**headers, "Content-Disposition": content_disposition(filename)},
    )


@router.post(
    "/runs/{run_id}/imports/xliff",
    responses={
        409: {"model": ErrorBody, "description": "The run is not open for review."},
        413: {"model": ErrorBody, "description": "The file is larger than the upload limit."},
        422: {
            "model": ErrorBody,
            "description": "Not an XLIFF 2 file downloaded from this run, a passage the run "
            "doesn't have, or a passage that lost its change marker; nothing is saved.",
        },
    },
)
async def import_xliff(run_id: uuid.UUID, file: UploadFile, ctx: Ctx, user: User) -> XliffImport:
    """CGL-90: an XLIFF file downloaded from this run and edited in a CAT tool. Each passage the
    file changed becomes a user revision by the signed-in user; passages it left as they are
    write nothing. A passage someone changed in Coglossa since the download is not overwritten:
    it is listed under `refused` with its current text (CGL-36's `passage_changed`), as is a
    changed passage Coglossa leaves as written, such as code (`kept_as_written`, CGL-175), and
    the other passages are still saved."""
    if ctx.cfg.api.max_upload_mb <= MAX_XLIFF_MB:
        data = await read_upload(file, ctx.cfg.api.max_upload_mb)
    else:
        data = await read_upload(file, MAX_XLIFF_MB, "the limit for XLIFF files")
    parsed = await asyncio.to_thread(read_xliff, data)
    return await review.import_xliff(ctx.db, run_id, parsed, user=user)
