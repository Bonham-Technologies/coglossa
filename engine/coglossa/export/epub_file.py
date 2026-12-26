"""The same-file EPUB download (CGL-281): the translation written back into a copy of the original
book.

Each chapter is edited as the same-file web page download edits a page
(`coglossa.export.html_file`): in its own source text, so its tags, styles and links stay as they
were. The package says the target language, and the page direction of a right-to-left one. Every
other part of the book is copied as it is, in its place.

A chapter whose source can't be followed, or that is in the reading order more than once, keeps
all its words, as a paragraph does that can't be written back safely (`Chapter.places`). The
book's title and details, and a contents list that is not in the reading order, are not
translated: ingest does not read them."""

import io
import lzma
import re
import zipfile
import zlib
from contextlib import suppress
from html import escape
from itertools import count
from typing import Any

from lxml import etree

from coglossa.export.html_file import Placed, Translation, match_places
from coglossa.export.office import (
    ExportError,
    ZipPackage,
    a_file,
    blocks_in_order,
    check_unchanged,
    mismatch,
)
from coglossa.export.rows import is_rtl, source_name
from coglossa.ingest.base import error_reason
from coglossa.ingest.epub import Chapter, package_path, parse_xml, read_chapters
from coglossa.ingest.html_source import SourceError
from coglossa.schema import Report

APP = "EPUB"
_DC = "http://purl.org/dc/elements/1.1/"
_DIRECTION = "page-progression-direction"
# A package's markup: a comment, CDATA section or instruction, the start of a DOCTYPE, or a tag
_MARKUP = re.compile(
    r"""<!--.*?-->|<!\[CDATA\[.*?\]\]>|<\?.*?\?>|<!"""
    r"""|<(?P<end>/?)(?P<name>[^\s/>]+)(?:[^>"']++|"[^"]*+"|'[^']*+')*+>""",
    re.DOTALL,
)
# What can hold a ">" in a DOCTYPE, the declarations inside it, and its end
_IN_DOCTYPE = re.compile(r"""<!--.*?-->|<\?.*?\?>|"[^"]*"|'[^']*'|[][>]""", re.DOTALL)
_ATTRIBUTE = re.compile(r"""([^\s=/>]+)\s*=\s*("[^"]*"|'[^']*')""")


def translated_epub(report: Report, original: bytes) -> bytes:
    check_unchanged(report, original, {"epub"}, APP)
    failed = f"{source_name(report).name} could not be written back as {a_file(APP)}"
    try:
        return _translated(report, original)
    except SourceError as e:
        raise ExportError(f"{failed}: {e}") from e
    except (
        *(zipfile.BadZipFile, zlib.error, lzma.LZMAError, EOFError, OSError),
        *(RuntimeError, KeyError),  # a part that is encrypted, or isn't there
    ) as e:
        raise ExportError(f"{failed}: a part of it can't be read ({error_reason(e)})") from e


def _translated(report: Report, original: bytes) -> bytes:
    blocks = blocks_in_order(report)
    package = _open(original)
    placed: Placed = []
    pages: list[tuple[Chapter, Placed]] = []
    length = 0
    for chapter in read_chapters(package.zip):
        source, places = chapter.places()
        rest = blocks[len(placed) : len(placed) + len(places)]
        found = match_places(chapter.items, places, rest)
        if found is None:
            raise mismatch(report, APP)
        placed += found
        if source is not None:
            pages.append((chapter, found))
            length += len(source.text)
    if len(placed) < len(blocks):
        raise mismatch(report, APP)
    translation = Translation(report, placed, length)
    for chapter, found in pages:
        # read again: the sources of all chapters at once can take gigabytes
        source, _ = chapter.places()
        assert source is not None
        page = translation.page(source, found)
        if page is None:
            continue
        if _is_xml(chapter.data) and not _is_xml(page):
            raise SourceError(f"{chapter.name} would no longer be valid XHTML")
        package.changed[chapter.name] = page
    if not package.changed:
        return original
    name = package_path(package.zip)
    package.changed[name] = _package(package.zip.read(name), translation.lang)
    return package.save()


def _open(original: bytes) -> ZipPackage:
    """The book, its parts' names read as UTF-8 where they don't say what they are in: a name
    read otherwise would be written as another, and links to it would break."""
    package = ZipPackage(original)
    with suppress(UnicodeDecodeError):
        package.zip = zipfile.ZipFile(io.BytesIO(original), metadata_encoding="utf-8")
    return package


def _is_xml(data: bytes) -> bool:
    try:
        parse_xml(data)
    except etree.XMLSyntaxError:
        return False
    return True


# ----------------------------------------------------------------------------- the package


def _package(data: bytes, lang: str) -> bytes:
    """The package document with its language, and the direction its pages turn in, set for the
    translation. It is changed as text; the same change made to its parsed copy has to read the
    same, so nothing else in it can differ."""
    root = parse_xml(data)
    encoding = root.getroottree().docinfo.encoding or "utf-8"
    try:
        text = data.decode(encoding)
        same = text.encode(encoding) == data
    except (LookupError, UnicodeError):
        same = False
    if same:
        source = _PackageText(text, root)
        source.set_language(lang)
        source.set_direction(is_rtl(lang))
        changed = source.save().encode(encoding, "xmlcharrefreplace")
        if _is_xml(changed) and etree.tostring(parse_xml(changed)) == etree.tostring(root):
            return changed
    raise SourceError("the language of the book can't be set in its package file")


class _PackageText:
    """A package document's source text beside its parsed copy: each change is made in both."""

    def __init__(self, text: str, root: Any) -> None:
        self.text, self.root = text, root
        self.elements = list(root.iter("*"))
        self.markup: list[re.Match[str]] = []
        at = 0
        while m := _MARKUP.search(text, at):
            self.markup.append(m)
            at = m.end() if m[0] != "<!" else _doctype_end(text, m.end())
        # the n-th start tag is the n-th element's
        self.tags = [n for n, m in enumerate(self.markup) if m["name"] and not m["end"]]
        self.edits: list[tuple[int, int, str]] = []

    def _find(self, name: str) -> tuple[Any, int] | None:
        """The first element with a name, whatever its namespace, and its start tag."""
        found = self.root.xpath("(//*[local-name()=$name])[1]", name=name)
        return (found[0], self._tag(found[0])) if found else None

    def _tag(self, element: Any) -> int:
        return self.tags[self.elements.index(element)]

    def _fill(self, n: int, content: str, *, until: int | None = None) -> None:
        """Writes `content` after a start tag, over what is there up to the markup `until`. One
        that is closed in itself gets an end tag."""
        tag = self.markup[n]
        if tag[0].endswith("/>"):
            opened = tag[0][:-2].rstrip()
            self.edits.append((*tag.span(), f"{opened}>{content}</{tag['name']}>"))
        else:
            end = tag.end() if until is None else self.markup[until].start()
            self.edits.append((tag.end(), end, content))

    def set_language(self, lang: str) -> None:
        """In the first dc:language of the metadata, or in a new one. A package without metadata,
        which none should be, has no place for it."""
        if (found := self._find("metadata")) is None:
            return
        metadata, tag = found
        if (element := metadata.find(f"{{{_DC}}}language")) is not None:
            n = end = self._tag(element)
            if not self.markup[n][0].endswith("/>"):
                end = next(e for e in count(n + 1) if self.markup[e]["name"])
            held = [m[0] for m in self.markup[n + 1 : end] if not m[0].startswith("<![CDATA[")]
            self._fill(n, escape(lang) + "".join(held), until=end)
            etree.strip_tags(element, etree.Entity)
            element.text = lang
            for child in element:
                child.tail = None
            return
        new = etree.Element(f"{{{_DC}}}language", nsmap={"dc": _DC})
        new.text, new.tail, metadata.text = lang, metadata.text, None
        declared = "" if _DC in metadata.nsmap.values() else f' xmlns:dc="{_DC}"'
        metadata.insert(0, new)  # which gives it the prefix the package uses
        name = f"{new.prefix}:language" if new.prefix else "language"
        self._fill(tag, f"<{name}{declared}>{escape(lang)}</{name}>")

    def set_direction(self, rtl: bool) -> None:
        """The spine's page direction: right to left for a language read so, and no longer that
        for another. One that says none gets it only in EPUB 3: EPUB 2 has no such attribute."""
        if (found := self._find("spine")) is None:
            return
        spine, n = found
        said = spine.get(_DIRECTION)
        if said is None and not (rtl and self.root.get("version", "").strip().startswith("3")):
            return
        if not rtl and said.strip() != "rtl":
            return
        value = "rtl" if rtl else "ltr"
        spine.set(_DIRECTION, value)
        tag = self.markup[n]
        for m in _ATTRIBUTE.finditer(self.text, tag.end("name"), tag.end()):
            if m[1] == _DIRECTION:
                self.edits.append((*m.span(2), f'"{value}"'))
                return
        end = tag.start() + len(tag[0].rstrip("/>").rstrip())
        self.edits.append((end, end, f' {_DIRECTION}="{value}"'))

    def save(self) -> str:
        out, at = [], 0
        for start, end, new in sorted(self.edits):
            out += [self.text[at:start], new]
            at = end
        return "".join([*out, self.text[at:]])


def _doctype_end(text: str, at: int) -> int:
    pieces = _IN_DOCTYPE.finditer(text, at)
    inside = False  # the declarations between "[" and "]"
    while (piece := next(pieces))[0] != ">" or inside:
        if piece[0] in "[]":
            inside = piece[0] == "["
    return piece.end()
