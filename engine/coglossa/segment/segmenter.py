from coglossa.schema import BlockKind, Segment, SourceDocument
from coglossa.segment.sentences import split_sentences


def segment_document(doc: SourceDocument) -> list[Segment]:
    segments: list[Segment] = []
    for block in doc.blocks:
        if block.kind is BlockKind.BREAK:
            continue
        # a block left as written (CGL-111) is one segment: code is never split into sentences;
        # so is a pair translated elsewhere (CGL-145): its translation goes with all of it
        whole = block.provenance.keep is not None or block.provenance.translation is not None
        spans = [(0, len(block.text))] if whole else split_sentences(block.text)
        for start, end in spans:
            segments.append(
                Segment(
                    id=f"s{len(segments) + 1}",
                    block_id=block.id,
                    start=start,
                    end=end,
                    text=block.text[start:end],
                )
            )
    return segments
