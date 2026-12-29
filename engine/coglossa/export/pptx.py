"""The PowerPoint download (CGL-110): the translation written back into a copy of the original
deck, so its slides, layouts, pictures, charts and everything else stay as they were.

Each paragraph that was read (`coglossa.ingest.pptx`) gets the translation of its block in
place of its text. The paragraph keeps its own settings (bullets, indents, alignment) and its
first run's look (font, size, colour); bold, italic, underlined, superscript and subscript words
and links come back on the translated words where the passage kept them (CGL-108). A paragraph
whose sentences were translated together with an earlier paragraph's is left empty; one with a
passage that has no translation keeps its original words, as it was (CGL-273). A shape's
description and title (its alt text, CGL-197) get their translation in place; one without a
translation keeps its words.

A chart's paragraphs and a SmartArt diagram's (CGL-201) are written like a slide's; a chart's
series name or category label takes its translation in every series that shows it, and a
diagram's translated paragraphs are written into the drawing PowerPoint caches of it too,
wherever a paragraph there has the same words, so the slide shows the translation before the
diagram is next laid out. Chart or diagram text without a translation keeps its words; values,
number formats and embedded objects keep theirs. A chart's own workbook (what "Edit Data" opens)
is not changed: editing the chart's data in PowerPoint brings back its original labels."""

import io
from copy import deepcopy
from typing import Any

from lxml import etree
from pptx.opc.constants import RELATIONSHIP_TYPE as RT
from pptx.opc.oxml import serialize_part_xml
from pptx.oxml.ns import qn
from pptx.oxml.xmlchemy import OxmlElement

from coglossa.export.kept import kept_blocks
from coglossa.export.office import (
    ExportError,
    ZipPackage,
    alt_translation,
    blocks_in_order,
    check_original,
    mismatch,
    present_alt,
    translations,
)
from coglossa.export.rows import TranslatedBlock, is_rtl, source_name
from coglossa.ingest.base import IngestError
from coglossa.ingest.pptx import (
    _BR,
    _FLD,
    _HLINK,
    _P,
    _PML,
    _R,
    _RPR,
    APP,
    EXTENSION,
    PptxAlt,
    PptxComment,
    PptxLabel,
    _paragraph_text,
    is_added,
    open_deck,
    walk,
)
from coglossa.schema import BlockKind, InlineMark, MarkKind, Report
from coglossa.segment.markup import MarkKey, char_keys, link_target
from coglossa.text import clean_text

# Each kind of formatting: its attribute on a:rPr, its value when on, its value when off
_ATTRS = (
    ("b", {MarkKind.BOLD: "1"}, "0"),
    ("i", {MarkKind.ITALIC: "1"}, "0"),
    ("u", {MarkKind.UNDERLINE: "sng", MarkKind.LINK: "sng"}, "none"),  # a link with an address
    ("baseline", {MarkKind.SUPERSCRIPT: "30000", MarkKind.SUBSCRIPT: "-25000"}, "0"),
)


def _turned_off(runs: list[Any]) -> set[str]:
    """The attributes a source run sets to off: a run of that paragraph that is not bold must
    say so, or it would take the bold of the placeholder it is in."""
    off: set[str] = set()
    for r in runs:
        rpr = r.find(_RPR)
        if rpr is None:
            continue
        for attr, _, value in _ATTRS:
            if rpr.get(attr) in (value, "false"):
                off.add(attr)
    return off


class Writer:
    """Writes a DrawingML paragraph's translation (a slide's, a chart's or a diagram's) in place
    of its runs; `part` holds its links, None for an Excel chart, which keeps none."""

    def __init__(self, p: Any, part: Any, lang: str) -> None:
        self.p, self.part = p, part
        runs = [c for c in p if c.tag in (_R, _FLD)]
        self.off = _turned_off(runs)
        first = runs[0].find(_RPR) if runs else None
        self.base = None if first is None else deepcopy(first)
        if self.base is not None:
            for attr, _, _ in _ATTRS:
                self.base.attrib.pop(attr, None)
            for link in self.base.findall(_HLINK):
                self.base.remove(link)
            if self.base.get("lang") is not None:
                self.base.set("lang", lang)
        for child in list(p):
            if child.tag in (_R, _BR, _FLD):
                p.remove(child)

    def _props(self, key: frozenset[MarkKey]) -> Any:
        rpr = deepcopy(self.base) if self.base is not None else None
        links = (link_target(h) for kind, h in sorted(key, key=str) if kind is MarkKind.LINK)
        href = next((h for h in links if h is not None), None)  # stored marks are checked again
        kinds = {kind for kind, _ in key if kind is not MarkKind.LINK or href is not None}
        for attr, on, off in _ATTRS:
            value = next((v for kind, v in on.items() if kind in kinds), None)
            if value is None and attr in self.off:
                value = off
            if value is not None:
                if rpr is None:
                    rpr = OxmlElement("a:rPr")
                rpr.set(attr, value)
        if href is not None and self.part is not None:  # an Excel chart's text has no links
            # rpr is set: a link is underlined
            rpr.add_hlinkClick(self.part.relate_to(href, RT.HYPERLINK, is_external=True))
        return rpr

    def _line_break(self) -> None:
        br = self.p.add_br()
        if self.base is not None:
            br.insert(0, deepcopy(self.base))

    def write(self, text: str, marks: list[InlineMark]) -> None:
        text = clean_text(text)
        keys = char_keys(len(text), marks)
        start = 0
        while start < len(text):
            end = start + 1
            while end < len(text) and keys[end] == keys[start]:
                end += 1
            rpr = self._props(keys[start])
            for n, line in enumerate(text[start:end].split("\n")):
                if n:
                    self._line_break()
                if line:
                    r = self.p.add_r(line)
                    if rpr is not None:
                        r.insert(0, deepcopy(rpr))
            start = end


def write_paragraph(p: Any, part: Any, item: TranslatedBlock | None, lang: str) -> None:
    writer = Writer(p, part, lang)
    if item is not None:
        writer.write(item.text, item.marks)
    if is_rtl(lang):
        p.get_or_add_pPr().set("rtl", "1")


def write_label(values: list[Any], text: str) -> None:
    """A chart's series name or category label, in every series that shows it (CGL-201)."""
    for v in values:
        v.text = text


def write_diagram_cache(
    root: Any, part: Any, written: dict[str, TranslatedBlock], lang: str
) -> bool:
    """The paragraphs of the drawing Office caches of a diagram (CGL-201) whose words are those
    of a diagram paragraph translated as `written` (by its original words) take the same
    translation, keeping their own look; one with a field is left as it is, as the data model's
    is. Whether any did."""
    changed = False
    for p in root.iter(_P):
        if p.find(_FLD) is not None:
            continue  # its words besides the field are not a translated paragraph's
        text, _ = _paragraph_text(p, part)
        item = written.get(text)
        if item is not None:
            write_paragraph(p, part, item, lang)
            changed = True
    return changed


# CGL-201: blocks of a kind a deck translated before it was read may lack
_OWN = (BlockKind.ALT_TEXT, BlockKind.CHART_TEXT, BlockKind.DIAGRAM_TEXT)


def _save_diagram(part: Any, root: Any) -> None:
    """A diagram's part, which python-pptx keeps as bytes, takes the edited XML."""
    part.blob = serialize_part_xml(root)


def translated_pptx(report: Report, original: bytes) -> bytes:
    check_original(report, original, "pptx", APP, EXTENSION)
    name = source_name(report).name
    try:
        presentation = open_deck(io.BytesIO(original), name)
        paragraphs, _, comment_parts = walk(presentation, name)
    except IngestError as e:
        raise ExportError(str(e)) from e
    # CGL-241: the text read in a picture has no paragraph; the picture is left as it is
    blocks = [b for b in blocks_in_order(report) if not b.provenance.from_picture]
    # what a run from before alt text, a chart's or diagram's text, comments, headers and
    # footers were read has no block for keeps its words (CGL-197, CGL-201, CGL-202)
    paragraphs = present_alt(paragraphs, report, is_added)
    if [p.locator for p in paragraphs] != [b.provenance.locator for b in blocks]:
        raise mismatch(report, APP)
    kept = kept_blocks(report.blocks, report.segments, report.spans)
    texts = translations(report, kept)
    lang = report.profile.target_lang
    diagrams: dict[Any, tuple[Any, Any, dict[str, TranslatedBlock]]] = {}
    changed: set[str] = set()  # the comments parts written to
    for paragraph, block in zip(paragraphs, blocks, strict=True):
        item = texts.get(block.id)
        if isinstance(paragraph, PptxComment):
            text = alt_translation(item)
            if text is not None:
                _write_comment(paragraph.element, text)
                changed.add(paragraph.partname)
            continue
        if isinstance(paragraph, (PptxAlt, PptxLabel)):
            text = alt_translation(item)  # None: it keeps its words
            if text is not None and isinstance(paragraph, PptxAlt):
                paragraph.c_nv_pr.set(paragraph.attr, text)
            elif text is not None:
                write_label(paragraph.values, text)
            continue
        if block.id in kept or (paragraph.kind in _OWN and alt_translation(item) is None):
            continue  # text without a translation keeps its words (CGL-201, CGL-273)
        write_paragraph(paragraph.p, paragraph.part, item, lang)
        if paragraph.kind is BlockKind.DIAGRAM_TEXT and item is not None:
            _, _, written = diagrams.setdefault(paragraph.part, (paragraph.p, paragraph.cache, {}))
            written.setdefault(paragraph.text, item)
    for part, (p, cache, written) in diagrams.items():
        _save_diagram(part, p.getroottree().getroot())
        if cache is not None and write_diagram_cache(cache[1], cache[0], written, lang):
            _save_diagram(*cache)
    out = io.BytesIO()
    presentation.save(out)
    if not changed:
        return out.getvalue()
    # python-pptx keeps a comments part as the bytes it read: the translated ones go in after
    package = ZipPackage(out.getvalue())
    for partname in changed:
        package.changed[partname.lstrip("/")] = etree.tostring(
            comment_parts[partname], xml_declaration=True, encoding="UTF-8", standalone=True
        )
    return package.save()


def _write_comment(element: Any, text: str) -> None:
    """A comment's text in place: a p:text's whole text, or a modern comment's lines in its first
    paragraph, which keeps its settings and its first run's look."""
    if element.tag == f"{{{_PML}}}text":
        element.text = text
        return
    paragraphs = element.findall(qn("a:p"))
    first = paragraphs[0]
    for p in paragraphs[1:]:
        element.remove(p)
    run = first.find(_R)
    rpr = run.find(_RPR) if run is not None else None
    for child in list(first):
        if child.tag in (_R, _BR):
            first.remove(child)
    end = first.find(qn("a:endParaRPr"))
    for n, line in enumerate(text.split("\n")):
        pieces = []
        if n:
            pieces.append(etree.Element(_BR))
        r = etree.Element(_R)
        if rpr is not None:
            r.append(deepcopy(rpr))
        etree.SubElement(r, qn("a:t")).text = line
        pieces.append(r)
        for piece in pieces:
            if end is not None:
                end.addprevious(piece)
            else:
                first.append(piece)
