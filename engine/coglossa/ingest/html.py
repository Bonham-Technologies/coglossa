"""HTML ingestion (spec §4.1), also used for the XHTML chapters of EPUB files. Block-level
elements become blocks in document order: headings, paragraphs, list items, table cells,
footnotes and breaks. Inline markup is flattened to its text, and bold, italic, underlined,
superscript and subscript text and links are recorded as the block's marks (CGL-108), those to
another page of the site or a place in this one too, for the same-file download alone (CGL-282);
the head, scripts, styles, comments and note-reference markers are skipped.

CGL-111: a <pre> block, a block whose text is all code (<code>, <samp>), and a block
whose text is all marked translate="no" (or class="notranslate", inherited until a
translate="yes") are left as written: never sent to a model, carried through unchanged. A <pre>
holding prose, such as verse, is translated when marked <pre translate="yes">. Code or
no-translate text inside a sentence stays part of the sentence, which would not read whole
without it, and is recorded as the block's literals, checked to come back unchanged.

CGL-197: an image's alt text (<img>, <area>, <input type="image">) is a block of its own after
the block the image sits in, so it never splits a sentence; not an empty alt, a decorative
image (role="presentation" or "none"), a file name, or one marked not to translate. CGL-213: nor
an image hidden from screen readers (aria-hidden="true" on it or on an element around it, which
aria-hidden="false" inside cannot undo), whose alt text is never read out.

CGL-270: a block the same-file download can't write a translation into safely is marked
(`word_kept`), so the notice about it and the download can't disagree."""

import re
from pathlib import Path
from typing import Any

import lxml.html
from lxml import etree

from coglossa.ingest.base import (
    NO_PROTECTION,
    Protection,
    alt_text,
    file_sha256,
    is_scene_break,
    make_blocks,
    strip_nul,
    trim_blank_lines,
)
from coglossa.schema import Block, BlockKind, InlineMark, KeepReason, MarkKind, SourceDocument
from coglossa.segment.markup import MarkKey, link_target, marks_from_keys, page_link

# What a run's document says its format is: a queued run has the file's extension
HTML_FORMATS = frozenset({"html", "htm", "xhtml"})
Item = tuple[BlockKind, str, str | None]
_MARK_OF_TAG = {
    "b": MarkKind.BOLD,
    "strong": MarkKind.BOLD,
    "i": MarkKind.ITALIC,
    "em": MarkKind.ITALIC,
    "u": MarkKind.UNDERLINE,
    "sup": MarkKind.SUPERSCRIPT,
    "sub": MarkKind.SUBSCRIPT,
}

SKIP = frozenset(
    {
        "head",
        "script",
        "style",
        "noscript",
        "template",
        "svg",
        "math",
        "iframe",
        "object",
        "select",
        "textarea",
        "button",
    }
)
_IMAGES = frozenset({"img", "area", "input"})  # what may hold alt text (CGL-197)
# <kbd> is not code: key names are localised ("Ctrl" is "Strg" in German), so it is translated
CODE_TAGS = frozenset({"code", "samp"})
_HEADINGS = frozenset({"h1", "h2", "h3", "h4", "h5", "h6"})
_KIND_OF_TAG = {
    **{h: BlockKind.HEADING for h in _HEADINGS},
    "li": BlockKind.LIST_ITEM,
    "td": BlockKind.TABLE_CELL,
    "th": BlockKind.TABLE_CELL,
}
BLOCK_TAGS = _HEADINGS | {
    "html",
    "body",
    "p",
    "div",
    "section",
    "article",
    "aside",
    "header",
    "footer",
    "main",
    "nav",
    "blockquote",
    "pre",
    "ul",
    "ol",
    "dl",
    "dt",
    "dd",
    "li",
    "table",
    "thead",
    "tbody",
    "tfoot",
    "tr",
    "td",
    "th",
    "caption",
    "figure",
    "figcaption",
    "address",
    "details",
    "summary",
    "hgroup",
    "center",
    "form",
    "fieldset",
    "legend",
}
_FOOTNOTE_TYPES = frozenset({"footnote", "endnote", "rearnote", "note"})
_FOOTNOTE_ROLES = frozenset({"doc-footnote", "doc-endnote"})
_NOTEREF_TYPES = frozenset({"noteref"})
LINE_BREAK = "\ue000"  # private-use char standing for <br> until whitespace is normalized
_WHITESPACE = re.compile(r"\s+")
_XML_DECLARATION = re.compile(r"^\s*<\?xml[^>]*\?>")


def _tag(el: Any) -> str | None:
    if not isinstance(el.tag, str):
        return None  # a comment or processing instruction
    return el.tag.rsplit("}", 1)[-1].lower()


def _epub_types(el: Any) -> set[str]:
    return set((el.get("epub:type") or "").split())


def is_footnote(el: Any) -> bool:
    return bool(_epub_types(el) & _FOOTNOTE_TYPES) or el.get("role") in _FOOTNOTE_ROLES


def is_noteref(el: Any) -> bool:
    return bool(_epub_types(el) & _NOTEREF_TYPES) or el.get("role") == "doc-noteref"


def _clean(text: str) -> str:
    return strip_nul(text).replace(LINE_BREAK, "")


def _normalize(text: str) -> str:
    lines = (_WHITESPACE.sub(" ", line).strip() for line in text.split(LINE_BREAK))
    return "\n".join(line for line in lines if line)


# A character's formatting, and whether the file marks it as code or not to translate (CGL-111)
Attr = tuple[frozenset[MarkKey], KeepReason | None]
_PLAIN: Attr = (frozenset(), None)
Piece = tuple[str, Attr]  # text and its formatting


def _normalize_marked(pieces: list[Piece]) -> tuple[str, list[Attr]]:
    """`_normalize` of the pieces' text, with the formatting of each character it keeps (none
    when nothing is formatted or protected). A collapsed run of whitespace takes its first
    character's."""
    text = "".join(t for t, _ in pieces)
    if all(a == _PLAIN for _, a in pieces):
        return _normalize(text), []
    keys = [a for t, a in pieces for _ in range(len(t))]
    out: list[str] = []
    out_keys: list[Attr] = []
    start = 0
    for line in text.split(LINE_BREAK):
        chars: list[str] = []
        line_keys: list[Attr] = []
        space: Attr | None = None
        for i in range(start, start + len(line)):
            if text[i].isspace():  # what \s matches
                if chars and space is None:
                    space = keys[i]
                continue
            if space is not None:
                chars.append(" ")
                line_keys.append(space)
                space = None
            chars.append(text[i])
            line_keys.append(keys[i])
        if chars:
            if out:
                out.append("\n")
                out_keys.append(_PLAIN)
            out += chars
            out_keys += line_keys
        start += len(line) + 1
    return "".join(out), out_keys


def _protection(text: str, protects: list[KeepReason | None]) -> Protection:
    """A block all of whose text is code or marked not to translate is left as written; else
    the marked pieces inside it are its literals."""
    if not any(p is not None for p in protects):
        return NO_PROTECTION
    solid = [p for c, p in zip(text, protects, strict=True) if not c.isspace()]
    if all(p is not None for p in solid):
        return (KeepReason.CODE if KeepReason.CODE in solid else KeepReason.NO_TRANSLATE), []
    literals: list[str] = []
    run: list[str] = []
    for c, p in zip([*text, ""], [*protects, None], strict=True):
        if p is not None:
            run.append(c)
        elif run:
            literals.append("".join(run).strip())
            run = []
    return None, [t for t in literals if t]


def mark_of(el: Any, tag: str) -> MarkKey | None:
    kind = _MARK_OF_TAG.get(tag)
    if kind is not None:
        return kind, None
    href = el.get("href") if tag == "a" else None
    if href is None:
        return None
    target = link_target(href)
    if target is None:
        target = page_link(href)
    return (MarkKind.LINK, target) if target is not None else None


class Collector:
    def __init__(self, locator: str | None) -> None:
        self.locator = locator
        self.items: list[Item] = []
        self.marks: list[list[InlineMark]] = []  # each item's
        self.protect: list[Protection] = []  # each item's (CGL-111)
        self._buffer: list[Piece] = []
        self._kinds: list[BlockKind] = [BlockKind.PARAGRAPH]
        self._keys: frozenset[MarkKey] = frozenset()  # the formatting of the text being read
        self._code = 0  # inside this many code elements
        self._no_translate = False  # inside translate="no"
        self._hidden = False  # inside aria-hidden="true": screen readers skip it (CGL-213)
        self._alt: list[str] = []  # alt text read since the last block ended (CGL-197)

    def _text(self, text: str) -> None:
        protect = (
            KeepReason.CODE
            if self._code
            else KeepReason.NO_TRANSLATE
            if self._no_translate
            else None
        )
        self._buffer.append((text, (self._keys, protect)))

    def flush(self) -> None:
        self._flush_text()
        for text in self._alt:  # after the block its images are in
            self.items.append((BlockKind.ALT_TEXT, text, self.locator))
            self.marks.append([])
            self.protect.append(NO_PROTECTION)
        self._alt.clear()

    def _image(self, el: Any, tag: str) -> None:
        """An image's alt text, read unless it is decorative or not to be translated."""
        if tag == "input" and (el.get("type") or "").strip().lower() != "image":
            return
        if self._no_translate or self._hidden:
            return
        if (el.get("role") or "").strip().lower() in ("presentation", "none"):
            return
        text = alt_text(_WHITESPACE.sub(" ", strip_nul(el.get("alt") or "")))
        if text is not None:
            self._alt.append(text)

    def _flush_text(self) -> None:
        text, attrs = _normalize_marked(self._buffer)
        self._buffer.clear()
        if not text:
            return
        protection = _protection(text, [p for _, p in attrs]) if attrs else NO_PROTECTION
        keys = [k for k, _ in attrs]
        kind = self._kinds[-1]
        if kind is BlockKind.PARAGRAPH and protection[0] is None and is_scene_break(text):
            kind = BlockKind.BREAK
        self.items.append((kind, text, self.locator))
        plain = not any(keys) or kind is BlockKind.BREAK
        self.marks.append([] if plain else marks_from_keys(text, keys))
        self.protect.append(NO_PROTECTION if kind is BlockKind.BREAK else protection)

    def _keep_pre(self, el: Any) -> None:
        """A <pre> block, left as written with its spacing and line breaks (CGL-111)."""
        text = trim_blank_lines(_clean(el.text_content()).replace("\r\n", "\n").split("\n"))
        if text.strip():
            kind = self._kinds[-1]
            self.items.append((kind, text, self.locator))
            self.marks.append([])
            self.protect.append((KeepReason.CODE, []))

    def walk(self, el: Any) -> None:
        tag = _tag(el)
        if tag is None or tag in SKIP or is_noteref(el):
            return  # the caller keeps the element's tail text
        if tag == "br":
            self._text(LINE_BREAK)
            return
        if tag == "hr":
            self.flush()
            self.items.append((BlockKind.BREAK, "* * *", self.locator))
            self.marks.append([])
            self.protect.append(NO_PROTECTION)
            return
        footnote = is_footnote(el)
        block = footnote or tag in BLOCK_TAGS
        if block:
            self.flush()
            outer = self._kinds[-1]
            if outer is not BlockKind.PARAGRAPH:
                kind = outer  # blocks nested in a heading, item, cell or note keep its kind
            else:
                kind = BlockKind.FOOTNOTE if footnote else _KIND_OF_TAG.get(tag, outer)
            self._kinds.append(kind)
        outer_keys, outer_code, outer_no = self._keys, self._code, self._no_translate
        outer_hidden = self._hidden
        mark = mark_of(el, tag)
        if mark is not None:
            self._keys = outer_keys | {mark}
        translate = el.get("translate")
        if translate is not None:  # inherited; "yes" or "" turns translation back on
            self._no_translate = translate.strip().lower() == "no"
        elif "notranslate" in (el.get("class") or "").split():
            self._no_translate = True
        if (el.get("aria-hidden") or "").strip().lower() == "true":
            self._hidden = True  # for the whole subtree: aria-hidden="false" does not undo it
        if tag in _IMAGES:
            self._image(el, tag)
        if tag in CODE_TAGS:
            self._code += 1
        if tag == "pre" and (translate or "").strip().lower() != "yes":
            self._keep_pre(el)
        elif tag == "pre":
            self._text(_clean(el.text_content()).replace("\n", LINE_BREAK))
        else:
            if el.text:
                self._text(_clean(el.text))
            for child in el:
                self.walk(child)
                if child.tail:
                    self._text(_clean(child.tail))
        self._keys, self._code, self._no_translate = outer_keys, outer_code, outer_no
        self._hidden = outer_hidden
        if block:
            self.flush()
            self._kinds.pop()


def parse_html(data: bytes) -> Any | None:
    """The document's root element, or None for an empty document. UTF-8 is assumed; bytes
    that are not valid UTF-8 go to lxml, which honours the document's declared charset."""
    source: str | bytes
    try:
        source = _XML_DECLARATION.sub("", data.decode("utf-8-sig"), count=1)
    except UnicodeDecodeError:
        source = data
    if not source.strip():
        return None
    try:
        return lxml.html.document_fromstring(source)
    except etree.ParserError:  # "Document is empty": only comments or whitespace
        return None


def collect_marked(
    root: Any, locator: str | None
) -> tuple[list[Item], list[list[InlineMark]], list[Protection]]:
    """The blocks under `root`, and each one's marks and protection."""
    collector = Collector(locator)
    collector.walk(root)
    collector.flush()
    return collector.items, collector.marks, collector.protect


def collect_blocks(root: Any, locator: str | None) -> list[Item]:
    return collect_marked(root, locator)[0]


class HtmlIngestor:
    format = "html"
    extensions = (".html", ".htm", ".xhtml")

    def ingest(self, path: Path) -> SourceDocument:
        data = path.read_bytes()
        root = parse_html(data)
        items, marks, protect = collect_marked(root, None) if root is not None else ([], [], [])
        blocks = make_blocks(str(path), items, marks, protect)
        _mark_kept(data, blocks)
        return SourceDocument(
            source_path=str(path),
            format=self.format,
            sha256=file_sha256(path),
            blocks=blocks,
        )


def _mark_kept(data: bytes, blocks: list[Block]) -> None:
    """Marks the blocks the same-file download can't write a translation into (CGL-270). A file
    whose source can't be followed has none marked: that download refuses it."""
    from coglossa.ingest.html_source import (  # it builds on this module
        HtmlSource,
        SourceError,
        can_write,
    )

    try:
        source = HtmlSource(data)
    except SourceError:
        return
    if [(b.kind, b.text) for b in blocks] != [(kind, text) for kind, text, _ in source.items]:
        return
    for block, place in zip(blocks, source.places, strict=True):
        held = can_write(place, block.provenance.marks) or block.provenance.keep is not None
        block.provenance.word_kept = not held
