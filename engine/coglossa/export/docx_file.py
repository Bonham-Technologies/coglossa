"""The same-file Word download (CGL-240): the translation written back into a copy of the original
.docx, so its pictures, charts, sections, page setup, styles and numbering stay as they were. The
clean and side-by-side Word downloads are `coglossa.export.docx`.

Each paragraph that was read (`coglossa.ingest.docx`) gets the translation of its block in place
of its words: in the body, tables, text boxes, headers and footers (every copy of one that
sections repeat), footnotes and endnotes. The paragraph keeps its own settings and its first
words' look (font, size, colour); bold, italic, underlined, superscript and subscript words and
links come back on the translated words where the passage kept them (CGL-108). What a paragraph
holds besides words stays in it: what stood before its first word stays before the translation, and
the rest (a picture, a page break, a note's mark, a comment's) comes after it. A table cell's
passages go back to the paragraphs they started in, and passages on different lines of a paragraph
stay on lines of their own. A paragraph whose sentences were translated
together with an earlier one's is left empty. A picture's title and description (CGL-197) are
translated in place; one without a translation keeps its words, and so does every one in a file
translated before alt text was read. Runs of a right-to-left translation are marked right to left,
as in the clean download.

A paragraph that can't be written back safely (`word_kept`: a field, a tracked change and the like)
keeps its original words, and so does every paragraph that shares a passage with one that does,
however long the chain (`kept_blocks`), so no text is lost or said twice. The run's notices name
them (`word_file_notices`).

Not translated here: charts, SmartArt, comments, equations and embedded objects, which ingest does
not read; the text read in a picture (CGL-241); and the copy of a text box kept for older versions
of Word. Only the parts written to are saved again: every other part is copied as it is."""

import io
from collections import defaultdict
from collections.abc import Iterable, Sequence
from collections.abc import Set as AbstractSet
from copy import deepcopy
from dataclasses import dataclass
from typing import Any

from docx.opc.constants import RELATIONSHIP_TYPE as RT
from docx.opc.oxml import serialize_part_xml
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.text.run import Run
from lxml import etree

from coglossa.export.office import (
    ExportError,
    ZipPackage,
    a_file,
    alt_translation,
    blocks_in_order,
    check_original,
    mismatch,
    present_alt,
    translations,
)
from coglossa.export.rows import is_rtl, source_name
from coglossa.ingest.base import IngestError
from coglossa.ingest.docx import (
    _ALT,
    _RPR,
    Source,
    _field_links,
    _Reader,
    is_words,
    own_finder,
    walk,
)
from coglossa.schema import (
    Block,
    BlockKind,
    Flag,
    FlagCode,
    InlineMark,
    MarkKind,
    Report,
    Segment,
    Span,
    kept_formatting,
)
from coglossa.segment.markup import (
    MarkKey,
    char_keys,
    clip_marks,
    join_marked,
    link_target,
    strip_marked,
)
from coglossa.segment.sentences import sentence_gap
from coglossa.text import clean_text

FORMAT, APP, EXTENSION = "docx", "Word", ".docx"
LISTED = 10  # the paragraphs the notice names; it counts the rest
_EXCERPT = 60  # the characters of a paragraph the notice shows
_RELS = "http://schemas.openxmlformats.org/package/2006/relationships"
_HYPERLINK, _ID = qn("w:hyperlink"), qn("r:id")
# What gives a run its text, as python-docx reads it
_TEXT = {qn(tag) for tag in ("w:t", "w:tab", "w:cr", "w:br", "w:noBreakHyphen")}
# A run's settings that the translation's own formatting and direction replace
_REPLACED = tuple(map(qn, ("w:b", "w:bCs", "w:i", "w:iCs", "w:u", "w:vertAlign", "w:rtl", "w:cs")))
# Each kind of formatting by the font settings that say it is on
_KINDS = {
    "bold": ("bold",),
    "italic": ("italic",),
    "underline": ("underline",),
    "position": ("superscript", "subscript"),
}

Part = tuple[str, list[InlineMark]]  # a piece of translation and its formatting


# ------------------------------------------------------------- what keeps its original words


def kept_blocks(
    blocks: Iterable[Block],
    segments: Sequence[Segment],
    spans: Iterable[Span],
    unsafe: AbstractSet[str] = frozenset(),
) -> set[str]:
    """The ids of the blocks that keep their original words: those marked `word_kept`, those in
    `unsafe`, and every block that shares a passage with one of them, and so on until none does.
    A picture's text (CGL-241) is no part of it: the picture is not written to."""
    pictures = {b.id for b in blocks if b.provenance.from_picture}
    kept = {b.id for b in blocks if b.provenance.word_kept} | set(unsafe)
    if not kept:
        return kept
    order = {seg.id: n for n, seg in enumerate(segments)}
    shared: dict[str, list[set[str]]] = defaultdict(list)  # a block's passages over several
    for span in spans:
        covered = {seg.block_id for seg in segments[order[span.start] : order[span.end] + 1]}
        covered -= pictures
        if len(covered) > 1:
            for block_id in covered:
                shared[block_id].append(covered)
    todo = list(kept)
    while todo:
        for covered in shared[todo.pop()]:
            todo += covered - kept
            kept |= covered
    return kept


def _named(block: Block) -> str:
    text = " ".join(block.text.split())
    text = text if len(text) <= _EXCERPT else f"{text[:_EXCERPT].rstrip()}…"
    where = block.provenance.locator
    return f'"{text}"' + (f" ({where})" if where else "")


def word_file_notices(
    fmt: str, blocks: Sequence[Block], segments: Sequence[Segment], spans: Sequence[Span]
) -> list[Flag]:
    """A document notice naming the paragraphs the same-file Word download leaves in the
    original language. None for a run of another format, when there are none, or for a file read
    before they were marked."""
    if fmt != FORMAT:
        return []
    ids = kept_blocks(blocks, segments, spans)
    kept = [b for b in sorted(blocks, key=lambda b: b.provenance.index) if b.id in ids]
    if not kept:
        return []
    one = len(kept) == 1
    named = "; ".join(_named(b) for b in kept[:LISTED])
    if len(kept) > LISTED:
        named += f"; and {len(kept) - LISTED} more"
    return [
        Flag(
            code=FlagCode.KEPT_IN_WORD_FILE,
            explanation=(
                f"In the Same file (Word) download, {len(kept)} "
                f"{'paragraph keeps its' if one else 'paragraphs keep their'} original words: "
                f"{named}. A paragraph is left as it was when it holds something a translation "
                "can't be written around, such as a page number, a cross-reference or a tracked "
                "change, or when it shares a sentence with one that does. The other downloads "
                f"have {'its' if one else 'their'} translation."
            ),
            evidence={"blocks": [b.id for b in kept]},
        )
    ]


# --------------------------------------------------------------------------- the download


@dataclass(frozen=True)
class _Item:
    """A block of the file as it is read again, and where it is."""

    block: Block
    source: Source

    @property
    def locator(self) -> str:
        return self.block.provenance.locator or ""


def _match(report: Report, original: bytes, name: str) -> tuple[_Reader, list[_Item], list[Block]]:
    """The file walked again, and each place in it with the run's block for it. The run may have
    read the pictures too (CGL-241), and then tells headers apart by them: the file is walked
    without them first, then, if that isn't what was translated, afresh with them."""
    # the text read in a picture has no paragraph; the picture is left as it is
    blocks = [b for b in blocks_in_order(report) if not b.provenance.from_picture]
    expected = [(b.kind, b.text, b.provenance.locator) for b in blocks]
    for pictures in (False, True):
        reader = walk(io.BytesIO(original), name, name, pictures=pictures)
        found = [_Item(b, s) for b, s in zip(reader.blocks, reader.sources, strict=True)]
        # a file translated before alt text was read keeps it (CGL-197)
        items = present_alt(found, report, lambda i: i.block.kind is BlockKind.ALT_TEXT)
        if [(i.block.kind, i.block.text, i.block.provenance.locator) for i in items] == expected:
            return reader, items, blocks
    raise mismatch(report, APP)


def translated_docx(report: Report, original: bytes) -> bytes:
    check_original(report, original, FORMAT, APP, EXTENSION)
    name = source_name(report).name
    try:
        reader, items, blocks = _match(report, original, name)
    except IngestError as e:
        raise ExportError(str(e)) from e
    # also what this walk finds: a file read before paragraphs were marked has no `word_kept`
    unsafe = {b.id for i, b in zip(items, blocks, strict=True) if i.block.provenance.word_kept}
    kept = kept_blocks(report.blocks, report.segments, report.spans, unsafe)
    texts, passages = translations(report), _passages(report)
    try:
        writer = _Writer(reader, report.profile.target_lang)
        for item, block in zip(items, blocks, strict=True):
            for source in (item.source, *item.source.copies):
                if block.kind is BlockKind.ALT_TEXT:
                    writer.alt(source, item.locator, alt_translation(texts.get(block.id)))
                elif block.kind is not BlockKind.BREAK and block.id not in kept:
                    writer.block(source, block, passages.get(block.id, []))
        return writer.save(original)
    except Exception as e:  # malformed markup the reading passed over
        raise ExportError(
            f"{name} could not be written back as {a_file(APP)}: part of it is damaged"
        ) from e


@dataclass(frozen=True)
class _Passage:
    """A passage's translation, and the lines of its block it was made from."""

    text: str
    marks: list[InlineMark]
    line: int
    lines: int


def _passages(report: Report) -> dict[str, list[_Passage]]:
    """Each block's passages with text, by the block they start in, as `translated_blocks`."""
    blocks = {b.id: b for b in report.blocks}
    segments = {s.id: s for s in report.segments}
    out: dict[str, list[_Passage]] = defaultdict(list)
    for span in report.spans:
        if not span.text.strip():
            continue
        first, last = segments[span.start], segments[span.end]
        text = blocks[first.block_id].text
        end = last.end if last.block_id == first.block_id else len(text)
        formatting = kept_formatting(span)
        out[first.block_id].append(
            _Passage(
                text=span.text,
                marks=formatting.marks if formatting is not None else [],
                line=text.count("\n", 0, first.start),
                lines=text.count("\n", first.start, end) + 1,
            )
        )
    return out


def _line_owners(source: Source, block: Block) -> list[int]:
    """For each line of the block's text, which of its paragraphs with words the line is in (an
    empty paragraph's goes with the one before it)."""
    owners: list[int] = []
    owner = -1
    for _, text in source.paragraphs:
        owner += bool(text.strip())
        owners += [max(owner, 0)] * (text.count("\n") + 1)
    joined = "\n".join(text for _, text in source.paragraphs)
    start = joined[: len(joined) - len(joined.lstrip())].count("\n")  # the block's text is stripped
    return owners[start : start + block.text.count("\n") + 1]


def _shares(
    source: Source, block: Block, passages: list[_Passage], lang: str
) -> dict[int, list[Part]]:
    """Which of a block's translation goes in which of its paragraphs with words: a passage
    goes line by line where it has the lines its original has, else all where it starts. After an
    earlier passage of the same paragraph comes what separates the two: the line breaks between
    their originals, or the space between two sentences of the target language."""
    owners = _line_owners(source, block)
    shares: dict[int, list[Part]] = defaultdict(list)
    last = 0  # the line of the block's text the passage before ends on
    for passage in passages:
        before = shares[owners[passage.line]]
        if before:
            breaks = passage.line - last
            before.append(("\n" * breaks or sentence_gap(before[-1][0], lang), []))
        last = passage.line + passage.lines - 1
        lines = passage.text.split("\n")
        if len(lines) != passage.lines:
            shares[owners[passage.line]].append((passage.text, passage.marks))
            continue
        start = 0  # of the lines that go in one paragraph
        end = -1
        for n, line in enumerate(lines, passage.line):
            end += len(line) + 1
            if n + 1 == passage.line + len(lines) or owners[n + 1] != owners[n]:
                part = strip_marked(passage.text[start:end], clip_marks(passage.marks, start, end))
                if part[0]:
                    shares[owners[n]].append(part)
                start = end + 1
    return shares


class _Writer:
    """Writes translations into the parts of the file `reader` walked, and saves those."""

    def __init__(self, reader: _Reader, lang: str) -> None:
        self.reader = reader
        self.lang = lang
        self.rtl = is_rtl(lang)
        self.roots: dict[Any, Any] = {}  # each part written to: its root element
        self.links: dict[Any, dict[str, str]] = {}  # and the links it gained: id -> address
        self.written: set[Any] = set()  # paragraphs: two sections can share a header's part

    def _edit(self, part: Any, element: Any) -> None:
        self.roots.setdefault(part, element.getroottree().getroot())

    def alt(self, source: Source, locator: str, text: str | None) -> None:
        """A picture's title or description; None keeps it."""
        if text is not None:
            attr = next(a for a, called in _ALT if locator.endswith(called))
            source.doc_pr.set(attr, text)
            self._edit(source.part, source.doc_pr)

    def block(self, source: Source, block: Block, passages: list[_Passage]) -> None:
        shares = _shares(source, block, passages, self.lang)
        worded = [(p, text) for p, text in source.paragraphs if text.strip()]
        for n, (p, original) in enumerate(worded):
            if p in self.written:
                continue
            self.written.add(p)
            self._edit(source.part, p)
            text, marks = join_marked(shares[n], "")
            _Paragraph(self, source.part, p, original).write(text, marks)

    def link(self, part: Any, href: str) -> str:
        """The id of the part's link to `href`, a new one if it has none."""
        known = set(part.rels)
        rid = part.relate_to(href, RT.HYPERLINK, is_external=True)
        if rid not in known:
            self.links.setdefault(part, {})[rid] = href
        return rid

    def save(self, original: bytes) -> bytes:
        """The original package with the parts written to, and the relationships of those that
        gained a link, saved again; every other part keeps its bytes."""
        package = ZipPackage(original)
        for part, root in self.roots.items():
            package.changed[part.partname.membername] = serialize_part_xml(root)
        names = set(package.zip.namelist())
        for part, links in self.links.items():
            name = part.partname.rels_uri.membername
            if name not in names:  # the part had no relationships
                package.trees[name] = etree.Element(
                    f"{{{_RELS}}}Relationships", nsmap={None: _RELS}
                )
            for rid, href in links.items():
                etree.SubElement(
                    package.xml(name),
                    f"{{{_RELS}}}Relationship",
                    {"Id": rid, "Type": RT.HYPERLINK, "Target": href, "TargetMode": "External"},
                )
            package.changed[name] = b""
        return package.save()


class _Paragraph:
    """A paragraph's words replaced with their translation, everything else left in it."""

    def __init__(self, writer: _Writer, part: Any, p: Any, original: str) -> None:
        self.writer, self.part, self.p, self.original = writer, part, p, original
        self.find = own_finder(p)
        self.runs = self.find("w:r")
        reader = writer.reader
        reader.part = part  # whose relationships its links name
        fields = _field_links(self.runs)
        worded = [(r, f) for r, f in zip(self.runs, fields, strict=True) if r.text.strip()]
        hrefs = [self._href(reader._format(r, f)) for r, f in worded]
        plain = [r for (r, _), href in zip(worded, hrefs, strict=True) if href is None]
        # each link's own look and settings, which its translated words take again
        self.styles: dict[str, str | None] = {}
        self.settings: dict[str, dict[str, str]] = {}
        for (r, _), href in zip(worded, hrefs, strict=True):
            if href is not None:
                self.styles.setdefault(href, r.style)
                for link in r.iterancestors(_HYPERLINK):
                    self.settings.setdefault(href, dict(link.attrib))
        fonts = {r: reader._fonts(r) for r, _ in worded}
        self.off = {kind for kind in _KINDS if _turned_off(kind, fonts.values())}
        base = plain[0] if plain else worded[0][0]
        self.base = self._base(base, fonts[base], linked=not plain)

    @staticmethod
    def _href(key: frozenset[MarkKey]) -> str | None:
        links = (link_target(h) for kind, h in sorted(key, key=str) if kind is MarkKind.LINK)
        return next((h for h in links if h is not None), None)  # stored marks are checked again

    def _base(self, r: Any, fonts: list[Any], *, linked: bool) -> Any:
        """The look the translation takes: the first words', without the formatting and the
        direction it has of its own."""
        rpr = OxmlElement("w:rPr") if r.rPr is None else deepcopy(r.rPr)
        for child in [c for c in rpr if c.tag in _REPLACED]:
            rpr.remove(child)
        if linked or any(_value(kind, fonts[:-1]) is not None for kind in _KINDS):
            rpr.style = None  # a link's style, or one that is itself formatting (Strong)
        lang = rpr.find(qn("w:lang"))
        if lang is not None:
            for attr in {*lang.attrib, qn("w:val"), *([qn("w:bidi")] if self.writer.rtl else [])}:
                lang.set(attr, self.writer.lang)
        size = rpr.find(qn("w:sz"))
        if self.writer.rtl and size is not None and rpr.find(qn("w:szCs")) is None:
            # right-to-left text has a size of its own, which the original may not give
            size.addnext(OxmlElement("w:szCs", attrs={qn("w:val"): size.get(qn("w:val"))}))
        return rpr

    def _run(self, text: str, key: frozenset[MarkKey]) -> Any:
        r = OxmlElement("w:r")
        r.append(deepcopy(self.base))
        kinds = {kind for kind, _ in key}
        href = self._href(key)
        if self.styles.get(href or "") is not None:
            r.style = self.styles[href]
        font = Run(r, None).font
        if MarkKind.BOLD in kinds or "bold" in self.off:
            font.bold = font.cs_bold = MarkKind.BOLD in kinds
        if MarkKind.ITALIC in kinds or "italic" in self.off:
            font.italic = font.cs_italic = MarkKind.ITALIC in kinds
        if MarkKind.UNDERLINE in kinds or href is not None or "underline" in self.off:
            font.underline = MarkKind.UNDERLINE in kinds or href is not None
        if MarkKind.SUPERSCRIPT in kinds:
            font.superscript = True
        elif MarkKind.SUBSCRIPT in kinds:
            font.subscript = True
        elif "position" in self.off:
            r.rPr.get_or_add_vertAlign().val = "baseline"
        if self.writer.rtl:
            font.rtl = True
        if not len(r.rPr):
            r.remove(r.rPr)
        # after its settings: a line feed becomes a line break, a tab a tab
        r.text = clean_text(text)
        if href is None:
            return r
        settings = self.settings.get(href)
        link = OxmlElement("w:hyperlink", attrs=settings)
        if settings is None:
            link.set(_ID, self.writer.link(self.part, href))
        link.append(r)
        return link

    def write(self, text: str, marks: list[InlineMark]) -> None:
        place, follows = self._first_word()
        new: list[Any] = []
        if text:  # with the spaces, tabs and line breaks the original has around its words
            before, after = self.before, self.original[len(self.original.rstrip()) :]
            keys = [frozenset(), *char_keys(len(text), marks), frozenset()]
            pieces = [before, *text, after]
            start = 0
            while start < len(pieces):
                end = start + 1
                while end < len(pieces) and keys[end] == keys[start]:
                    end += 1
                piece = "".join(pieces[start:end])
                if piece:
                    new.append(self._run(piece, keys[start]))
                start = end
        for element in new:
            if follows:
                place.addnext(element)
                place = element
            else:
                place.addprevious(element)
        self._remove_words()

    def _first_word(self) -> tuple[Any, bool]:
        """The child of the paragraph its first word is in, and whether something else in that
        child stands before it (a note's number, a picture), so that the translation follows it.
        Spaces and tabs before such a thing are left where they are; those after it are `before`."""
        self.left: set[Any] = set()  # the spaces that stay
        spaces: list[Any] = []
        thing = None  # the run of the last thing that is no word
        for r in self.runs:
            for child in r:
                if child.tag != _RPR and not is_words(child):
                    self.left.update(spaces)
                    spaces, thing = [], r
                elif child.tag in _TEXT and str(child).strip():
                    text = str(child)
                    self.before = "".join(map(str, spaces)) + text[: -len(text.lstrip())]
                    place = r
                    while place.getparent() is not self.p:
                        place = place.getparent()
                    return place, thing is place or (
                        thing is not None and place in thing.iterancestors()
                    )
                elif child.tag in _TEXT:
                    spaces.append(child)
        raise AssertionError("a paragraph written to has words")  # pragma: no cover

    def _remove_words(self) -> None:
        """The original's words, and the runs, links and fields left with nothing in them. What
        else a link held (a bookmark) stays where it was."""
        for r in self.runs:
            for child in [c for c in r if is_words(c) and c not in self.left]:
                r.remove(child)
            if all(child.tag == _RPR for child in r):
                r.getparent().remove(r)
        around = "*[self::w:hyperlink or self::w:fldSimple or self::w:dir or self::w:bdo]"
        for wrapper in reversed(self.find(around)):
            if wrapper.find(f".//{qn('w:r')}") is None:
                for child in [c for c in wrapper if c.tag != qn("w:fldData")]:
                    wrapper.addprevious(child)
                wrapper.getparent().remove(wrapper)
        for mark in self.find("w:proofErr"):  # where the original's spelling was checked
            mark.getparent().remove(mark)


def _value(kind: str, fonts: list[Any]) -> bool | None:
    """Whether a run's settings (`_Reader._fonts`) turn a kind of formatting on, or off; None
    when they say neither, and the paragraph's own style decides."""
    value = None
    for font in fonts:
        own = [getattr(font, attr) for attr in _KINDS[kind]]
        if any(v is not None for v in own):
            value = any(own)
    return value


def _turned_off(kind: str, runs: Iterable[list[Any]]) -> bool:
    """Whether the words without this formatting say so themselves (in a paragraph whose style
    is bold, say): the translation's words without it must too."""
    values = [v for v in (_value(kind, fonts) for fonts in runs) if not v]
    return bool(values) and None not in values
