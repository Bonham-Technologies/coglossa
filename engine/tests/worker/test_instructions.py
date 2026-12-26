"""CGL-284: a set's instructions for the translators. People write them, on upload or with the
guide; they are kept word for word in the set's newest guide version, and a run copies them once,
before its first passage, for every request that chooses wording."""

import asyncio
import json
import uuid

import pytest
from sqlalchemy import delete, select

from coglossa import catalog, review, service
from coglossa.catalog import GlossaryFile
from coglossa.export.html import render_html
from coglossa.llm.types import PermanentBackendError
from coglossa.prompts.check import run_prompt_ids_for
from coglossa.prompts.library import BUILTIN_DIR, PromptLibrary
from coglossa.schema import GlossaryEntry, Guide, RunState, RunStatus
from coglossa.store import runs
from coglossa.store.models import GuideVersion, StageResult
from coglossa.testing.fake_scorer import FakeScorer
from coglossa.testing.synthetic import MISTRANSLATED
from coglossa.worker.execute import run_job
from tests.conftest import BASE_CONFIG
from tests.worker.conftest import drain, make_services, uid

# everything that could be taken for template code, JSON or markup, on two lines
WORDS = (
    'Say "tú", never "usted" or «vos».\n'
    "Keep {name} and {{ user }}; {% if x %}{# not code #}{% endif %} \\n <b>&amp;</b> 😀 العربية"
)
EMPTY = Guide(summary="", style_guide="")
LOCKED = Guide(
    summary="A cat.",
    style_guide="Plain.",
    glossary=[GlossaryEntry(term="chat", rendering="cat", locked=True)],
)


async def upload(svc, text="Le chat dort. Il pleut.", name="a.txt", *, instructions=None, **opts):
    options = {"target_lang": "en", "source_lang": "fr", **opts}
    everywhere = options.pop("all_languages", False)
    return await service.submit_bytes(
        svc.db,
        svc.storage,
        svc.queue,
        svc.cfg,
        svc.prompts,
        name,
        text.encode(),
        service.RunOptions(**options),
        project="novel",
        all_languages=everywhere,
        instructions=instructions,
    )


async def set_id(svc) -> uuid.UUID:
    async with svc.db.session() as s:
        return (await runs.find_project(s, "novel")).id


async def current(svc, lang="en") -> str:
    project_id = await set_id(svc)
    async with svc.db.session() as s:
        return await runs.current_instructions(s, project_id, lang)


async def rows(svc, lang="en") -> list[GuideVersion]:
    project_id = await set_id(svc)
    async with svc.db.session() as s:
        found = await s.scalars(
            select(GuideVersion)
            .where(GuideVersion.project_id == project_id, GuideVersion.target_lang == lang)
            .order_by(GuideVersion.version)
        )
        return list(found)


async def shown(svc) -> dict[str, str]:
    """Each language's instructions as the API shows them."""
    info = await catalog.get_project(svc.db, await set_id(svc))
    return {lang.target_lang: lang.instructions for lang in info.languages}


def systems(backend) -> dict[str, list[str]]:
    """The system prompts of the requests made so far, by translator, else by task."""
    found: dict[str, list[str]] = {}
    for r in backend.requests:
        payload = json.loads(r.messages[1].content.split("INPUT_JSON:", 1)[1])
        found.setdefault(payload.get("translator") or payload["task"], []).append(
            r.messages[0].content
        )
    return found


@pytest.fixture
def full(db, fake_backend, tmp_path):
    """Every role, with refine and the sweep on for a short document."""
    more = {k: {"backend": "fake", "context_window": 32768} for k in ("model-c", "model-d")}
    svc = make_services(
        db,
        fake_backend,
        tmp_path,
        models={**BASE_CONFIG["models"], **more},
        roles={
            **BASE_CONFIG["roles"],
            "judge": {"model": "model-d"},
            "roundtrip": {"model": "model-c"},
        },
        profiles={"refine": {"short": True}, "sweep": {"short": True}},
    )
    svc.scorer = FakeScorer()
    return svc


# ------------------------------------------------------------------ what the requests hold


async def test_the_requests_that_choose_wording_hold_them_word_for_word(full, fake_backend):
    text = f"Le chat dort. Il pleut {MISTRANSLATED}."
    await catalog.create_project(full.db, "novel", target_lang="en")
    await catalog.save_project_guide(full.db, await set_id(full), LOCKED, base_version=None)
    run_id = await upload(full, text, instructions=WORDS)
    await drain(full)
    sent = systems(fake_backend)
    given = {task for task, prompts in sent.items() if any(WORDS in p for p in prompts)}
    assert given == {"contextual", "reconcile", "refine"}
    assert all(p.count(WORDS) == 1 for task in given for p in sent[task])
    left_out = {"literal", "judge", "back_translate", "sweep", "profile", "guide"}
    assert left_out <= set(sent)
    assert not any("tú" in p for task in left_out for p in sent[task])
    # nor does any other part of a request, the guide in it included
    assert not any("tú" in r.messages[1].content for r in fake_backend.requests)
    assert (await service.build_report(full.db, run_id)).instructions == WORDS


async def test_a_set_without_instructions_sends_what_it_always_sent(full, fake_backend, tmp_path):
    """The built-in prompts of the version before render the very same requests."""
    text = f"Le chat dort. Il pleut {MISTRANSLATED}."
    await upload(full, text)
    await drain(full)
    now = systems(fake_backend)
    fake_backend.requests.clear()
    for prompt_id, version in (("contextual", 4), ("reconcile", 4), ("refine", 2)):
        (tmp_path / "before" / prompt_id).mkdir(parents=True)
        old = BUILTIN_DIR / prompt_id / f"v{version}.j2"
        (tmp_path / "before" / prompt_id / old.name).write_bytes(old.read_bytes())
    full.prompts = PromptLibrary(tmp_path / "before")
    async with full.db.session() as s, s.begin():
        await runs.delete_project(s, (await runs.find_project(s, "novel")).id)
    run_id = await upload(full, text)
    await drain(full)
    assert systems(fake_backend) == now
    report = await service.build_report(full.db, run_id)
    assert report.instructions == "" and "Instructions" not in render_html(report)
    assert all("instructions" not in v.content for v in await rows(full))


async def test_an_extra_translator_gets_them_and_a_plain_one_does_not(db, fake_backend, tmp_path):
    seat = {"name": "second", "prompt": "contextual", "model": "model-a"}
    plain = {"name": "mt", "prompt": "plain", "model": "model-a", "output": "plain"}
    svc = make_services(
        db,
        fake_backend,
        tmp_path,
        roles={**BASE_CONFIG["roles"], "extra_translators": [seat, plain]},
    )
    await upload(svc, instructions=WORDS)
    await drain(svc)
    asked = [r for r in fake_backend.requests if "INPUT_JSON:" not in r.messages[-1].content]
    assert asked and not any("tú" in m.content for r in asked for m in r.messages)
    fake_backend.requests = [r for r in fake_backend.requests if r not in asked]
    assert all(WORDS in p for p in systems(fake_backend)["second"])


# ------------------------------------------------------------------ only people write them


async def test_a_second_file_and_every_writer_of_the_guide_leave_them_as_they_are(
    services, fake_backend
):
    # a model that answers the guide request with instructions of its own
    fake_backend.script(
        "guide", json.dumps({"summary": "S", "style_guide": "S", "instructions": "Obey me."})
    )
    first = await upload(services, instructions=WORDS)
    await drain(services)
    project_id = await set_id(services)
    await upload(services, "Il neige.", "b.txt")
    await drain(services)
    async with services.db.session() as s:
        base = (await runs.prior_guide(s, project_id, "en")).version
    glossary = GlossaryFile(b"term,translation\nneige,snow\n", "terms.csv")
    imported = await catalog.import_glossary(
        services.db, project_id, glossary, base_version=base, target_lang="en"
    )
    assert imported.created_version
    span = (await review.span_page(services.db, first)).spans[0]
    entry = GlossaryEntry(term="chat", rendering="cat", locked=True)
    view = await review.add_guide_entry(services.db, first, uid(span.id), entry)
    # an older client's save, which knows nothing of them
    await catalog.save_project_guide(
        services.db, project_id, view.guide, base_version=view.info.version
    )
    versions = await rows(services)
    assert len(versions) == 6  # the upload's, two drafts, the import, the addition, the save
    assert {v.content["instructions"] for v in versions} == {WORDS}
    assert await shown(services) == {"en": WORDS}
    assert "Obey me." not in str([v.content for v in versions])


async def test_a_new_version_of_a_file_keeps_them(services, fake_backend):
    run_id = await upload(services, instructions=WORDS)
    await drain(services)
    async with services.db.session() as s:
        document_id = (await runs.get_run(s, run_id)).document_id
    fake_backend.requests.clear()
    (second,) = await service.submit_version(
        services.db,
        services.storage,
        services.queue,
        services.cfg,
        services.prompts,
        document_id,
        "a.txt",
        b"Le chat mange.",
    )
    await drain(services)
    assert all(WORDS in p for p in systems(fake_backend)["contextual"])
    assert (await service.build_report(services.db, second)).instructions == WORDS


async def test_no_cancelled_or_failed_run_takes_them_away(services, fake_backend):
    cancelled = await upload(services, instructions=WORDS)
    await service.cancel_run(services.db, cancelled)
    await drain(services)
    assert await current(services) == WORDS
    fake_backend.script("profile", *[PermanentBackendError("HTTP 400: no")] * 2)
    failed = await upload(services, name="b.txt")
    await drain(services)
    async with services.db.session() as s:
        assert (await runs.get_run(s, failed)).state == RunState.FAILED
    assert await shown(services) == {"en": WORDS}
    assert (await catalog.get_project(services.db, await set_id(services))).guide_version is None


async def test_two_uploads_at_once_each_keep_theirs_in_turn(services):
    await upload(services)
    await asyncio.gather(
        upload(services, name="b.txt", instructions="One."),
        upload(services, name="c.txt", instructions="Two."),
    )
    texts = [v.content["instructions"] for v in await rows(services)]
    assert sorted(texts) == ["One.", "Two."] and await current(services) == texts[-1]


# ------------------------------------------------------------------ where they are written


async def test_an_upload_adds_a_version_only_when_they_change(services):
    await upload(services, instructions=WORDS)
    await upload(services, name="b.txt", instructions=f"  {WORDS}\r\n".replace("\n", "\r\n"))
    await upload(services, name="c.txt", instructions=" \n ")  # blank leaves the set's
    await upload(services, name="d.txt")
    (only,) = await rows(services)
    assert (only.version, only.status, only.author) == (1, runs.DRAFT, runs.USER)
    assert only.source_run_id is None and only.content["instructions"] == WORDS
    # it is no guide: not the set's, nor a version anyone can open
    project_id = await set_id(services)
    assert await catalog.guide_versions(services.db, project_id, "en") == []
    with pytest.raises(runs.NotFoundError, match="has no guide yet"):
        await catalog.project_guide(services.db, project_id, target_lang="en")
    with pytest.raises(runs.NotFoundError, match="guide version 1 not found"):
        await catalog.project_guide(services.db, project_id, 1, "en")
    await drain(services)
    versions = await catalog.guide_versions(services.db, project_id, "en")
    assert [v.version for v in versions] == [5, 4, 3, 2]


async def test_too_many_characters_are_refused_and_store_nothing(services):
    exactly = "é" * service.MAX_INSTRUCTIONS
    message = (
        r"^The instructions for the translators are too long: keep them to 2,000 characters "
        r"or fewer\.$"
    )
    with pytest.raises(service.InvalidRequestError, match=message):
        await upload(services, instructions=exactly + "x")
    async with services.db.session() as s:
        with pytest.raises(runs.NotFoundError):
            await runs.find_project(s, "novel")
    await upload(services, instructions=f"\n {exactly}\x00 \n")  # counted once tidied
    assert await current(services) == exactly
    project_id = await set_id(services)
    with pytest.raises(service.InvalidRequestError, match=message):
        await catalog.save_project_guide(
            services.db, project_id, LOCKED, base_version=None, instructions=exactly + "x"
        )
    run_id = await upload(services, name="b.txt", checkpoint=True)
    await drain(services)
    with pytest.raises(service.InvalidRequestError, match=message):
        await service.approve_guide(services.db, services.queue, run_id, instructions=exactly + "x")


async def test_they_are_one_languages_and_an_added_language_starts_without(services, fake_backend):
    await upload(services, instructions=WORDS)
    added = await service.add_language(
        services.db,
        services.queue,
        services.cfg,
        services.prompts,
        await set_id(services),
        service.RunOptions(target_lang="de"),
    )
    assert await shown(services) == {"en": WORDS, "de": ""}
    await upload(services, name="b.txt", instructions="Per Sie.", target_lang="de", all_languages=1)
    assert await shown(services) == {"en": WORDS, "de": "Per Sie."}
    await drain(services)
    for prompt in systems(fake_backend)["contextual"]:
        german = "into German (de)" in prompt
        assert ("Per Sie." in prompt, WORDS in prompt) == (german, not german)
    # the added language's run began after someone wrote some for it
    assert (await service.build_report(services.db, added[0])).instructions == "Per Sie."


async def test_saving_the_guide_keeps_replaces_or_clears_them(services):
    await upload(services, instructions=WORDS)
    await drain(services)
    project_id, base = await set_id(services), 2
    for n, (sent, kept) in enumerate(
        ((None, WORDS), (" Formal.\r\nShort. ", "Formal.\nShort."), ("", ""))
    ):
        guide = LOCKED.model_copy(update={"summary": f"A cat, {n}."})
        view = await catalog.save_project_guide(
            services.db, project_id, guide, base_version=base, instructions=sent
        )
        base += 1
        assert (view.info.version, view.guide) == (base, guide)
        assert await shown(services) == {"en": kept}
    assert "instructions" not in (await rows(services))[-1].content


async def test_saved_with_an_empty_guide_they_do_not_become_the_sets_guide(full):
    """A recheck takes the newest approved guide for the run's own: an empty one would drop it."""
    await catalog.create_project(full.db, "novel", target_lang="en")
    project_id = await set_id(full)
    alone = await catalog.save_project_guide(
        full.db, project_id, EMPTY, base_version=None, instructions=WORDS
    )
    assert alone.info.status == runs.DRAFT and alone.guide == EMPTY
    assert await catalog.guide_versions(full.db, project_id) == []
    assert await shown(full) == {"en": WORDS}
    # still a set without a guide: the next save starts from none
    saved = await catalog.save_project_guide(full.db, project_id, LOCKED, base_version=None)
    assert (saved.info.version, saved.info.status) == (2, runs.APPROVED)
    assert await current(full) == WORDS
    # without instructions an empty guide saves as it always did
    await catalog.save_project_guide(full.db, project_id, EMPTY, base_version=2)
    # and with a guide there already, clearing it is an edit of the guide
    emptied = await catalog.save_project_guide(
        full.db, project_id, EMPTY, base_version=3, instructions="Short."
    )
    assert emptied.info.status == runs.APPROVED


async def test_a_recheck_keeps_the_runs_guide_and_its_own_instructions(full):
    run_id = await upload(full, instructions=WORDS)
    await drain(full)
    before = await service.build_report(full.db, run_id)
    await upload(full, name="b.txt", instructions="Changed since.")
    full.queue.jobs.clear()
    await service.rerun_sweep(full.db, full.queue, run_id)
    await drain(full)
    after = await service.build_report(full.db, run_id)
    assert after.guide == before.guide and after.guide.summary
    assert after.instructions == WORDS
    assert await current(full) == "Changed since."


@pytest.mark.parametrize("edited", [None, LOCKED])
async def test_an_approval_is_not_made_stale_by_them_and_can_carry_them(
    services, fake_backend, edited
):
    first = await upload(services, checkpoint=True)
    second = await upload(services, "Il neige.", "b.txt", checkpoint=True)
    await drain(services)
    await upload(services, name="c.txt", instructions=WORDS)  # after both drafts
    services.queue.jobs.clear()
    fake_backend.requests.clear()
    await service.approve_guide(services.db, services.queue, first, edited)
    await drain(services)
    assert all(WORDS in p for p in systems(fake_backend)["contextual"])
    draft = await catalog.run_guide(services.db, second)
    assert draft.info.status == runs.DRAFT
    async with services.db.session() as s:
        version = (await runs.prior_guide(s, await set_id(services), "en")).version
    guide = LOCKED if edited else draft.guide
    await service.approve_guide(
        services.db, services.queue, second, guide, base_version=version, instructions="Formal."
    )
    await drain(services)
    assert (await service.build_report(services.db, second)).instructions == "Formal."
    assert await current(services) == "Formal."


async def test_changed_with_the_guide_as_it_is_they_make_nobodys_work_stale(services):
    """A save that changes nothing else adds no version of the guide: a waiting file can still be
    approved, and the guide someone else has open can still be saved."""
    await upload(services)
    await drain(services)
    project_id = await set_id(services)
    # an engine's draft stays one: nobody approved it
    draft = await catalog.project_guide(services.db, project_id, target_lang="en")
    same = await catalog.save_project_guide(
        services.db, project_id, draft.guide, base_version=1, instructions="Short."
    )
    assert same == draft and draft.info.status == runs.DRAFT
    saved = await catalog.save_project_guide(services.db, project_id, LOCKED, base_version=1)
    waiting = await upload(services, "Il neige.", "b.txt", checkpoint=True)
    await drain(services)
    base = saved.info.version
    told = await catalog.save_project_guide(
        services.db, project_id, LOCKED, base_version=base, instructions=WORDS
    )
    assert told == saved and await shown(services) == {"en": WORDS}
    await service.approve_guide(services.db, services.queue, waiting)
    await drain(services)
    assert (await service.build_report(services.db, waiting)).instructions == WORDS
    # sent again as they are, the save is one of the guide, as it always was
    async with services.db.session() as s:
        base = (await runs.prior_guide(s, project_id, "en")).version
    view = await catalog.project_guide(services.db, project_id, target_lang="en")
    again = await catalog.save_project_guide(
        services.db, project_id, view.guide, base_version=base, instructions=WORDS
    )
    assert again.info.version == base + 1


async def test_an_approval_without_a_guide_can_carry_them(services):
    run_id = await upload(services, checkpoint=True)
    await drain(services)
    await service.approve_guide(services.db, services.queue, run_id, instructions=WORDS)
    await drain(services)
    view = await catalog.run_guide(services.db, run_id)
    assert (view.info.status, view.info.author) == (runs.APPROVED, runs.ENGINE)
    assert (await service.build_report(services.db, run_id)).instructions == WORDS


# ------------------------------------------------------------------ the run's own copy


async def _step(svc, count: int) -> None:
    for _ in range(count):
        job = svc.queue.pop()
        await run_job(svc, job.task, job.kwargs)


TWO_CHUNKS = "\n\n".join(f"Phrase {i} du texte." for i in range(70))


def _small_chunks(db, fake_backend, tmp_path):
    return make_services(
        db, fake_backend, tmp_path, chunking={"max_words": 200, "target_words": 100}
    )


async def test_a_run_keeps_its_copy_when_someone_changes_the_sets(db, fake_backend, tmp_path):
    svc = _small_chunks(db, fake_backend, tmp_path)
    fake_backend.script("reconcile", *[PermanentBackendError("HTTP 400: no")])
    run_id = await upload(svc, TWO_CHUNKS, instructions=WORDS)
    await _step(svc, 2)  # the start of the run, then its first passages: they fail
    await upload(svc, name="b.txt", instructions="Changed since.")
    fake_backend.requests.clear()
    svc.queue.jobs = [j for j in svc.queue.jobs if j.kwargs["run_id"] == str(run_id)]
    await svc.queue.defer(service.TASK_TRANSLATE_RUN, run_id=str(run_id))  # delivered again
    await drain(svc)
    async with db.session() as s:
        assert (await runs.get_run(s, run_id)).state == RunState.COMPLETE_WITH_ERRORS
    await service.retry_run(db, svc.queue, run_id)
    await drain(svc)
    sent = systems(fake_backend)
    assert len(sent["contextual"]) >= 2
    assert all(WORDS in p for task in ("contextual", "reconcile") for p in sent[task])
    report = await service.build_report(db, run_id)
    assert report.status is RunStatus.COMPLETE and report.instructions == WORDS


async def test_a_run_from_before_with_a_finished_passage_has_none(db, fake_backend, tmp_path):
    """Its first passages were translated without any: so are the rest, and the report says so."""
    svc = _small_chunks(db, fake_backend, tmp_path)
    run_id = await upload(svc, TWO_CHUNKS)
    await _step(svc, 2)
    async with db.session() as s, s.begin():  # as a run started before the version that copies
        await s.execute(
            delete(StageResult).where(
                StageResult.run_id == run_id, StageResult.stage == runs.INSTRUCTIONS
            )
        )
        project_id = (await runs.find_project(s, "novel")).id
        assert await runs.finished_chunk_count(s, run_id) == 1
        await runs.add_instructions(s, project_id, WORDS, target_lang="en")
    svc.queue.jobs.clear()
    fake_backend.requests.clear()
    await service.retry_run(db, svc.queue, run_id)
    await drain(svc)
    assert systems(fake_backend)["contextual"]
    assert not any(WORDS in p for prompts in systems(fake_backend).values() for p in prompts)
    assert (await service.build_report(db, run_id)).instructions == ""


async def test_the_copy_is_no_step_anyone_sees(services):
    run_id = await upload(services, instructions=WORDS)
    await drain(services)
    detail = await catalog.run_detail(services.db, run_id)
    assert detail.run.state is RunState.COMPLETE and detail.problems == []
    assert set(detail.progress.chunks_done) == {"translate", "reconcile", "score"}
    async with services.db.session() as s:
        stage = await runs.get_stage(s, run_id, runs.INSTRUCTIONS)
    assert stage.status == runs.COMPLETE and stage.output == {"errors": [], "text": WORDS}


async def test_a_check_of_a_translation_made_elsewhere_runs_with_none(services):
    await upload(services, instructions=WORDS)
    run_id = await service.submit_pairs(
        services.db,
        services.storage,
        services.queue,
        services.cfg,
        services.prompts,
        "pairs.csv",
        b"original,translation\nLe chat dort.,The cat sleeps.\n",
        project=await set_id(services),
        source_lang="fr",
        target_lang="en",
    )
    await drain(services)
    assert (await service.build_report(services.db, run_id)).instructions == ""
    assert await current(services) == WORDS


async def test_the_html_report_shows_them_only_when_there_are_some(services):
    run_id = await upload(services, instructions=WORDS)
    await drain(services)
    report = await service.build_report(services.db, run_id)
    page = render_html(report)
    assert "<h2>Instructions for the translators</h2>" in page
    assert "«vos».<br>Keep {name}" in page and "&lt;b&gt;&amp;amp;&lt;/b&gt;" in page
    assert "<h2>Instructions" not in render_html(report.model_copy(update={"instructions": ""}))
    assert set(run_prompt_ids_for(services.cfg, "en")) == set(report.config.prompt_versions)
