"""The kinds of system a bench run translates with: the full pipeline, and a single-model
one-pass baseline (one model, one call per chunk, no guide, no reconciliation, no scoring), or
a plain one (CGL-91: a model that answers in plain text, a segment or a few per call).
The bench document carries inline formatting, and each system counts the passages whose
formatting markers came back whole (CGL-108)."""

import asyncio
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

from coglossa.bench.config import Pair
from coglossa.bench.units import (
    Unit,
    fill_missing,
    group_units,
    joiner,
    write_source_document,
)
from coglossa.config import CoglossaConfig, ConfigError, TranslatorConfig
from coglossa.glossary_import import GlossaryFileError, merge_import, parse_glossary, plan_import
from coglossa.ingest.pairs import PairsError
from coglossa.ingest.registry import ingest_file
from coglossa.llm.agent import AGENT_FAILURES, AgentRunner, CallLog
from coglossa.llm.types import LOOP_MARKER, OVERSIZE_ERRORS, TRUNCATED_MARKER, Backend
from coglossa.memory import IndexedUnit, read_tmx
from coglossa.pipeline import GuideCheckpoint, RunOptions, run_document
from coglossa.prompts.library import PromptLibrary
from coglossa.schema import (
    Candidate,
    DocumentProfile,
    FlagCode,
    Genre,
    Guide,
    LLMCallRecord,
    PipelineProfile,
    kept_formatting,
)
from coglossa.schema.scorecard import QualityScorecard
from coglossa.scoring.client import Scorer
from coglossa.scoring.scorecard import report_scorecard
from coglossa.segment.chunking import chunk_segments, compute_budget
from coglossa.segment.segmenter import segment_document
from coglossa.stages.chunk import unmark_spans
from coglossa.stages.context import StageContext
from coglossa.stages.translate import build_chunk_inputs, translate_with


@dataclass(frozen=True)
class SystemOutput:
    units: list[Unit]
    tokens_in: int
    tokens_out: int
    calls: int
    errors: list[str]
    markers_kept: int = 0  # passages whose formatting came back whole
    markers_total: int = 0  # passages whose source has formatting
    # CGL-149: the checking model's errors and penalty; None for a system with no judge step
    scorecard: QualityScorecard | None = None
    # CGL-230: model calls cut off as a repetition loop, and calls that ran to the output limit
    loops: int = 0
    truncated: int = 0


def cut_off_calls(records: Iterable[LLMCallRecord]) -> tuple[int, int]:
    """(repetition loops, output-limit cut-offs) among the calls, read from the messages their
    records keep (the markers the backend writes into them)."""
    errors = [r.error or "" for r in records]
    return sum(LOOP_MARKER in e for e in errors), sum(TRUNCATED_MARKER in e for e in errors)


async def run_pipeline_system(
    cfg: CoglossaConfig,
    pair: Pair,
    sentences: list[str],
    workdir: Path,
    *,
    backends: dict[str, Backend],
    scorer: Scorer | None,
    prompts: PromptLibrary | None = None,
    memory: Path | None = None,
) -> SystemOutput:
    """`memory` (CGL-92): a TMX file of past approved translations, in the pair's languages,
    the pipeline takes examples from."""
    path = write_source_document(sentences, workdir, formatting=True)
    opts = RunOptions(target_lang=pair.tgt, source_lang=pair.src, checkpoint=False)
    report = await run_document(
        path,
        cfg,
        backends,
        opts,
        prompts=prompts,
        scorer=scorer,
        memory=memory_units(memory, pair) if memory is not None else None,
    )
    assert not isinstance(report, GuideCheckpoint)  # checkpoint=False never stops at the guide
    units = group_units(
        [(s.start, s.end, s.text) for s in report.spans],
        report.segments,
        report.blocks,
        len(sentences),
        joiner(pair.tgt),
    )
    formatted = [
        s
        for s in report.spans
        if s.formatting is not None or any(f.code is FlagCode.FORMATTING_LOST for f in s.flags)
    ]
    loops, truncated = cut_off_calls(report.llm_calls)
    return SystemOutput(
        units=fill_missing(units, len(sentences)),
        tokens_in=report.usage.tokens_in,
        tokens_out=report.usage.tokens_out,
        calls=report.usage.calls,
        errors=[f"{e.stage}: {e.message}" for e in report.errors],
        markers_kept=sum(kept_formatting(s) is not None for s in formatted),
        markers_total=len(formatted),
        scorecard=report_scorecard(report),
        loops=loops,
        truncated=truncated,
    )


def glossary_guide(path: Path, pair: Pair) -> Guide:
    """A plain system's glossary file (CGL-243) as the guide its seat is given for `pair`: the
    file's terms in the pair's languages, read as a set's import reads them, none locked, so
    they come in the file's order."""
    try:
        data = path.read_bytes()
    except OSError as e:
        raise ConfigError(f"cannot read the glossary file {path}: {e.strerror or e}") from e
    try:
        parsed = parse_glossary(data, path.name, target_lang=pair.tgt, source_lang=pair.src)
    except GlossaryFileError as e:
        raise ConfigError(f"glossary file {path}: {e}") from e
    plan = plan_import(None, parsed.terms)
    return merge_import(None, plan, lock_all=False, overwrite_conflicts=False)[0]


def memory_units(path: Path, pair: Pair) -> list[IndexedUnit]:
    """The units of a bench system's memory file in the pair's languages, each keyed by its
    place among them (u1, u2, …), so a selection names the same unit in every run."""
    try:
        read = read_tmx(path, source_lang=pair.src, target_lang=pair.tgt)
    except PairsError as e:
        raise ConfigError(f"memory file: {e}") from e
    return [IndexedUnit(f"u{k}", u.source, u.target) for k, u in enumerate(read.units, 1)]


async def run_baseline_system(
    cfg: CoglossaConfig,
    model_key: str,
    pair: Pair,
    sentences: list[str],
    workdir: Path,
    *,
    backends: dict[str, Backend],
    prompts: PromptLibrary | None = None,
    translator: TranslatorConfig | None = None,
    guide: Guide | None = None,
) -> SystemOutput:
    """`translator`: how the model translates; unset, with the contextual prompt in one call
    per chunk. A plain one (CGL-91) gets a segment or a few per call. `guide`: what its
    translator is given (CGL-243: a plain system's glossary); unset, an empty one."""
    if model_key not in cfg.models:
        raise ConfigError(f"model '{model_key}' is not defined in this config")
    path = write_source_document(sentences, workdir, formatting=True)
    doc = ingest_file(path)
    segments = segment_document(doc)
    # the chunks a run of the pair would make (CGL-196: its route's seats)
    chunks = chunk_segments(doc, segments, compute_budget(cfg.for_pair(pair.src, pair.tgt)))
    profile = DocumentProfile(
        source_lang=pair.src,
        target_lang=pair.tgt,
        mixed_language=False,
        genre=Genre.OTHER,
        tone_register="neutral",
        word_count=sum(len(s.text.split()) for s in segments),
        pipeline_profile=PipelineProfile.SHORT,
    )
    guide = guide or Guide(summary="", style_guide="")
    log = CallLog(store_io=cfg.audit.store_llm_io)
    runner = AgentRunner(cfg, backends, prompts or PromptLibrary(cfg.prompts_dir), log)
    ctx = StageContext(cfg=cfg, runner=runner, target_lang=pair.tgt)
    translator = translator or TranslatorConfig(
        name="baseline", prompt="contextual", model=model_key
    )
    inputs = build_chunk_inputs(chunks, segments, doc.blocks)
    # chunks in parallel, as the pipeline translates them, so wall times compare
    results = await asyncio.gather(
        *(translate_with(ctx, profile, guide, ci, translator) for ci in inputs),
        return_exceptions=True,
    )
    candidates: list[Candidate] = []
    errors: list[str] = []
    kept = total = 0
    for ci, result in zip(inputs, results, strict=True):
        if isinstance(result, (*AGENT_FAILURES, *OVERSIZE_ERRORS)):
            errors.append(f"translate: {ci.chunk.id}: {result}")
        elif isinstance(result, BaseException):
            raise result
        else:
            plain, found = unmark_spans(ci, result)
            candidates.extend(plain)
            kept += sum(u.formatting is not None for u in found)
            total += sum(u.formatting is not None or u.lost for u in found)
    units = group_units(
        [(c.start, c.end, c.text) for c in candidates],
        segments,
        doc.blocks,
        len(sentences),
        joiner(pair.tgt),
    )
    usage = log.usage()
    loops, truncated = cut_off_calls(log.records)
    return SystemOutput(
        units=fill_missing(units, len(sentences)),
        tokens_in=usage.tokens_in,
        tokens_out=usage.tokens_out,
        calls=usage.calls,
        errors=errors,
        markers_kept=kept,
        markers_total=total,
        loops=loops,
        truncated=truncated,
    )
