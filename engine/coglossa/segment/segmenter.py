from coglossa.ingest.xliff import is_xliff_format
from coglossa.schema import BlockKind, Segment, SourceDocument
from coglossa.segment.sentences import split_sentences

# Segment ids number a document's segments from 1 in reading order: the segment stored at
# ordinal k (0-based, store.runs.save_source) has id segment_id(k + 1). The review's search reads
# a passage's original by ordinal and checks the id against this rule (CGL-151).
SEGMENT_PREFIX = "s"


def segment_id(number: int) -> str:
    return f"{SEGMENT_PREFIX}{number}"


def segment_document(doc: SourceDocument) -> list[Segment]:
    segments: list[Segment] = []
    # a translation tool's XLIFF unit or segment is one passage, never split (CGL-195)
    units = is_xliff_format(doc.format)
    for block in doc.blocks:
        if block.kind is BlockKind.BREAK:
            continue
        # a block left as written (CGL-111) is one segment: code is never split into sentences;
        # so is a pair translated elsewhere (CGL-145): its translation goes with all of it
        whole = (
            units or block.provenance.keep is not None or block.provenance.translation is not None
        )
        spans = [(0, len(block.text))] if whole else split_sentences(block.text)
        for start, end in spans:
            segments.append(
                Segment(
                    id=segment_id(len(segments) + 1),
                    block_id=block.id,
                    start=start,
                    end=end,
                    text=block.text[start:end],
                )
            )
    return segments
