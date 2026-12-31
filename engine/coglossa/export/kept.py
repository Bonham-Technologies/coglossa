"""What keeps its original words in a same-file download, and the notice that names it (CGL-240,
CGL-267, CGL-270, CGL-273, CGL-277, CGL-280).

A paragraph or cell with a passage that has no translation keeps its words, rather than being
left empty; so does a Word or web page paragraph a translation can't be written back into
safely (`word_kept`), and every one that shares a passage with one of those, however long the
chain, so no text is lost or said twice. One whose sentences were all translated in an earlier
one's passage is still left empty: its translation is there.

A Markdown block also keeps its words when its translation would read as something else there, or
has lost a link, a label, a tag or a line of code (`coglossa.export.md_text`). One whose
translation is the same as the original is not named: nothing of it is missing.

A string of a JSON or RESX file with a passage that has no translation keeps its words whole
(CGL-277). A passage never joins two strings, so none is kept for another's sake. The filled-in
XLIFF needs no notice: each of its segments is one passage, left unfilled when that has no
translation."""

from collections import defaultdict
from collections.abc import Iterable, Sequence
from collections.abc import Set as AbstractSet

from coglossa.export.md_text import markdown_texts, unsafe_blocks
from coglossa.ingest.html import HTML_FORMATS
from coglossa.ingest.markdown import MARKDOWN_FORMATS
from coglossa.schema import Block, BlockKind, Flag, FlagCode, Segment, Span

LISTED = 10  # the paragraphs the notice names; it counts the rest
_EXCERPT = 60  # the characters of a paragraph the notice shows
_WORD = "docx"
_STRINGS = frozenset({"json", "resx"})
# What a translation can't be written around, in the formats whose reading marks it (`word_kept`)
_HOLDS = {
    _WORD: "a page number, a cross-reference or a tracked change",
    **dict.fromkeys(  # CGL-270
        HTML_FORMATS,
        "a tag that is not closed, or a link that was not recorded when the file was read",
    ),
    "epub": (  # CGL-281: also a whole chapter, for its encoding or because it is there twice
        "a tag that is not closed, or a link that was not recorded when the file was read, or is "
        "in a chapter that can't be changed safely"
    ),
    **dict.fromkeys(  # CGL-280
        MARKDOWN_FORMATS,
        "the settings at the top of the file, a block of HTML, a link's or a footnote's "
        "definition, or code that is indented or in a list",
    ),
}
# What else than its words a Markdown block's translation changed, when it can't take its place
_CHANGED = "a link, a list, a table or something else besides its words"
# Each format's download, as the Download menu names it (web/src/set/SetHeader.tsx)
_DOWNLOADS = {
    _WORD: "Same file (Word)",
    **dict.fromkeys(HTML_FORMATS, "Same file (web page)"),
    "epub": "EPUB book",
    **dict.fromkeys(MARKDOWN_FORMATS, "Same file (Markdown)"),
    "pptx": "PowerPoint file",
    "xlsx": "Excel file",
    "odt": "OpenDocument text",
    "ods": "OpenDocument spreadsheet",
    "odp": "OpenDocument presentation",
    "json": "App text file (JSON)",
    "resx": "App text file (RESX)",
}
KEPT_FORMATS = frozenset(_DOWNLOADS)
# Text that keeps its words by itself when none of it has a translation (CGL-197, CGL-201, CGL-202)
_ALONE = frozenset(
    {BlockKind.ALT_TEXT, BlockKind.CHART_TEXT, BlockKind.DIAGRAM_TEXT, BlockKind.COMMENT}
)


def _covered(segments: Sequence[Segment], spans: Iterable[Span]) -> Iterable[tuple[Span, set[str]]]:
    """Each passage with the ids of the blocks it covers."""
    order = {seg.id: n for n, seg in enumerate(segments)}
    for span in spans:
        yield span, {seg.block_id for seg in segments[order[span.start] : order[span.end] + 1]}


def _untranslated(
    blocks: Iterable[Block], segments: Sequence[Segment], spans: Iterable[Span]
) -> set[str]:
    """The ids of the paragraphs and cells with a passage that has no translation (CGL-267), but
    for the text read in a picture, and the text that keeps its words by itself (`_ALONE`) when
    none of it was translated: with a part that was, it would be cut short."""
    blank: set[str] = set()
    worded: set[str] = set()
    for span, ids in _covered(segments, spans):
        (worded if span.text.strip() else blank).update(ids)
    return {
        b.id
        for b in blocks
        if b.id in blank
        and not b.provenance.from_picture
        and (b.kind not in _ALONE or b.id in worded)
    }


def kept_blocks(
    blocks: Sequence[Block],
    segments: Sequence[Segment],
    spans: Sequence[Span],
    unsafe: AbstractSet[str] = frozenset(),
) -> set[str]:
    """The ids of the blocks that keep their original words: those marked `word_kept`, those in
    `unsafe`, those with a passage that has no translation, and every block that shares a passage
    with one of them, and so on until none does. A picture's text (CGL-241) is no part of it: the
    picture is not written to."""
    pictures = {b.id for b in blocks if b.provenance.from_picture}
    kept = {b.id for b in blocks if b.provenance.word_kept} | set(unsafe)
    kept |= _untranslated(blocks, segments, spans)
    if not kept:
        return kept
    shared: dict[str, list[set[str]]] = defaultdict(list)  # a block's passages over several
    for _, covered in _covered(segments, spans):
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


def _kind(fmt: str, kept: Sequence[Block]) -> str:
    """What the kept blocks are called: paragraphs, table cells (a spreadsheet's are cells) or
    both; or an app text file's strings."""
    if fmt in _STRINGS:
        return "string" if len(kept) == 1 else "strings"
    cell = "cell" if fmt in ("xlsx", "ods") else "table cell"
    cells = [b.kind is BlockKind.TABLE_CELL for b in kept]
    if len(kept) == 1:
        return cell if cells[0] else "paragraph"
    if any(cells):
        return f"{cell}s" if all(cells) else f"paragraphs and {cell}s"
    return "paragraphs"


def _kept_markdown(
    blocks: Sequence[Block], segments: Sequence[Segment], spans: Sequence[Span], lang: str
) -> tuple[set[str], set[str]]:
    """The ids of a Markdown file's blocks that keep their words, and of those among them whose
    translation can't take their place."""
    texts = markdown_texts(blocks, segments, spans, lang)
    unsafe = unsafe_blocks(blocks, segments, spans, texts)
    same = {b.id for b in blocks if texts.get(b.id) == b.text.strip()}
    return kept_blocks(blocks, segments, spans, unsafe) - same, unsafe


def _why_markdown(fmt: str, kept: Sequence[Block], unsafe: AbstractSet[str], blank: str) -> str:
    """Why these blocks keep their words. `blank`: how one that was not all translated is
    described, empty when there is none."""
    marked = {b.id for b in kept if b.provenance.word_kept}
    changed = unsafe - marked and (len(kept) > 1 or not blank)
    reasons = [
        *[f"holds {_HOLDS[fmt]}"] * bool(marked),
        *[f"has a translation that changed {_CHANGED}"] * bool(changed),
        *[blank] * bool(blank),
    ]
    if len(kept) == 1:
        return f"It {reasons[0]}."
    return f"Each {', '.join(reasons)}, or shares a sentence with one like that."


def kept_notices(
    fmt: str,
    blocks: Sequence[Block],
    segments: Sequence[Segment],
    spans: Sequence[Span],
    target_lang: str = "",
) -> list[Flag]:
    """A document notice naming the paragraphs, table cells and strings a run's same-file download
    leaves in the original language. None for a format without such a download, when there are
    none, or, in a file read before they were marked, for those a translation can't be
    written into. `target_lang` joins a Markdown block's sentences as its download does."""
    if fmt not in KEPT_FORMATS:
        return []
    unsafe: set[str] = set()
    if fmt in MARKDOWN_FORMATS:
        blocks = sorted(blocks, key=lambda b: b.provenance.index)
        ids, unsafe = _kept_markdown(blocks, segments, spans, target_lang)
    else:
        ids = kept_blocks(blocks, segments, spans)
    kept = [b for b in sorted(blocks, key=lambda b: b.provenance.index) if b.id in ids]
    if not kept:
        return []
    one = len(kept) == 1
    named = "; ".join(_named(b) for b in kept[:LISTED])
    if len(kept) > LISTED:
        named += f"; and {len(kept) - LISTED} more"
    held = f"holds something a translation can't be written around, such as {_HOLDS.get(fmt, '')}"
    blank = "has a part that was not translated"
    empty = bool(_untranslated(kept, segments, spans) & ids)
    if fmt in MARKDOWN_FORMATS:
        why = _why_markdown(fmt, kept, unsafe, blank if empty else "")
    elif one:
        why = f"It {held if kept[0].provenance.word_kept else blank}."
    elif fmt in _STRINGS:
        why = f"Each {blank}."
    elif fmt not in _HOLDS:
        why = f"Each {blank}, or shares a sentence with one that does."
    elif empty:
        why = f"Each {held}, {blank}, or shares a sentence with one like that."
    else:
        why = f"Each {held}, or shares a sentence with one that does."
    others = "what was translated" if empty else ("its translation" if one else "their translation")
    return [
        Flag(
            code=FlagCode.KEPT_IN_WORD_FILE if fmt == _WORD else FlagCode.KEPT_IN_SAME_FILE,
            explanation=(
                f"In the {_DOWNLOADS[fmt]} download, {len(kept)} {_kind(fmt, kept)} "
                f"{'keeps its' if one else 'keep their'} original words: {named}. {why} "
                f"The other downloads have {others}."
            ),
            evidence={"blocks": [b.id for b in kept]},
        )
    ]
