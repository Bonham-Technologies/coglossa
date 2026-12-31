"""Shared ingestion helpers and the Ingestor protocol."""

import hashlib
import re
import zipfile
import zlib
from collections.abc import Iterable, Iterator, Sequence
from pathlib import Path
from typing import Any, Protocol

from lxml import etree

from coglossa.schema import Block, BlockKind, InlineMark, KeepReason, Provenance, SourceDocument
from coglossa.text import drop_lone_surrogates

# How a document notice about content left out begins (CGL-87). The run and its report show it
# as a document notice (FlagCode.UNREAD_CONTENT), not an error: the translation itself is fine.
UNREAD_PREFIX = "Some parts of this file couldn't be read, so they aren't translated: "


class IngestError(ValueError):
    """The file cannot be turned into translatable text; message is user-facing.

    `retryable`: whether the same file may be read later. Usually not: the file itself is the
    problem, so a retry fails the same way (CGL-170). It is when the problem lies elsewhere, such
    as a model that didn't answer or a reader that isn't set up yet."""

    retryable: bool = False

    def __init__(self, message: str, *, retryable: bool | None = None) -> None:
        super().__init__(message)
        if retryable is not None:
            self.retryable = retryable


class UnsupportedFormatError(IngestError):
    pass


class Ingestor(Protocol):
    format: str
    extensions: tuple[str, ...]

    def ingest(self, path: Path) -> SourceDocument: ...


_SCENE_BREAK_RE = re.compile(r"^\s*(?:(?:\*\s*){3,}|(?:-\s*){3,}|(?:_\s*){3,}|~{3,}|#|§)\s*$")
_BLANK_LINES_RE = re.compile(r"\n\s*\n")


def is_scene_break(text: str) -> bool:
    return bool(_SCENE_BREAK_RE.match(text))


def file_sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def read_utf8(path: Path) -> str:
    try:
        return path.read_bytes().decode("utf-8-sig")
    except UnicodeDecodeError as e:
        raise IngestError(
            f"{path.name} is not valid UTF-8 (byte {e.start}); re-save it as UTF-8 and try again"
        ) from e


# An OLE compound file: what Office saves a password-protected file as, and its pre-2007 formats
_OLE_MAGIC = bytes.fromhex("d0cf11e0a1b11ae1")


def check_office_zip(
    name: str, head: bytes, is_zip: bool, app: str, ext: str, editor: str | None = None
) -> None:
    """Refuse, in plain words, an Office file that is not the zip package its extension says
    (CGL-110): a password-protected file (an encrypted OLE container), one saved in the old
    format and renamed, or anything else. `head` is the file's first bytes; `editor` is the
    program the message says to open it in, `app` by default."""
    if head.startswith(_OLE_MAGIC):
        raise IngestError(
            f"{name} is password-protected or saved in an older {app} format, so it can't be "
            f"read; {password_advice(editor or app, ext)}"
        )
    if not is_zip:
        raise IngestError(f"{name} is not a readable {app} file")


def password_advice(editor: str, ext: str) -> str:
    return f"open it in {editor}, remove the password, save it as a {ext} file and try again"


# What a Word, PowerPoint, Excel or OpenDocument file may expand to: their readers hold every
# part they read in memory, so a small file that unpacks to gigabytes (a "zip bomb"), or that
# holds a great many tiny parts, is refused before they open it (CGL-110, CGL-132, CGL-146).
# 256 MB is far more than the text of any real document, and photos and video barely compress,
# so most files within the default upload limit (`api.max_upload_mb`, 200 MB) stay under it;
# uncompressed artwork (BMP, TIFF, EMF) or embedded objects can unpack past it.
MAX_OFFICE_UNCOMPRESSED_BYTES = 256 * 1024 * 1024
MAX_OFFICE_MEMBERS = 20_000


def check_office_file(path: Path, app: str, ext: str, editor: str | None = None) -> None:
    with path.open("rb") as f:
        head = f.read(len(_OLE_MAGIC))
    is_zip = zipfile.is_zipfile(path)
    check_office_zip(path.name, head, is_zip, app, ext, editor)
    try:
        with zipfile.ZipFile(path) as z:
            members = z.infolist()
            if len(members) > MAX_OFFICE_MEMBERS:
                raise IngestError(
                    f"{path.name} holds too many parts to translate (more than "
                    f"{MAX_OFFICE_MEMBERS:,}); split it into smaller files and try again"
                )
            if sum(info.file_size for info in members) > MAX_OFFICE_UNCOMPRESSED_BYTES:
                raise IngestError(
                    f"{path.name} is too large to translate once unpacked (more than "
                    f"{MAX_OFFICE_UNCOMPRESSED_BYTES // 2**20} MB); split it into smaller files "
                    "and try again"
                )
            # The sizes above are what the file says. Unpack each part in small pieces, which
            # stops at its stated size and checks its checksum, so a part that claims to be
            # small and is not is refused here; the libraries read a whole part at once, and
            # would unpack all of it into memory before they noticed.
            for info in members:
                with z.open(info) as part:
                    while part.read(1 << 16):
                        pass
    except (zipfile.BadZipFile, ValueError, EOFError, zlib.error) as e:
        raise IngestError(f"{path.name} is not a readable {app} file ({error_reason(e)})") from e


def xml_parser() -> etree.XMLParser:
    """For XML from a file someone uploaded: no entities, no network. One per use: a parser
    must not be shared between threads."""
    return etree.XMLParser(resolve_entities=False, no_network=True)


def unread_notices(counts: Iterable[tuple[int, str, str]]) -> list[str]:
    """The notice naming what a file holds that cannot be read, from (count, singular, plural);
    none when every count is 0."""
    names = [f"{n} {one if n == 1 else many}" for n, one, many in counts if n]
    if not names:
        return []
    listed = names[0] if len(names) == 1 else f"{', '.join(names[:-1])} and {names[-1]}"
    return [f"{UNREAD_PREFIX}{listed}."]


def error_reason(e: BaseException) -> str:
    """A library exception's message on one line, for "not a readable … file (…)". A KeyError's
    str() quotes its message; its first argument does not."""
    reason = e.args[0] if isinstance(e, KeyError) and e.args else e
    return " ".join(str(reason).split())


# CGL-197: what Office fills in as a picture's description when it is inserted: its file name
_FILE_NAME = re.compile(
    r"[^\n]*\.(?:png|jpe?g|jfif|gif|bmp|dib|tiff?|svgz?|emf|wmf|webp|heic|heif|ico|avif)",
    re.IGNORECASE,
)


def alt_text(value: str | None) -> str | None:
    """A picture's description or title (its alt text, CGL-197) as a block's text: line breaks
    as line feeds, without surrounding space. None when there is nothing to translate: no
    words, or only a file name or a path, which Office fills in when a picture is inserted."""
    if value is None:
        return None
    text = strip_nul(value).replace("\r\n", "\n").replace("\r", "\n").strip()
    if not any(c.isalpha() for c in text) or _FILE_NAME.fullmatch(text):
        return None
    if ("/" in text or "\\" in text) and not any(c.isspace() for c in text):
        return None  # a path or an address
    return text


_DECORATIVE = "{http://schemas.microsoft.com/office/drawing/2017/decorative}decorative"


def is_decorative(c_nv_pr: Any) -> bool:
    """An Office drawing object marked decorative (CGL-197): screen readers pass over it, so its
    alt text is not read. `c_nv_pr` is its non-visual properties (wp:docPr, p:cNvPr,
    xdr:cNvPr)."""
    return any(e.get("val") in ("1", "true") for e in c_nv_pr.iter(_DECORATIVE))


def strip_nul(text: str) -> str:
    """NUL characters carry no text and Postgres cannot store them; nor can it store a lone
    surrogate (CGL-220), which is dropped by the rule `coglossa.text` uses."""
    return drop_lone_surrogates(text.replace("\x00", ""))


def split_paragraphs(text: str) -> list[str]:
    normalized = strip_nul(text).replace("\r\n", "\n").replace("\r", "\n")
    return [paragraph for paragraph, _ in paragraph_places(normalized)]


def paragraph_places(text: str) -> Iterator[tuple[str, int]]:
    """The paragraphs of a text whose line ends are line feeds, each with where it starts."""
    at = 0
    for end, after in [*(m.span() for m in _BLANK_LINES_RE.finditer(text)), (len(text), 0)]:
        paragraph = text[at:end]
        lead = len(paragraph) - len(paragraph.lstrip())
        if lead < len(paragraph):
            yield paragraph.strip(), at + lead
        at = after


def trim_blank_lines(lines: Sequence[str]) -> str:
    """`lines` joined, without the blank lines at either end (by index: linear time)."""
    start, end = 0, len(lines)
    while start < end and not lines[start].strip():
        start += 1
    while end > start and not lines[end - 1].strip():
        end -= 1
    return "\n".join(lines[start:end])


# The kinds of block translated on their own, never joined with the text around them: a
# picture's description (CGL-197), the text of a chart or a diagram (CGL-201) and the text a
# model read in a picture (CGL-241)
OWN_PASSAGE_KINDS = frozenset(
    {BlockKind.ALT_TEXT, BlockKind.CHART_TEXT, BlockKind.DIAGRAM_TEXT, BlockKind.PICTURE_TEXT}
)


# Text a file marks to leave as written (CGL-111): the whole block, or pieces inside it
Protection = tuple[KeepReason | None, list[str]]
NO_PROTECTION: Protection = (None, [])


def make_blocks(
    source_path: str,
    items: list[tuple[BlockKind, str, str | None]],
    marks: list[list[InlineMark]] | None = None,  # each item's inline formatting (CGL-108)
    protect: list[Protection] | None = None,  # each item's keep and literals (CGL-111)
) -> list[Block]:
    protect = protect or [NO_PROTECTION] * len(items)
    return [
        Block(
            id=f"b{i + 1}",
            kind=kind,
            text=text,
            provenance=Provenance(
                source_path=source_path,
                index=i,
                locator=locator,
                marks=marks[i] if marks is not None else [],
                keep=protect[i][0],
                literals=protect[i][1],
                separate=kind in OWN_PASSAGE_KINDS,  # CGL-197, CGL-201
            ),
        )
        for i, (kind, text, locator) in enumerate(items)
    ]
