"""The OpenDocument download (CGL-146): the translation written back into a copy of the
original .odt, .ods or .odp file. Only content.xml changes, and in it only the paragraphs,
cells, alt text (CGL-197) and comments (CGL-202) that were read (`coglossa.ingest.odf`); every
other part of the package is copied as it is, in its place (the uncompressed `mimetype` first),
so styles, pictures, charts, page layout, formulas, numbers and dates stay exactly as they were.

A translated paragraph keeps its own settings (its paragraph style) and the look of the span its
first word was in; bold, italic, underlined, superscript and subscript words and links come back
on the translated words where the passage kept them (CGL-108), each look as an automatic text
style of the file's own. What a paragraph holds besides text stays in it: pictures, text boxes,
comments and bookmarks at its start, footnotes and endnotes at its end (where among the words
they stood is not kept). A spreadsheet cell's lines are its paragraphs. A paragraph or cell whose
sentences were translated together with an earlier one's is left empty; one with a passage that
has no translation keeps its original words, as it was (CGL-273). A picture's title or
description without a translation keeps its words, and so does every one in a file translated
before alt text was read; likewise a comment's paragraphs, which take the translation a line
each.

For a right-to-left target (CGL-205) each translated paragraph takes an automatic paragraph style
based on its own, written right to left (`style:writing-mode="rl-tb"`) in the target language
(`fo:language`, `fo:country` and their complex-script equivalents); a spreadsheet cell, whose
direction Calc reads from its cell style, takes such a cell style instead, based on the one it
shows. A left-to-right target's download is as it was."""

import re
from copy import deepcopy
from typing import Any

from lxml import etree

from coglossa.export.kept import kept_blocks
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
from coglossa.ingest.odf import (
    CELL,
    CONTENT,
    COVERED,
    EDITOR,
    FORMATS,
    HREF,
    LINE_BREAK,
    NOTE,
    SPAN,
    STYLE_NAME,
    TAB,
    TABLE,
    VALUE_TYPE,
    A,
    Inline,
    S,
    Styles,
    Unit,
    _count,
    q,
    read_package,
    walk,
)
from coglossa.schema import BlockKind, InlineMark, MarkKind, Report
from coglossa.segment.markup import MarkKey, char_keys, clip_marks, link_target
from coglossa.text import clean_text

_TEXT_PROPS = q("style:text-properties")
# Each kind of formatting: the text properties that set it, its value when on and when off.
# The Asian and complex-script variants are set too, so the look holds in every script.
_WEIGHT = ("fo:font-weight", "style:font-weight-asian", "style:font-weight-complex")
_POSTURE = ("fo:font-style", "style:font-style-asian", "style:font-style-complex")
_UNDERLINE = (
    "style:text-underline-style",
    "style:text-underline-width",
    "style:text-underline-color",
    "style:text-underline-mode",
)
_FORMATTING = {q(a) for a in (*_WEIGHT, *_POSTURE, *_UNDERLINE, "style:text-position")}
_LANGUAGE, _COUNTRY = q("fo:language"), q("fo:country")
_PARA_PROPS = q("style:paragraph-properties")
_STYLE, _NAME, _FAMILY, _PARENT = (
    q("style:style"),
    q("style:name"),
    q("style:family"),
    q("style:parent-style-name"),
)
_CELL_STYLE, _DEFAULT_CELL_STYLE = q("table:style-name"), q("table:default-cell-style-name")
_COLUMN = q("table:table-column")
_COLUMN_GROUPS = {
    q("table:table-columns"),
    q("table:table-header-columns"),
    q("table:table-column-group"),
}
_PIECES = re.compile(r"( +|\n|\t)")  # spaces, a line break, a tab, or other text


def translated_odf(report: Report, original: bytes, fmt: str) -> bytes:
    odf = FORMATS[fmt]
    check_original(report, original, odf.format, odf.app, odf.extension, EDITOR)
    name = source_name(report).name
    try:
        document = read_package(original, name, odf)
        units, _ = walk(document, name, odf)
    except IngestError as e:
        raise ExportError(str(e)) from e
    blocks = blocks_in_order(report)
    # a file translated before alt text (CGL-197) or comments (CGL-202) were read keeps them
    units = present_alt(units, report, lambda u: u.kind in (BlockKind.ALT_TEXT, BlockKind.COMMENT))
    if [u.locator for u in units] != [b.provenance.locator for b in blocks]:
        raise mismatch(report, odf.app)
    try:
        kept = kept_blocks(report.blocks, report.segments, report.spans)
        texts = translations(report, kept)
        styles = Styles(document.content, document.styles)
        writer = _Writer(document.content, styles, report.profile.target_lang)
        for unit, block in zip(units, blocks, strict=True):
            item = texts.get(block.id)
            if unit.kind is BlockKind.ALT_TEXT:
                _write_alt(unit.element, alt_translation(item))
                continue
            if unit.kind is BlockKind.COMMENT:  # never left empty (CGL-202)
                if item is not None and clean_text(item.text).strip():
                    writer.lines(unit, clean_text(item.text), item.marks)
                continue
            if block.id in kept:
                continue
            text, marks = (clean_text(item.text), item.marks) if item else ("", [])
            writer.write(unit, text, marks)
        package = ZipPackage(original)
        package.trees[CONTENT] = document.content
        package.changed[CONTENT] = b""
        return package.save(standalone=None)
    except Exception as e:  # malformed markup the reading passed over
        raise ExportError(
            f"{name} could not be written back as {a_file(odf.app)}: part of it is damaged"
        ) from e


def _write_alt(element: Any, text: str | None) -> None:
    """An svg:title's or svg:desc's translation in place of its text; None keeps it."""
    if text is None:
        return
    for child in list(element):
        element.remove(child)
    element.text = text


def _append(parent: Any, text: str) -> None:
    """`text` after the last thing in `parent`."""
    if len(parent):
        parent[-1].tail = (parent[-1].tail or "") + text
    else:
        parent.text = (parent.text or "") + text


class _Text:
    """Text written as the office programs read it back: a space after another space, or at the
    start of a line, is a text:s; a tab and a line break are elements."""

    def __init__(self) -> None:
        self.after_space = True  # at the start of the paragraph

    def put(self, parent: Any, text: str) -> None:
        for piece in _PIECES.split(text):
            if piece in ("\n", "\t"):
                etree.SubElement(parent, LINE_BREAK if piece == "\n" else TAB)
                self.after_space = True
            elif piece.startswith(" "):
                literal = 0 if self.after_space else 1
                if literal:
                    _append(parent, " ")
                if len(piece) > literal:
                    s = etree.SubElement(parent, S)
                    if len(piece) - literal > 1:
                        s.set(q("text:c"), str(len(piece) - literal))
                self.after_space = True
            elif piece:
                _append(parent, piece)
                self.after_space = False


class _Writer:
    def __init__(self, content: Any, styles: Styles, lang: str) -> None:
        self.styles = styles
        self.lang = lang
        automatic = content.find(q("office:automatic-styles"))
        if automatic is None:
            automatic = etree.Element(q("office:automatic-styles"))
            content.find(q("office:body")).addprevious(automatic)
        self.automatic = automatic
        self.taken = {s.get(q("style:name")) for s in automatic} | {
            name for _, name in styles.common
        }
        self.made: dict[tuple[Any, ...], str] = {}
        # a right-to-left target's paragraph and cell styles (CGL-205), by the style each is
        # based on; None for a left-to-right target, whose download is as it was
        self.rtl = _rtl_language(lang) if is_rtl(lang) else None
        self.paragraph_styles: dict[str | None, str] = {}
        self.cell_styles: dict[str | None, str] = {}

    def write(self, unit: Unit, text: str, marks: list[InlineMark]) -> None:
        if unit.element.tag == CELL:
            self._cell(unit, text, marks)
        else:
            self._paragraph(unit.element, unit.inline, unit.inline.kept, text, marks)
            if text:  # one left empty is not translated
                self._right_to_left(unit.element)

    def _paragraph(
        self, p: Any, inline: Inline, kept: list[Any], text: str, marks: list[InlineMark]
    ) -> None:
        notes = [k for k in kept if k.tag == NOTE]
        p.text = None
        for child in list(p):
            p.remove(child)
        for element in [k for k in kept if k.tag != NOTE]:
            element.tail = None
            p.append(element)
        keys = char_keys(len(text), marks)
        out = _Text()
        start = 0
        while start < len(text):
            end = start + 1
            while end < len(text) and keys[end] == keys[start]:
                end += 1
            parent = p
            href = _href(keys[start])
            style = self._style(keys[start], inline, linked=href is not None)
            if style is not None:
                parent = etree.SubElement(parent, SPAN, {STYLE_NAME: style})
            if href is not None:  # inside the span, where Impress keeps it too
                parent = etree.SubElement(parent, A, {q("xlink:type"): "simple", HREF: href})
            out.put(parent, text[start:end])
            start = end
        for note in notes:
            note.tail = None
            p.append(note)

    def _cell(self, unit: Unit, text: str, marks: list[InlineMark]) -> None:
        """A spreadsheet cell: a paragraph per line, each like its first paragraph."""
        cell = unit.element
        cell.attrib.pop(q("office:string-value"), None)
        if not text:  # an empty cell keeps its look
            for p in unit.paragraphs:
                cell.remove(p)
            cell.attrib.pop(VALUE_TYPE, None)
            cell.attrib.pop(q("calcext:value-type"), None)
            return
        self.lines(unit, text, marks)

    def lines(self, unit: Unit, text: str, marks: list[InlineMark]) -> None:
        """A cell's or a comment's (CGL-202) text: a paragraph per line, each like its first
        paragraph, where its paragraphs were."""
        cell, first = unit.element, unit.paragraphs[0]
        at = cell.index(first)
        for p in unit.paragraphs:
            cell.remove(p)
        start = 0
        for n, line in enumerate(text.split("\n")):
            p = etree.Element(first.tag, dict(first.attrib))
            cell.insert(at + n, p)
            kept = unit.inline.kept if n == 0 else []
            line_marks = clip_marks(marks, start, start + len(line))
            self._paragraph(p, unit.inline, kept, line, line_marks)
            if cell.tag != CELL:  # a comment's; a cell's paragraphs take its direction
                self._right_to_left(p)
            start += len(line) + 1
        if cell.tag == CELL:
            self._right_to_left_cell(cell)

    def _style(self, key: frozenset[MarkKey], inline: Inline, *, linked: bool) -> str | None:
        """The automatic text style of a run with this formatting, made the first time; None
        for a plain run where the paragraph's own look is enough."""
        parent, attrs = self._base(inline.base)
        kinds = {kind for kind, _ in key}
        for names, kind, on, off in (
            (_WEIGHT, MarkKind.BOLD, "bold", "weight"),
            (_POSTURE, MarkKind.ITALIC, "italic", "style"),
        ):
            value = on if kind in kinds else "normal" if off in inline.off else None
            if value is not None:
                attrs.update({q(n): value for n in names})
        if MarkKind.UNDERLINE in kinds or linked:  # a link is underlined
            attrs[q("style:text-underline-style")] = "solid"
            attrs[q("style:text-underline-width")] = "auto"
            attrs[q("style:text-underline-color")] = "font-color"
        elif "underline" in inline.off:
            attrs[q("style:text-underline-style")] = "none"
        if MarkKind.SUPERSCRIPT in kinds:
            attrs[q("style:text-position")] = "super 58%"
        elif MarkKind.SUBSCRIPT in kinds:
            attrs[q("style:text-position")] = "sub 58%"
        elif "position" in inline.off:
            attrs[q("style:text-position")] = "0% 100%"
        if parent is None and not attrs:
            return None
        if self.rtl is not None:  # a run's own language would override the paragraph's
            attrs.update(self.rtl)
        signature = (parent, tuple(sorted(attrs.items())))
        if signature not in self.made:
            self.made[signature] = self._new_style(parent, attrs)
        return self.made[signature]

    def _right_to_left(self, p: Any) -> None:
        """A right-to-left target's paragraph: an automatic paragraph style based on its own,
        written right to left in the target language."""
        if self.rtl is None:
            return
        name = p.get(STYLE_NAME)
        if name not in self.paragraph_styles:
            self.paragraph_styles[name] = self._direction_style("paragraph", name, "CgP", self.rtl)
        p.set(STYLE_NAME, self.paragraph_styles[name])

    def _right_to_left_cell(self, cell: Any) -> None:
        """A right-to-left target's spreadsheet cell: an automatic cell style based on the one
        it shows, written right to left in the target language."""
        if self.rtl is None:
            return
        name = _cell_style(cell)
        if name is None and self.styles.get("table-cell", "Default") is not None:
            name = "Default"
        if name not in self.cell_styles:
            self.cell_styles[name] = self._direction_style("table-cell", name, "CgC", self.rtl)
        cell.set(_CELL_STYLE, self.cell_styles[name])

    def _direction_style(
        self, family: str, based_on: str | None, prefix: str, language: dict[str, str]
    ) -> str:
        """A new automatic style written right to left in the target language: a copy of
        `based_on` if it is one of content.xml's own (an automatic style cannot be a parent),
        else based on it."""
        name = self._free_name(prefix)
        own = self.styles.own.get((family, based_on or ""))
        if own is not None:
            style = deepcopy(own)
            style.tail = None
            style.set(_NAME, name)
            self.automatic.append(style)
        else:
            style = etree.SubElement(self.automatic, _STYLE, {_NAME: name, _FAMILY: family})
            if based_on is not None and self.styles.get(family, based_on) is not None:
                style.set(_PARENT, based_on)
        text = style.find(_TEXT_PROPS)
        if text is None:  # after the other properties, before a conditional style's style:map
            text = etree.Element(_TEXT_PROPS)
            props = [c for c in style if isinstance(c.tag, str) and c.tag.endswith("-properties")]
            if props:
                props[-1].addnext(text)
            else:
                style.insert(0, text)
        paragraph = style.find(_PARA_PROPS)
        if paragraph is None:
            paragraph = etree.Element(_PARA_PROPS)
            text.addprevious(paragraph)  # the order the schema sets
        paragraph.set(q("style:writing-mode"), "rl-tb")
        text.attrib.update(language)
        return name

    def _free_name(self, prefix: str) -> str:
        n = 1
        while f"{prefix}{n}" in self.taken:
            n += 1
        self.taken.add(f"{prefix}{n}")
        return f"{prefix}{n}"

    def _base(self, name: str | None) -> tuple[str | None, dict[str, str]]:
        """The style a new run's style is based on, and the text properties it copies: those of
        the span the paragraph's first word was in, without the formatting marks set, in the
        target language."""
        if name is None or self.styles.get("text", name) is None:
            return None, {}
        if ("text", name) not in self.styles.own:
            return name, {}  # a common style: based on it
        style = self.styles.own[("text", name)]
        props = style.find(_TEXT_PROPS)
        attrs = {} if props is None else {k: v for k, v in props.attrib.items()}
        attrs = {k: v for k, v in attrs.items() if k not in _FORMATTING}
        if _LANGUAGE in attrs:
            attrs[_LANGUAGE], country = _language(self.lang)
            if country is not None:
                attrs[_COUNTRY] = country
            else:
                attrs.pop(_COUNTRY, None)
        return style.get(q("style:parent-style-name")), attrs

    def _new_style(self, parent: str | None, attrs: dict[str, str]) -> str:
        n = len(self.made) + 1
        while f"CgT{n}" in self.taken:
            n += 1
        name = f"CgT{n}"
        self.taken.add(name)
        style = etree.SubElement(
            self.automatic, q("style:style"), {q("style:name"): name, q("style:family"): "text"}
        )
        if parent is not None:
            style.set(q("style:parent-style-name"), parent)
        etree.SubElement(style, _TEXT_PROPS, attrs)
        return name


def _language(lang: str) -> tuple[str, str | None]:
    """A language tag's language and its region, if it names a country."""
    language, _, region = lang.replace("_", "-").partition("-")
    region = region.split("-")[-1]
    return language.lower(), region.upper() if len(region) == 2 and region.isalpha() else None


def _rtl_language(lang: str) -> dict[str, str]:
    """The text properties that set the target language, for Western and complex-script text
    alike; "none" is LibreOffice's country for a language named without one."""
    language, country = _language(lang)
    return {
        _LANGUAGE: language,
        _COUNTRY: country or "none",
        q("style:language-complex"): language,
        q("style:country-complex"): country or "none",
    }


def _cell_style(cell: Any) -> str | None:
    """The style a spreadsheet cell shows: its own, else its row's default, else its
    column's."""
    name = cell.get(_CELL_STYLE)
    if name is not None:
        return name
    row = cell.getparent()
    if row.get(_DEFAULT_CELL_STYLE) is not None:
        return row.get(_DEFAULT_CELL_STYLE)
    before = row[: row.index(cell)]  # the cell's column, counting repeated and covered cells
    col = sum(
        _count(c, "table:number-columns-repeated") for c in before if c.tag in (CELL, COVERED)
    )
    end = 0
    for column in _columns(next(row.iterancestors(TABLE))):
        end += _count(column, "table:number-columns-repeated")
        if col < end:
            return column.get(_DEFAULT_CELL_STYLE)
    return None


def _columns(parent: Any) -> Any:
    """A table's columns, in their groups too (not those of a table inside a cell)."""
    for child in parent:
        if child.tag == _COLUMN:
            yield child
        elif child.tag in _COLUMN_GROUPS:
            yield from _columns(child)


def _href(key: frozenset[MarkKey]) -> str | None:
    links = (link_target(h) for kind, h in sorted(key, key=str) if kind is MarkKind.LINK)
    return next((h for h in links if h is not None), None)  # stored marks are checked again
