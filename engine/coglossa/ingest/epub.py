"""EPUB ingestion (spec §4.1): the chapters in reading (spine) order, each parsed like HTML.
A block's locator is its chapter's path inside the EPUB. DRM-protected books are refused;
font obfuscation alone is not DRM.

CGL-281: a block the same-file download (`coglossa.export.epub_file`) can't write a translation
into safely is marked (`word_kept`), as in an HTML file. The download reads the book with the same
`read_chapters`, so the two can't disagree."""

import posixpath
import zipfile
from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import unquote

from lxml import etree

from coglossa.ingest.base import IngestError, Protection, error_reason, file_sha256, make_blocks
from coglossa.ingest.html import Item, collect_marked, parse_html
from coglossa.ingest.html_source import HtmlSource, Place, SourceError, can_write
from coglossa.schema import BlockKind, InlineMark, SourceDocument

MAX_UNCOMPRESSED_BYTES = 512 * 1024 * 1024
_CHAPTER_TYPES = frozenset({"application/xhtml+xml", "text/html"})
# Package files come from untrusted books: no entity expansion, DTDs or network access.
_XML_PARSER = etree.XMLParser(resolve_entities=False, no_network=True, load_dtd=False)


class _Unreadable(ValueError):
    pass


@dataclass(frozen=True)
class Chapter:
    """A chapter as ingest reads it: its path in the book, and its blocks."""

    name: str
    data: bytes
    items: list[Item]
    marks: list[list[InlineMark]]
    protect: list[Protection]
    whole: bool  # keeps all its words: nothing can be written into its file

    def places(self) -> tuple[HtmlSource | None, list[Place]]:
        """Its source with where each of its blocks is written there (CGL-281), or no source when
        the whole chapter keeps its words: its source can't be followed, or reads as others."""
        if self.items and not self.whole:
            try:
                source = HtmlSource(self.data, xml=True)
            except SourceError:
                pass
            else:
                if [i[:2] for i in source.items] == [i[:2] for i in self.items]:
                    return source, source.places
        return None, [Place(writable=kind is BlockKind.BREAK) for kind, _, _ in self.items]


def parse_xml(data: bytes) -> Any:
    return etree.fromstring(data, parser=_XML_PARSER)


def _xml(z: zipfile.ZipFile, name: str) -> Any:
    try:
        return parse_xml(z.read(name))
    except etree.XMLSyntaxError as e:
        raise _Unreadable(f"{name}: {e}") from e


def package_path(z: zipfile.ZipFile) -> str:
    container = _xml(z, "META-INF/container.xml")
    rootfiles = container.xpath("//*[local-name()='rootfile']/@full-path")
    if not rootfiles:
        raise _Unreadable("META-INF/container.xml names no package document")
    return str(rootfiles[0])


def _chapters(z: zipfile.ZipFile) -> list[str]:
    opf_path = package_path(z)
    opf = _xml(z, opf_path)
    base = posixpath.dirname(opf_path)
    manifest: dict[str, tuple[str, str]] = {}
    for item in opf.xpath("//*[local-name()='manifest']/*[local-name()='item']"):
        href = posixpath.normpath(posixpath.join(base, unquote(item.get("href", ""))))
        manifest[item.get("id", "")] = (href, item.get("media-type", ""))
    chapters = []
    for idref in opf.xpath("//*[local-name()='spine']/*[local-name()='itemref']/@idref"):
        href, media_type = manifest.get(str(idref), ("", ""))
        if media_type in _CHAPTER_TYPES:
            chapters.append(href)
    if not chapters:
        raise _Unreadable("its spine lists no chapters")
    return chapters


def read_chapters(z: zipfile.ZipFile, names: list[str] | None = None) -> Iterator[Chapter]:
    """The book's chapters in reading order. One that is there more than once can't be translated
    in place, since each time may have another translation; nor can a file that says what the book
    is made of."""
    names = _chapters(z) if names is None else names
    times = Counter(names)
    own = {"mimetype", package_path(z)}
    repeated: dict[str, Chapter] = {}
    for name in names:
        chapter = repeated.get(name)
        if chapter is None:
            data = z.read(name)
            root = parse_html(data)
            read = collect_marked(root, name) if root is not None else ([], [], [])
            whole = times[name] > 1 or name in own or name.startswith("META-INF/")
            chapter = Chapter(name, data, *read, whole)
            if times[name] > 1:
                repeated[name] = chapter
        yield chapter


def _encrypted(z: zipfile.ZipFile) -> set[str]:
    if "META-INF/encryption.xml" not in z.namelist():
        return set()
    uris = _xml(z, "META-INF/encryption.xml").xpath("//*[local-name()='CipherReference']/@URI")
    return {posixpath.normpath(unquote(str(u))) for u in uris}


class EpubIngestor:
    format = "epub"
    extensions = (".epub",)

    def ingest(self, path: Path) -> SourceDocument:
        try:
            with zipfile.ZipFile(path) as z:
                if sum(info.file_size for info in z.infolist()) > MAX_UNCOMPRESSED_BYTES:
                    raise IngestError(
                        f"{path.name} expands to more than {MAX_UNCOMPRESSED_BYTES // 2**20} MB; "
                        "split the book and try again"
                    )
                names = _chapters(z)
                if _encrypted(z) & set(names):
                    raise IngestError(
                        f"{path.name} is DRM-protected; only DRM-free EPUB files can be translated"
                    )
                items: list[Item] = []
                marks: list[list[InlineMark]] = []
                protect: list[Protection] = []
                places: list[Place] = []
                for chapter in read_chapters(z, names):
                    items += chapter.items
                    marks += chapter.marks
                    protect += chapter.protect
                    places += chapter.places()[1]
        except (IngestError, OSError):
            raise  # OSError: the registry reports "cannot be read"
        except Exception as e:  # zipfile, zlib and lxml raise many unrelated types
            raise IngestError(f"{path.name} is not a readable EPUB file ({error_reason(e)})") from e
        blocks = make_blocks(str(path), items, marks, protect)
        for block, place in zip(blocks, places, strict=True):
            held = can_write(place, block.provenance.marks) or block.provenance.keep is not None
            block.provenance.word_kept = not held
        return SourceDocument(
            source_path=str(path),
            format=self.format,
            sha256=file_sha256(path),
            blocks=blocks,
        )
