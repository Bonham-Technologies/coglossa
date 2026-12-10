""".NET resource files (.resx) (CGL-163).

Only the text of string resources is read: the `<value>` of each `<data>` element directly
under `<root>`, in the order of the file, one block each (`coglossa.ingest.strings`) with the
locator "resource '<name>'". Left as written, and never part of a block:

- resources that are not strings: a `<data>` with a `type` other than System.String (a
  Point, a Size, an icon) or a `mimetype` (pictures and other binary data, in base64);
- a Windows Forms designer's own entries, whose names start with ">>" (a control's name, type
  and parent, which the form's code reads);
- the `<resheader>`, `<assembly>` and `<metadata>` elements and the embedded XML schema;
- each resource's `<comment>`: a note from the developer to translators, kept as written so
  that it still describes the original. It is not translated, so a note in the original
  language stays one;
- a `<value>` with elements or comments inside it, which no .NET tool writes; the document's
  notices count them.

The file is read with no document type declaration (DTD), no entities and no network: a file
that has a DOCTYPE or an ENTITY declaration is refused before it is parsed, and again if the
parsed file has one, so no entity is ever expanded, in text or in attributes. A file is UTF-8
or UTF-16 (with its byte order mark or its declaration); the download is written in the
same, and a file whose declaration names another encoding is refused. The download
(`coglossa.export.strings`) keeps CDATA sections, comments, `xml:space`, the XML declaration
and the schema; XML itself reads every line break as a line feed, so the download writes them
all as the original's (CRLF when the original used CRLF)."""

import codecs
import io
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from lxml import etree

from coglossa.ingest.base import IngestError, error_reason, file_sha256, unread_notices
from coglossa.ingest.strings import ends, read_bounded, string_block, translatable
from coglossa.schema import SourceDocument

FORMAT, EXTENSION = "resx", ".resx"
_UTF16_BOMS = (codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)
# a document type or entity declaration, wherever it is: <!DOCTYPE, <!ENTITY
_DECLARATION = re.compile(r"<!\s*(?:DOCTYPE|ENTITY)", re.IGNORECASE)


@dataclass(frozen=True)
class Encoding:
    """How the file's text is written: its codec and the byte order mark it starts with."""

    codec: str
    bom: bytes

    def encode(self, text: str) -> bytes:
        return self.bom + text.encode(self.codec)


def decode(data: bytes, name: str) -> tuple[str, Encoding]:
    """The file's text and how it is written: UTF-8, or UTF-16 with a byte order mark or
    without one (its first character, "<", says which byte order)."""
    if data.startswith(codecs.BOM_UTF8):
        codec, bom = "utf-8", codecs.BOM_UTF8
    elif data.startswith(_UTF16_BOMS):
        bom = data[:2]
        codec = "utf-16-le" if bom == codecs.BOM_UTF16_LE else "utf-16-be"
    elif data.startswith(b"<\x00"):
        codec, bom = "utf-16-le", b""
    elif data.startswith(b"\x00<"):
        codec, bom = "utf-16-be", b""
    else:
        codec, bom = "utf-8", b""
    try:
        return data[len(bom) :].decode(codec), Encoding(codec, bom)
    except UnicodeDecodeError as e:
        raise IngestError(
            f"{name} is not valid UTF-8 or UTF-16 (byte {e.start + len(bom)}); re-save it as "
            "UTF-8 and try again"
        ) from e


def resx_parser() -> etree.XMLParser:
    """No DTD, no entities, no network, and every CDATA section, comment and space kept. One
    per use: a parser must not be shared between threads."""
    return etree.XMLParser(
        resolve_entities=False,
        no_network=True,
        load_dtd=False,
        dtd_validation=False,
        huge_tree=False,
        strip_cdata=False,
        remove_comments=False,
        remove_blank_text=False,
        remove_pis=False,
    )


def _refuse_declarations(name: str) -> IngestError:
    return IngestError(
        f"{name} has a document type or entity declaration, which is not read, for safety; "
        "remove it (.NET resource files have none) and try again"
    )


def parse(data: bytes, name: str) -> tuple[Any, str, Encoding]:
    """The file's XML tree, its text and its encoding. Refused: a DOCTYPE or ENTITY
    declaration, XML that does not parse, and a top element other than <root>."""
    text, encoding = decode(data, name)
    if _DECLARATION.search(text):
        raise _refuse_declarations(name)
    try:
        # bytes, so that the parser reads the file's own encoding declaration
        tree = etree.parse(io.BytesIO(data), resx_parser())
    except etree.XMLSyntaxError as e:
        raise IngestError(f"{name} is not a readable RESX file ({error_reason(e)})") from e
    info = tree.docinfo
    if info.doctype or info.internalDTD is not None or info.externalDTD is not None:
        raise _refuse_declarations(name)  # read above already; checked again on the tree
    declared = (info.encoding or "UTF-8").lower().replace("_", "-")
    if not declared.startswith(("utf-8", "utf8", "utf-16", "utf16")):
        # the XML reader read it in that encoding, but the text above, and the download, are
        # UTF-8 or UTF-16
        raise IngestError(f"{name} is saved as {info.encoding}; re-save it as UTF-8 and try again")
    root = tree.getroot()
    if root.tag != "root":
        raise IngestError(
            f"{name} is not a .NET resource file: its top element is <{root.tag}>, not <root>"
        )
    return tree, text, encoding


@dataclass(frozen=True)
class Resource:
    """A string resource: its name and its `<value>` element."""

    name: str
    value: Any

    @property
    def locator(self) -> str:
        return f"resource '{self.name}'"


def _is_string(data: Any) -> bool:
    kind = data.get("type")
    if data.get("mimetype") is not None:
        return False
    return kind is None or kind.split(",", 1)[0].strip() == "System.String"


def resources(tree: Any) -> tuple[list[Resource], int]:
    """The string resources with text to translate, in the order of the file, and how many
    string values hold markup and are left as written."""
    out: list[Resource] = []
    marked = 0
    for data in tree.getroot().iterfind("data"):
        name = data.get("name") or ""
        value = data.find("value")
        if name.startswith(">>") or value is None or not _is_string(data):
            continue
        if len(value):  # elements, comments or processing instructions inside it
            marked += 1
            continue
        if translatable(ends(value.text or "")[1]):
            out.append(Resource(name, value))
    return out, marked


class ResxIngestor:
    format = FORMAT
    extensions = (EXTENSION,)

    def ingest(self, path: Path) -> SourceDocument:
        tree, _, _ = parse(read_bounded(path, "a RESX file"), path.name)
        found, marked = resources(tree)
        blocks = [
            string_block(str(path), i, ends(r.value.text)[1], r.locator)
            for i, r in enumerate(found)
        ]
        return SourceDocument(
            source_path=str(path),
            format=self.format,
            sha256=file_sha256(path),
            blocks=blocks,
            notices=unread_notices([(marked, "resource with markup", "resources with markup")]),
        )
