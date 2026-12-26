"""Reading an original and its translation uploaded as two files into one document of pairs
(CGL-285). Each file is read as any other is; then the scorer's embedding model says how close
the passages are, and `ingest.align` matches them in order.

Without a scorer that can embed (none set up, one with no embedding model, one older than
`/v1/embed`) nothing is guessed: two files with exactly the same structure are paired by position,
and any others are refused. A scorer that can but doesn't answer is an outage: the reading fails
and can be retried, and is never settled by position."""

import asyncio
import tempfile
from collections.abc import Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol, cast

from coglossa.ingest.align import Match, Side, align
from coglossa.ingest.base import IngestError, file_sha256
from coglossa.ingest.pairs import TWO_FILES_FORMAT
from coglossa.ingest.two_files import (
    MIN_PAIRED,
    ORIGINAL,
    StoredFile,
    TwoFilesError,
    bare_key,
    check_sizes,
    has_letters,
    pair_blocks,
    passages,
    reworded,
    structure,
    unpack,
)
from coglossa.memory import EMBED_BATCH
from coglossa.schema import Block, PairedBy, SourceDocument
from coglossa.scoring.client import Scorer, ScorerUnavailableError
from coglossa.stages.context import StageContext
from coglossa.stages.ocr import read_file

if TYPE_CHECKING:
    import numpy as np

    Array = np.ndarray[Any, Any]

# LaBSE reads about 256 tokens and ignores the rest, so a longer passage is compared by its start
MAX_COMPARED_CHARS = 2000
DOUBTFUL = 0.6  # a passage in a match below this may be half of one: read it with its neighbours

NEEDS_SCORER = (
    "these two files are laid out differently, and matching them needs a scorer that can compare "
    "meanings, which isn't set up here; use files with the same layout, or one file of pairs, or "
    "ask your administrator to set up the scorer"
)
SCORER_DOWN = (
    "the scorer that compares the two files' meanings didn't answer, so they couldn't be matched; "
    "try again in a while"
)


class _Embedder(Protocol):
    async def embed(self, texts: list[str]) -> list[list[float]]: ...


async def read_two_files(
    archive: Path, name: str, ctx: StageContext, scorer: Scorer | None
) -> SourceDocument:
    """The document of pairs of the two files in `archive`. `name`: the original's file name."""
    embedder = await _embedder(scorer)  # first: reading a file may take a model's work
    with tempfile.TemporaryDirectory(prefix="coglossa-") as folder:
        files = await asyncio.to_thread(unpack, archive, Path(folder))
        docs = [await _read(file, ctx) for file in files]
        sha256 = await asyncio.to_thread(file_sha256, archive)
    ours, theirs = sides = [passages(doc) for doc in docs]
    check_sizes(files, sides)
    found = await _by_meaning(embedder, ours, theirs) if embedder is not None else None
    by = PairedBy.MEANING
    if found is None:
        if structure(docs[0]) != structure(docs[1]):
            raise TwoFilesError(NEEDS_SCORER)
        found, by = [Match((k,), (k,), 0.0) for k in range(len(ours))], PairedBy.POSITION
    return SourceDocument(
        source_path=str(archive),
        format=TWO_FILES_FORMAT,
        sha256=sha256,
        blocks=pair_blocks(name, ours, theirs, found, by),
        notices=[
            reworded(notice, file.name)
            for file, doc in zip(files, docs, strict=True)
            for notice in doc.notices
        ],
    )


async def _read(file: StoredFile, ctx: StageContext) -> SourceDocument:
    try:
        return await read_file(file.path, ctx)
    except IngestError as e:  # name the uploaded file, not its safe name, and say which it is
        which = "original" if file.side is ORIGINAL else "translation"
        message = str(e).replace(file.path.name, file.name)
        raise IngestError(f"the {which} couldn't be read: {message}", retryable=e.retryable) from e


async def _embedder(scorer: Scorer | None) -> _Embedder | None:
    """The scorer, when it can compare meanings; None when it can't, whatever is tried."""
    if scorer is None or not hasattr(scorer, "embed"):
        return None
    try:
        health = await scorer.health()
    except ScorerUnavailableError as e:
        raise TwoFilesError(SCORER_DOWN, retryable=True) from e
    return cast(_Embedder, scorer) if health.embed_model is not None else None


class _TooOldError(Exception):
    """The scorer is from before `/v1/embed`."""


async def _by_meaning(
    embedder: _Embedder, ours: Sequence[Block], theirs: Sequence[Block]
) -> list[Match] | None:
    """The matches by similarity; None when the scorer is too old to compare meanings."""
    try:
        a, b = await _sides(embedder, ours, theirs)
        found = await asyncio.to_thread(align, a, b)
        # a passage that found no good match may be half of one, or hold two
        joins = [
            await _join(embedder, side, blocks, places)
            for side, blocks, places in (
                (a, ours, [(m.original, m.similarity) for m in found]),
                (b, theirs, [(m.translation, m.similarity) for m in found]),
            )
        ]
    except _TooOldError:
        return None
    if any(joins):
        found = await asyncio.to_thread(align, a, b)
    _check_same_document(a, b, found)
    return found


async def _sides(
    embedder: _Embedder, ours: Sequence[Block], theirs: Sequence[Block]
) -> tuple[Side, Side]:
    import numpy as np  # lazily: only two files to match need it

    texts = [[b.text for b in blocks] for blocks in (ours, theirs)]
    vectors = await _vectors(embedder, [t for side in texts for t in side if has_letters(t)])
    width = next((len(v) for v in vectors.values()), 1)
    keys: dict[tuple[str, ...], int] = {}
    sides = []
    for side in texts:
        rows = np.zeros((len(side), width), dtype=np.float32)
        codes = np.full(len(side), -1, dtype=np.int64)
        for k, text in enumerate(side):
            if has_letters(text):
                rows[k] = vectors[text]
            else:
                codes[k] = keys.setdefault(bare_key(text), len(keys))
        sides.append(Side(rows, codes, np.zeros_like(rows), np.zeros(len(side), dtype=bool)))
    return sides[0], sides[1]


async def _join(
    embedder: _Embedder,
    side: Side,
    blocks: Sequence[Block],
    matched: Sequence[tuple[tuple[int, ...], float]],
) -> bool:
    """Reads each passage without a good match with its neighbours too (`Side.merged`); whether
    there was any to read."""
    good = {k for places, similarity in matched if similarity >= DOUBTFUL for k in places}
    texts = {
        k: f"{blocks[k].text}\n{blocks[k + 1].text}"
        for k in range(len(blocks) - 1)
        if not {k, k + 1} <= good and side.codes[k] < 0 and side.codes[k + 1] < 0
    }
    vectors = await _vectors(embedder, list(texts.values()), side.vectors.shape[1])
    for k, text in texts.items():
        side.merged[k], side.has_merged[k] = vectors[text], True
    return bool(texts)


async def _vectors(
    embedder: _Embedder, texts: Sequence[str], width: int | None = None
) -> "dict[str, Array]":
    """The unit-length vector of each text's start, each different start asked for once. All of
    them are of one length: `width`, when it is known."""
    import numpy as np

    starts = {t: t[:MAX_COMPARED_CHARS] for t in texts}
    asked = list(dict.fromkeys(starts.values()))
    rows: list[Array] = []
    for begin in range(0, len(asked), EMBED_BATCH):
        some = asked[begin : begin + EMBED_BATCH]
        try:
            batch = np.array(await embedder.embed(some), dtype=np.float32)
        except ScorerUnavailableError as e:
            if e.status in (404, 405):
                raise _TooOldError from e
            raise TwoFilesError(SCORER_DOWN, retryable=True) from e
        except ValueError as e:  # vectors of different lengths: not an answer
            raise TwoFilesError(SCORER_DOWN, retryable=True) from e
        width = width or batch.shape[-1]
        if not width or batch.shape != (len(some), width):
            raise TwoFilesError(SCORER_DOWN, retryable=True)
        batch = np.nan_to_num(batch, posinf=0.0, neginf=0.0)
        rows.extend(batch / np.maximum(np.linalg.norm(batch, axis=1, keepdims=True), 1e-9))
    by_start = dict(zip(asked, rows, strict=True))
    return {t: by_start[start] for t, start in starts.items()}


def _check_same_document(a: Side, b: Side, found: Sequence[Match]) -> None:
    """Refuses two files of which hardly a passage matches, rather than list them whole."""
    lettered = [int((side.codes < 0).sum()) for side in (a, b)]
    shorter = min(lettered)
    of = lettered.index(shorter)
    matched = sum(len((m.original, m.translation)[of]) for m in found if a.codes[m.original[0]] < 0)
    if matched * MIN_PAIRED < shorter:
        raise TwoFilesError(
            f"only {matched:,} of the {shorter:,} passages in the "
            f"{('original', 'translation')[of]} match the other file, so these don't look like "
            "the same document; check that you chose the right two files"
        )
