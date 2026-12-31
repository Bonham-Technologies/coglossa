"""The translation of each Markdown block, and which can be written back into the file safely
(CGL-280). The same-file download (`coglossa.export.md_file`) and the notice about it
(`coglossa.export.kept`) both ask here, from the run alone, so they can't disagree."""

from collections import Counter
from collections.abc import Iterator, Mapping, Sequence

from coglossa.ingest.markdown import pieces
from coglossa.ingest.markdown_shape import Token, definition, inline, is_plain, outline
from coglossa.schema import Block, BlockKind, Segment, Span
from coglossa.segment.sentences import sentence_gap
from coglossa.text import clean_text

# What a block's text stands behind in the file: one of the ways to write it, for the check that
# it reads back as it is. Any number of # and any list marker read alike.
_BEHIND = {BlockKind.HEADING: "# ", BlockKind.LIST_ITEM: "- "}


def markdown_texts(
    blocks: Sequence[Block], segments: Sequence[Segment], spans: Sequence[Span], lang: str
) -> dict[str, str]:
    """Each block's translation by its id, from the passages that start in it. Two passages are
    joined with what stood between their originals when that holds a line break, so the lines of
    a list, a table or a quote stay apart; else as sentences of the target language."""
    by_id = {seg.id: seg for seg in segments}
    sources = {b.id: b.text for b in blocks}
    texts: dict[str, list[str]] = {}
    ends: dict[str, int] = {}
    for span in spans:
        said = clean_text(span.text).replace("\r\n", "\n").replace("\r", "\n").strip()
        first, last = by_id[span.start], by_id[span.end]
        if not said:
            if span.text.strip():  # only characters no file may hold: never an empty block
                texts.setdefault(first.block_id, [])
            continue
        parts = texts.setdefault(first.block_id, [])
        if parts:
            between = sources[first.block_id][ends[first.block_id] : first.start]
            parts.append(between if "\n" in between else sentence_gap(parts[-1], lang))
        parts.append(said)
        same = first.block_id == last.block_id
        ends[first.block_id] = last.end if same else len(sources[first.block_id])
    return {block_id: "".join(parts) for block_id, parts in texts.items()}


def defined_labels(blocks: Sequence[Block]) -> frozenset[str]:
    """The labels of links the file defines (`[label]: address`)."""
    lines = (line for b in blocks if "]:" in b.text for line in b.text.split("\n"))
    return frozenset(label for line in lines if (label := definition(line)) is not None)


def _joined(
    blocks: Sequence[Block], segments: Sequence[Segment], spans: Sequence[Span]
) -> Iterator[list[Block]]:
    """The blocks that passages over several join, each set of them in order."""
    position = {b.id: n for n, b in enumerate(blocks)}
    by_id = {seg.id: seg for seg in segments}
    first, last = 0, 0
    for span in spans:
        start, end = position[by_id[span.start].block_id], position[by_id[span.end].block_id]
        if start == end:
            continue
        if start > last:
            if last > first:
                yield list(blocks[first : last + 1])
            first = start
        last = max(last, end)
    if last > first:
        yield list(blocks[first : last + 1])


def _reads_alike(kind: BlockKind, source: str, text: str) -> bool:
    """Whether a translation reads back as one block of its original's kind with the outline of
    its lines."""
    if kind in _BEHIND and "\n" in text:
        return False
    before = _BEHIND.get(kind, "")
    if kind is not BlockKind.HEADING:  # in one, only what is inside the line has a meaning
        said = outline(before + text)
        if said is None or said != outline(before + source):
            return False
    read = pieces(before + text)
    # `held`: more space than the original's can make a line code
    held = any(p.held for p in read) and not any(p.held for p in pieces(before + source))
    return [(p.kind, p.text) for p in read] == [(kind, text)] and not held


def unsafe_blocks(
    blocks: Sequence[Block],
    segments: Sequence[Segment],
    spans: Sequence[Span],
    texts: Mapping[str, str],
) -> set[str]:
    """The ids of the blocks whose translation can't take their place: it would read as something
    else, or a link, a label, a tag or a line of code in it is not the original's."""
    labels = defined_labels(blocks)

    def holds(texts: Sequence[str]) -> Counter[Token]:
        return inline("\n\n".join(texts), labels)

    unsafe: set[str] = set()
    joined: set[str] = set()
    for group in _joined(blocks, segments, spans):
        joined |= {b.id for b in group}
        said = [texts[b.id] for b in group if b.id in texts]
        # only paragraphs of plain text may leave one of them empty: the rest have a marker of
        # their own, which would stay behind
        plain = all(
            b.kind is BlockKind.PARAGRAPH and not b.provenance.keep and is_plain(b.text)
            for b in group
        )
        plain = plain and all(_reads_alike(BlockKind.PARAGRAPH, group[0].text, t) for t in said)
        if not plain or holds(said) != holds([b.text for b in group]):
            unsafe |= {b.id for b in group if b.kind is not BlockKind.BREAK}
    for block in blocks:
        text, source = texts.get(block.id), block.text.strip()
        if text is None or text == source or block.id in joined or block.provenance.keep:
            continue
        if not _reads_alike(block.kind, source, text) or holds([text]) != holds([source]):
            unsafe.add(block.id)
    return unsafe
