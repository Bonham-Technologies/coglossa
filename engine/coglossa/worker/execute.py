"""Worker job bodies (spec §7.1–§7.3). Each public coroutine is one queue job. Jobs are
idempotent, keyed by (run, stage, chunk) in stage_result: a re-delivered or re-queued job skips
work that already completed. The library stages do the work; this module loads inputs, saves
outputs and moves the run through its lifecycle. No transaction is held across a model call."""

import asyncio
import dataclasses
import functools
import logging
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from sqlalchemy.exc import InterfaceError, OperationalError
from sqlalchemy.ext.asyncio import AsyncSession

from coglossa.concordance import GuideMemory
from coglossa.config import (
    CoglossaConfig,
    ConfigError,
    config_hash,
    read_by_ocr,
    read_by_transcribe,
)
from coglossa.ingest.audio import is_audio_format
from coglossa.ingest.base import IngestError
from coglossa.ingest.pairs import TWO_FILES_FORMAT, made_elsewhere, read_pairs
from coglossa.ingest.two_files import pairing_counts
from coglossa.llm.agent import AgentRunner, CallLog
from coglossa.llm.types import Backend
from coglossa.memory import MemorySelection, choose_examples, chunk_texts
from coglossa.problems import GUIDE_CHANGED_AGAIN
from coglossa.prompts.library import PromptLibrary
from coglossa.schema import (
    TERMINAL_STATES,
    DocumentProfile,
    Entity,
    GlossaryEntry,
    Guide,
    LLMCallRecord,
    PipelineProfile,
    Reliability,
    RunError,
    RunState,
    ScorerHealth,
    SourceDocument,
)
from coglossa.scoring.aggregate import model_diversity
from coglossa.scoring.client import Scorer
from coglossa.scoring.tiers import LanguageTiers
from coglossa.segment.chunking import chunk_segments, compute_run_budget
from coglossa.segment.keep import kept_segment_ids, translatable
from coglossa.segment.segmenter import segment_document
from coglossa.service import (
    TASK_CORRECT_PASSAGE,
    TASK_FINISH_RUN,
    TASK_PROCESS_CHUNK,
    TASK_START_RUN,
    TASK_TRANSLATE_RUN,
    JobQueue,
    ingest_pairing,
    queue_correction,
    run_instructions,
)
from coglossa.stages.chunk import ChunkOutcome, engine_error_outcome, process_chunk
from coglossa.stages.context import StageContext, StageError
from coglossa.stages.correct import CorrectedPassage, corrected_input, translate_corrected
from coglossa.stages.elsewhere import (
    check_chunk,
    given_translations,
    to_translate,
    unlikely_pairs,
)
from coglossa.stages.guide import (
    by_excerpts,
    carry_over,
    excerpt_counts,
    guide_was_built,
    run_guide,
)
from coglossa.stages.ocr import read_file
from coglossa.stages.pair_files import read_two_files
from coglossa.stages.profile import run_profile
from coglossa.stages.sweep import SpanChange, run_sweep
from coglossa.stages.translate import ChunkInput, build_chunk_inputs, with_blocks
from coglossa.storage import Storage, StorageError
from coglossa.store import corrections, outputs, repeats, runs, subtitles, versions
from coglossa.store import memory as memory_store
from coglossa.store.db import Database
from coglossa.store.models import Run, SpanRow, StageResult, utcnow
from coglossa.text import entry_key
from coglossa.versions import plan_carry

log = logging.getLogger("coglossa.worker")

DB_ERRORS: tuple[type[Exception], ...] = (OperationalError, InterfaceError)
RUN_FAILURES: tuple[type[Exception], ...] = (StageError, IngestError, ConfigError, StorageError)
_BEFORE_TRANSLATION = (
    RunState.CREATED,
    RunState.INGESTING,
    RunState.PROFILING,
    RunState.BUILDING_GUIDE,
)
_NEXT_STAGE = {"translate": "reconcile", "reconcile": "score"}
_DONE = (runs.COMPLETE, runs.FAILED)  # a chunk is done when its score row is one of these


@dataclass
class WorkerServices:
    cfg: CoglossaConfig
    db: Database
    storage: Storage
    queue: JobQueue
    backends: dict[str, Backend]
    prompts: PromptLibrary
    tiers: LanguageTiers
    scorer: Scorer | None = None
    scorer_health: ScorerHealth | None = None
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep
    # The hash of the configuration this worker runs with. It is taken when the worker loads its
    # tiers file (build_services), not when a run starts: the worker scores with the table it
    # loaded, so an edit to the file it has not applied yet must read as a change.
    cfg_hash: str = ""

    def __post_init__(self) -> None:
        if not self.cfg_hash:
            self.cfg_hash = config_hash(self.cfg)

    def call_log(self) -> CallLog:
        return CallLog(store_io=self.cfg.audit.store_llm_io)

    def context(
        self,
        calls: CallLog,
        target_lang: str,
        source_lang: str | None = None,
        *,
        instructions: str = "",
    ) -> StageContext:
        """`source_lang`: the run's, once known (CGL-196: the pair picks its route's seats); before
        profiling, the source the run was given, if any. `instructions`: the run's own copy of
        the set's instructions for the translators (CGL-284)."""
        runner = AgentRunner(self.cfg, self.backends, self.prompts, calls, sleep=self.sleep)
        cfg = self.cfg.for_pair(source_lang, target_lang)
        return StageContext(
            cfg=cfg, runner=runner, target_lang=target_lang, instructions=instructions
        )

    async def aclose(self) -> None:
        for backend in self.backends.values():
            await backend.aclose()
        if self.scorer is not None:
            await self.scorer.aclose()
        await self.db.dispose()


class _Stop(Exception):
    """The run cannot continue in this job (failed or cancelled); already recorded."""


def _internal(e: BaseException) -> str:
    return f"internal error: {type(e).__name__}: {e}"


def _cancel_if_requested(run: Run) -> bool:
    """True when the run must stop: a cancel was requested (the state becomes cancelled)."""
    if not run.cancel_requested:
        return False
    if RunState(run.state) not in TERMINAL_STATES:
        run.state = RunState.CANCELLED
        run.finished_at = utcnow()
    return True


def _job[**P](fn: Callable[P, Awaitable[None]]) -> Callable[P, Awaitable[None]]:
    @functools.wraps(fn)
    async def wrapper(*args: P.args, **kwargs: P.kwargs) -> None:
        try:
            await fn(*args, **kwargs)
        except runs.NotFoundError as e:
            log.info("job skipped: %s", e)

    return wrapper


# ---------------------------------------------------------------- run-level stages

Saver = Callable[[AsyncSession], Awaitable[None]]
StageFn = Callable[["WorkerServices", uuid.UUID, CallLog], Awaitable[tuple[dict[str, Any], Saver]]]


async def _stage(
    svc: WorkerServices, run_id: uuid.UUID, name: str, state: RunState, fn: StageFn
) -> dict[str, Any]:
    async with svc.db.session() as s, s.begin():
        run = await runs.get_run(s, run_id, lock=True)
        cancelled = _cancel_if_requested(run)
        done = None if cancelled else await runs.get_stage(s, run_id, name)
        row_id: int | None = None
        if not cancelled and (done is None or done.status != runs.COMPLETE):
            run.state = state
            row_id = (await runs.begin_stage(s, run_id, name)).id
    if cancelled:
        raise _Stop
    if row_id is None:
        assert done is not None
        return done.output or {}
    calls = svc.call_log()
    try:
        output, save = await fn(svc, run_id, calls)
    except DB_ERRORS:
        raise
    except RUN_FAILURES as e:
        # a file that can't be read fails the same way again: no retry is offered (CGL-170)
        unreadable = isinstance(e, IngestError) and not e.retryable
        await _fail_run(svc, run_id, row_id, str(e), calls, name, unreadable=unreadable)
        raise _Stop from e
    except Exception as e:
        log.exception("stage %s failed", name, extra={"run_id": str(run_id), "stage": name})
        await _fail_run(svc, run_id, row_id, _internal(e), calls, name)
        raise _Stop from e
    try:
        async with svc.db.session() as s, s.begin():
            # the run first: `save` may lock its document, which a removal of that version
            # deletes once it has the runs (CGL-293)
            await runs.get_run(s, run_id, lock=True)
            await save(s)
            row = await s.get(StageResult, row_id)
            assert row is not None
            runs.finish_stage(row, output)
            await runs.save_llm_calls(s, run_id, calls.records, stage=name)
    except DB_ERRORS:
        raise
    except Exception as e:
        # the save rolled back; the failure is recorded in a fresh transaction (spec §7.3)
        log.exception("saving stage %s failed", name, extra={"run_id": str(run_id), "stage": name})
        await _fail_run(svc, run_id, row_id, _internal(e), calls, name)
        raise _Stop from e
    log.info("stage complete", extra={"run_id": str(run_id), "stage": name})
    return output


async def _record_failure(run_id: uuid.UUID, record: Callable[[bool], Awaitable[None]]) -> None:
    """Records a failure in a fresh transaction: record(True) saves it with everything the
    failed work produced (the call log, engine_error passages). If that cannot be saved for a
    reason other than the database, record(False) saves the failure alone, so the run never
    stays stranded in its working state."""
    try:
        await record(True)
    except DB_ERRORS:
        raise
    except Exception:
        log.exception("recording a failure in full failed", extra={"run_id": str(run_id)})
        await record(False)


async def _fail_run(
    svc: WorkerServices,
    run_id: uuid.UUID,
    row_id: int,
    message: str,
    calls: CallLog,
    stage: str,
    *,
    unreadable: bool = False,
) -> None:
    async def record(full: bool) -> None:
        async with svc.db.session() as s, s.begin():
            run = await runs.get_run(s, run_id, lock=True)
            row = await s.get(StageResult, row_id)
            assert row is not None
            runs.fail_stage(row, message, unreadable=unreadable)
            await runs.save_llm_calls(s, run_id, calls.records if full else [], stage=stage)
            if RunState(run.state) not in TERMINAL_STATES:
                run.state, run.error, run.finished_at = RunState.FAILED, message, utcnow()

    await _record_failure(run_id, record)


async def _ingest(
    svc: WorkerServices, run_id: uuid.UUID, calls: CallLog
) -> tuple[dict[str, Any], Saver]:
    async with svc.db.session() as s:
        run = await runs.get_run(s, run_id)
        doc = await runs.get_document(s, run.document_id)
        blocks, segments = await runs.load_source(s, doc.id)
        notices = await runs.first_ingest_notices(s, doc.id) if blocks else []
        # CGL-92: a set with past translations into the language keeps room for them
        memory = await _memory_pair(svc, s, doc, run.source_lang, run.target_lang) is not None
        reader = svc.cfg.for_pair(run.source_lang, run.target_lang)
        if not blocks and svc.cfg.routes:
            pairs = await runs.document_pairs(s, doc.id)
            reader = _reader(svc, pairs, reader, heard=is_audio_format(doc.format))
    fresh = not blocks
    read_with: str | None = None
    heard_by: str | None = None
    if fresh:
        async with svc.storage.local_file(doc.storage_key) as path:
            try:
                if doc.format == TWO_FILES_FORMAT:  # an original and its translation (CGL-285)
                    ctx = dataclasses.replace(
                        svc.context(calls, run.target_lang, run.source_lang), cfg=reader
                    )
                    source = await read_two_files(path, doc.filename, ctx, svc.scorer)
                elif made_elsewhere(doc.format):  # pairs translated elsewhere (CGL-145)
                    source = read_pairs(
                        path,
                        source_lang=run.source_lang or "",
                        target_lang=run.target_lang,
                        name=doc.filename,
                    )
                else:  # with an ocr role, pictures of text are read by its model (CGL-160);
                    # with a transcribe role, recordings are heard by its model (CGL-198)
                    ctx = dataclasses.replace(
                        svc.context(calls, run.target_lang, run.source_lang),
                        cfg=reader,
                    )
                    source = await read_file(path, ctx)
                    if svc.cfg.routes:  # the model that read it, if a route chose it (CGL-196)
                        read_with = read_by_ocr(ctx.cfg, source.blocks)
                        heard_by = read_by_transcribe(ctx.cfg, source.blocks)
            except IngestError as e:  # name the uploaded file, not its safe storage key
                message = str(e).replace(path.name, doc.filename)
                raise IngestError(message, retryable=e.retryable) from e
        blocks = [
            b.model_copy(
                update={"provenance": b.provenance.model_copy(update={"source_path": doc.filename})}
            )
            for b in source.blocks
        ]
        source = source.model_copy(update={"source_path": doc.filename, "blocks": blocks})
        segments = segment_document(source)
        notices = source.notices
    else:
        source = SourceDocument(
            source_path=doc.filename, format=doc.format, sha256=doc.sha256, blocks=blocks
        )
    # fits every route the run may take once profiling finds its source (CGL-196)
    budget = compute_run_budget(
        svc.cfg.pre_source_configs(run.source_lang, run.target_lang), memory=memory
    )
    chunks = chunk_segments(source, segments, budget)

    async def save(s: AsyncSession) -> None:
        if fresh:
            await runs.save_source(s, doc.id, source.blocks, segments)
        await runs.save_chunks(s, run_id, chunks)

    # notices: parts of the file left out (CGL-87), shown as document notices, not errors
    output: dict[str, Any] = {
        "errors": [],
        "notices": notices,
        "segments": len(segments),
        "chunks": len(chunks),
    }
    # CGL-285: from the blocks, so a run that reads no file says it too; its floor is this run's
    pairing = pairing_counts(source.blocks, svc.cfg.scoring.alignment_floor)
    if pairing is not None:
        output["pairing"] = pairing.model_dump(mode="json")
    if read_with is not None:
        output["ocr_model"] = read_with
    if heard_by is not None:
        output["transcribe_model"] = heard_by
    return output, save


def _reader(
    svc: WorkerServices,
    pairs: list[tuple[str | None, str]],
    own: CoglossaConfig,
    *,
    heard: bool = False,
) -> CoglossaConfig:
    """CGL-196: the config whose seats read a document's file. Its runs (a set's languages)
    share one reading, and may read it at the same time; so that each reads it with the same
    picture reader, whichever is first, it is the one CoglossaConfig.picture_reader picks for
    their pairs (CGL-214: a route the oldest such pair may take once profiled counts). With
    none, the run's own pair's. `heard`: the file is a recording (CGL-198), so it is the
    speech model CoglossaConfig.audio_reader picks, by the same rule (CGL-252), as the upload
    check does."""
    if heard:
        return svc.cfg.audio_reader(pairs) or own
    return svc.cfg.picture_reader(pairs) or own


async def _profile(
    svc: WorkerServices, run_id: uuid.UUID, calls: CallLog
) -> tuple[dict[str, Any], Saver]:
    async with svc.db.session() as s:
        run = await runs.get_run(s, run_id)
        blocks, segments = await runs.load_source(s, run.document_id)
    readable, _ = translatable(segments, [], blocks)  # never text left as written (CGL-111)
    ctx = svc.context(calls, run.target_lang, run.source_lang)
    profile = await run_profile(
        ctx,
        readable,
        source_lang=run.source_lang,
        pipeline_profile=PipelineProfile(run.pipeline_profile) if run.pipeline_profile else None,
    )
    tier = svc.tiers.tier(profile.source_lang, profile.target_lang)

    async def save(s: AsyncSession) -> None:
        locked = await runs.get_run(s, run_id, lock=True)
        locked.profile = profile.model_dump(mode="json")
        locked.language_tier = tier.value

    output: dict[str, Any] = {"errors": []}
    if svc.cfg.routes:  # the model that profiled, if a route may make it another (CGL-196)
        output["profiler_model"] = ctx.cfg.roles.profiler_guide.model
    return output, save


async def _guide(
    svc: WorkerServices, run_id: uuid.UUID, calls: CallLog
) -> tuple[dict[str, Any], Saver]:
    async with svc.db.session() as s:
        run = await runs.get_run(s, run_id)
        doc = await runs.get_document(s, run.document_id)
        blocks, segments = await runs.load_source(s, doc.id)
        chunks = await runs.load_chunks(s, run_id)
        prior_row = await runs.prior_guide(s, doc.project_id, run.target_lang)
    profile = DocumentProfile.model_validate(run.profile)
    if run.use_project_guide and prior_row is not None:
        # reused as-is: the set guide, which may be a draft of a file translating alongside this
        # one and newer than the latest approved version, so the files share names (CGL-28)
        reused_id, reused_version = prior_row.id, prior_row.version

        async def reuse(s: AsyncSession) -> None:
            (await runs.get_run(s, run_id, lock=True)).guide_version_id = reused_id

        return {"errors": [], "checkpoint": False, "reused_version": reused_version}, reuse
    prior = Guide.model_validate(prior_row.content) if prior_row is not None else None
    built_from = prior_row.version if prior_row is not None else None
    readable, readable_chunks = translatable(segments, chunks, blocks)
    ctx = svc.context(calls, run.target_lang, profile.source_lang)
    past = await _guide_memory(svc, run, doc, profile.source_lang, [x.text for x in readable])
    guide, errors = await run_guide(
        ctx, profile, readable, readable_chunks, prior=prior, memory=past
    )
    excerpts = len(readable_chunks) if by_excerpts(ctx, profile, readable) else 0
    checkpoint = guide_was_built(errors) and (
        run.checkpoint
        if run.checkpoint is not None
        else svc.cfg.profiles.checkpoint.get(profile.pipeline_profile, False)
    )

    async def save(s: AsyncSession) -> None:
        locked = await runs.get_run(s, run_id, lock=True)  # lock order: run, then project
        await runs.lock_project(s, doc.project_id)
        # The files of one set agree on names: the draft is merged onto the project guide as it
        # is now, which may have grown while the model worked (another file's draft, a person's
        # save). Its entries win; the draft adds what is new (CGL-23).
        current = await runs.prior_guide(s, doc.project_id, run.target_lang)
        merged = guide
        if current is not None:
            now = Guide.model_validate(current.content)
            merged = carry_over(now, guide)
            if current.author == runs.USER and current.version != built_from:
                # a person saved the guide while the model worked: their style guide wins
                merged = merged.model_copy(update={"style_guide": now.style_guide})
        version = await runs.add_guide_version(
            s,
            doc.project_id,
            merged,
            target_lang=run.target_lang,
            status=runs.DRAFT,
            author=runs.ENGINE,
            source_run_id=run_id,
            # what a checkpoint approval is measured against
            built_from_version=current.version if current is not None else None,
        )
        locked.guide_version_id = version.id
        if checkpoint:  # in the same transaction: an unapproved draft is never the set guide
            locked.state = RunState.AWAITING_GUIDE_APPROVAL

    return {
        "errors": [e.model_dump() for e in errors],
        "checkpoint": checkpoint,
        "excerpts": excerpt_counts(errors, excerpts),  # CGL-253: how many failed, of how many
    }, save


async def _guide_memory(
    svc: WorkerServices,
    run: Any,
    doc: Any,
    source_lang: str,
    texts: list[str],
) -> GuideMemory | None:
    """CGL-287: the set's past translations that share words with the text, for its guide. The
    whole memory is let go of before the guide's first model call."""
    async with svc.db.session() as s:
        pair = await _memory_pair(svc, s, doc, source_lang, run.target_lang)
        if pair is None:
            return None
        rows = await memory_store.load_texts(s, doc.project_id, pair)
    return await asyncio.to_thread(GuideMemory.build, rows, texts)


async def _memory_pair(
    svc: WorkerServices, s: AsyncSession, doc: Any, source_lang: str | None, target_lang: str
) -> tuple[str, str] | None:
    """The set's memory pair a run of `doc` takes past translations from (CGL-92); None: the
    memory is off, the file was translated elsewhere, or the set has none for the languages."""
    if svc.cfg.memory.examples == 0 or made_elsewhere(doc.format):
        return None
    return await memory_store.pick_pair(s, doc.project_id, source_lang, target_lang)


async def _memory(
    svc: WorkerServices, run_id: uuid.UUID, calls: CallLog
) -> tuple[dict[str, Any], Saver]:
    """CGL-92: each chunk's past translations, chosen once for the run. The stage never fails
    on the scorer: without one that can embed, only exact matches are chosen, and its output
    says why. It holds ids, similarities and flags, never the units' text."""
    async with svc.db.session() as s:
        run = await runs.get_run(s, run_id)
        doc = await runs.get_document(s, run.document_id)
        profile = DocumentProfile.model_validate(run.profile)
        pair = await _memory_pair(svc, s, doc, profile.source_lang, run.target_lang)
        if pair is not None:
            units = await memory_store.load_units(s, doc.project_id, pair)
            blocks, segments = await runs.load_source(s, doc.id)
            chunks = await runs.load_chunks(s, run_id)
            plan = await versions.carry_plan(s, run_id)

    async def nothing(s: AsyncSession) -> None:
        return None

    if pair is None:
        return {"pair": None, **MemorySelection().dump()}, nothing
    readable, readable_chunks = translatable(segments, chunks, blocks)
    if plan is not None:  # nor do the passages kept from an earlier version (CGL-244)
        readable_chunks = plan.to_translate(readable_chunks)
    selection = await choose_examples(
        svc.scorer,
        svc.cfg.memory,
        units,
        # a chunk that is checked, not translated, needs no past translations (CGL-203)
        chunk_texts(readable, to_translate(readable_chunks, readable, blocks)),
        save_vectors=functools.partial(memory_store.save_vectors, svc.db),
    )
    del units  # the vectors go with them, before the chunks are queued
    return {"pair": list(pair), **selection.dump()}, nothing


async def _instructions(
    svc: WorkerServices, run_id: uuid.UUID, calls: CallLog
) -> tuple[dict[str, Any], Saver]:
    """CGL-284: the run's own copy of the set's instructions for the translators, made once,
    before its first passage is translated: every passage, a retry's too, and the report read it
    and never the set's, which a person may change meanwhile. A run with a finished passage that
    has no copy began before there were any, so it has none; nor has a check of a translation
    made elsewhere, which asks no translator."""
    async with svc.db.session() as s:
        run = await runs.get_run(s, run_id)
        doc = await runs.get_document(s, run.document_id)
        text = ""
        if not made_elsewhere(doc.format) and await runs.finished_chunk_count(s, run_id) == 0:
            text = await runs.current_instructions(s, doc.project_id, run.target_lang)

    async def nothing(s: AsyncSession) -> None:
        return None

    return {"errors": [], "text": text}, nothing


async def _carry(
    svc: WorkerServices, run_id: uuid.UUID, calls: CallLog
) -> tuple[dict[str, Any], Saver]:
    """CGL-244: which passages a file's new version keeps from the earlier one, decided once for
    the run against the guide its sweep would enforce now. A run with nothing earlier to keep
    from is an ordinary one. The earlier version is read as it is at one moment: a retry of it
    meanwhile deletes the passages it does again (CGL-271)."""
    async with svc.db.session() as s:
        await s.connection(execution_options={"isolation_level": "REPEATABLE READ"})
        run = await runs.get_run(s, run_id)
        earlier = await versions.earlier_version(s, run)
        if earlier is not None:
            blocks, segments = await runs.load_source(s, run.document_id)
            chunks = await runs.load_chunks(s, run_id)
            guide = await _sweep_guide(s, run)

    async def nothing(s: AsyncSession) -> None:
        return None

    if earlier is None:
        return {"plan": None}, nothing
    # comparing two long files takes a while: off the event loop
    plan = await asyncio.to_thread(plan_carry, earlier, segments, blocks, chunks, guide)

    async def save(s: AsyncSession) -> None:
        await versions.store_carried(s, run_id, plan)

    return {"plan": plan.model_dump(mode="json", exclude={"carried"})}, save


@_job
async def start_run(svc: WorkerServices, run_id: uuid.UUID) -> None:
    async with svc.db.session() as s, s.begin():
        run = await runs.get_run(s, run_id, lock=True)
        cancelled = _cancel_if_requested(run)
        stop = cancelled or RunState(run.state) not in _BEFORE_TRANSLATION
        # translating was committed but the chunk jobs may not all be queued (a crash between)
        resume = not cancelled and run.state in (RunState.TRANSLATING, RunState.SWEEPING)
        if not stop:
            run.started_at = run.started_at or utcnow()
            if svc.scorer_health is not None:
                run.scorer_health = svc.scorer_health.model_dump(mode="json")
            current = svc.cfg_hash
            if run.config_hash != current and await runs.get_stage(s, run_id, "config") is None:
                message = (
                    f"the worker's configuration ({current}) differs from the one this run "
                    f"was submitted with ({run.config_hash}); results reflect the worker's "
                    "configuration"
                )
                row = await runs.begin_stage(s, run_id, "config")
                runs.finish_stage(
                    row, {"errors": [RunError(stage="config", message=message).model_dump()]}
                )
    if resume:
        await translate_run(svc, run_id)
    if stop:
        return
    try:
        await _stage(svc, run_id, "ingest", RunState.INGESTING, _ingest)
        await _stage(svc, run_id, "profile", RunState.PROFILING, _profile)
        guide = await _stage(svc, run_id, "guide", RunState.BUILDING_GUIDE, _guide)
    except _Stop:
        return
    async with svc.db.session() as s, s.begin():
        run = await runs.get_run(s, run_id, lock=True)
        proceed = not _cancel_if_requested(run) and RunState(run.state) in _BEFORE_TRANSLATION
        if proceed:
            if guide.get("checkpoint"):
                run.state = RunState.AWAITING_GUIDE_APPROVAL
                proceed = False
            else:
                run.state = RunState.TRANSLATING
    if proceed:
        await translate_run(svc, run_id)


# ---------------------------------------------------------------- chunks


@_job
async def translate_run(svc: WorkerServices, run_id: uuid.UUID) -> None:
    async with svc.db.session() as s, s.begin():
        run = await runs.get_run(s, run_id, lock=True)
        if _cancel_if_requested(run):
            return
        state = RunState(run.state)
        if state is RunState.TRANSLATING:
            doc = await runs.get_document(s, run.document_id)
            chunks = await runs.load_chunks(s, run_id)
            finished = {
                r.chunk_id
                for r in await runs.stage_rows(s, run_id)
                if r.stage == "score" and r.status in _DONE
            }
    if state is RunState.SWEEPING:
        await _queue_finish(svc, run_id)
    if state is not RunState.TRANSLATING:
        return
    pending = [c.id for c in chunks if c.id not in finished]
    if pending:
        try:  # CGL-92: once per run, before its chunks; a re-delivery reads the stored output
            if doc.replaces_id is not None:  # CGL-244
                await _stage(svc, run_id, versions.STAGE, RunState.TRANSLATING, _carry)
            await _stage(svc, run_id, runs.INSTRUCTIONS, RunState.TRANSLATING, _instructions)
            await _stage(svc, run_id, "memory", RunState.TRANSLATING, _memory)
        except _Stop:
            return
    for chunk_id in pending:
        await svc.queue.defer(
            TASK_PROCESS_CHUNK,
            lock=f"{run_id}:{chunk_id}",
            run_id=str(run_id),
            chunk_id=chunk_id,
        )
    if not pending:
        await _maybe_finish(svc, run_id)


@_job
async def process_chunk_job(svc: WorkerServices, run_id: uuid.UUID, chunk_id: str) -> None:
    async with svc.db.session() as s, s.begin():
        run = await runs.get_run(s, run_id, lock=True)
        if _cancel_if_requested(run):
            return
        state = RunState(run.state)
        done = await runs.get_stage(s, run_id, "score", chunk_id)
        finished = done is not None and done.status in _DONE
        if state is RunState.TRANSLATING and not finished:
            chunks = await runs.load_chunks(s, run_id)
            blocks, segments = await runs.load_source(s, run.document_id)
            guide = await runs.load_guide(s, run.guide_version_id)
            profile = DocumentProfile.model_validate(run.profile)
            tier = Reliability(run.language_tier)
            target_lang = run.target_lang
            stored = await runs.get_stage(s, run_id, "memory")  # CGL-92
            selection = MemorySelection.load(stored.output if stored is not None else None)
            picked = [p.id for p in selection.chunks.get(chunk_id, [])]
            memory_units = await memory_store.units_by_id(s, picked)
            carried = await versions.carried_in_chunk(s, run_id, chunk_id)  # CGL-244
            pairing = ingest_pairing(await runs.get_stage(s, run_id, "ingest"))  # CGL-285
            copied = await runs.get_stage(s, run_id, runs.INSTRUCTIONS)  # CGL-284
            instructions = run_instructions([copied] if copied is not None else [])
            await runs.begin_stage(s, run_id, "translate", chunk_id)
    if state is RunState.SWEEPING:
        await _queue_finish(svc, run_id)
    if state is not RunState.TRANSLATING:
        return
    if finished:
        await _maybe_finish(svc, run_id)
        return

    calls = svc.call_log()

    async def on_stage(stage: str) -> None:
        # With a split chunk this fires once per half; the rows settle when the chunk ends.
        # A late copy of the job (another delivery finished the chunk, or the run moved on)
        # leaves the rows alone, and a stage row that already finished is never reopened.
        following = _NEXT_STAGE[stage]
        async with svc.db.session() as s, s.begin():
            run = await runs.get_run(s, run_id, lock=True)
            score = await runs.get_stage(s, run_id, "score", chunk_id)
            if (
                run.cancel_requested
                or run.state != RunState.TRANSLATING
                or (score is not None and score.status in _DONE)
            ):
                return
            row = await runs.get_stage(s, run_id, stage, chunk_id)
            if row is not None and row.status == runs.RUNNING:
                runs.finish_stage(row, None)
            if await runs.get_stage(s, run_id, following, chunk_id) is None:
                await runs.begin_stage(s, run_id, following, chunk_id)

    ci: ChunkInput | None = None
    ordinal = -1
    given: dict[str, str] = {}
    try:
        ordinal = [c.id for c in chunks].index(chunk_id)
        kept = kept_segment_ids(segments, blocks)  # never a neighbour's context (CGL-111)
        ci = build_chunk_inputs(chunks, segments, kept=kept)[ordinal]
        ci = dataclasses.replace(ci, carried=carried)
        # this chunk's markers and kept text only: building every chunk's for each job is
        # quadratic
        if blocks:
            ci = with_blocks(ci, {b.id: b for b in blocks})
        ci = dataclasses.replace(ci, memory=selection.examples(chunk_id, memory_units))
        given = given_translations(blocks, ci.segments)
        if pairing is not None:
            ci = dataclasses.replace(
                ci, unlikely=unlikely_pairs(blocks, ci.segments, pairing.floor)
            )
        # a translation made elsewhere is checked, not translated (CGL-145, CGL-203)
        if given:
            outcome = await check_chunk(
                svc.context(calls, target_lang, profile.source_lang),
                svc.scorer,
                profile,
                guide,
                ci,
                given,
                tier=tier,
                diverse=model_diversity(svc.cfg.for_pair(profile.source_lang, target_lang)),
                on_stage=on_stage,
            )
        else:
            outcome = await process_chunk(
                svc.context(calls, target_lang, profile.source_lang, instructions=instructions),
                svc.scorer,
                profile,
                guide,
                ci,
                tier=tier,
                diverse=model_diversity(svc.cfg.for_pair(profile.source_lang, target_lang)),
                on_stage=on_stage,
            )
    except DB_ERRORS:
        raise
    except Exception as e:
        log.exception("chunk failed", extra={"run_id": str(run_id), "chunk_id": chunk_id})
        await _fail_chunk(svc, run_id, chunk_id, ci, ordinal, calls, _internal(e), given)
    else:
        try:
            await _save_chunk(svc, run_id, chunk_id, (ordinal, outcome), calls)
        except DB_ERRORS:
            raise
        except Exception as e:
            # the save rolled back; the chunk fails in a fresh transaction (spec §7.3)
            log.exception(
                "saving chunk failed", extra={"run_id": str(run_id), "chunk_id": chunk_id}
            )
            await _fail_chunk(svc, run_id, chunk_id, ci, ordinal, calls, _internal(e), given)
    await _maybe_finish(svc, run_id)


async def _fail_chunk(
    svc: WorkerServices,
    run_id: uuid.UUID,
    chunk_id: str,
    ci: ChunkInput | None,
    ordinal: int,
    calls: CallLog,
    message: str,
    given: dict[str, str] | None = None,
) -> None:
    """Fails the chunk's score row. Spec §7.3: the chunk's passages stay in the report, as
    engine_error passages (a translation made elsewhere shows it, CGL-203). If even that cannot
    be saved, the failure is recorded alone."""
    failed = (ordinal, engine_error_outcome(ci, message, given=given)) if ci is not None else None

    async def record(full: bool) -> None:
        saved, log_ = (failed, calls) if full else (None, svc.call_log())
        await _save_chunk(svc, run_id, chunk_id, saved, log_, error=message)

    await _record_failure(run_id, record)


async def _save_chunk(
    svc: WorkerServices,
    run_id: uuid.UUID,
    chunk_id: str,
    saved: tuple[int, ChunkOutcome] | None,
    calls: CallLog,
    *,
    error: str | None = None,
) -> None:
    """Replaces the chunk's outputs with `saved` (ordinal, outcome) and settles its stage rows
    in one transaction: `error` fails the score row, otherwise it completes with the outcome.
    A late copy of the job (another delivery already finished the chunk, or the run has moved
    on) only logs its model calls: a finished chunk's results are never overwritten."""
    async with svc.db.session() as s, s.begin():
        run = await runs.get_run(s, run_id, lock=True)
        await runs.save_llm_calls(s, run_id, calls.records, stage="chunk", chunk_id=chunk_id)
        score = await runs.get_stage(s, run_id, "score", chunk_id)
        finished = score is not None and score.status in _DONE
        if finished or run.state != RunState.TRANSLATING:
            log.info(
                "late chunk result discarded", extra={"run_id": str(run_id), "chunk_id": chunk_id}
            )
            return
        if score is None:
            score = await runs.begin_stage(s, run_id, "score", chunk_id)
        if saved is not None:
            ordinal, outcome = saved
            await outputs.delete_chunk_outputs(s, run_id, [chunk_id])
            await outputs.save_chunk_outcome(s, run_id, ordinal, outcome)
        if error is not None:
            runs.fail_stage(score, error)
            return
        assert saved is not None
        for stage in ("translate", "reconcile"):
            row = await runs.get_stage(s, run_id, stage, chunk_id)
            if row is not None and row.status == runs.RUNNING:
                runs.finish_stage(row, None)
        runs.finish_stage(score, saved[1].model_dump(mode="json"))


async def _maybe_finish(svc: WorkerServices, run_id: uuid.UUID) -> None:
    async with svc.db.session() as s, s.begin():
        run = await runs.get_run(s, run_id, lock=True)
        ready = not _cancel_if_requested(run) and run.state == RunState.TRANSLATING
        if ready:
            total = await runs.chunk_count(s, run_id)
            ready = await runs.finished_chunk_count(s, run_id) >= total
            if ready:
                run.state = RunState.SWEEPING  # the state change guards against a second finish
    if ready:
        await _queue_finish(svc, run_id)


async def _queue_finish(svc: WorkerServices, run_id: uuid.UUID) -> None:
    """Queues finish_run. Re-delivered jobs call it again when the run is already sweeping, in
    case a crash lost the first one; the queueing lock drops a duplicate and finish_run is
    idempotent."""
    await svc.queue.defer(TASK_FINISH_RUN, lock=f"{run_id}:finish", run_id=str(run_id))


# ---------------------------------------------------------------- sweep and final state


MAX_SWEEP_PASSES = 3  # the first sweep and at most two more for a guide that changed meanwhile


@_job
async def finish_run(svc: WorkerServices, run_id: uuid.UUID) -> None:
    # a rule that changed while the file was swept is swept in with another pass, up to a cap
    for passes in range(1, MAX_SWEEP_PASSES + 1):
        if not await _sweep_and_finish(svc, run_id, passes):
            break


async def _sweep_guide(s: AsyncSession, run: Run) -> Guide:
    """The guide the sweep enforces: the run's own merged onto the set guide as it is now, so a
    rule a person added, changed or unlocked while this file translated applies to it too; the
    run keeps its own summary and style guide (CGL-23)."""
    own = await runs.load_guide(s, run.guide_version_id)
    doc = await runs.get_document(s, run.document_id)
    current = await runs.prior_guide(s, doc.project_id, run.target_lang)
    return own if current is None else carry_over(Guide.model_validate(current.content), own)


def _rules(guide: Guide) -> tuple[list[GlossaryEntry], list[Entity]]:
    """What the sweep enforces: the locked entries, sorted by key so their order does not matter.
    A list, not a dict by key, so a change to either of two entries with one key is still seen."""
    terms = [g for g in guide.glossary if g.locked]
    names = [e for e in guide.entities if e.locked]
    return (
        sorted(terms, key=lambda g: (entry_key(g.term), g.model_dump_json())),
        sorted(names, key=lambda e: (entry_key(e.name), e.model_dump_json())),
    )


async def _sweep_and_finish(svc: WorkerServices, run_id: uuid.UUID, passes: int = 1) -> bool:
    """Sweeps the run and completes it. True when a rule changed during the sweep's model calls:
    the sweep stage is cleared for another pass (up to MAX_SWEEP_PASSES in all; after that the run
    finishes with a note), since the recheck a person starts after adding a
    rule refuses a file that is not complete (CGL-28). The check is made under the run lock that
    completes the run, so a rule saved before a refused recheck is always seen."""
    async with svc.db.session() as s, s.begin():
        run = await runs.get_run(s, run_id, lock=True)
        if _cancel_if_requested(run) or run.state != RunState.SWEEPING:
            return False
        swept = await runs.get_stage(s, run_id, "sweep")
        needed = swept is None or swept.status != runs.COMPLETE
        if needed:
            profile = DocumentProfile.model_validate(run.profile)
            snapshot = CoglossaConfig.model_validate(run.config_snapshot)
            doc = await runs.get_document(s, run.document_id)
            # a translation made elsewhere is checked, never rewritten (CGL-145)
            enabled = snapshot.profiles.sweep.get(
                profile.pipeline_profile, True
            ) and not made_elsewhere(doc.format)
            await runs.begin_stage(s, run_id, "sweep")
            target_lang = run.target_lang
            if enabled:
                stored = await outputs.load_spans(s, run_id)
                _, segments = await runs.load_source(s, run.document_id)
                guide = await _sweep_guide(s, run)
    if needed:
        calls = svc.call_log()
        changes: list[SpanChange] = []
        cleared: list[str] = []
        if enabled:
            errors: list[RunError]
            try:
                result = await run_sweep(
                    svc.context(calls, target_lang, profile.source_lang),
                    profile,
                    guide,
                    stored.spans,
                    segments,
                )
                changes, errors, cleared = result.changes, result.errors, result.cleared
            except DB_ERRORS:
                raise
            except Exception as e:
                log.exception("sweep failed", extra={"run_id": str(run_id), "stage": "sweep"})
                errors = [RunError(stage="sweep", message=_internal(e))]
            output: dict[str, Any] = {
                "errors": [e.model_dump() for e in errors],
                "revised": len(changes),
            }
        else:
            output = {"errors": [], "skipped": True}
        try:
            row_ids = stored.row_ids if changes or cleared else {}
            await _save_sweep(svc, run_id, calls.records, output, changes, row_ids, cleared)
        except DB_ERRORS:
            raise
        except Exception as e:
            # the save rolled back: the run keeps its unswept text and ends with a sweep error
            log.exception("saving the sweep failed", extra={"run_id": str(run_id)})
            message = _internal(e)

            async def record(full: bool) -> None:
                records = calls.records if full else []
                await _save_sweep(svc, run_id, records, None, [], {}, error=message)

            await _record_failure(run_id, record)
    async with svc.db.session() as s, s.begin():
        run = await runs.get_run(s, run_id, lock=True)
        if _cancel_if_requested(run) or run.state != RunState.SWEEPING:
            return False
        if needed and enabled and _rules(await _sweep_guide(s, run)) != _rules(guide):
            if passes < MAX_SWEEP_PASSES:
                await runs.delete_stages(s, run_id, stages=["sweep"])
                return True
            await _note_sweep_cap(s, run_id)
        problems = await runs.total_error_count(s, run_id)
        run.state = RunState.COMPLETE_WITH_ERRORS if problems else RunState.COMPLETE
        run.finished_at = utcnow()
        # CGL-148: subtitles too long to read, from the swept text
        await subtitles.refresh(s, run)
        # CGL-113: the same original translated two ways, in this file or a finished one of its
        # set; whether or not the sweep ran
        await repeats.refresh(s, run)
        # CGL-286: a correction made just before a recheck waited for the run to finish
        waiting = await corrections.translating(s, [run_id])
    for span_id in sorted(waiting):
        await queue_correction(svc.queue, run_id, span_id)
    log.info(
        "run finished after %d sweep pass%s",
        passes,
        "" if passes == 1 else "es",
        extra={"run_id": str(run_id), "state": str(run.state), "sweep_passes": passes},
    )
    return False


async def _note_sweep_cap(s: AsyncSession, run_id: uuid.UUID) -> None:
    """Records on the sweep stage that the last guide change was not applied. A sweep that could
    not be saved already ends the run with an error a retry re-sweeps with the latest guide."""
    row = await runs.get_stage(s, run_id, "sweep")
    if row is None or row.status != runs.COMPLETE:
        return
    output = dict(row.output or {})
    note = RunError(stage="sweep", role="sweep", message=GUIDE_CHANGED_AGAIN)
    output["errors"] = [*(output.get("errors") or []), note.model_dump()]
    row.output = output
    row.error_count = runs.count_errors(output)


async def _save_sweep(
    svc: WorkerServices,
    run_id: uuid.UUID,
    records: list[LLMCallRecord],
    output: dict[str, Any] | None,
    changes: list[SpanChange],
    row_ids: dict[str, uuid.UUID],
    cleared: list[str] | None = None,
    *,
    error: str | None = None,
) -> None:
    async with svc.db.session() as s, s.begin():
        run = await runs.get_run(s, run_id, lock=True)
        await runs.save_llm_calls(s, run_id, records, stage="sweep")
        row = await runs.get_stage(s, run_id, "sweep")
        # a duplicate finish job that already saved the sweep must not apply it twice
        if row is None or row.status == runs.COMPLETE or run.state != RunState.SWEEPING:
            return
        if error is not None:
            runs.fail_stage(row, error)
            return
        if changes or cleared:
            await outputs.apply_sweep(s, row_ids, changes, cleared or [])
        runs.finish_stage(row, output)


# ---------------------------------------------------------------- a corrected original (CGL-286)


@_job
async def correct_passage(svc: WorkerServices, run_id: uuid.UUID, span_id: uuid.UUID) -> None:
    """Translates one passage again from the original a person corrected, in place of what the
    model misread in its picture or recording. A run whose sweep is running again is left alone:
    it queues the job once more when it finishes. A guide rule that changed while the passage was
    translated has it translated once more, as often as a sweep would run again for one."""
    for passes in range(1, MAX_SWEEP_PASSES + 1):
        if not await _correct_once(svc, run_id, span_id, last=passes == MAX_SWEEP_PASSES):
            break


async def _correct_once(
    svc: WorkerServices, run_id: uuid.UUID, span_id: uuid.UUID, *, last: bool
) -> bool:
    """Whether the guide changed meanwhile, so the passage must be translated once more; never on
    the `last` try. Whatever fails here is recorded on the passage: it is locked until then."""
    async with svc.db.session() as s, s.begin():
        run = await runs.get_run(s, run_id, lock=True)
        correction = await _waiting_correction(s, run, span_id)
    if correction is None:
        return False
    calls = svc.call_log()
    where = {"run_id": str(run_id), "span_id": str(span_id)}
    done: CorrectedPassage | None = None
    enforce: Guide | None = None
    message = ""
    try:
        done, enforce = await _translate_corrected(svc, calls, run_id, span_id, correction.after)
    except DB_ERRORS:
        raise
    except StageError as e:
        message = str(e)
        log.warning("a corrected passage was not translated: %s", message, extra=where)
    except Exception as e:
        log.exception("translating a corrected passage failed", extra=where)
        message = _internal(e)
    if done is not None:
        try:
            return await _save_correction(
                svc,
                run_id,
                span_id,
                correction,
                calls.records,
                done,
                enforced=None if last else enforce,
            )
        except DB_ERRORS:
            raise
        except Exception as e:  # rolled back: the passage keeps what it had
            log.exception("saving a corrected passage failed", extra=where)
            message = _internal(e)

    async def record(full: bool) -> None:
        records = calls.records if full else []
        await _save_correction(svc, run_id, span_id, correction, records, None, error=message)

    await _record_failure(run_id, record)
    return False


async def _translate_corrected(
    svc: WorkerServices, calls: CallLog, run_id: uuid.UUID, span_id: uuid.UUID, text: str
) -> tuple[CorrectedPassage, Guide | None]:
    """The passage translated from `text`, and the guide enforced in it (None: this run's files
    are not swept)."""
    async with svc.db.session() as s, s.begin():
        run = await runs.get_run(s, run_id)
        _, segments = await runs.load_source(s, run.document_id)
        stored = await outputs.load_spans(s, run_id)
        at = list(stored.row_ids.values()).index(span_id)
        chunk_id = stored.spans[at].chunk_id
        guide = await runs.load_guide(s, run.guide_version_id)
        profile = DocumentProfile.model_validate(run.profile)
        snapshot = CoglossaConfig.model_validate(run.config_snapshot)
        swept = snapshot.profiles.sweep.get(profile.pipeline_profile, True)
        enforce = await _sweep_guide(s, run) if swept else None
        tier = Reliability(run.language_tier)
        target_lang = run.target_lang
        chosen = await runs.get_stage(s, run_id, "memory")
        selection = MemorySelection.load(chosen.output if chosen is not None else None)
        picked = [p.id for p in selection.chunks.get(chunk_id, [])]
        memory_units = await memory_store.units_by_id(s, picked)
        copied = await runs.get_stage(s, run_id, runs.INSTRUCTIONS)
        instructions = run_instructions([copied] if copied is not None else [])
    done = await translate_corrected(
        svc.context(calls, target_lang, profile.source_lang, instructions=instructions),
        svc.scorer,
        profile,
        guide,
        corrected_input(
            stored.spans,
            segments,
            at,
            text,
            source_lang=profile.source_lang,
            memory=selection.examples(chunk_id, memory_units),
        ),
        tier=tier,
        diverse=model_diversity(svc.cfg.for_pair(profile.source_lang, target_lang)),
        enforce=enforce,
    )
    return done, enforce


async def _waiting_correction(
    s: AsyncSession, run: Run, span_id: uuid.UUID
) -> corrections.Correction | None:
    """The correction the passage waits to be translated from; None: nothing to do now."""
    row = await runs.get_stage(s, run.id, runs.CORRECT, str(span_id))
    if row is None or row.status != runs.RUNNING or run.state not in runs.FINISHED_STATES:
        return None
    return await corrections.newest(s, run.id, span_id)


async def _save_correction(
    svc: WorkerServices,
    run_id: uuid.UUID,
    span_id: uuid.UUID,
    correction: corrections.Correction,
    records: list[LLMCallRecord],
    done: CorrectedPassage | None,
    *,
    error: str = "",
    enforced: Guide | None = None,
) -> bool:
    """Saves the passage's new translation with the correction it follows, or that it failed, in
    one transaction. A late copy of the job (another delivery finished it, a newer correction
    came, or the run is being swept or retried) only logs its model calls. True: nothing is
    saved, as the rules are no longer those of the guide `enforced` in it; a recheck that came
    and went meanwhile saw only the old translation."""
    async with svc.db.session() as s, s.begin():
        run = await runs.get_run(s, run_id, lock=True)
        await runs.save_llm_calls(s, run_id, records, stage=runs.CORRECT, chunk_id=str(span_id))
        waiting = await _waiting_correction(s, run, span_id)
        if waiting is None or waiting.event_id != correction.event_id:
            log.info("late corrected passage discarded", extra={"run_id": str(run_id)})
            return False
        if enforced is not None and _rules(await _sweep_guide(s, run)) != _rules(enforced):
            return True
        row = await runs.get_stage(s, run_id, runs.CORRECT, str(span_id))
        assert row is not None  # _waiting_correction read it
        if done is None:
            runs.fail_stage(row, error)
            row.error_count = 0  # the passage keeps its translation: no error of the run
            return False
        await outputs.save_corrected(s, await s.get_one(SpanRow, span_id), correction, done)
        runs.finish_stage(row, None)
        await subtitles.refresh(s, run)  # CGL-148
        await repeats.refresh(s, run)  # CGL-113
    return False


async def run_job(svc: WorkerServices, task: str, kwargs: dict[str, str]) -> None:
    run_id = uuid.UUID(kwargs["run_id"])
    if task == TASK_START_RUN:
        await start_run(svc, run_id)
    elif task == TASK_TRANSLATE_RUN:
        await translate_run(svc, run_id)
    elif task == TASK_PROCESS_CHUNK:
        await process_chunk_job(svc, run_id, kwargs["chunk_id"])
    elif task == TASK_FINISH_RUN:
        await finish_run(svc, run_id)
    elif task == TASK_CORRECT_PASSAGE:
        await correct_passage(svc, run_id, uuid.UUID(kwargs["span_id"]))
    else:
        raise ValueError(f"unknown job '{task}'")
