"""A set's past approved translations in the database (CGL-92): importing them, removing a
pair (CGL-208), choosing the pair a run uses, loading them for a run, keeping their vectors,
finding an exact match, and searching them (CGL-287)."""

import uuid
from collections.abc import AsyncIterator, Sequence
from dataclasses import dataclass

from sqlalchemy import ColumnElement, bindparam, delete, func, not_, or_, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from coglossa.glossary_import import language_rank
from coglossa.memory import MAX_MEMORY_UNITS as MAX_UNITS
from coglossa.memory import IndexedUnit, MemoryUnit, memory_key, too_many
from coglossa.store.db import Database
from coglossa.store.models import MemoryUnitRow
from coglossa.store.search import fold, folded_needle, kept_private, without_jit

_BATCH = 1_000  # rows per insert


def language_key(code: str) -> str:
    """How a pair's language is stored: trimmed, lowercase, with "-" (pt-br)."""
    return code.strip().casefold().replace("_", "-")


@dataclass(frozen=True)
class PairCount:
    source_lang: str
    target_lang: str
    units: int


async def _lock_pair(s: AsyncSession, project_id: uuid.UUID, src: str, tgt: str) -> None:
    """Imports into, and removals of, one pair of one set wait for each other until the
    transaction ends."""
    await s.execute(
        select(
            func.pg_advisory_xact_lock(func.hashtextextended(f"memory:{project_id}:{src}:{tgt}", 0))
        )
    )


async def import_units(
    s: AsyncSession,
    project_id: uuid.UUID,
    source_lang: str,
    target_lang: str,
    units: Sequence[MemoryUnit],
) -> int:
    """Adds the units the set's memory for the pair does not have yet; how many were added.
    Refused (PairsError) when the pair would hold more than MAX_MEMORY_UNITS."""
    src, tgt = language_key(source_lang), language_key(target_lang)
    # imports into one pair of one set wait for each other, so two at once can't both pass the
    # count below and together take the pair past the limit
    await _lock_pair(s, project_id, src, tgt)
    held = await s.scalar(
        select(func.count())
        .select_from(MemoryUnitRow)
        .where(
            MemoryUnitRow.project_id == project_id,
            MemoryUnitRow.source_lang == src,
            MemoryUnitRow.target_lang == tgt,
        )
    )
    added = 0
    rows = [
        {
            "project_id": project_id,
            "source_lang": src,
            "target_lang": tgt,
            "source": u.source,
            "target": u.target,
            "source_key": u.source_key,
            "target_key": u.target_key,
        }
        for u in units
    ]
    for start in range(0, len(rows), _BATCH):
        result = await s.execute(
            pg_insert(MemoryUnitRow)
            .values(rows[start : start + _BATCH])
            .on_conflict_do_nothing(constraint="uq_memory_unit")
            .returning(MemoryUnitRow.id)
        )
        added += len(result.all())
    if (held or 0) + added > MAX_UNITS:
        raise too_many(
            (held or 0) + added, source_lang, target_lang, limit=MAX_UNITS
        )  # the caller rolls back
    return added


async def memory_pairs(s: AsyncSession, project_id: uuid.UUID) -> list[PairCount]:
    rows = await s.execute(
        select(MemoryUnitRow.source_lang, MemoryUnitRow.target_lang, func.count())
        .where(MemoryUnitRow.project_id == project_id)
        .group_by(MemoryUnitRow.source_lang, MemoryUnitRow.target_lang)
        .order_by(MemoryUnitRow.source_lang, MemoryUnitRow.target_lang)
    )
    return [PairCount(src, tgt, n) for src, tgt, n in rows.all()]


async def pick_pair(
    s: AsyncSession, project_id: uuid.UUID, source_lang: str | None, target_lang: str
) -> tuple[str, str] | None:
    """The set's memory pair that serves a run in these languages best (`held_for`)."""
    held = await held_for(s, project_id, source_lang, target_lang)
    return (held.source_lang, held.target_lang) if held is not None else None


async def held_for(
    s: AsyncSession, project_id: uuid.UUID, source_lang: str | None, target_lang: str
) -> PairCount | None:
    """The set's memory pair for these languages, and how many units it has. Languages are
    matched as the glossary import does (the same, else a bare language for a regional one or
    the other way round, never a sibling region). `source_lang` None: any pair into the target
    language."""
    ranked = []
    for pair in await memory_pairs(s, project_id):
        target = language_rank(pair.target_lang, target_lang)
        source = 0 if source_lang is None else language_rank(pair.source_lang, source_lang)
        if target is not None and source is not None:
            ranked.append((source + target, pair.source_lang, pair.target_lang, pair.units))
    return PairCount(*min(ranked)[1:]) if ranked else None


def _in_pair(project_id: uuid.UUID, pair: tuple[str, str]) -> tuple[ColumnElement[bool], ...]:
    return (
        MemoryUnitRow.project_id == project_id,
        MemoryUnitRow.source_lang == pair[0],
        MemoryUnitRow.target_lang == pair[1],
    )


async def remove_pair(
    s: AsyncSession, project_id: uuid.UUID, source_lang: str, target_lang: str
) -> int:
    """Deletes every unit of exactly this pair (stored codes, never a related regional pair);
    how many it deleted. It waits for an import into the pair, and an import waits for it."""
    src, tgt = language_key(source_lang), language_key(target_lang)
    await _lock_pair(s, project_id, src, tgt)
    result = await s.execute(
        delete(MemoryUnitRow).where(*_in_pair(project_id, (src, tgt))).returning(MemoryUnitRow.id)
    )
    return len(result.all())


async def load_units(
    s: AsyncSession, project_id: uuid.UUID, pair: tuple[str, str]
) -> list[IndexedUnit]:
    """The pair's units, oldest first, with their vectors."""
    rows = await s.execute(
        select(
            MemoryUnitRow.id,
            MemoryUnitRow.source,
            MemoryUnitRow.target,
            MemoryUnitRow.embedding,
            MemoryUnitRow.embed_model,
        )
        .where(*_in_pair(project_id, pair))
        .order_by(MemoryUnitRow.id)
    )
    return [IndexedUnit(str(i), src, tgt, vec, model) for i, src, tgt, vec, model in rows.all()]


async def units_by_id(s: AsyncSession, ids: Sequence[str]) -> dict[str, IndexedUnit]:
    """The units with these ids that are still there, without their vectors."""
    wanted = [int(i) for i in ids]
    if not wanted:
        return {}
    rows = await s.execute(
        select(MemoryUnitRow.id, MemoryUnitRow.source, MemoryUnitRow.target).where(
            MemoryUnitRow.id.in_(wanted)
        )
    )
    return {str(i): IndexedUnit(str(i), src, tgt) for i, src, tgt in rows.all()}


async def save_vectors(db: Database, model: str, vectors: list[tuple[str, bytes]]) -> None:
    """Keeps a batch of units' vectors in a transaction of its own. A unit already given one
    by this model (another run of the set got there first) keeps it."""
    if not vectors:
        return
    table = MemoryUnitRow.__table__
    async with db.session() as s, s.begin():
        await s.execute(
            update(table)
            .where(
                table.c.id == bindparam("unit_id"),
                or_(table.c.embedding.is_(None), table.c.embed_model.is_distinct_from(model)),
            )
            .values(embedding=bindparam("vector"), embed_model=model),
            [{"unit_id": int(i), "vector": v} for i, v in vectors],
        )


async def approved_before(
    s: AsyncSession, project_id: uuid.UUID, source_lang: str, target_lang: str, source: str
) -> str | None:
    """The newest approved translation in the set's memory whose original is exactly `source`
    (`coglossa.memory.normalize`), if there is one."""
    pair = await pick_pair(s, project_id, source_lang, target_lang)
    if pair is None or not source.strip():
        return None
    return await s.scalar(
        select(MemoryUnitRow.target)
        .where(*_in_pair(project_id, pair), MemoryUnitRow.source_key == memory_key(source))
        .order_by(MemoryUnitRow.id.desc())
        .limit(1)
    )


# CGL-287: looking into past translations -------------------------------------------------------

Texts = tuple[str, str, str]  # a unit's id, original and translation
_LOOK_BATCH = 1_000  # rows read at a time
_TEXTS = (MemoryUnitRow.id, MemoryUnitRow.source, MemoryUnitRow.target)


async def load_texts(s: AsyncSession, project_id: uuid.UUID, pair: tuple[str, str]) -> list[Texts]:
    """The pair's units, newest first, without their vectors."""
    rows = await s.execute(
        select(*_TEXTS).where(*_in_pair(project_id, pair)).order_by(MemoryUnitRow.id.desc())
    )
    return [(str(i), source, target) for i, source, target in rows.all()]


async def found_units(
    s: AsyncSession, project_id: uuid.UUID, pair: tuple[str, str], needle: str, *, limit: int
) -> tuple[int, list[Texts]]:
    """How many of the pair's units have `needle` (`search.search_needle`'s) in their original
    or translation, ignoring case and accents, and the newest `limit` of them."""
    wanted = folded_needle(needle)
    with kept_private(needle):
        await without_jit(s, needle)
        rows = await s.execute(
            select(*_TEXTS, func.count().over())
            .where(
                *_in_pair(project_id, pair),
                or_(
                    func.strpos(fold(MemoryUnitRow.source), wanted) > 0,
                    func.strpos(fold(MemoryUnitRow.target), wanted) > 0,
                ),
            )
            .order_by(MemoryUnitRow.id.desc())
            .limit(limit)
        )
        found = rows.all()
    return (found[0][3] if found else 0), [(str(i), src, tgt) for i, src, tgt, _ in found]


def _loosely(text: ColumnElement[str]) -> ColumnElement[str]:
    """`fold`ed text with runs of space as one and "ss" for "ß", so that no original
    `scoring.rules.term_in` would find a term in is missed."""
    return func.replace(func.regexp_replace(text, r"\s+", " ", "g"), "ß", "ss")


async def units_with_term(
    s: AsyncSession,
    project_id: uuid.UUID,
    pair: tuple[str, str],
    term: str,
    *,
    limit: int,
    without: bool = False,
) -> AsyncIterator[list[Texts]]:
    """The newest `limit` units whose original may have `term` (whatever its case, accents and
    place in a word: the caller looks closer), or with `without` those that don't, newest first,
    a batch at a time. Read it to its end inside one transaction."""
    has = func.strpos(_loosely(fold(MemoryUnitRow.source)), _loosely(folded_needle(term))) > 0
    with kept_private(term):
        await without_jit(s, term)
        result = await s.stream(
            select(*_TEXTS)
            .where(*_in_pair(project_id, pair), not_(has) if without else has)
            .order_by(MemoryUnitRow.id.desc())
            .limit(limit)
            .execution_options(yield_per=_LOOK_BATCH)
        )
        async for batch in result.partitions():
            yield [(str(i), source, target) for i, source, target in batch]
