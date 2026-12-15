"""CGL-92: a set's past approved translations through the queued pipeline: imported from TMX,
chosen once per run (the "memory" stage), given to the translators and the reviewer, named in
`llm_call`, shown on a passage that matches exactly, and deleted with the set. CGL-208: one
pair removed on its own."""

import pytest
from sqlalchemy import func, select

from coglossa import catalog, review, service
from coglossa.ingest.pairs import PairsError
from coglossa.memory import MemorySelection, Pick, to_bytes
from coglossa.schema import RunStatus
from coglossa.store import memory as memory_store
from coglossa.store import runs
from coglossa.store.models import LLMCall, MemoryUnitRow
from coglossa.testing.fake_scorer import FakeScorer
from tests.worker.conftest import drain, submit, uid

WRITERS = {"translator:literal", "translator:contextual", "reviewer"}


def _tmx(*units: tuple[tuple[str, str], ...]) -> bytes:
    body = "".join(
        "<tu>"
        + "".join(f'<tuv xml:lang="{lang}"><seg>{seg}</seg></tuv>' for lang, seg in u)
        + "</tu>"
        for u in units
    )
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n<!DOCTYPE tmx SYSTEM "tmx14.dtd">\n'
        f'<tmx version="1.4"><header srclang="fr"/><body>{body}</body></tmx>'
    ).encode()


MEMORY = _tmx(
    (("fr", "Le chat dort."), ("en", "The cat is asleep.")),
    (("fr", "Il pleut des cordes."), ("en", "It is pouring.")),
    (("fr", "Bonjour."), ("de", "Hallo.")),
    (("fr", "Vide."), ("en", "")),
)
TEXT = "Le chat dort.\n\nIl pleut."


async def _set_with_memory(db, data=MEMORY):
    project = await catalog.create_project(db, "novel", target_lang="en", source_lang="fr")
    result = await catalog.import_memory(db, uid(project.id), data, "past.tmx")
    return uid(project.id), result


async def _units(db, project_id):
    async with db.session() as s:
        return (
            await s.scalars(
                select(MemoryUnitRow)
                .where(MemoryUnitRow.project_id == project_id)
                .order_by(MemoryUnitRow.id)
            )
        ).all()


async def test_importing_counts_what_it_skipped_and_never_adds_twice(db):
    project_id, first = await _set_with_memory(db)
    assert (first.source_lang, first.target_lang) == ("fr", "en")
    assert (first.added, first.already_there, first.other_languages, first.left_out) == (
        2,
        0,
        1,
        1,
    )
    assert first.units == 2
    again = await catalog.import_memory(db, project_id, MEMORY, "past.tmx")
    assert (again.added, again.already_there, again.units) == (0, 2, 2)
    pairs = await catalog.memory_pairs(db, project_id)
    assert [(p.source_lang, p.target_lang, p.units) for p in pairs] == [("fr", "en", 2)]
    units = await _units(db, project_id)
    assert all(u.embedding is None and u.embed_model is None for u in units)


async def test_an_import_past_the_limit_adds_nothing(db, monkeypatch):
    project = await catalog.create_project(db, "novel", target_lang="en", source_lang="fr")
    monkeypatch.setattr(memory_store, "MAX_UNITS", 1)
    with pytest.raises(PairsError, match="at most 1 past translations"):
        await catalog.import_memory(db, uid(project.id), MEMORY, "past.tmx")
    assert await _units(db, uid(project.id)) == []


async def test_an_import_needs_both_languages_and_a_tmx_file(db):
    project = await catalog.create_project(db, "novel", target_lang="en")
    with pytest.raises(service.InvalidRequestError, match="which language the originals"):
        await catalog.import_memory(db, uid(project.id), MEMORY, "past.tmx")
    with pytest.raises(PairsError, match="is not a TMX file"):
        await catalog.import_memory(db, uid(project.id), b"a,b", "past.csv", source_lang="fr")


async def test_the_pair_a_run_uses_is_matched_as_languages_are(db):
    project_id, _ = await _set_with_memory(db)
    async with db.session() as s:
        assert await memory_store.pick_pair(s, project_id, "fr", "en") == ("fr", "en")
        assert await memory_store.pick_pair(s, project_id, "fr-FR", "en_GB") == ("fr", "en")
        assert await memory_store.pick_pair(s, project_id, None, "en") == ("fr", "en")
        assert await memory_store.pick_pair(s, project_id, "de", "en") is None
        assert await memory_store.pick_pair(s, project_id, "fr", "es") is None


async def test_a_vector_is_kept_once_per_model(db):
    project_id, _ = await _set_with_memory(db)
    unit = (await _units(db, project_id))[0]
    await memory_store.save_vectors(db, "m1", [(str(unit.id), to_bytes([1.0]))])
    await memory_store.save_vectors(db, "m1", [(str(unit.id), to_bytes([2.0]))])
    assert (await _units(db, project_id))[0].embedding == to_bytes([1.0])
    await memory_store.save_vectors(db, "m2", [(str(unit.id), to_bytes([3.0]))])
    saved = (await _units(db, project_id))[0]
    assert (saved.embedding, saved.embed_model) == (to_bytes([3.0]), "m2")
    await memory_store.save_vectors(db, "m2", [])


async def _llm_calls(db, run_id):
    async with db.session() as s:
        return (await s.scalars(select(LLMCall).where(LLMCall.run_id == run_id))).all()


async def test_a_run_gives_the_writers_the_sets_past_translations(services, tmp_path):
    services.scorer = FakeScorer()
    project_id, _ = await _set_with_memory(services.db)
    exact = (await _units(services.db, project_id))[0]
    run_id = uid(await submit(services, tmp_path, text=TEXT))
    await drain(services)
    report = await service.build_report(services.db, run_id)
    assert report.status is RunStatus.COMPLETE
    async with services.db.session() as s:
        stage = await runs.get_stage(s, run_id, "memory")
    assert stage is not None and stage.status == runs.COMPLETE
    assert stage.output["pair"] == ["fr", "en"] and stage.output["skipped"] is None
    picks = stage.output["chunks"]["c1"]
    assert picks[0] == [str(exact.id), None, True]
    # ids, similarities and flags only: never the units' text
    assert "cat" not in str(stage.output) and "chat" not in str(stage.output)
    calls = await _llm_calls(services.db, run_id)
    used = {c.role: c.memory_units for c in calls if c.memory_units}
    assert set(used) == WRITERS
    assert all(ids[0] == str(exact.id) for ids in used.values())
    assert all(c.memory_units is None for c in calls if c.role not in WRITERS)
    assert any(c.memory_units for c in report.llm_calls)
    # each unit's vector was kept for the next run
    assert all(u.embed_model == "fake-labse" for u in await _units(services.db, project_id))


async def test_without_a_scorer_a_run_takes_exact_matches_only(services, tmp_path):
    project_id, _ = await _set_with_memory(services.db)
    run_id = uid(await submit(services, tmp_path, text=TEXT))
    await drain(services)
    report = await service.build_report(services.db, run_id)
    assert report.status is RunStatus.COMPLETE and report.errors == []
    async with services.db.session() as s:
        stage = await runs.get_stage(s, run_id, "memory")
    assert "no scorer is set up" in stage.output["skipped"]
    assert all(sim is None and exact for _, sim, exact in stage.output["chunks"]["c1"])
    units = await _units(services.db, project_id)
    assert all(u.embedding is None for u in units)


async def test_a_run_of_a_set_without_a_memory_records_an_empty_stage(services, tmp_path):
    run_id = uid(await submit(services, tmp_path, text=TEXT))
    await drain(services)
    async with services.db.session() as s:
        stage = await runs.get_stage(s, run_id, "memory")
    assert stage.output == {"pair": None, "skipped": None, "chunks": {}}
    assert all(c.memory_units is None for c in await _llm_calls(services.db, run_id))


async def test_a_passage_matching_an_approved_unit_says_so(services, tmp_path):
    project_id, _ = await _set_with_memory(services.db)
    newer = _tmx((("fr", "Le  chat dort."), ("en", "The cat sleeps.")))
    await catalog.import_memory(services.db, project_id, newer, "newer.tmx")
    run_id = uid(await submit(services, tmp_path, text=TEXT))
    await drain(services)
    page = await review.span_page(services.db, run_id)
    first, second = page.spans
    assert (await review.span_detail(services.db, run_id, uid(first.id))).approved_before == (
        "The cat sleeps."  # the newest of the two
    )
    assert (await review.span_detail(services.db, run_id, uid(second.id))).approved_before is None


async def test_deleting_the_set_deletes_its_memory(services, tmp_path):
    project_id, _ = await _set_with_memory(services.db)
    await service.delete_project(services.db, services.storage, "novel")
    async with services.db.session() as s:
        assert await s.scalar(select(func.count()).select_from(MemoryUnitRow)) == 0


async def _pairs(db, project_id):
    return [
        (p.source_lang, p.target_lang, p.units) for p in await catalog.memory_pairs(db, project_id)
    ]


async def test_removing_a_pair_removes_only_that_pair(db):
    project_id, _ = await _set_with_memory(db)
    await catalog.import_memory(
        db, project_id, _tmx((("fr", "Bonjour."), ("de", "Hallo."))), "de.tmx", target_lang="de"
    )
    await catalog.import_memory(
        db,
        project_id,
        _tmx((("fr", "Bonjour."), ("en-GB", "Hello."))),
        "gb.tmx",
        target_lang="en-GB",
    )
    removed_ids = [str(u.id) for u in await _units(db, project_id) if u.target_lang == "en"]
    assert len(removed_ids) == 2
    result = await catalog.remove_memory(db, project_id, " FR", "En")
    assert (result.source_lang, result.target_lang, result.removed) == ("fr", "en", 2)
    # exact codes only: the regional en-gb pair and the de pair stay
    assert await _pairs(db, project_id) == [("fr", "de", 1), ("fr", "en-gb", 1)]
    async with db.session() as s:
        assert await memory_store.units_by_id(s, removed_ids) == {}
    again = await catalog.remove_memory(db, project_id, "fr", "en")
    assert again.removed == 0
    with pytest.raises(runs.NotFoundError):
        await catalog.remove_memory(db, uid("00000000-0000-0000-0000-000000000000"), "fr", "en")


async def test_a_run_after_removing_a_pair_gets_no_examples_from_it(services, tmp_path):
    services.scorer = FakeScorer()
    project_id, _ = await _set_with_memory(services.db)
    removed_ids = {str(u.id) for u in await _units(services.db, project_id)}
    await catalog.remove_memory(services.db, project_id, "fr", "en")
    run_id = uid(await submit(services, tmp_path, text=TEXT))
    await drain(services)
    report = await service.build_report(services.db, run_id)
    assert report.status is RunStatus.COMPLETE
    async with services.db.session() as s:
        stage = await runs.get_stage(s, run_id, "memory")
    assert stage.output == {"pair": None, "skipped": None, "chunks": {}}
    calls = await _llm_calls(services.db, run_id)
    assert calls and all(c.memory_units is None for c in calls)
    assert not removed_ids & {i for c in calls for i in c.memory_units or ()}
    page = await review.span_page(services.db, run_id)
    first = page.spans[0]
    # before the removal this passage showed "The cat is asleep." (the CGL-92 test above)
    assert (await review.span_detail(services.db, run_id, uid(first.id))).approved_before is None


async def test_a_run_that_chose_examples_before_the_removal_uses_none_of_them(db):
    project_id, _ = await _set_with_memory(db)
    ids = [str(u.id) for u in await _units(db, project_id)]
    selection = MemorySelection(chunks={"c1": [Pick(i, None, True) for i in ids]})
    async with db.session() as s:
        assert len(selection.examples("c1", await memory_store.units_by_id(s, ids))) == 2
    await catalog.remove_memory(db, project_id, "fr", "en")
    async with db.session() as s:
        assert selection.examples("c1", await memory_store.units_by_id(s, ids)) == ()
