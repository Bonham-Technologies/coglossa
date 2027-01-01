"""run_document: ingest → segment → profile → guide → [checkpoint] → per-chunk
(translate → reconcile → score) in parallel → report (spec §4). Scores come from the
scorer service, the judge and the roundtrip stages (spec §6)."""

import asyncio
import dataclasses
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

import coglossa
from coglossa.concordance import GuideMemory
from coglossa.config import (
    CoglossaConfig,
    ConfigError,
    config_hash,
    read_by_ocr,
    read_by_transcribe,
    report_roles,
    route_names,
)
from coglossa.export.kept import kept_notices
from coglossa.export.subtitles import subtitle_notices
from coglossa.llm.agent import AgentRunner, CallLog
from coglossa.llm.types import Backend
from coglossa.memory import IndexedUnit, MemorySelection, choose_examples, chunk_texts
from coglossa.prompts.check import run_prompt_ids_for, validate_prompts
from coglossa.prompts.library import PromptLibrary
from coglossa.schema import (
    Candidate,
    Chunk,
    ConfigSnapshot,
    DocumentInfo,
    DocumentProfile,
    GlossaryEntry,
    Guide,
    PipelineProfile,
    Reliability,
    Report,
    Revision,
    RunError,
    RunStatus,
    ScorerHealth,
    Segment,
    SourceDocument,
    Span,
)
from coglossa.scoring.aggregate import any_scored, document_notices, model_diversity
from coglossa.scoring.client import Scorer
from coglossa.scoring.tiers import LanguageTiers
from coglossa.segment.chunking import chunk_segments, compute_run_budget
from coglossa.segment.keep import translatable
from coglossa.segment.segmenter import segment_document
from coglossa.stages.chunk import ChunkOutcome, process_chunk
from coglossa.stages.context import StageContext
from coglossa.stages.elsewhere import check_chunk, given_translations, holds_given, to_translate
from coglossa.stages.guide import guide_was_built, run_guide
from coglossa.stages.ocr import read_file
from coglossa.stages.profile import run_profile
from coglossa.stages.repeats import flag_repeats
from coglossa.stages.subtitle_length import flag_long_cues
from coglossa.stages.sweep import resolve_proposals, run_sweep
from coglossa.stages.translate import ChunkInput, build_chunk_inputs


@dataclass
class RunOptions:
    target_lang: str
    source_lang: str | None = None
    pipeline_profile: PipelineProfile | None = None
    guide: Guide | None = None
    guide_approved: bool = False  # use `guide` verbatim; skip generation and checkpoint
    checkpoint: bool | None = None  # None = per-profile default from config
    profile: DocumentProfile | None = (
        None  # use as-is (e.g. a reviewed profile.json); skip profiling
    )


@dataclass
class _Collected:
    spans: list[Span]
    candidates: list[Candidate]
    proposals: list[GlossaryEntry]
    errors: list[RunError]
    engine_error: bool
    revisions: list[Revision]  # the refine step's (CGL-159), by report span id


@dataclass
class GuideCheckpoint:
    profile: DocumentProfile
    guide: Guide
    errors: list[RunError]


async def run_document(
    path: Path,
    cfg: CoglossaConfig,
    backends: dict[str, Backend],
    opts: RunOptions,
    *,
    prompts: PromptLibrary | None = None,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    now: Callable[[], datetime] = lambda: datetime.now(UTC),
    progress: Callable[[str], None] | None = None,
    scorer: Scorer | None = None,
    scorer_health: ScorerHealth | None = None,  # recorded in the report's config snapshot
    memory: list[IndexedUnit] | None = None,  # CGL-92: past translations in the run's languages
) -> Report | GuideCheckpoint:
    def say(message: str) -> None:
        if progress is not None:
            progress(message)

    with_memory = bool(memory) and cfg.memory.examples > 0
    # CGL-196: until profiling finds the source, the pair resolves with the source given
    before = cfg.for_pair(opts.source_lang, opts.target_lang)
    budget = compute_run_budget(
        cfg.pre_source_configs(opts.source_lang, opts.target_lang), memory=with_memory
    )
    prompts = prompts or PromptLibrary(cfg.prompts_dir)
    validate_prompts(cfg, prompts)
    tiers = LanguageTiers.load(cfg.scoring.language_tiers_file)
    log = CallLog(store_io=cfg.audit.store_llm_io)
    runner = AgentRunner(cfg, backends, prompts, log, sleep=sleep)
    ctx = StageContext(cfg=before, runner=runner, target_lang=opts.target_lang)
    # pictures of text too, with an ocr role (CGL-160); recordings with a transcribe role
    doc = await read_file(path, ctx)
    # what read the file and what profiles it, when a route may make them others (CGL-196)
    ocr_model = read_by_ocr(before, doc.blocks) if cfg.routes else None
    heard_by = read_by_transcribe(before, doc.blocks) if cfg.routes else None
    profiler_model = None
    segments = segment_document(doc)
    chunks = chunk_segments(doc, segments, budget)
    # the profile and the guide never see text left as written (CGL-111)
    readable, readable_chunks = translatable(segments, chunks, doc.blocks)

    if opts.profile is not None:
        if opts.profile.target_lang != opts.target_lang:
            raise ConfigError(
                f"profile target language '{opts.profile.target_lang}' does not match "
                f"--target-lang '{opts.target_lang}'"
            )
        profile = opts.profile
        say("profile: using supplied profile")
    else:
        profile = await run_profile(
            ctx, readable, source_lang=opts.source_lang, pipeline_profile=opts.pipeline_profile
        )
        if cfg.routes:
            profiler_model = before.roles.profiler_guide.model
        say(
            f"profile: {profile.source_lang} -> {profile.target_lang}, {profile.genre.value}, "
            f"{profile.word_count} words, {profile.pipeline_profile.value}"
        )
    tier = tiers.tier(profile.source_lang, profile.target_lang)
    run_cfg = cfg.for_pair(profile.source_lang, opts.target_lang)  # from the guide on
    ctx = dataclasses.replace(ctx, cfg=run_cfg)
    diverse = model_diversity(run_cfg)
    errors: list[RunError] = []
    if opts.guide is not None and opts.guide_approved:
        guide = opts.guide
        say("guide: using approved guide")
    else:
        past = None
        if with_memory:  # CGL-287: newest first
            rows = [(u.id, u.source, u.target) for u in reversed(memory or [])]
            texts = [x.text for x in readable]
            past = await asyncio.to_thread(GuideMemory.build, rows, texts)
        guide, guide_errors = await run_guide(
            ctx, profile, readable, readable_chunks, prior=opts.guide, memory=past
        )
        errors.extend(guide_errors)
        checkpoint = guide_was_built(guide_errors) and (
            opts.checkpoint
            if opts.checkpoint is not None
            else cfg.profiles.checkpoint.get(profile.pipeline_profile, False)
        )
        if checkpoint:
            say("guide: ready for review")
            return GuideCheckpoint(profile=profile, guide=guide, errors=errors)
        say("guide: ready")

    done = 0

    async def process(ci: ChunkInput) -> ChunkOutcome:
        nonlocal done
        given = given_translations(doc.blocks, ci.segments)
        if given:  # a translation a translation tool's file holds is checked (CGL-203)
            outcome = await check_chunk(
                ctx, scorer, profile, guide, ci, given, tier=tier, diverse=diverse
            )
        else:
            outcome = await process_chunk(
                ctx, scorer, profile, guide, ci, tier=tier, diverse=diverse
            )
        done += 1
        say(f"chunk {done}/{len(chunks)} done")
        return outcome

    inputs = build_chunk_inputs(chunks, segments, doc.blocks)
    if with_memory:
        assert memory is not None
        # a chunk that is checked, not translated, needs no past translations (CGL-203)
        wanted = to_translate(readable_chunks, readable, doc.blocks)
        selection = await choose_examples(scorer, cfg.memory, memory, chunk_texts(readable, wanted))
        inputs = _with_examples(inputs, selection, memory)
        if selection.skipped:
            say(f"memory: {selection.skipped}")
        say(f"memory: {len(selection.unit_ids())} past translation(s) given as examples")
    outcomes = await asyncio.gather(*(process(ci) for ci in inputs))
    collected = _collect(list(outcomes))
    errors.extend(collected.errors)
    spans = collected.spans
    revisions = list(collected.revisions)
    if cfg.profiles.sweep.get(profile.pipeline_profile, True):
        swept = await run_sweep(ctx, profile, guide, spans, segments)
        spans = swept.spans
        revisions += swept.revisions
        errors.extend(swept.errors)
        say(f"sweep: {len(swept.changes)} passage(s) revised")
    else:
        say(f"sweep: off for the {profile.pipeline_profile.value} profile")
    # CGL-113: after the sweep, and whether or not it ran
    spans = flag_repeats(spans, segments)
    # CGL-148: subtitles too long to read
    spans = flag_long_cues(doc.format, doc.blocks, segments, spans, cfg.subtitles)
    report = _assemble(
        doc,
        segments,
        chunks,
        profile,
        guide,
        tier,
        spans,
        collected.candidates,
        resolve_proposals(guide, collected.proposals),
        revisions,
        collected.engine_error,
        errors,
        cfg,
        prompts,
        log,
        now(),
        scorer_health,
        _RunConfig(
            roles=report_roles(
                run_cfg, ocr=ocr_model, transcribe=heard_by, profiler=profiler_model
            ),
            routes=route_names(cfg, opts.source_lang, profile.source_lang, opts.target_lang),
        ),
    )
    flagged = sum(1 for s in report.spans if s.flags)
    say("report: assembled")
    if any_scored(report.spans):
        say(f"scoring: tier {tier.value}, {flagged} of {len(report.spans)} spans flagged")
    else:
        say("scoring: unscored (no scorer or judge produced scores)")
    return report


def _with_examples(
    inputs: list[ChunkInput], selection: MemorySelection, units: list[IndexedUnit]
) -> list[ChunkInput]:
    by_id = {u.id: u for u in units}
    return [dataclasses.replace(ci, memory=selection.examples(ci.chunk.id, by_id)) for ci in inputs]


def _collect(outcomes: list[ChunkOutcome]) -> _Collected:
    collected = _Collected([], [], [], [], False, [])
    for outcome in outcomes:
        collected.candidates.extend(outcome.candidates)
        collected.errors.extend(outcome.errors)
        collected.engine_error = collected.engine_error or outcome.engine_error
        report_ids: dict[str, str] = {}
        for span, terms in zip(outcome.spans, outcome.proposed_terms, strict=True):
            report_ids[span.id] = f"p{len(collected.spans) + 1}"
            collected.spans.append(span.model_copy(update={"id": report_ids[span.id]}))
            collected.proposals.extend(terms)
        collected.revisions += [
            r.model_copy(update={"span_id": report_ids[r.span_id]}) for r in outcome.revisions
        ]
    return collected


@dataclasses.dataclass(frozen=True)
class _RunConfig:
    """What a report says of the models its run's pair took (CGL-196): the model of each role
    and its route names."""

    roles: dict[str, str]
    routes: tuple[str | None, str | None]


def _assemble(
    doc: SourceDocument,
    segments: list[Segment],
    chunks: list[Chunk],
    profile: DocumentProfile,
    guide: Guide,
    tier: Reliability,
    spans: list[Span],
    candidates: list[Candidate],
    proposals: list[GlossaryEntry],
    revisions: list[Revision],
    engine_error: bool,
    errors: list[RunError],
    cfg: CoglossaConfig,
    prompts: PromptLibrary,
    log: CallLog,
    created_at: datetime,
    scorer_health: ScorerHealth | None,
    run: "_RunConfig",
) -> Report:
    prompt_ids = run_prompt_ids_for(cfg, profile.target_lang)
    return Report(
        coglossa_version=coglossa.__version__,
        created_at=created_at,
        status=(RunStatus.COMPLETE_WITH_ERRORS if errors or engine_error else RunStatus.COMPLETE),
        document=DocumentInfo(source_path=doc.source_path, format=doc.format, sha256=doc.sha256),
        profile=profile,
        guide=guide,
        guide_proposals=proposals,
        blocks=doc.blocks,
        segments=segments,
        chunks=chunks,
        candidates=candidates,
        spans=spans,
        revisions=revisions,
        errors=errors,
        usage=log.usage(),
        config=ConfigSnapshot(
            hash=config_hash(cfg),
            roles=run.roles,
            route=run.routes[0],
            profile_route=run.routes[1],
            prompt_versions=prompts.versions(prompt_ids),
            scorer=scorer_health,
        ),
        llm_calls=log.records,
        language_tier=tier,
        notices=[
            *document_notices(
                tier,
                profile.source_lang,
                profile.target_lang,
                scored=any_scored(spans),
                unread=doc.notices,
                some_elsewhere=holds_given(doc.blocks),  # CGL-203
            ),
            *subtitle_notices(doc.format, doc.blocks, segments, spans),
            *kept_notices(doc.format, doc.blocks, segments, spans, profile.target_lang),
        ],
    )
