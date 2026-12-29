"""The same-file web page download (CGL-270): the translation written back into a copy of the
original .html, .htm or .xhtml file. The web page made new from the report is
`coglossa.export.html`.

The file's source text is edited, never saved again from a parsed page: each block's words give way
to its translation (`coglossa.ingest.html_source` says where they are), an alt text (CGL-197) is
replaced inside its tag, and the page's language and direction are set for the translation. Every
other character stays as it was.

In a block, bold, italic, underlined, superscript and subscript words and links, to another page of
the site or a place in this one too (CGL-282), come back on the translated words where the passage
kept them, with their original tags. Formatting around the whole block is not touched. A plain
wrapper such as a <span> stays around the whole passages it held, and goes when it held part of one.
Code and text marked not to translate go back as they were when the translation holds them exactly
as often as the original; otherwise their words are written as plain text (a missing one is flagged
by the literals check). An image, a note's mark, a comment and the like come after the translation
of the passage they stood in or after, as in the same-file Word download (CGL-267), and what stood
before the first word stays there. An element that goes but has a name a link can point to leaves an
empty one behind.

A block that can't be written back safely (`word_kept`), or with a passage that has no
translation, keeps its original words, and so does every block that shares a passage with one
(`kept_blocks`); the run's notices name them. The page's title, descriptions for search engines,
form hints and scripts are not translated: ingest does not read them."""

import re
from bisect import bisect_left, bisect_right
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from html import escape
from itertools import groupby

from coglossa.export.kept import kept_blocks
from coglossa.export.office import (
    ExportError,
    a_file,
    alt_translation,
    blocks_in_order,
    check_unchanged,
    mismatch,
    translations,
)
from coglossa.export.rows import is_rtl, source_name
from coglossa.ingest.html import HTML_FORMATS, Item
from coglossa.ingest.html_source import Element, HtmlSource, Layout, Place, SourceError, can_write
from coglossa.schema import Block, BlockKind, InlineMark, MarkKind, Report, kept_formatting
from coglossa.segment.markup import MarkKey, char_keys, is_page_link
from coglossa.segment.sentences import sentence_gap
from coglossa.text import clean_text

APP = "HTML"
_TAGS = {
    MarkKind.BOLD: "b",
    MarkKind.ITALIC: "i",
    MarkKind.UNDERLINE: "u",
    MarkKind.SUPERSCRIPT: "sup",
    MarkKind.SUBSCRIPT: "sub",
}
_SPACES = re.compile(r"\s*")
_REPEATED = 1_000_000  # characters of tags written again, over those of the file itself
_ID = re.compile(r"[iI][dD]\s*=\s*\Z")
_WORD = re.compile(r"[A-Za-z0-9_]")


def translated_html(report: Report, original: bytes) -> bytes:
    check_unchanged(report, original, HTML_FORMATS, APP)
    blocks = blocks_in_order(report)
    try:
        source = HtmlSource(original)
        placed = match_places(source.items, source.places, blocks)
        if placed is None or len(placed) < len(blocks):
            raise mismatch(report, APP)
        page = Translation(report, placed, len(source.text)).page(source, placed)
    except SourceError as e:
        name = source_name(report).name
        raise ExportError(f"{name} could not be written back as {a_file(APP)}: {e}") from e
    return original if page is None else page


Placed = list[tuple[Block, Place]]


def match_places(items: list[Item], places: list[Place], blocks: list[Block]) -> Placed | None:
    """The first of `blocks` with the places of a page's `items`, or None when the page reads as
    others. One translated before alt text was read (CGL-197) keeps it."""
    for skipped in (None, BlockKind.ALT_TEXT):
        held = [(i, p) for i, p in zip(items, places, strict=True) if i[0] is not skipped]
        found = blocks[: len(held)]
        if [(b.kind, b.text) for b in found] == [(kind, text) for (kind, text, _), _ in held]:
            return [(b, p) for b, (_, p) in zip(found, held, strict=True)]
    return None


class Translation:
    """A run's passages, for the page or, in a book (CGL-281), the pages they are written into."""

    def __init__(self, report: Report, placed: Placed, length: int) -> None:
        """`placed`: all of the run's blocks; `length`: the characters of all its pages."""
        # also what is found now: a file read before blocks were marked has no `word_kept`, and
        # one read before links to a place on the site were (CGL-282) has no mark for them
        unsafe = {
            b.id
            for b, p in placed
            if b.provenance.keep is None and not can_write(p, b.provenance.marks)
        }
        self.kept = kept_blocks(report.blocks, report.segments, report.spans, unsafe)
        self.texts, self.passages = translations(report, self.kept), _passages(report)
        self.lang = report.profile.target_lang
        self.room = length + _REPEATED

    def page(self, source: HtmlSource, placed: Placed) -> bytes | None:
        """The page with the translation of its blocks, or None when none is written."""
        writer = _Writer(source, self)
        # the tags first: one inside a block's words is written with them
        for block, place in placed:
            alt = alt_translation(self.texts.get(block.id))
            if place.tag is not None and alt is not None:
                writer.alt(place, alt)
                writer.settings(place)
        writable = [
            (block, place)
            for block, place in placed
            if block.id not in self.kept
            and block.provenance.keep is None
            and place.layout is not None
        ]
        for _, place in writable:
            writer.settings(place)
        for block, place in writable:
            assert place.layout is not None
            writer.block(place.layout, block, self.passages.get(block.id, []))
        return writer.save() if writer.written else None


@dataclass(frozen=True)
class _Passage:
    """A passage's translation, and which characters of its block it was made from."""

    text: str
    marks: list[InlineMark]
    start: int
    end: int


def _passages(report: Report) -> dict[str, list[_Passage]]:
    """Each block's passages with text, by the block they start in, as `translated_blocks`."""
    sources = {b.id: b.text for b in report.blocks}
    segments = {s.id: s for s in report.segments}
    out: dict[str, list[_Passage]] = defaultdict(list)
    for span in report.spans:
        if not span.text.strip():
            continue
        first, last = segments[span.start], segments[span.end]
        same = last.block_id == first.block_id
        end = last.end if same else len(sources[first.block_id])
        formatting = kept_formatting(span)
        marks = formatting.marks if formatting is not None else []
        out[first.block_id].append(_Passage(span.text, marks, first.start, end))
    return out


class _Writer:
    """Collects the changes to a page's source, and makes them."""

    def __init__(self, source: HtmlSource, said: Translation) -> None:
        self.source, self.said, self.lang = source, said, said.lang
        self.rtl = is_rtl(self.lang)
        self.values: dict[int, dict[str, str]] = {}  # new attribute values, by start tag
        self.pieces: list[tuple[int, int, str]] = []  # (start, end, what goes there)
        self.written = False

    def alt(self, place: Place, text: str) -> None:
        assert place.tag is not None
        self.values.setdefault(place.tag, {})["alt"] = text

    def settings(self, place: Place) -> None:
        """Sets the language and direction that the tags around a translation give it."""
        self.written = True
        for n in place.settings:
            self._set(n)

    def _set(self, n: int, *, page: bool = False) -> None:
        token = self.source.tokens[n]
        values = self.values.setdefault(n, {})
        values |= {name: self.lang for name in ("lang", "xml:lang") if name in token.attrs}
        said = (self.source.value(token, "dir") or "").strip().lower()
        if page:
            values |= dict.fromkeys(["lang", *["xml:lang"] * self.source.xml], self.lang)
        if said in ("ltr", "rtl") or page and self.rtl:
            values["dir"] = "rtl" if self.rtl else "ltr"

    def repeat(self, *tags: str) -> None:
        """Counts what is written again: one long tag around many sentences is written for each,
        and a line break for each that the translation has over the original's."""
        self.said.room -= sum(map(len, tags))
        if self.said.room < 0:
            raise SourceError(
                "its tags are too long to be written as often as the translation needs"
            )

    def tag(self, n: int, *, again: bool = False) -> str:
        """A start tag as it is written now: its new values in the quotes they had. One written
        `again` goes without the id that only one element can have."""
        token, text = self.source.tokens[n], self.source.text
        values = self.values.get(n, {})
        at = token.start + 1 + len(token.name)
        out = [text[token.start : at]]
        out += [f' {name}="{escape(v)}"' for name, v in values.items() if not token.attrs.get(name)]
        for name, where in token.attrs.items():  # in the order they are written
            if where is None:
                continue
            start, end = where
            if name in values:
                quote = "'" if text[start] == "'" else '"'
                out += [text[at:start], quote, escape(values[name]), quote]
                at = end
            elif name == "id" and again:
                name_at = _ID.search(text, at, start)
                assert name_at is not None
                out.append(text[at : name_at.start()].rstrip())
                at = end
        return "".join([*out, text[at : token.end]])

    def copy(self, first: int, last: int) -> str:
        """Tokens as they are, but for the new values of their tags."""
        tokens = self.source.tokens[first : last + 1]
        return "".join(
            self.tag(n) if n in self.values else self.source.text[t.start : t.end]
            for n, t in enumerate(tokens, first)
        )

    def block(self, layout: Layout, block: Block, passages: list[_Passage]) -> None:
        text = _Text(self, layout, block, passages).write()
        self.pieces.append((*self.source.edges(layout), text))

    def save(self) -> bytes:
        text, tokens = self.source.text, self.source.tokens
        tail = self._page()
        inside = sorted((a, b) for a, b, _ in self.pieces)
        starts = [a for a, _ in inside]
        for n in self.values:
            at = tokens[n].start
            found = bisect_right(starts, at) - 1
            if found < 0 or inside[found][1] <= at:  # else written with the block's words
                self.pieces.append((at, tokens[n].end, self.tag(n)))
        out, at = [], 0
        for start, end, piece in sorted(self.pieces):
            out += [text[at:start], piece]
            at = end
        out += [text[at:], tail]
        # what the file's encoding can't hold is written as a character reference
        return "".join(out).encode(self.source.encoding, "xmlcharrefreplace")

    def _page(self) -> str:
        """Sets the page's own language and direction; what to add at its end, if anything."""
        tokens = self.source.tokens
        page = next(
            (n for n, t in enumerate(tokens) if t.kind == "start" and t.name == "html"), None
        )
        if page is not None:
            self._set(page, page=True)
        if page is not None or self.source.xml:  # a chapter's <html> would need its namespace
            return ""
        text = self.source.text
        first = next(
            t
            for t in tokens
            if t.kind == "start" or t.kind == "text" and text[t.start : t.end].strip(" \t\n\r\f")
        )
        direction = ' dir="rtl"' if self.rtl else ""
        tag = f'<html lang="{escape(self.lang)}"{direction}>'
        self.pieces.append((first.start, first.start, tag))
        ended = any(t.kind == "end" and t.name == "html" for t in tokens)
        return "" if ended or self.source.ends_raw else "</html>"


def _touching(elements: list[Element], spans: list[tuple[int, int]]) -> list[list[Element]]:
    """The elements that share words with each span, both in the order they start."""
    out = []
    near: list[Element] = []
    n = 0
    for a, b in spans:
        while n < len(elements) and elements[n].a < b:
            near.append(elements[n])
            n += 1
        near = [e for e in near if a < e.b]
        out.append([e for e in near if e.a < b])
    return out


class _Text:
    """A block's words written anew: its passages' translations, with what the words held."""

    def __init__(
        self, writer: _Writer, layout: Layout, block: Block, passages: list[_Passage]
    ) -> None:
        self.writer, self.layout, self.passages = writer, layout, passages
        self.block = block
        self.solid = [n for n, c in enumerate(block.text) if not c.isspace()]
        self.lines = [n for n, c in enumerate(block.text) if c == "\n"]
        self.used: set[int] = set()  # the start tags written again
        self.breaks = self._breaks()
        self.broken: set[int] = set()  # those written

    def _breaks(self) -> list[str]:
        """The original's line breaks, each as it is written: one or more <br> in a row, and the
        white space after them."""
        out = []
        source = self.writer.source
        for _, group in groupby(self.layout.breaks, key=lambda b: b[0]):
            written = ""
            for _, n in group:
                space = _SPACES.match(source.text, source.tokens[n].end)
                written += source.source(n, n) + (space[0] if space else "")
            out.append(written)
        return out

    def _place(self, at: int) -> int:
        """How many of the block's characters but white space are before `at`."""
        return bisect_left(self.solid, at)

    def _line(self, at: int) -> int:
        """How many of the block's line breaks are before `at`."""
        return bisect_left(self.lines, at)

    def write(self) -> str:
        elements = self.layout.elements
        wrappers = [e for e in elements if e.key is None and not e.literal]
        spans = [(self._place(p.start), self._place(p.end)) for p in self.passages]
        around = [
            [e for e in near if e.a <= a and b <= e.b]
            for (a, b), near in zip(spans, _touching(wrappers, spans), strict=True)
        ]
        self.used |= {e.start for held in around for e in held}
        # also one that holds words of the next passage, whose tags are then written for each
        inside = _touching([e for e in elements if e.a < e.b], spans)
        texts = [
            self._passage(p, *at, near)
            for p, at, near in zip(self.passages, spans, inside, strict=True)
        ]
        things = [
            *((at, first, self.writer.copy(first, last)) for at, first, last in self.layout.things),
            *((e.a, e.start, self._anchor(e)) for e in elements if self._named(e)),
        ]
        things.sort(key=lambda t: t[:2])
        where = [at for at, _, _ in things]

        def held(low: int, high: int) -> str:
            some = things[bisect_right(where, low) : bisect_right(where, high)]
            return "".join(text for _, _, text in some)

        starts = [a for a, _ in spans]
        out = [held(-1, starts[0] if starts else len(self.solid))]
        opened: list[Element] = []
        for n, (passage, wanted) in enumerate(zip(self.passages, around, strict=True)):
            same = 0
            while same < min(len(opened), len(wanted)) and opened[same] == wanted[same]:
                same += 1
            out += [self._close(e) for e in reversed(opened[same:])]
            if n:
                out.append(self._gap(self.passages[n - 1], passage))
            out += [self.writer.tag(e.start) for e in wanted[same:]]
            opened = wanted
            after = starts[n + 1] if n + 1 < len(starts) else len(self.solid)
            out += [texts[n], held(starts[n], after)]
        out += [self._close(e) for e in reversed(opened)]
        return "".join(out)

    def _close(self, element: Element) -> str:
        return self.writer.source.source(element.end, element.end)

    def _named(self, element: Element) -> bool:
        """Whether an element that isn't written again has a name that a link can point to."""
        held = self.writer.source.tokens[element.start].attrs
        return element.start not in self.used and ("id" in held or "name" in held)

    def _anchor(self, element: Element) -> str:
        return self.writer.source.source(element.start, element.start) + self._close(element)

    def _gap(self, before: _Passage, passage: _Passage) -> str:
        """What separates two passages: the line breaks between their originals, or the space
        between two sentences of the target language."""
        first = self._line(before.end)
        lines = self._line(passage.start) - first
        if lines <= 0:
            return sentence_gap(before.text, self.writer.lang)
        return "".join(self._break(first + n) for n in range(lines))

    def _break(self, n: int) -> str:
        """The block's n-th line break; one the original doesn't have is written as its last."""
        if not self.breaks:
            return "<br/>"
        n = min(n, len(self.breaks) - 1)
        if n in self.broken:
            self.writer.repeat(self.breaks[n])
        self.broken.add(n)
        return self.breaks[n]

    # ------------------------------------------------------------------ one passage

    def _passage(self, passage: _Passage, a: int, b: int, inside: list[Element]) -> str:
        """A passage's translation with its formatting, code and line breaks. `inside`: the
        elements that hold words of it."""
        text = passage.text
        keys = [k - self.layout.around for k in char_keys(len(text), passage.marks)]
        literals = self._literals(text, [e for e in inside if a <= e.a and e.b <= b])
        line = self._line(passage.start)
        tags = _Formatting(self, passage.marks, inside)
        at = 0
        while at < len(text):
            element = literals.get(at)
            if element is not None:
                end = at + len(self._words(element))
                shared = frozenset.intersection(*keys[at:end]) - element.inner
                self.used.add(element.start)
                line += text.count("\n", at, end)
                tags.add(at, shared, self.writer.source.source(element.start, element.end))
                at = end
                continue
            end = at + 1
            while end < len(text) and end not in literals and keys[end] == keys[at]:
                end += 1
            lines = clean_text(text[at:end]).split("\n")
            written = escape(lines[0], quote=False)
            for part in lines[1:]:
                written += self._break(line) + escape(part, quote=False)
                line += 1
            tags.add(at, keys[at], written)
            at = end
        return tags.finish()

    def _words(self, element: Element) -> str:
        return self.block.text[self.solid[element.a] : self.solid[element.b - 1] + 1]

    def _literals(self, text: str, elements: list[Element]) -> dict[int, Element]:
        """Where the code and the text not to translate of a passage go in its translation. A
        translation that doesn't hold a literal as often as the original gets it as plain text:
        which of its words are the code can't be told. Each is looked for by itself: a passage is
        never longer than the words of one chunk."""
        same: dict[str, list[Element]] = defaultdict(list)
        for element in elements:
            if element.literal:
                same[self._words(element)].append(element)
        out: dict[int, Element] = {}
        taken: list[tuple[int, int]] = []
        for words in sorted(same, key=len, reverse=True):  # "f(x)" before the "x" it holds
            # whole words: no letter or digit of the same word at either side
            before = r"(?<![A-Za-z0-9_])" if _WORD.match(words[0]) else ""
            after = r"(?![A-Za-z0-9_])" if _WORD.match(words[-1]) else ""
            found = [
                m.start()
                for m in re.finditer(f"{before}{re.escape(words)}{after}", text)
                if not any(m.start() < end and start < m.end() for start, end in taken)
            ]
            if len(found) == len(same[words]):
                out.update(zip(found, same[words], strict=True))
                taken += [(at, at + len(words)) for at in found]
        return out


class _Formatting:
    """Writes pieces of a passage inside the tags of their formatting: the original's, the first
    of a kind for the first words that have it, and so on."""

    def __init__(
        self, text: _Text, marks: Sequence[InlineMark], elements: Sequence[Element]
    ) -> None:
        self.text = text
        self.ends: dict[MarkKey, list[int]] = defaultdict(list)
        for mark in marks:
            self.ends[mark.kind, mark.href].append(mark.end)
        self.elements: dict[MarkKey, list[Element]] = defaultdict(list)
        for element in elements:
            if element.key is not None:
                self.elements[element.key].append(element)
        # tags are nested as they first are in the original
        self.order = {key: held[0].start for key, held in self.elements.items()}
        self.open: list[tuple[MarkKey, str]] = []  # with what closes each
        self.out: list[str] = []

    def add(self, at: int, keys: frozenset[MarkKey], written: str) -> None:
        wanted = sorted(keys, key=lambda k: (self.order.get(k, -1), k[0].value, k[1] or ""))
        same = 0
        while same < min(len(self.open), len(wanted)) and self.open[same][0] == wanted[same]:
            same += 1
        self._close(same)
        for key in wanted[same:]:
            tag, close = self._tag(key, at)
            self.out.append(tag)
            self.open.append((key, close))
        self.out.append(written)

    def finish(self) -> str:
        self._close(0)
        return "".join(self.out)

    def _close(self, down_to: int) -> None:
        while len(self.open) > down_to:
            self.out.append(self.open.pop()[1])

    def _tag(self, key: MarkKey, at: int) -> tuple[str, str]:
        held = self.elements.get(key)
        if not held:  # not formatted so in the original of this passage
            kind, href = key
            if kind is MarkKind.LINK:
                # an address that means something on one page only is not taken to another, and
                # no link is written in one (CGL-282)
                here = key in self.text.writer.source.addresses
                if is_page_link(key) and (self.text.layout.linked or not here):
                    return "", ""
                link = f'<a href="{escape(href or "")}">'
                self.text.writer.repeat(link)
                return link, "</a>"
            return f"<{_TAGS[kind]}>", f"</{_TAGS[kind]}>"
        element = held[min(sum(end <= at for end in self.ends[key]), len(held) - 1)]
        writer = self.text.writer
        again = element.start in self.text.used
        tag, close = writer.tag(element.start, again=again), self.text._close(element)
        if again:
            writer.repeat(tag, close)
        self.text.used.add(element.start)
        return tag, close
