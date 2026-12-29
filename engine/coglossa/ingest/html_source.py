"""An HTML file's source text and where each of its blocks is written in it (CGL-270), so the
same-file download (`coglossa.export.html_file`) can put a translation in place of a block's words
and leave every other character of the file as it was.

lxml keeps no source positions and would rewrite the quotes, entities and implied tags of a page
it saved, so the source is split into tokens here, and a marked copy of it, with a numbered
attribute on each start tag and a numbered marker in each text, goes through ingest's own parse and
walk (`coglossa.ingest.html`). Each block then knows the texts its words are in, and each alt text
its tag. The marked copy has to read as the same blocks as the file; if it doesn't, nothing is
written (`SourceError` here, or the download's own check against the run).

A block's place is the smallest run of tokens that holds all its words and in which every tag has
its other half. A translation can be written there only when the run holds nothing but the
block's words and inline markup whose loss or move does no harm (`_layout`); a block without such
a place keeps its original words.

CGL-281: a chapter of an EPUB book is read the same way, as XML: an XML reader ends a CDATA section,
a comment that starts "<!-->", an instruction or a DOCTYPE with declarations inside elsewhere than
ingest's HTML parser does, so a chapter with one is not followed. Nor is one whose declaration names
another encoding than UTF-8, which ingest doesn't read it in.

CGL-304: nor is a page or chapter with too many tags (`_MOST_TAGS`): following one takes far more
memory than its size. The page is read without, and the same-file download refuses it.

CGL-282: a link to another page of the site or a place in this one is written back like any other,
when the block's marks have it (`can_write`): a file read before they were recorded keeps those
blocks. Each link's address is the one ingest's parser reads."""

import re
import string
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from html import unescape
from itertools import count
from typing import Any, NamedTuple

import lxml.html
from lxml import etree

from coglossa.ingest.base import strip_nul
from coglossa.ingest.html import (
    BLOCK_TAGS,
    CODE_TAGS,
    LINE_BREAK,
    SKIP,
    Collector,
    Item,
    is_footnote,
    is_noteref,
    mark_of,
)
from coglossa.schema import BlockKind, InlineMark, MarkKind
from coglossa.segment.markup import MarkKey, is_page_link

_VOID = frozenset(
    {
        *("area", "base", "basefont", "bgsound", "br", "col", "embed", "frame", "hr", "img"),
        *("input", "keygen", "link", "meta", "param", "source", "track", "wbr"),
    }
)
# Elements whose content is text, not tags
_RAW = frozenset(["script", "style", "textarea", "title", "xmp", "iframe", "noembed", "noframes"])
# Inline elements that say how words look or what they are: one around part of a passage is
# dropped, as the same-file Word download drops a font that changes in the middle of a sentence
_WRAPPERS = frozenset(
    {
        *("span", "font", "small", "big", "abbr", "acronym", "cite", "dfn", "mark", "kbd"),
        *("var", "time", "data", "tt", "bdi", "nobr"),
    }
)
# In a tag, only these count as white space: a no-break space is part of a value
_S = r"[ \t\n\r\f]"
# What a <head> can hold: a parser ends it at anything else
_IN_HEAD = frozenset(
    {
        *("base", "basefont", "bgsound", "link", "meta", "noframes", "noscript", "script"),
        *("style", "template", "title"),
    }
)
_NAME = re.compile(r"[A-Za-z][^ \t\n\r\f/>]*")
_ATTRIBUTE = re.compile(
    r"""[ \t\n\r\f/]*([^ \t\n\r\f/>][^ \t\n\r\f/>=]*)"""
    rf"""(?:{_S}*={_S}*("[^"]*"|'[^']*'|[^ \t\n\r\f>"'][^ \t\n\r\f>]*))?"""
)
_OPEN_QUOTE = re.compile(rf"""{_S}*={_S}*["']""")
_TAG_END = re.compile(r"[ \t\n\r\f/]*>")
_COMMENT_END = re.compile("--(!?)>")
# Names are lowered as a parser does: str.lower() can change their length ("\u0130")
_LOWER = str.maketrans(string.ascii_uppercase, string.ascii_lowercase)
# White space as ingest sees it, as it is or as a character reference
_SPACE = r"(?:\s|&nbsp;|&#160;|&#[xX][aA]0;)"
_SPACES = re.compile(f"{_SPACE}*")
_LAST_SPACE = re.compile(f"{_SPACE}\\Z")
_PRIVATE = range(0xE001, 0xF8FF)
_UTF8 = re.compile(r"\s*utf-?8\s*", re.IGNORECASE)
_CHARSET = re.compile(r"""charset\s*=\s*["']?([^\s;"']+)""", re.IGNORECASE)
_XML_ENCODING = re.compile(r"""\ufeff?\s*<\?xml\s[^>]*?\sencoding\s*=\s*["']([^"'>]*)""")
_XML_DIFFERS = "it holds text that an XML reader reads differently"
# More tags than any real chapter or nearly any page has, counted as each "<", one in a script too.
# Each takes a kilobyte or more to follow: a book of a few kilobytes can unpack to millions of them
# (CGL-281), and a page of a few megabytes can hold as many (CGL-304)
_MOST_TAGS = 250_000
_FORMATS = 64  # more formats around one text than this are tags that were never closed
_DEEP = 64  # and so are more inline elements inside each other than this


class SourceError(ValueError):
    """The file's source can't be followed, so nothing can be written back into it."""


@dataclass
class Token:
    """A piece of the source: text; a start or end tag; or a comment, doctype or the like."""

    kind: str  # "text", "start", "end" or "other"
    start: int
    end: int
    name: str = ""  # a tag's, in lower case
    attrs: dict[str, tuple[int, int] | None] = field(default_factory=dict)  # where its values are
    pair: int | None = None  # a tag's other half; a void or self-closed element's is itself
    parent: int | None = None  # the start tag it is inside
    block: int | None = None  # a start tag's nearest block element: itself, or one it is inside
    blank: bool = False  # text that is only white space
    closed: bool = False  # a tag that ends in "/>"


class _Counts(NamedTuple):
    bars: int  # tags that no run of a block's words can have in it
    texts: int  # texts with words
    breaks: int  # <br>


@dataclass(frozen=True)
class Element:
    """An inline element around some of a block's words: which ones, counted in characters
    that are not white space, and what it is."""

    start: int  # its start tag
    end: int  # its end tag
    a: int
    b: int
    key: MarkKey | None = None  # formatting a passage records
    literal: bool = False  # code, or marked not to translate
    inner: frozenset[MarkKey] = frozenset()  # the formatting a literal's own tags give


@dataclass(frozen=True)
class Layout:
    """What the tokens a block's words are in hold, each thing with the count of the block's
    characters (but for white space) before it."""

    first: int
    last: int
    elements: list[Element]  # in the order they open
    things: list[tuple[int, int, int]]  # (characters before, first token, last token)
    breaks: list[tuple[int, int]]  # (characters before, a <br>)
    around: frozenset[MarkKey]  # the formatting of the elements all of it is inside
    page_links: frozenset[MarkKey] = frozenset()  # those its elements are (CGL-282)
    linked: bool = False  # inside a link


@dataclass(frozen=True)
class Place:
    """Where a block is: an alt text's tag, or the texts its words are in."""

    tag: int | None = None
    layout: Layout | None = None
    settings: frozenset[int] = frozenset()  # the tags around it that say a language or direction
    writable: bool = True  # False: a translation can't be written there safely


def can_write(place: Place, marks: Iterable[InlineMark]) -> bool:
    """Whether a translation can be written over a block with these `marks`: not when it would
    lose a link to a place on the site (CGL-282), which a file read before those were recorded, or
    one too long to record, has no mark for."""
    links = place.layout.page_links if place.layout is not None else frozenset()
    return place.writable and links <= {(m.kind, m.href) for m in marks}


class HtmlSource:
    """`data` split into tokens, with the blocks ingest reads from it and the place of each.
    `xml`: it is read as XML too, as a book's chapter is (CGL-281)."""

    def __init__(self, data: bytes, *, xml: bool = False) -> None:
        self.xml = xml
        self.text, self.encoding = _decode(data)
        if self.text.count("<") > _MOST_TAGS:  # before the source is split into tokens
            raise SourceError(f"it has more than {_MOST_TAGS:,} tags")
        self.tokens = _tokens(self.text, xml)
        declared = _XML_ENCODING.match(self.text) if xml else None
        if data.isascii():
            if not self._says_utf8(declared[1] if declared else None):
                # any encoding could be meant, so other letters are written as character references
                self.encoding = "ascii"
        elif declared and _UTF8.fullmatch(declared[1]) is None:
            raise SourceError("the file is not written in the encoding it declares")
        self.links: dict[int, MarkKey | None] = {}  # what the parser reads each <a> as
        self.addresses: frozenset[MarkKey | None] = frozenset()  # each of them once
        self.formats: dict[int, frozenset[MarkKey] | None] = {}
        self.page_links: dict[int, frozenset[MarkKey] | None] = {}
        self.skipped, self.counts = self._count()
        self.items: list[Item] = []
        self.places: list[Place] = []
        self._read()

    def value(self, token: Token, name: str) -> str | None:
        """A tag's attribute as it is written, without its quotes."""
        if name not in token.attrs:
            return None
        where = token.attrs[name]
        value = "" if where is None else self.text[slice(*where)]
        return value[1:-1] if value[:1] in ("'", '"') else value

    def key(self, n: int) -> MarkKey | None:
        """The formatting a start tag gives, with a link's address as the parser reads it: it takes
        `?a=1&region=2` as written, and `unescape` finds a character in it."""
        if n in self.links:
            return self.links[n]
        return mark_of(_Attributes(self, self.tokens[n]), self.tokens[n].name)

    def _read_formats(self) -> None:
        """The formatting that each start tag and those it is inside give, and apart from it the
        links to a place on the site (CGL-282), with one that no passage records as a link to None;
        None for too many."""
        for n, token in enumerate(self.tokens):
            if token.kind != "start":
                continue
            key = self.key(n)
            if key is None and token.name == "a" and "href" in token.attrs:
                key = MarkKind.LINK, None
            linked = key is not None and is_page_link(key)
            for held, own in ((self.formats, not linked), (self.page_links, linked)):
                keys = frozenset() if token.parent is None else held[token.parent]
                if own and keys is not None and key is not None and key not in keys:
                    keys = keys | {key} if len(keys) < _FORMATS else None
                held[n] = keys

    def _count(self) -> tuple[list[bool], list[_Counts]]:
        """Which tokens are inside an element that ingest skips, and how many of what
        `_Reader` looks for are before each token and after the last, but for those."""
        skipped: list[bool] = []
        counts = [_Counts(0, 0, 0)]
        stop = -1  # the end of the skipped element being read
        for n, token in enumerate(self.tokens):
            skipped.append(n <= stop)
            bars, texts, breaks = counts[-1]
            if n > stop:
                if token.kind in ("start", "end"):
                    whole = token.pair is not None
                    bars += not whole or token.name in BLOCK_TAGS or token.name == "hr"
                    if token.kind == "start" and whole and _is_skipped(self, token):
                        stop = self._skipped_to(n)
                elif token.kind == "text" and not token.blank:
                    texts += bool(_solid(unescape(self.source(n, n))))
                breaks += token.name == "br"
            counts.append(_Counts(bars, texts, breaks))
        return skipped, counts

    def _skipped_to(self, n: int) -> int:
        """The last token inside the skipped element that starts at `n`: its end tag, or for a
        <head> that holds more than one can, the token before that."""
        end = self.tokens[n].pair
        assert end is not None
        if self.tokens[n].name != "head":
            return end
        at = n + 1
        while at < end:
            token = self.tokens[at]
            if token.kind == "text" and not token.blank:
                return at - 1
            if token.kind == "start":
                if token.name not in _IN_HEAD:
                    return at - 1
                at = max(at, token.pair or at)
            at += 1
        return end

    def _says_utf8(self, declared: str | None) -> bool:
        """Whether the first <meta> that names an encoding names UTF-8. XML is in UTF-8 unless
        that or its declaration (`declared`) names another."""
        if declared is not None and _UTF8.fullmatch(declared) is None:
            return False
        for token in self.tokens:
            if token.kind == "start" and token.name == "meta":
                said = self.value(token, "charset")
                if said is None and (m := _CHARSET.search(self.value(token, "content") or "")):
                    said = m[1]
                if said is not None:
                    return _UTF8.fullmatch(said) is not None
        return self.xml

    @property
    def ends_raw(self) -> bool:
        """Whether the file ends in an element whose content is text, where a tag would be too."""
        return any(t.kind == "start" and t.name in _RAW and t.pair is None for t in self.tokens)

    def source(self, first: int, last: int) -> str:
        return self.text[self.tokens[first].start : self.tokens[last].end]

    def edges(self, layout: Layout) -> tuple[int, int]:
        """Where a block's words start and end in the source, without the space around them."""
        first, last = self.tokens[layout.first], self.tokens[layout.last]
        start, end = first.start, last.end
        if first.kind == "text":
            start = _SPACES.match(self.text, start, first.end).end()  # type: ignore[union-attr]
        if last.kind == "text":
            while space := _LAST_SPACE.search(self.text, max(last.start, end - 6), end):
                end = space.start()
        return start, end

    def _read(self) -> None:
        low, high = _unused(self.text)
        held = set(re.findall(r"data-place([0-9]+)", self.text, re.IGNORECASE))
        attribute = f"data-place{next(n for n in count() if str(n) not in held)}"
        marked: list[str] = []
        for n, token in enumerate(self.tokens):
            piece = self.text[token.start : token.end]
            if token.kind == "start":
                at = 1 + len(token.name)
                piece = f'{piece[:at]} {attribute}="{n}"{piece[at:]}'
            elif token.kind == "text" and not token.blank:
                at = len(piece) - len(piece.lstrip())
                piece = f"{piece[:at]}{low}{n}{high}{piece[at:]}"
            elif piece.lower().startswith("<?xml"):
                piece = ""  # lxml refuses one in a string
            marked.append(piece)
        source = "".join(marked)
        if not source.strip():
            return
        try:
            root = lxml.html.document_fromstring(source)
        except etree.ParserError:  # only comments or white space
            return
        for el in root.iter("a"):
            if (n := el.get(attribute)) is not None:
                self.links[int(n)] = mark_of(el, "a")
        self.addresses = frozenset(self.links.values())
        self._read_formats()
        walk = _Places(self, attribute, re.compile(f"{low}(\\d+){high}"))
        walk.walk(root)
        walk.flush()
        self.items = walk.items
        for n, (kind, _, _) in enumerate(walk.items):
            settings = walk.settings.get(n, frozenset())
            words = walk.words.get(n)
            if n in walk.tags:
                tag = walk.tags[n]
                self.places.append(Place(tag=tag, settings=settings, writable=tag is not None))
            elif kind is BlockKind.BREAK or words is None:  # a rule, or a <pre> left as written
                self.places.append(Place())
            else:
                layout = _layout(self, words, walk.shared[n])
                self.places.append(Place(None, layout, settings, layout is not None))
        self._part()

    def _part(self) -> None:
        """Leaves a block no place in tokens that are another's too, where the source and the
        parser disagree about what is inside what."""
        end, holder = -1, -1
        runs = [(p.layout.first, p.layout.last, n) for n, p in enumerate(self.places) if p.layout]
        for first, last, n in sorted(runs):
            if first <= end:
                self.places[n] = self.places[holder] = Place(writable=False)
            if last > end:
                end, holder = last, n


def _decode(data: bytes) -> tuple[str, str]:
    """The file's text and the encoding that gives the same bytes back, read as `parse_html`
    reads it: UTF-8, else what the file declares."""
    encoding = "utf-8"
    try:
        text = data.decode(encoding)
    except UnicodeDecodeError:
        try:
            root = lxml.html.document_fromstring(data)
            encoding = root.getroottree().docinfo.encoding or "iso-8859-1"
            text = data.decode(encoding)
            same = text.encode(encoding) == data
        except (etree.ParserError, LookupError, UnicodeError) as e:
            raise SourceError("the encoding of the file can't be told") from e
        if not same:
            raise SourceError("the file is not written in the encoding it declares") from None
    return text, encoding


def _unused(text: str) -> tuple[str, str]:
    """Two private-use characters the file doesn't hold, as they are or as references."""
    held = set(text) | set(unescape(text))
    free = (c for c in map(chr, _PRIVATE) if c not in held)
    low, high = next(free, None), next(free, None)
    if low is None or high is None:
        raise SourceError("the file uses every private-use character")
    return low, high


def _tokens(text: str, xml: bool) -> list[Token]:
    out: list[Token] = []
    at = begin = 1 if text.startswith("\ufeff") else 0

    def words(end: int) -> None:
        if begin < end:
            blank = _SPACES.fullmatch(text, begin, end) is not None
            out.append(Token("text", begin, end, blank=blank))

    while (at := text.find("<", at)) >= 0:
        token = _tag(text, at, xml)
        if token is None:  # a "<" in the text
            at += 1
            continue
        words(at)
        out.append(token)
        at = begin = token.end
        if token.kind == "start" and token.name in _RAW and not token.closed:
            close = re.compile(rf"</{re.escape(token.name)}(?=[\s/>])", re.IGNORECASE)
            end = close.search(text, at)
            stop = end.start() if end else len(text)
            if at < stop:
                out.append(Token("other", at, stop))
            at = begin = stop
    words(len(text))
    _pair(out)
    return out


def _tag(text: str, at: int, xml: bool) -> Token | None:
    """The tag, comment or the like that starts at the "<" at `at`, or None if it starts none."""
    if text.startswith("<!--", at):
        # as a browser reads them, "<!-->" and "<!--->" are whole comments, and "--!>" ends one
        end = _COMMENT_END.search(text, at + 2)
        if end is not None and end[1] and end.start() < at + 4:  # "<!--!>" doesn't
            end = _COMMENT_END.search(text, at + 4)
        if end is None:
            raise SourceError("a comment is not closed")
        if xml and text.find("-->", at + 4) != end.end() - 3:
            raise SourceError(_XML_DIFFERS)
        return Token("other", at, end.end())
    closing = text.startswith("</", at)
    name = _NAME.match(text, at + 1 + closing)
    if name is None:
        if closing or text.startswith(("<!", "<?"), at):
            end_at = text.find(">", at)
            if end_at < 0:
                raise SourceError("a comment is not closed")
            if xml and _ends_elsewhere(text[at : end_at + 1]):
                raise SourceError(_XML_DIFFERS)
            return Token("other", at, end_at + 1)
        return None
    token = Token("end" if closing else "start", at, at, name[0].translate(_LOWER))
    at = name.end()
    while (end := _TAG_END.match(text, at)) is None:
        attribute = _ATTRIBUTE.match(text, at)
        if attribute is None:
            raise SourceError("a tag is not closed")
        at = attribute.end()
        if attribute[2] is None and _OPEN_QUOTE.match(text, at):
            raise SourceError("a quote is not closed")
        # the first of two attributes with one name counts
        token.attrs.setdefault(
            attribute[1].translate(_LOWER), attribute.span(2) if attribute[2] else None
        )
    token.end = end.end()
    # the slash of <a href=x/> is part of its address
    token.closed = text.endswith("/>", end.start(), token.end)
    return token


def _ends_elsewhere(piece: str) -> bool:
    """Whether what starts as `piece`, up to its first ">", can end after it in XML."""
    if piece.startswith("<?"):
        return not piece.endswith("?>")
    return piece.startswith("<![CDATA[") or piece[:9].upper() == "<!DOCTYPE" and "[" in piece


def _pair(tokens: list[Token]) -> None:
    """Gives each tag its other half and each token the element it is in. An element whose end
    tag is missing or comes after its parent's has no pair."""
    inside: list[int] = []
    held: dict[str, int] = {}  # how many open elements have each name
    for n, token in enumerate(tokens):
        if token.kind == "end" and held.get(token.name):
            while True:
                opened = inside.pop()
                name = tokens[opened].name
                held[name] -= 1
                if name == token.name:
                    break
            token.pair, tokens[opened].pair = opened, n
        token.parent = inside[-1] if inside else None
        if token.kind != "start":
            continue
        if token.name in BLOCK_TAGS:
            token.block = n
        elif token.parent is not None:
            token.block = tokens[token.parent].block
        if token.name in _VOID or token.closed:
            token.pair = n
        else:
            inside.append(n)
            held[token.name] = held.get(token.name, 0) + 1


_Words = tuple[int | None, int]


def _solid(text: str) -> str:
    """`text` without white space, and what ingest leaves out."""
    return "".join(strip_nul(text).replace(LINE_BREAK, "").split())


class _Places(Collector):
    """Ingest's walk over the marked copy: the same blocks, and where each is in the source."""

    def __init__(self, source: HtmlSource, attribute: str, marker: re.Pattern[str]) -> None:
        super().__init__(None)
        self.source, self.attribute, self.marker = source, attribute, marker
        # each item's words: (text token, how many characters that are not white space); the
        # token is None for words the source doesn't have where the walk found them
        self.words: dict[int, list[_Words]] = {}
        # each alt text's tag; None for one that the source doesn't have as a tag
        self.tags: dict[int, int | None] = {}
        self.settings: dict[int, frozenset[int]] = {}
        self.shared: dict[int, frozenset[MarkKey]] = {}  # the formatting all of an item has
        self._words: list[_Words] = []
        self._shared: list[frozenset[MarkKey]] = []
        self._images: list[tuple[int | None, frozenset[int]]] = []
        self._around: list[int] = []  # the tags with a language or a direction being read
        self._said: set[int] = set()  # those around the words of the block being read

    def _text(self, text: str) -> None:
        pieces = self.marker.split(text)
        if len(pieces) > 1 or _solid(text):
            self._shared.append(self._keys)
        if solid := _solid(pieces[0]):
            self._words.append((None, len(solid)))
        for n, piece in zip(pieces[1::2], pieces[2::2], strict=True):
            solid = _solid(piece)
            # what the parser reads as text the tokens may not, and the reverse
            same = solid == _solid(unescape(self.source.source(int(n), int(n))))
            self._words.append((int(n) if same else None, len(solid)))
        self._said.update(self._around)
        super()._text(pieces[0] + "".join(pieces[2::2]))

    def _image(self, el: Any, tag: str) -> None:
        before = len(self._alt)
        super()._image(el, tag)
        if len(self._alt) > before:
            n = el.get(self.attribute)
            self._images.append((None if n is None else int(n), frozenset(self._around)))

    def _keep_pre(self, el: Any) -> None:
        before = len(self.items)
        super()._keep_pre(el)
        for n in range(before, len(self.items)):
            kind, text, locator = self.items[n]
            self.items[n] = (kind, self.marker.sub("", text), locator)

    def _flush_text(self) -> None:
        n = len(self.items)
        super()._flush_text()
        if len(self.items) > n:
            self.words[n], self.settings[n] = self._words, frozenset(self._said)
            self.shared[n] = frozenset.intersection(*self._shared)
        self._words, self._said, self._shared = [], set(), []

    def flush(self) -> None:
        super().flush()
        for n, (tag, around) in enumerate(self._images, len(self.items) - len(self._images)):
            self.tags[n], self.settings[n] = tag, around
        self._images = []

    def walk(self, el: Any) -> None:
        says = isinstance(el.tag, str) and any(el.get(a) for a in ("lang", "xml:lang", "dir"))
        n = el.get(self.attribute) if says else None
        if n is None:
            super().walk(el)
            return
        self._around.append(int(n))
        super().walk(el)
        self._around.pop()


class _Unsafe(Exception):
    """A translation can't be written where the block is."""


class _Attributes:
    """A start tag's attributes, as ingest's questions ask an element for them."""

    def __init__(self, source: HtmlSource, token: Token) -> None:
        self.source, self.token = source, token

    def get(self, name: str) -> str | None:
        value = self.source.value(self.token, name)
        return None if value is None else unescape(value)

    @property
    def literal(self) -> bool:
        said = self.get("translate")
        if self.token.name in CODE_TAGS:
            return True
        if said is not None:
            return said.strip().lower() == "no"
        return "notranslate" in (self.get("class") or "").split()


def _is_skipped(source: HtmlSource, token: Token) -> bool:
    return token.name in SKIP or is_noteref(_Attributes(source, token))


def _layout(source: HtmlSource, words: list[_Words], shared: frozenset[MarkKey]) -> Layout | None:
    try:
        return _Reader(source, words).layout(shared)
    except _Unsafe:
        return None


class _Reader:
    """Finds what the tokens that hold a block's words also hold, or that a translation can't
    be written there (`_Unsafe`)."""

    def __init__(self, source: HtmlSource, words: list[_Words]) -> None:
        self.source, self.tokens = source, source.tokens
        self.words = {n: count for n, count in words if n is not None}
        if len(self.words) < len(words):
            raise _Unsafe
        worded = [n for n, count in words if n is not None and count]
        self.first, self.last = worded[0], worded[-1]
        self.texts = len(worded)
        self.count = 0  # the characters read so far
        self.depth = 0  # how many elements the token being read is inside
        self.elements: list[Element] = []
        self.things: list[tuple[int, int, int]] = []
        self.breaks: list[tuple[int, int]] = []

    def layout(self, shared: frozenset[MarkKey]) -> Layout:
        """`shared`: the formatting that ingest found on all the words. A tag around them may have
        ended before them, as a link does when another starts in it."""
        self._pair_up()
        around = self._around(shared)
        self._read(self.first, self.last)
        if self.count != sum(self.words.values()):
            raise _Unsafe  # some are in an element that would be copied, and said twice
        self.elements.sort(key=lambda e: e.start)
        page_links, open_links = self._page_links()
        whole = frozenset(k for k in shared if is_page_link(k))
        if page_links and (open_links is None or open_links - whole):
            raise _Unsafe  # one link inside another, as `_around` says
        # with none of its own, the block is in a link that starts and ends elsewhere
        around |= whole & open_links if page_links and open_links is not None else whole
        linked = open_links != frozenset() or any(k[0] is MarkKind.LINK for k in around)
        # a line break before or after all the words is no part of the block's text
        edge = (0, self.count)
        self.things += [(at, n, n) for at, n in self.breaks if at in edge]
        self.breaks = [b for b in self.breaks if b[0] not in edge]
        return Layout(
            self.first,
            self.last,
            self.elements,
            self.things,
            self.breaks,
            around,
            page_links,
            linked,
        )

    def _page_links(self) -> tuple[frozenset[MarkKey], frozenset[MarkKey] | None]:
        """The links to a place on the site that the run holds, and those it is inside, as
        `HtmlSource.page_links` has them."""
        own = {k for e in self.elements for k in (e.key, *e.inner) if k is not None}
        parent = self.tokens[self.first].parent
        around = frozenset() if parent is None else self.source.page_links[parent]
        return frozenset(k for k in own if is_page_link(k)), around

    def _pair_up(self) -> None:
        """Widens the run until every tag in it has its other half there. What is added holds no
        words, so no token is read for more than the two blocks beside it."""
        if self.source.skipped[self.first] or self.source.skipped[self.last]:
            raise _Unsafe  # the parser read words that ingest skips
        if self._counted(self.first, self.last) != (0, self.texts):
            raise _Unsafe  # another block's words
        todo = [(self.first, self.last)]
        while todo:
            for n in self._over(*todo.pop()):
                pair = self.tokens[n].pair
                if pair is None:
                    continue
                if pair < self.first:
                    added = (pair, self.first - 1)
                    self.first = pair
                elif pair > self.last:
                    added = (self.last + 1, pair)
                    self.last = pair
                else:
                    continue
                if self._counted(*added) != (0, 0):
                    raise _Unsafe
                todo.append(added)

    def _counted(self, first: int, last: int) -> tuple[int, int]:
        """How many tags that can't be there and how many texts with words a run holds."""
        before, after = self.source.counts[first], self.source.counts[last + 1]
        return after.bars - before.bars, after.texts - before.texts

    def _over(self, first: int, last: int) -> Iterator[int]:
        """The tokens from `first` to `last`, but for those inside an element ingest skips."""
        n = first
        while n <= last:
            yield n
            n += 1
            while n <= last and self.source.skipped[n]:
                n += 1

    def _around(self, shared: frozenset[MarkKey]) -> frozenset[MarkKey]:
        """Which of `shared` are the formatting of elements the whole run is inside, block
        elements between them or not: a link can be around a heading and a paragraph."""
        parent = self.tokens[self.first].parent
        if parent is None:
            return frozenset()
        block = self.tokens[parent].block
        if block is not None and self.tokens[block].name == "pre":  # its spacing would be lost
            raise _Unsafe
        keys = self.source.formats[parent]
        # a link that the parser ended elsewhere: one written here could be inside it
        if keys is None or any(k[0] is MarkKind.LINK for k in keys - shared):
            raise _Unsafe
        return shared & keys

    def _read(self, first: int, last: int, inner: set[MarkKey] | None = None) -> None:
        """Reads the run, or, with `inner`, what is inside a literal."""
        n = first
        while n <= last:
            token = self.tokens[n]
            if token.kind == "text":
                if n not in self.words and not token.blank:
                    raise _Unsafe  # another block's words
                self.count += self.words.get(n, 0)
            elif token.name == "br":
                self.breaks.append((self.count, n))
            elif token.kind == "other" or token.pair == n or self._wordless(n, token):
                if inner is not None:
                    raise _Unsafe  # a thing inside code has no place of its own
                end = n if token.pair is None else token.pair
                self.things.append((self.count, n, end))
                n = end
            elif token.kind == "start":
                self._element(n, token, inner)
                assert token.pair is not None
                n = token.pair
            n += 1

    def _wordless(self, n: int, token: Token) -> bool:
        """Whether nothing in an element was read as a word or a line break."""
        if token.kind != "start" or token.pair is None:
            return False
        before, after = self.source.counts[n + 1], self.source.counts[token.pair]
        return before[1:] == after[1:]

    def _element(self, n: int, token: Token, inner: set[MarkKey] | None) -> None:
        attributes = _Attributes(self.source, token)
        key = self.source.key(n)
        literal = attributes.literal
        linked = token.name == "a" and attributes.get("href") is not None
        known = key is not None or token.name in _WRAPPERS or token.name == "a" and not linked
        if is_footnote(attributes) or not (known or literal) or linked and key is None:
            raise _Unsafe
        assert token.pair is not None
        begin, breaks = self.count, len(self.breaks)
        self.depth += 1
        if self.depth > _DEEP:
            raise _Unsafe
        if inner is not None:
            if key is not None:
                inner.add(key)
            self._read(n + 1, token.pair - 1, inner)
            self.depth -= 1
            return
        held = set() if key is None else {key}
        self._read(n + 1, token.pair - 1, held if literal else None)
        self.depth -= 1
        if literal and any(at in (begin, self.count) for at, _ in self.breaks[breaks:]):
            raise _Unsafe  # a line break before or after the code would move with it
        self.elements.append(
            Element(n, token.pair, begin, self.count, key, literal, frozenset(held))
        )
