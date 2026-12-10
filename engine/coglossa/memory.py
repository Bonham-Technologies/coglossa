"""Past approved translations (CGL-92): a set's translation memory, imported from TMX files, and
the examples a run takes from it.

A memory belongs to a set and a language pair. Its units are pairs a person approved
elsewhere: an original and its translation. The import reads a TMX file with the reader of
translations made elsewhere (`ingest.pairs.tmx_units`: no DTD, entities or network, a unit at
a time, units over its limits refused), keeps each unit in the two languages once, and counts
the units in other languages, the ones missing a side or longer than `MAX_UNIT_CHARS`, and
the repeats.

A run of a set with a memory for its languages gives each chunk up to `memory.examples` units:
first those whose original is exactly one of the chunk's segments (or the whole chunk), marked
previously approved, then the closest in meaning to a segment, by the cosine of their LaBSE
vectors (the scorer's `/v1/embed`), at `memory.min_similarity` or above, until
`MAX_EXAMPLE_CHARS` of text. Exact matches need no scorer; without one (or with one too old to
embed) the closest ones are skipped, and the selection says why. A unit's vector is kept with
it once made, so each unit is embedded once per embedding model.

"Exactly" compares the texts after `normalize`: Unicode NFC, runs of whitespace as one space,
no space at either end. Case and punctuation count. Where one original has several approved
translations, the newest wins."""

import asyncio
import hashlib
import unicodedata
from collections.abc import Awaitable, Callable, Iterable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

from coglossa.config import MemoryConfig
from coglossa.ingest.pairs import PairsError, Skipped, tmx_units
from coglossa.languages import label
from coglossa.scoring.client import Scorer, ScorerUnavailableError

MAX_UNIT_CHARS = 2_000  # each side of a unit; longer ones are left out and counted
MAX_MEMORY_UNITS = 50_000  # units of one set and language pair
MAX_EXAMPLE_CHARS = 4_000  # the examples' text (originals and translations) in one prompt
EMBED_BATCH = 256  # texts per embedding request, each batch saved before the next
_BLOCK = 4_096  # units compared at a time, so a large memory never becomes one big matrix

NOT_LOOKED_UP = "Closest matches were not looked up"
EXACT_ONLY = "only exact matches were used."


def normalize(text: str) -> str:
    """The text as exact matching compares it: NFC, whitespace runs as one space, trimmed."""
    return " ".join(unicodedata.normalize("NFC", text).split())


def memory_key(text: str) -> str:
    """The SHA-256 of the normalized text, in hex: how a unit is found by its original."""
    return hashlib.sha256(normalize(text).encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class MemoryUnit:
    source: str
    target: str

    @property
    def source_key(self) -> str:
        return memory_key(self.source)

    @property
    def target_key(self) -> str:
        return memory_key(self.target)


@dataclass(frozen=True)
class TmxRead:
    units: list[MemoryUnit]  # in the two languages, each once, in file order
    other_languages: int  # units with no variant in one of the two languages
    left_out: int  # units missing a side, or with a side over MAX_UNIT_CHARS
    repeated: int  # units the file already gave


def too_many(count: int, source_lang: str, target_lang: str, *, limit: int) -> PairsError:
    return PairsError(
        f"a set keeps at most {limit:,} past translations from {label(source_lang)} "
        f"into {label(target_lang)}, and this would make {count:,}: import a smaller file"
    )


def read_tmx(path: Path, *, source_lang: str, target_lang: str, name: str | None = None) -> TmxRead:
    """The units of a TMX file in the two languages. Refused (PairsError, a plain message): a
    file that isn't TMX or can't be read, one with no unit in the two languages, and one with
    more than MAX_MEMORY_UNITS of them."""
    units: list[MemoryUnit] = []
    seen: set[tuple[str, str]] = set()
    other = left_out = repeated = 0
    for unit in tmx_units(path, source_lang=source_lang, target_lang=target_lang, name=name):
        if unit is Skipped.OTHER_LANGUAGES:
            other += 1
            continue
        if not isinstance(unit, tuple) or max(len(unit[0]), len(unit[1])) > MAX_UNIT_CHARS:
            left_out += 1
            continue
        found = MemoryUnit(unit[0], unit[1])
        key = (found.source_key, found.target_key)
        if key in seen:
            repeated += 1
            continue
        seen.add(key)
        units.append(found)
        if len(units) > MAX_MEMORY_UNITS:
            raise too_many(len(units), source_lang, target_lang, limit=MAX_MEMORY_UNITS)
    return TmxRead(units=units, other_languages=other, left_out=left_out, repeated=repeated)


# Examples --------------------------------------------------------------------------------------


@dataclass(frozen=True)
class IndexedUnit:
    """A unit a run may take examples from. `id`: the database id, or a bench file's ordinal;
    `vector`: its stored LaBSE vector (little-endian float32), made with `vector_model`."""

    id: str
    source: str
    target: str
    vector: bytes | None = None
    vector_model: str | None = None

    @property
    def source_key(self) -> str:
        return memory_key(self.source)


@dataclass(frozen=True)
class MemoryExample:
    """A unit given to the models with one chunk. `similarity`: None for an exact match, which
    needs none, and is never made up."""

    id: str
    source: str
    target: str
    similarity: float | None
    exact: bool

    def prompt_dump(self) -> dict[str, Any]:
        return {
            "source": self.source,
            "translation": self.target,
            "previously_approved": self.exact,
        }


@dataclass(frozen=True)
class Pick:
    id: str
    similarity: float | None
    exact: bool


@dataclass
class MemorySelection:
    """Each chunk's examples, as ids, similarities and flags (never their text), and why the
    closest matches were not looked up, if they were not."""

    chunks: dict[str, list[Pick]] = field(default_factory=dict)
    skipped: str | None = None

    def dump(self) -> dict[str, Any]:
        return {
            "skipped": self.skipped,
            "chunks": {
                chunk_id: [[p.id, p.similarity, p.exact] for p in picks]
                for chunk_id, picks in self.chunks.items()
                if picks
            },
        }

    @classmethod
    def load(cls, output: dict[str, Any] | None) -> "MemorySelection":
        output = output or {}
        chunks = {
            chunk_id: [Pick(str(i), s, bool(e)) for i, s, e in picks]
            for chunk_id, picks in (output.get("chunks") or {}).items()
        }
        return cls(chunks=chunks, skipped=output.get("skipped"))

    def unit_ids(self) -> set[str]:
        return {p.id for picks in self.chunks.values() for p in picks}

    def examples(self, chunk_id: str, units: dict[str, IndexedUnit]) -> tuple[MemoryExample, ...]:
        """The chunk's examples, leaving out a unit no longer there."""
        return tuple(
            MemoryExample(p.id, u.source, u.target, p.similarity, p.exact)
            for p in self.chunks.get(chunk_id, [])
            if (u := units.get(p.id)) is not None
        )


def chunk_texts(segments: Iterable[Any], chunks: Iterable[Any]) -> list[tuple[str, list[str]]]:
    """Each chunk's id and the texts of its segments, for `choose_examples`: given the
    segments and chunks without the text left as written (`segment.keep.translatable`)."""
    text = {s.id: s.text for s in segments}
    return [(c.id, [text[i] for i in c.segment_ids if i in text]) for c in chunks]


class _Embedder(Protocol):
    async def embed(self, texts: list[str]) -> list[list[float]]: ...


SaveVectors = Callable[[str, list[tuple[str, bytes]]], Awaitable[None]]


def to_bytes(vector: Sequence[float]) -> bytes:
    import numpy as np  # lazily: only a run with a memory needs it

    return np.asarray(vector, dtype="<f4").tobytes()


async def choose_examples(
    scorer: Scorer | None,
    settings: MemoryConfig,
    units: Sequence[IndexedUnit],
    chunks: Iterable[tuple[str, Sequence[str]]],
    *,
    save_vectors: SaveVectors | None = None,
) -> MemorySelection:
    """Each chunk's examples from `units` (oldest first), for chunks given as (id, the texts
    of their segments). Units without a vector from the scorer's current model are embedded
    first, in batches of EMBED_BATCH that `save_vectors(model, [(id, vector)])` keeps."""
    chunk_texts = [(cid, [t for t in texts if t.strip()]) for cid, texts in chunks]
    if settings.examples == 0 or not units:
        return MemorySelection()
    newest: dict[str, IndexedUnit] = {}
    for unit in units:
        newest[unit.source_key] = unit
    exact: dict[str, list[IndexedUnit]] = {}
    for cid, texts in chunk_texts:
        keys = [memory_key(t) for t in [*texts, "\n".join(texts)]]
        exact[cid] = list({u.id: u for k in keys if (u := newest.get(k)) is not None}.values())
    near: dict[str, list[tuple[float, IndexedUnit]]] = {}
    skipped = None
    # an original imported again later: only its newest translation is compared (and embedded),
    # so older ones never take the places of other close matches
    candidates = [u for u in units if newest[u.source_key].id == u.id]
    try:
        near = await _closest(scorer, settings, candidates, chunk_texts, save_vectors)
    except _NotLookedUp as e:
        skipped = f"{NOT_LOOKED_UP}: {e}; {EXACT_ONLY}"
    selection = MemorySelection(skipped=skipped)
    by_id = {u.id: u for u in units}
    for cid, _ in chunk_texts:
        picks = [Pick(u.id, None, True) for u in exact[cid]]
        taken = {p.id for p in picks}
        picks += [
            Pick(u.id, round(sim, 4), False)
            for sim, u in near.get(cid, [])
            # an original imported again later: only its newest translation is an example
            if u.id not in taken and newest[u.source_key].id == u.id
        ]
        selection.chunks[cid] = _within_budget(picks, by_id, settings.examples)
    return selection


def _within_budget(picks: list[Pick], units: dict[str, IndexedUnit], most: int) -> list[Pick]:
    kept: list[Pick] = []
    chars = 0
    for p in picks:
        size = len(units[p.id].source) + len(units[p.id].target)
        if len(kept) == most or chars + size > MAX_EXAMPLE_CHARS:
            continue
        kept.append(p)
        chars += size
    return kept


class _NotLookedUp(Exception):
    """Why the closest matches were not looked up, in plain words."""


async def _closest(
    scorer: Scorer | None,
    settings: MemoryConfig,
    units: Sequence[IndexedUnit],
    chunk_texts: list[tuple[str, list[str]]],
    save_vectors: SaveVectors | None,
) -> dict[str, list[tuple[float, IndexedUnit]]]:
    if scorer is None:
        raise _NotLookedUp("no scorer is set up")
    embed: _Embedder | None = scorer if hasattr(scorer, "embed") else None  # type: ignore[assignment]
    if embed is None:
        raise _NotLookedUp(f"the '{scorer.name}' scorer can't compare meanings")
    try:
        health = await scorer.health()
        model = health.embed_model
        if model is None:
            raise _NotLookedUp("the scorer has no embedding model loaded")
        vectors = {u.id: u.vector for u in units if u.vector and u.vector_model == model}
        missing = [u for u in units if u.id not in vectors]
        for start in range(0, len(missing), EMBED_BATCH):
            batch = missing[start : start + EMBED_BATCH]
            made = [to_bytes(v) for v in await embed.embed([u.source for u in batch])]
            if save_vectors is not None:
                await save_vectors(model, [(u.id, v) for u, v in zip(batch, made, strict=True)])
            vectors.update((u.id, v) for u, v in zip(batch, made, strict=True))
        queries = list(dict.fromkeys(t for _, texts in chunk_texts for t in texts))
        query_vectors = [to_bytes(v) for v in await embed.embed(queries)] if queries else []
    except ScorerUnavailableError as e:
        if e.status in (404, 405):
            raise _NotLookedUp(
                "the scorer service is too old to compare meanings (rebuild the scorer image)"
            ) from e
        raise _NotLookedUp(f"the scorer is unavailable ({e})") from e
    if not queries:
        return {}
    ordered = [vectors[u.id] for u in units]
    best = await asyncio.to_thread(
        _nearest, query_vectors, ordered, settings.examples, settings.min_similarity
    )
    by_query = dict(zip(queries, best, strict=True))
    out: dict[str, list[tuple[float, IndexedUnit]]] = {}
    for cid, texts in chunk_texts:
        top: dict[int, float] = {}
        for text in texts:
            for index, sim in by_query[text]:
                top[index] = max(sim, top.get(index, -1.0))
        ranked = sorted(top.items(), key=lambda item: (-item[1], item[0]))
        out[cid] = [(sim, units[index]) for index, sim in ranked]
    return out


def _nearest(
    queries: list[bytes], units: list[bytes], k: int, floor: float
) -> list[list[tuple[int, float]]]:
    """For each query vector, up to `k` (unit index, cosine) at `floor` or above, best first.
    The units are compared _BLOCK at a time; a vector of another width never matches."""
    import numpy as np  # lazily: only a run with a memory needs it

    width = len(queries[0]) // 4
    q = np.frombuffer(b"".join(queries), dtype="<f4").reshape(len(queries), width)
    best_sims = np.empty((len(queries), 0), dtype=np.float32)
    best_idx = np.empty((len(queries), 0), dtype=np.int64)
    for start in range(0, len(units), _BLOCK):
        block = units[start : start + _BLOCK]
        rows = np.zeros((len(block), width), dtype=np.float32)
        for i, vector in enumerate(block):
            if len(vector) == width * 4:
                rows[i] = np.frombuffer(vector, dtype="<f4")
        sims = q @ rows.T
        sims = np.concatenate([best_sims, sims], axis=1)
        here = np.tile(np.arange(start, start + len(block), dtype=np.int64), (len(queries), 1))
        idx = np.concatenate([best_idx, here], axis=1)
        if sims.shape[1] > k:
            keep = np.argpartition(-sims, k - 1, axis=1)[:, :k]
            sims = np.take_along_axis(sims, keep, axis=1)
            idx = np.take_along_axis(idx, keep, axis=1)
        best_sims, best_idx = sims, idx
    found = []
    for sims_row, idx_row in zip(best_sims, best_idx, strict=True):
        pairs = [
            (int(i), float(min(1.0, s)))
            for s, i in zip(sims_row, idx_row, strict=True)
            if s >= floor
        ]
        found.append(sorted(pairs, key=lambda p: (-p[1], p[0])))
    return found
