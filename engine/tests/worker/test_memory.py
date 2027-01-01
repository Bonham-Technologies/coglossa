"""CGL-92: a set's past approved translations through the queued pipeline: imported from TMX,
chosen once per run (the "memory" stage), given to the translators and the reviewer, named in
`llm_call`, shown on a passage that matches exactly, and deleted with the set. CGL-208: one
pair removed on its own."""

import json
import uuid

import pytest
from sqlalchemy import func, select
from sqlalchemy.exc import DBAPIError

from coglossa import catalog, review, service
from coglossa.ingest.pairs import PairsError
from coglossa.memory import MemorySelection, MemoryUnit, Pick, to_bytes
from coglossa.schema import RunStatus
from coglossa.store import memory as memory_store
from coglossa.store import runs, search
from coglossa.store.models import LLMCall, MemoryUnitRow
from coglossa.testing.fake_scorer import FakeScorer
from tests.worker.conftest import drain, make_services, submit, uid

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
    assert set(used) == {*WRITERS, "guide"}
    assert all(used[role][0] == str(exact.id) for role in WRITERS)
    # the guide is given those that share a term with the text (CGL-287)
    assert set(used["guide"]) == {str(u.id) for u in await _units(services.db, project_id)}
    (guide,) = [c for c in report.llm_calls if c.role == "guide"]
    assert set(guide.memory_units) == set(used["guide"])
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


# CGL-287: the guide step --------------------------------------------------------------------


def _guide_requests(fake_backend):
    sent = [
        json.loads(r.messages[1].content.split("INPUT_JSON:", 1)[1]) for r in fake_backend.requests
    ]
    return [p for p in sent if p["task"] == "guide"]


async def test_a_guide_takes_none_when_the_set_has_none_to_give(db, fake_backend, tmp_path):
    """Another language, past translations turned off, or a memory that shares no words."""
    off = make_services(db, fake_backend, tmp_path, memory={"examples": 0})
    await _set_with_memory(db)
    await submit(off, tmp_path, text=TEXT)
    await drain(off)
    svc = make_services(db, fake_backend, tmp_path)
    path = tmp_path / "other.txt"
    path.write_text(TEXT, encoding="utf-8")
    options = service.SubmitOptions(project="novel", target_lang="es", source_lang="fr")
    await service.submit_run(svc.db, svc.storage, svc.queue, svc.cfg, svc.prompts, path, options)
    await submit(svc, tmp_path, text="Bonsoir, madame.", name="third.txt")
    await drain(svc)
    sent = _guide_requests(fake_backend)
    assert len(sent) == 3
    assert all("memory" not in p for p in sent)


async def test_a_reused_guide_reads_no_past_translations(services, tmp_path, monkeypatch):
    await _set_with_memory(services.db)
    await submit(services, tmp_path, text=TEXT)
    await drain(services)

    async def never(*args):
        raise AssertionError("read past translations for a guide that is not drafted")

    monkeypatch.setattr(memory_store, "load_texts", never)
    run_id = uid(
        await submit(services, tmp_path, text=TEXT, name="two.txt", use_project_guide=True)
    )
    await drain(services)
    report = await service.build_report(services.db, run_id)
    assert report.status is RunStatus.COMPLETE


# CGL-287: looking into them -----------------------------------------------------------------

LOOK = [
    ("Le contrat est signé.", "The contract is signed."),
    ("Un Contrat de bail", "A lease contract"),
    ("L'ÉTÉ arrive", "Summer comes"),
    ("Sous contrat", "Under contract"),
    ("Le chat dort.", "The cat sleeps."),
    ("La pluie tombe.", "The rain falls."),
]


async def _look_set(db, units=LOOK, source="fr", target="en"):
    project = await catalog.create_project(db, "novel", target_lang="en", source_lang="fr")
    await _add(db, uid(project.id), units, source, target)
    return uid(project.id)


async def _add(db, project_id, units, source="fr", target="en"):
    async with db.session() as s, s.begin():
        await memory_store.import_units(
            s, project_id, source, target, [MemoryUnit(a, b) for a, b in units]
        )


FR_EN = {"source_lang": "fr", "target_lang": "en"}


@pytest.mark.parametrize(
    ("text", "found"),
    [
        (
            "CONTRAT",
            ["Sous contrat", "Un Contrat de bail", "Le contrat est signé."],
        ),  # newest first
        ("été", ["L'ÉTÉ arrive"]),
        ("ete", ["L'ÉTÉ arrive"]),
        (" rain ", ["La pluie tombe."]),  # in the translation
        ("100%", []),
        ("_", []),
    ],
)
async def test_a_search_finds_words_in_either_side(db, text, found):
    project_id = await _look_set(db)
    result = await catalog.found_in_memory(db, project_id, text, **FR_EN)
    assert (result.units, result.count) == (6, len(found))
    assert [p.source for p in result.pairs] == found


async def test_a_search_lists_the_newest_and_counts_all(db):
    project_id = await _look_set(db, [(f"contrat {i}", f"contract {i}") for i in range(25)])
    result = await catalog.found_in_memory(db, project_id, "contrat", **FR_EN)
    assert (result.count, len(result.pairs)) == (25, catalog.FOUND_PAIRS)
    assert result.pairs[0].source == "contrat 24"


@pytest.mark.parametrize("nothing", [None, "", "  ", "\u0301"])
async def test_without_words_only_the_sets_past_translations_are_counted(db, nothing, monkeypatch):
    project_id = await _look_set(db)

    def never(*args, **kwargs):
        raise AssertionError("searched for nothing")

    monkeypatch.setattr(memory_store, "found_units", never)
    monkeypatch.setattr(memory_store, "units_with_term", never)
    found = await catalog.found_in_memory(db, project_id, nothing, **FR_EN)
    assert (found.units, found.count, found.pairs) == (6, 0, [])
    term = await catalog.term_in_memory(db, project_id, nothing or "", **FR_EN)
    assert (term.units, term.count, term.rendering) == (6, 0, None)


async def test_the_languages_looked_in_are_those_a_run_would_use(db):
    project_id = await _look_set(db, target="pt")
    for target, source, units in (
        ("pt-BR", "fr", 6),
        ("pt", "fr-CA", 6),
        ("pt", None, 6),
        ("en", "fr", 0),
        ("pt", "de", 0),
    ):
        pair = {"source_lang": source, "target_lang": target}
        found = await catalog.found_in_memory(db, project_id, "contrat", **pair)
        term = await catalog.term_in_memory(db, project_id, "contrat", **pair)
        assert found.units == term.units == units
        assert found.count == term.count == (3 if units else 0)


async def test_another_sets_past_translations_are_never_found(db):
    await _look_set(db)
    other = uid((await catalog.create_project(db, "b", target_lang="en", source_lang="fr")).id)
    assert (await catalog.found_in_memory(db, other, "contrat", **FR_EN)).units == 0
    await _add(db, other, [("rien", "nothing")])
    assert (await catalog.found_in_memory(db, other, "contrat", **FR_EN)).count == 0
    assert (await catalog.term_in_memory(db, other, "contrat", **FR_EN)).count == 0
    missing = uuid.uuid4()
    for look in (catalog.found_in_memory, catalog.term_in_memory):
        with pytest.raises(runs.NotFoundError):
            await look(db, missing, "contrat", **FR_EN)


async def test_a_term_its_count_its_rendering_and_some_pairs(db):
    project_id = await _look_set(db, [("Il est tard.", "It is late."), *LOOK])
    term = await catalog.term_in_memory(db, project_id, "contrat", **FR_EN)
    assert (term.count, term.at_least) == (3, False)
    assert term.rendering.model_dump() == {
        "text": "contract",
        "count": 3,
        "of": 3,
        "exact": False,
    }
    assert [p.source for p in term.pairs] == [
        "Sous contrat",
        "Un Contrat de bail",
        "Le contrat est signé.",
    ]
    # the guide's own way of finding a term: accents count
    assert (await catalog.term_in_memory(db, project_id, "ete", **FR_EN)).count == 0
    assert (await catalog.term_in_memory(db, project_id, "été", **FR_EN)).count == 1


async def test_a_term_whose_originals_are_exactly_it(db):
    project_id = await _look_set(
        db,
        [
            ("Straße", "street"),
            ("die  lange Strasse", "the long road"),
            ("STRASSE", "Street"),
            ("Ort", "place"),
        ],
    )
    term = await catalog.term_in_memory(db, project_id, "Straße", **FR_EN)
    assert term.count == 3
    assert (term.rendering.count, term.rendering.of, term.rendering.exact) == (2, 2, True)
    assert term.rendering.text == "Street"  # as the newest writes it
    assert (await catalog.term_in_memory(db, project_id, "lange Straße", **FR_EN)).count == 1


async def test_only_the_newest_that_may_have_a_term_are_looked_through(db, monkeypatch):
    monkeypatch.setattr(catalog, "TERM_UNITS", 2)
    monkeypatch.setattr(memory_store, "_LOOK_BATCH", 1)
    project_id = await _look_set(db, [("Il est tard.", "It is late."), *LOOK])
    term = await catalog.term_in_memory(db, project_id, "contrat", **FR_EN)
    assert (term.count, term.at_least) == (2, True)
    assert term.rendering.of == 2


async def test_past_translations_removed_during_a_search(db):
    project_id = await _look_set(db)
    async with db.session() as s:
        held = await memory_store.held_for(s, project_id, "fr", "en")
        assert held is not None and held.units == 6
    await catalog.remove_memory(db, project_id, "fr", "en")
    async with db.session() as s:
        assert await memory_store.found_units(s, project_id, ("fr", "en"), "chat", limit=5) == (
            0,
            [],
        )
        batches = memory_store.units_with_term(s, project_id, ("fr", "en"), "chat", limit=5)
        assert [b async for b in batches] == []


@pytest.mark.parametrize("text", ["x" * 201, "zz\x00secret", "zz\ud800secret"])
async def test_a_search_of_past_translations_no_text_can_hold_is_refused(db, text):
    project_id = await _look_set(db)
    for look in (catalog.found_in_memory, catalog.term_in_memory):
        with pytest.raises(service.InvalidRequestError) as refused:
            await look(db, project_id, text, **FR_EN)
        assert "secret" not in str(refused.value) and "xxx" not in str(refused.value)


async def test_a_failed_search_of_past_translations_keeps_its_words_private(db, monkeypatch):
    """As the search of passages does (CGL-151), also when it fails part of the way through."""
    project_id = await _look_set(db, [(f"zzsecret {i}", "x") for i in range(3)])

    def hidden(raised):
        error = raised.value
        assert "zzsecret" not in str(error) and error.params is None
        assert error.__suppress_context__ and error.__cause__ is None

    with monkeypatch.context() as broken:
        broken.setattr(search, "_MARKS_SQL", "[")
        for look in (catalog.found_in_memory, catalog.term_in_memory):
            with pytest.raises(DBAPIError) as raised:
                await look(db, project_id, "zzsecret", **FR_EN)
            hidden(raised)
    # the statement starts well and fails at the oldest row, after a batch was read
    real, oldest = memory_store._in_pair, min(u.id for u in await _units(db, project_id))

    def fails_at_the_oldest(*args):
        return (*real(*args), 1 / (MemoryUnitRow.id - oldest) < 2)

    monkeypatch.setattr(memory_store, "_in_pair", fails_at_the_oldest)
    monkeypatch.setattr(memory_store, "_LOOK_BATCH", 1)
    seen = []
    with pytest.raises(DBAPIError) as raised:
        async with db.session() as s:
            async for batch in memory_store.units_with_term(
                s, project_id, ("fr", "en"), "zzsecret", limit=9
            ):
                seen += batch
    hidden(raised)
    assert "22012" in str(raised.value)
