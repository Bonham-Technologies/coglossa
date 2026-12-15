"""CGL-196: the worker runs each stage with the seats of the run's route, and the report names
the models that made the calls."""

import json

from sqlalchemy import select

from coglossa import service
from coglossa.store import runs
from coglossa.store.models import Run
from coglossa.testing.pictures import RED, solid
from tests.conftest import BASE_CONFIG
from tests.worker.conftest import drain, make_services

MODELS = {
    **BASE_CONFIG["models"],
    "gemma": {"backend": "fake", "context_window": 32768},
    "judge-m": {"backend": "fake", "context_window": 32768},
    "guide-m": {"backend": "fake", "context_window": 32768},
    "vision": {"backend": "fake", "context_window": 8192},
    "vision-2": {"backend": "fake", "context_window": 8192},
}
GEMMA_SEAT = {"model": "gemma", "output": "plain", "prompt": "translategemma"}


def _services(db, fake_backend, tmp_path, routes, **roles):
    return make_services(
        db,
        fake_backend,
        tmp_path,
        models=MODELS,
        roles={**BASE_CONFIG["roles"], **roles},
        routes=routes,
    )


async def _upload(svc, name, data, **opts):
    return await service.submit_bytes(
        svc.db,
        svc.storage,
        svc.queue,
        svc.cfg,
        svc.prompts,
        name,
        data,
        service.RunOptions(**opts),
        project="routes",
    )


def _used(report) -> dict[str, set[str]]:
    used: dict[str, set[str]] = {}
    for call in report.llm_calls:
        used.setdefault(call.role, set()).add(call.model)
    return used


async def test_a_routed_run_uses_and_names_its_routes_models(db, fake_backend, tmp_path):
    svc = _services(
        db,
        fake_backend,
        tmp_path,
        [{"name": "african", "target": ["ha"], "roles": {"literal_translator": GEMMA_SEAT}}],
    )
    run_id = await _upload(
        svc, "a.txt", b"Le chat dort. Il pleut.", source_lang="fr", target_lang="ha"
    )
    await drain(svc)
    report = await service.build_report(svc.db, run_id)
    assert _used(report)["translator:literal"] == {"gemma"}
    assert report.config.roles["translator:literal"] == "gemma"
    assert report.config.route == "african"
    assert report.config.profile_route is None
    assert "translategemma" in report.config.prompt_versions
    async with svc.db.session() as s:
        rows = {r.stage: r for r in await runs.stage_rows(s, run_id) if not r.chunk_id}
    assert "ocr_model" not in rows["ingest"].output  # nothing was read from pictures


async def test_a_run_without_routes_records_what_it_did(db, fake_backend, tmp_path):
    svc = make_services(db, fake_backend, tmp_path)
    run_id = await _upload(svc, "a.txt", b"Il pleut.", source_lang="fr", target_lang="en")
    await drain(svc)
    report = await service.build_report(svc.db, run_id)
    assert set(json.loads(report.model_dump_json())["config"]) == {
        "hash",
        "roles",
        "prompt_versions",
        "scorer",
    }
    async with svc.db.session() as s:
        rows = {r.stage: r for r in await runs.stage_rows(s, run_id) if not r.chunk_id}
    assert set(rows["ingest"].output) == {"errors", "notices", "segments", "chunks"}
    assert rows["profile"].output == {"errors": []}


async def test_a_detected_source_routes_the_stages_after_profiling(db, fake_backend, tmp_path):
    fake_backend.script(
        "profile",
        json.dumps(
            {
                "source_lang": "pt_BR",
                "mixed_language": False,
                "genre": "other",
                "tone_register": "neutral",
            }
        ),
    )
    svc = _services(
        db,
        fake_backend,
        tmp_path,
        [
            {
                "name": "from-pt",
                "source": ["pt"],
                "roles": {"profiler_guide": {"model": "guide-m"}, "judge": {"model": "judge-m"}},
            }
        ],
        judge={"model": "model-b"},
    )
    run_id = await _upload(svc, "a.txt", b"Chove. O gato dorme.", target_lang="en")
    await drain(svc)
    report = await service.build_report(svc.db, run_id)
    used = _used(report)
    assert used["profiler"] == {"model-b"}
    assert used["guide"] == {"guide-m"}
    assert used["judge"] == {"judge-m"}
    assert report.config.roles["profiler"] == "model-b"
    assert report.config.roles["profiler_guide"] == "guide-m"
    assert report.config.roles["judge"] == "judge-m"
    assert report.config.route == "from-pt"
    assert report.config.profile_route == "none"
    # the run's chunks fit the route it might take, so its prompts were recorded at submit
    assert "judge" in report.config.prompt_versions


async def test_a_file_read_once_names_the_model_that_read_it_in_every_language(
    db, fake_backend, tmp_path
):
    svc = _services(
        db,
        fake_backend,
        tmp_path,
        [{"name": "hausa", "target": ["ha"], "roles": {"ocr": {"model": "vision-2"}}}],
        ocr={"model": "vision"},
    )
    first = await _upload(svc, "page.png", solid(RED), source_lang="fr", target_lang="ha")
    await drain(svc)
    async with svc.db.session() as s:
        doc_id = (await runs.get_run(s, first)).document_id
    second = await service.submit_existing(
        svc.db,
        svc.queue,
        svc.cfg,
        svc.prompts,
        doc_id,
        service.RunOptions(source_lang="fr", target_lang="en"),
    )
    await drain(svc)
    one = await service.build_report(svc.db, first)
    two = await service.build_report(svc.db, second)
    assert _used(one)["ocr"] == {"vision-2"}
    assert one.config.roles["ocr"] == "vision-2"
    assert "ocr" not in _used(two)  # it reused the blocks the first run read
    assert two.config.roles["ocr"] == "vision-2"


async def test_a_picture_is_refused_for_a_pair_whose_seats_read_none(db, fake_backend, tmp_path):
    from coglossa.ingest.base import IngestError

    svc = _services(
        db,
        fake_backend,
        tmp_path,
        [{"target": ["ha"], "roles": {"ocr": {"model": "vision"}}}],
    )
    await _upload(svc, "page.png", solid(RED), source_lang="fr", target_lang="ha")
    try:
        await _upload(svc, "page.png", solid(RED), source_lang="fr", target_lang="en")
    except IngestError as e:
        assert "needs OCR" in str(e)
    else:  # pragma: no cover - the assertion above is the test
        raise AssertionError("a picture into en should be refused")


async def test_a_sets_runs_read_a_picture_with_one_reader_whichever_starts_first(
    db, fake_backend, tmp_path
):
    """The runs of a set share one reading of the file and may start in any order: a run whose
    own pair reads no pictures reads it with the reader of the oldest run whose pair has one."""
    svc = _services(
        db,
        fake_backend,
        tmp_path,
        [{"name": "hausa", "target": ["ha"], "roles": {"ocr": {"model": "vision"}}}],
    )
    await _upload(svc, "a.txt", b"Il pleut.", source_lang="fr", target_lang="en")
    await drain(svc)
    hausa = await service.submit_bytes(
        svc.db,
        svc.storage,
        svc.queue,
        svc.cfg,
        svc.prompts,
        "page.png",
        solid(RED),
        service.RunOptions(source_lang="fr", target_lang="ha"),
        project="routes",
        all_languages=True,
    )
    svc.queue.jobs.reverse()  # the run into en, whose pair reads no pictures, starts first
    await drain(svc)
    async with svc.db.session() as s:
        doc_id = (await runs.get_run(s, hausa)).document_id
        pairs = await runs.document_pairs(s, doc_id)
    assert [target for _, target in pairs] == ["ha", "en"]
    async with svc.db.session() as s:
        english = await s.scalar(
            select(Run.id).where(Run.document_id == doc_id, Run.target_lang == "en")
        )
    for run_id in (hausa, english):  # the run into en no longer fails as needing OCR
        report = await service.build_report(svc.db, run_id)
        assert report.config.roles["ocr"] == "vision"
    assert _used(await service.build_report(svc.db, english))["ocr"] == {"vision"}


async def test_a_picture_left_to_profiling_is_read_by_a_route_naming_its_source(
    db, fake_backend, tmp_path
):
    """CGL-214: the only reader sits on a route that names a source; a picture whose source is
    left to profiling is accepted, and read with that route's reader."""
    svc = _services(
        db,
        fake_backend,
        tmp_path,
        [{"name": "amharic", "source": ["am"], "roles": {"ocr": {"model": "vision"}}}],
    )
    run_id = await _upload(svc, "page.png", solid(RED), target_lang="en")
    await drain(svc)
    report = await service.build_report(svc.db, run_id)
    assert _used(report)["ocr"] == {"vision"}
    assert report.config.roles["ocr"] == "vision"


async def test_a_picture_into_a_set_is_read_by_the_one_language_that_can(
    db, fake_backend, tmp_path
):
    """CGL-214: a set where only Hausa's route reads pictures; a picture sent into English and
    every language of the set is accepted, and every run reads it with Hausa's reader."""
    svc = _services(
        db,
        fake_backend,
        tmp_path,
        [{"name": "hausa", "target": ["ha"], "roles": {"ocr": {"model": "vision"}}}],
    )
    await _upload(svc, "a.txt", b"Il pleut.", source_lang="fr", target_lang="ha")
    await drain(svc)
    english = await service.submit_bytes(
        svc.db,
        svc.storage,
        svc.queue,
        svc.cfg,
        svc.prompts,
        "page.png",
        solid(RED),
        service.RunOptions(source_lang="fr", target_lang="en"),
        project="routes",
        all_languages=True,
    )
    await drain(svc)
    async with svc.db.session() as s:
        doc_id = (await runs.get_run(s, english)).document_id
        hausa = await s.scalar(
            select(Run.id).where(Run.document_id == doc_id, Run.target_lang == "ha")
        )
    assert hausa is not None
    for run_id in (english, hausa):
        report = await service.build_report(svc.db, run_id)
        assert report.config.roles["ocr"] == "vision"
    used = [_used(await service.build_report(svc.db, r)).get("ocr") for r in (english, hausa)]
    assert {"vision"} in used  # one of them read it; the other reused that reading


async def test_a_picture_into_a_set_none_of_whose_languages_can_read_it_is_refused(
    db, fake_backend, tmp_path
):
    from coglossa.ingest.registry import PictureNeedsOCRError
    from coglossa.store.models import Document

    svc = _services(
        db,
        fake_backend,
        tmp_path,
        [{"name": "hausa", "target": ["ha"], "roles": {"ocr": {"model": "vision"}}}],
    )
    await _upload(svc, "a.txt", b"Il pleut.", source_lang="fr", target_lang="de")
    await drain(svc)
    try:
        await service.submit_bytes(
            svc.db,
            svc.storage,
            svc.queue,
            svc.cfg,
            svc.prompts,
            "page.png",
            solid(RED),
            service.RunOptions(source_lang="fr", target_lang="en"),
            project="routes",
            all_languages=True,
        )
    except PictureNeedsOCRError as e:
        assert "needs OCR" in str(e)
    else:  # pragma: no cover - the assertion above is the test
        raise AssertionError("no language of the set reads pictures")
    async with svc.db.session() as s:  # nothing of the refused picture is kept
        docs = list(await s.scalars(select(Document)))
    assert [d.filename for d in docs] == ["a.txt"]
    stored = svc.storage.list_prefixes(f"projects/{docs[0].project_id}/documents/")
    assert stored == [str(docs[0].id)]
