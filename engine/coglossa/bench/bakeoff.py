"""`coglossa bench bakeoff` (CGL-230): the model bake-off suite for translation.

A suite (bench/bakeoff/suite.yaml with its manifest.json) fixes the data, the settings and the
scoring, so a model added later is compared like for like. For each model it writes a Coglossa
config in which that model fills every role, then translates every group (20 FLORES-200
sentences in each of the sentence pairs, and each news document into each document language)
with the pipeline and with a one-pass baseline, through `run_bench`; it runs the flag
test (`run_flag_test`, rule-made errors only, so every model judges the same errors); and it
writes the model's rows in the shared model-results ledger's format (`coglossa.bench.ledger`).

Spend is measured where it happens: every backend is wrapped so the tokens of each call that
answered are counted, whatever becomes of its group, and an answer that says the money is spent
(HTTP 402, or the HTTP 403 of a key's own limit) stops every later call of the run. A group that
did not finish scores 0 and is flagged; a run the cap stopped has no score and is never ranked.
The rules a reader needs are in docs/model-bakeoff.md.
"""

import argparse
import asyncio
import csv
import datetime
import hashlib
import io
import json
import os
import re
import subprocess
import sys
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

from coglossa.bench.config import BenchConfig, DatasetConfig, Pair, SystemConfig, parse_pair
from coglossa.bench.flagtest import SpanRecord, TierMetrics, flag_metrics, run_flag_test
from coglossa.bench.ledger import check_rows, to_csv
from coglossa.bench.metrics import SystemPairResult, summarise
from coglossa.bench.run import pick_indexes, run_bench, write_atomic
from coglossa.config import CoglossaConfig, ConfigError, StructuredOutput, _first_error
from coglossa.llm.registry import build_backends
from coglossa.llm.types import (
    Backend,
    BackendError,
    ChatRequest,
    ChatResponse,
    PermanentBackendError,
)
from coglossa.scoring.client import Scorer, http_scorer

TEST = "bakeoff-coglossa"
REPO = "Bonham-Technologies/coglossa"
SOURCE = f"{REPO}:docs/model-bakeoff.md"
BACKEND = "openrouter"  # the backend's name in every generated config
SYSTEMS = ("pipeline", "baseline")
# The one-pass baseline is another harness, so its rows have a role of their own and are never
# ranked against the pipeline's (docs/model-bakeoff.md).
ROLE = {"pipeline": "translation", "baseline": "translation-baseline"}
ROLES = (
    "literal_translator",
    "contextual_translator",
    "reviewer",
    "profiler_guide",
    "judge",
    "roundtrip",
)
# What OpenRouter answers once the money is spent: 402 with no credit left, and 403 for a spent
# key limit or budget (https://openrouter.ai/docs/api/reference/errors-and-debugging, "Budget
# errors"). Any other 403 (moderation, a guardrail) is about one request. NOT_SENT is this
# module's own, for the calls after it.
NOT_SENT = "not sent: the spending cap was reached"
_CAP = re.compile(
    rf"HTTP 402\b|HTTP 403\b.*(openrouter_(key_limit|\w+_budget)|(key|budget) limit exceeded)"
    rf"|{NOT_SENT}",
    re.IGNORECASE | re.DOTALL,
)
GRADER = "chrF against human references (automatic)"
# October's measured tokens per source word (in, out), for --estimate: the complete rows of
# bench/m6-calibration/results/summary.md (both models, 21 pairs), over the source words of
# the 100 FLORES-200 devtest sentences (seed 1) each pair translated.
OCTOBER_TOKENS_PER_WORD = {"pipeline": (44.55, 23.25), "baseline": (3.50, 3.93)}
# Passages the flag test judges per sentence, at most: the clean one, six rule-made errors
# and a planted instruction. The estimate counts each at the pipeline's rate.
FLAG_PASSAGES = 8
_SAFE_KEY = re.compile(r"^[A-Za-z0-9._-]+$")
_HARNESS = re.compile(r"^[\w.-]+/[\w.-]+@[0-9a-f]{7,40}$")
PAIR_COLUMNS = (
    "system",
    "part",
    "document",
    "pair",
    "status",
    "score",
    "chrf",
    "metricx",
    "units",
    "scored_units",
    "words",
    "tokens_in",
    "tokens_out",
    "calls",
    "seconds",
    "loops",
    "truncated",
    "error",
)
# A group is "incomplete" when it failed or any of its sentences came back untranslated.
Status = Literal["complete", "incomplete", "capped", "not attempted"]
NOT_RUN = ("capped", "not attempted")  # the spending cap stopped it: no fault of the model


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class BackendSettings(_Strict):
    base_url: str
    api_key_env: str
    max_concurrency: int = Field(8, ge=1)
    timeout_s: float = Field(300.0, gt=0)


class _Pairs(_Strict):
    pairs: list[str] = Field(min_length=1)

    @field_validator("pairs")
    @classmethod
    def _parse(cls, value: list[str]) -> list[str]:
        for text in value:
            parse_pair(text)
        if len(set(value)) != len(value):
            raise ValueError("a pair is listed twice")
        return value

    def parsed(self) -> list[Pair]:
        return [parse_pair(text) for text in self.pairs]


class SentencePart(_Pairs):
    dir: Path
    sentences: int = Field(ge=1)


class Chunking(_Strict):
    target_words: int = Field(ge=100)
    max_words: int = Field(ge=200)


class DocumentPart(_Pairs):
    dir: Path
    ids: list[str] = Field(min_length=1)
    chunking: Chunking


class FlagPart(_Pairs):
    sentences: int = Field(ge=1)
    seed: int = 1


class SuiteConfig(_Strict):
    manifest: Path
    sums: Path
    candidates: Path
    backend: BackendSettings
    context_window: int = Field(ge=2048)
    quantizations: list[str] = Field(min_length=1)
    sentences: SentencePart
    documents: DocumentPart
    flags: FlagPart

    @model_validator(mode="after")
    def _flags_within_sentences(self) -> "SuiteConfig":
        extra = [p for p in self.flags.pairs if p not in self.sentences.pairs]
        if extra:
            raise ValueError(f"flag pair {extra[0]} is not one of the sentence pairs")
        if self.flags.sentences > self.sentences.sentences:
            raise ValueError("the flag test cannot take more sentences than a sentence pair has")
        return self


class Price(_Strict):
    """A route's listed price, from the page named in `source` on the `checked` date."""

    provider: str | None = None
    input_usd_per_mtok: float | None = Field(None, ge=0)
    output_usd_per_mtok: float | None = Field(None, ge=0)
    source: str | None = None
    checked: datetime.date | None = None

    def listed(self) -> bool:
        return None not in (
            self.input_usd_per_mtok,
            self.output_usd_per_mtok,
            self.source,
            self.checked,
        )

    def cost(self, tokens_in: float, tokens_out: float) -> float:
        assert self.input_usd_per_mtok is not None and self.output_usd_per_mtok is not None
        return (tokens_in * self.input_usd_per_mtok + tokens_out * self.output_usd_per_mtok) / 1e6


class Weights(_Strict):
    licence: str = ""
    params_total: str = ""
    params_active: str = ""
    serve_memory_gb: str = ""
    quantisation: str = ""


class Candidate(_Strict):
    model: str = Field(min_length=1)  # the route's model id
    key: str  # the model's name in the generated config and its results folder
    lab: str = Field(min_length=1)  # the ledger's provider: the lab that makes the model
    open_weight: Literal["yes", "no", ""] = ""
    self_hostable: Literal["yes", "no", "partial", ""] = ""
    sources: list[str] = Field(default_factory=list)  # the pages the claims come from
    checked: datetime.date | None = None
    providers: list[str] = Field(min_length=1)  # the hosts, pinned, with no fallback
    # "effort": the suite's reasoning effort is sent; "none": the model has no such control
    reasoning: Literal["effort", "none"] = "effort"
    structured_output: StructuredOutput = StructuredOutput.JSON_SCHEMA
    weights: Weights = Field(default_factory=Weights)
    price: Price = Field(default_factory=Price)
    note: str = ""

    @model_validator(mode="after")
    def _consistent(self) -> "Candidate":
        if not _SAFE_KEY.fullmatch(self.key):
            raise ValueError(f"key '{self.key}' must use only letters, digits, '.', '_' and '-'")
        if self.self_hostable in {"yes", "partial"} and self.open_weight != "yes":
            raise ValueError(f"{self.model}: self-hostable without open weights")
        if self.open_weight == "no" and any(self.weights.model_dump().values()):
            raise ValueError(f"{self.model}: a closed-weight model has no weights facts")
        if self.price.provider is not None and self.price.provider not in self.providers:
            raise ValueError(f"{self.model}: its price is for a host it is not pinned to")
        return self


class _CandidatesFile(_Strict):
    candidates: list[Candidate] = Field(min_length=1)


STUB = Candidate(
    model="stub/fake",
    key="stub",
    lab="none (a stub model)",
    providers=["stub"],
    price=Price(
        provider="stub",
        input_usd_per_mtok=0.0,
        output_usd_per_mtok=0.0,
        source="the dry run's stub model, which costs nothing",
        checked=datetime.date(2026, 12, 20),
    ),
)


@dataclass(frozen=True)
class Group:
    """One translation the suite scores: a sentence pair, or one document into one language."""

    part: Literal["sentences", "documents"]
    document: str | None
    pair: Pair
    source_file: Path
    reference_file: Path
    lines: int
    words: int

    @property
    def label(self) -> str:
        return f"{self.document} {self.pair.label}" if self.document else self.pair.label

    @property
    def folder(self) -> Path:
        if self.document is None:
            return Path("sentences") / self.pair.slug
        return Path("documents") / self.document / self.pair.slug


@dataclass(frozen=True)
class Suite:
    path: Path
    config: SuiteConfig
    manifest: dict[str, Any]
    digest: str
    candidates: list[Candidate]
    groups: list[Group]

    @property
    def name(self) -> str:
        return self.manifest["suite"]

    @property
    def version(self) -> int:
        return self.manifest["suite_version"]

    @property
    def settings(self) -> dict[str, Any]:
        return self.manifest["settings"]


def _read_yaml(path: Path) -> Any:
    try:
        return yaml.safe_load(path.read_text(encoding="utf-8"))
    except yaml.YAMLError as e:
        raise ConfigError(f"{path}: invalid YAML: {' '.join(str(e).split())}") from e
    except (OSError, UnicodeDecodeError) as e:
        raise ConfigError(f"cannot read {path}: {e}") from e


def _lines(path: Path) -> list[str]:
    try:
        lines = path.read_text(encoding="utf-8").split("\n")
    except (OSError, UnicodeDecodeError) as e:
        raise ConfigError(f"cannot read {path}: {e}") from e
    if lines[-1] == "":
        lines.pop()
    return lines


def _check_sums(sums: Path) -> str:
    """The checksums file's text, once every file beside it matches and is listed."""
    try:
        text = sums.read_text(encoding="utf-8")
    except OSError as e:
        raise ConfigError(f"cannot read {sums}: {e}") from e
    root = sums.parent
    listed: dict[str, str] = {}
    for line in text.splitlines():
        digest, _, name = line.partition("  ")
        listed[name] = digest
    for name, digest in listed.items():
        path = root / name
        if not path.is_file() or hashlib.sha256(path.read_bytes()).hexdigest() != digest:
            raise ConfigError(
                f"{path} does not match {sums}: the suite's data changed, which is a new suite "
                "version (docs/model-bakeoff.md)"
            )
    files = {p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file()}
    unlisted = sorted(files - set(listed) - {sums.name})
    if unlisted:
        raise ConfigError(f"{root / unlisted[0]} is not listed in {sums}")
    return text


def _manifest(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        settings = data["settings"]
        for key in ("temperature", "reasoning_effort", "max_output_tokens"):
            settings[key]  # noqa: B018 -- present, or the manifest is not this suite's shape
        settings["provider_routing"]["open_weight_providers"]
        for key in ("suite", "suite_version", "unit", "quality_floor"):
            data[key]  # noqa: B018
    except (OSError, ValueError) as e:
        raise ConfigError(f"cannot read the manifest {path}: {e}") from e
    except (KeyError, TypeError) as e:
        raise ConfigError(f"the manifest {path} has no {e}") from e
    return data


def _groups(cfg: SuiteConfig) -> list[Group]:
    groups = []

    def add(part, document, pair, folder: Path, expected: int | None) -> None:
        src, ref = folder / f"{pair.src}.txt", folder / f"{pair.tgt}.txt"
        sources, references = _lines(src), _lines(ref)
        if len(sources) != len(references) or (expected and len(sources) != expected):
            raise ConfigError(f"{src} and {ref} must have the same lines, one sentence each")
        words = sum(len(line.split()) for line in sources)
        groups.append(Group(part, document, pair, src, ref, len(sources), words))

    for pair in cfg.sentences.parsed():
        add("sentences", None, pair, cfg.sentences.dir, cfg.sentences.sentences)
    for doc in cfg.documents.ids:
        for pair in cfg.documents.parsed():
            add("documents", doc, pair, cfg.documents.dir / doc, None)
    return groups


def _candidates(path: Path, manifest: dict[str, Any]) -> list[Candidate]:
    raw = _read_yaml(path)
    try:
        found = _CandidatesFile.model_validate(raw).candidates
    except ValidationError as e:
        raise ConfigError(f"{path}: {_first_error(e)}") from e
    allowed = manifest["settings"]["provider_routing"]["open_weight_providers"]
    seen: set[str] = set()
    for c in found:
        if c.key in seen or c.model in seen:
            raise ConfigError(f"{path}: {c.model} is listed twice")
        seen |= {c.key, c.model}
        if c.open_weight == "yes" and not set(c.providers) <= set(allowed):
            raise ConfigError(
                f"{path}: {c.model} is pinned to a host the suite does not allow "
                f"({', '.join(allowed)}); a new host is a new suite version"
            )
        if c.open_weight != "yes" and len(c.providers) != 1:
            raise ConfigError(f"{path}: {c.model} must be pinned to its own lab alone")
        if len(c.providers) != 1:  # one host, so the rows name the host that served
            raise ConfigError(f"{path}: {c.model} must be pinned to one host of the allowed list")
    return found


def load_suite(path: Path) -> Suite:
    if not path.is_file():
        raise ConfigError(f"bake-off suite file not found: {path}")
    raw = _read_yaml(path)
    try:
        cfg = SuiteConfig.model_validate(raw)
    except ValidationError as e:
        raise ConfigError(f"{path}: {_first_error(e)}") from e
    base = path.resolve().parent
    cfg = cfg.model_copy(
        update={
            "manifest": base / cfg.manifest,
            "sums": base / cfg.sums,
            "candidates": base / cfg.candidates,
            "sentences": cfg.sentences.model_copy(update={"dir": base / cfg.sentences.dir}),
            "documents": cfg.documents.model_copy(update={"dir": base / cfg.documents.dir}),
        }
    )
    manifest = _manifest(cfg.manifest)
    sums = _check_sums(cfg.sums)
    blob = json.dumps({"manifest": manifest, "suite": raw, "sums": sums}, sort_keys=True)
    return Suite(
        path=path,
        config=cfg,
        manifest=manifest,
        digest=hashlib.sha256(blob.encode("utf-8")).hexdigest(),
        candidates=_candidates(cfg.candidates, manifest),
        groups=_groups(cfg),
    )


def model_config(
    suite: Suite, cand: Candidate, *, documents: bool, dry_run: bool = False
) -> dict[str, Any]:
    """A Coglossa config in which `cand` fills every role, reached as the suite fixes it. A dry
    run's names no key and an address nothing listens on: its stub answers in-process."""
    s = suite.settings
    provider: dict[str, Any] = {
        "order": list(cand.providers),
        "only": list(cand.providers),
        "allow_fallbacks": False,
        "require_parameters": True,
    }
    if cand.open_weight == "yes":
        provider["quantizations"] = list(suite.config.quantizations)
    extra: dict[str, Any] = {"provider": provider}
    if cand.reasoning == "effort":
        extra["reasoning"] = {"effort": s["reasoning_effort"]}
    b = suite.config.backend
    backend: dict[str, Any] = {
        "base_url": "http://127.0.0.1:9/v1" if dry_run else b.base_url,
        "max_concurrency": b.max_concurrency,
        "timeout_s": b.timeout_s,
    }
    if not dry_run:
        backend["api_key_env"] = b.api_key_env
    cfg: dict[str, Any] = {
        "backends": {BACKEND: backend},
        "models": {
            cand.key: {
                "backend": BACKEND,
                "name": cand.model,
                "context_window": suite.config.context_window,
                "structured_output": cand.structured_output.value,
                "max_output_tokens": s["max_output_tokens"],
                "temperature": s["temperature"],
                "extra_body": extra,
            }
        },
        "roles": {role: {"model": cand.key} for role in ROLES},
    }
    if documents:
        cfg["chunking"] = suite.config.documents.chunking.model_dump()
    return cfg


@dataclass
class Spend:
    tokens_in: int = 0
    tokens_out: int = 0
    calls: int = 0

    def add(self, other: "Spend") -> None:
        self.tokens_in += other.tokens_in
        self.tokens_out += other.tokens_out
        self.calls += other.calls


@dataclass
class _Cap:
    hit: bool = False
    refused: int = 0  # calls the cap refused, by the server's answer or by not being sent


def says_capped(error: str) -> bool:
    return _CAP.search(error) is not None


class MeteredBackend:
    """A backend that counts the tokens of every call that answered, and once an answer says the
    spending cap is reached sends nothing more."""

    def __init__(self, inner: Backend, spend: Spend, cap: _Cap) -> None:
        self.name = inner.name
        self._inner = inner
        self._spend = spend
        self._cap = cap

    async def chat(self, request: ChatRequest) -> ChatResponse:
        if self._cap.hit:
            self._cap.refused += 1
            raise PermanentBackendError(f"{self.name}: {NOT_SENT}")
        try:
            response = await self._inner.chat(request)
        except BackendError as e:
            if says_capped(str(e)):
                self._cap.hit = True
                self._cap.refused += 1
            raise
        self._spend.calls += 1
        self._spend.tokens_in += response.tokens_in or 0
        self._spend.tokens_out += response.tokens_out or 0
        return response

    async def list_models(self) -> list[str]:
        return await self._inner.list_models()

    async def aclose(self) -> None:
        await self._inner.aclose()


BackendsFactory = Callable[[CoglossaConfig], dict[str, Backend]]


def _metered(make: BackendsFactory, spend: Spend, cap: _Cap) -> BackendsFactory:
    return lambda cfg: {n: MeteredBackend(b, spend, cap) for n, b in make(cfg).items()}


@dataclass
class Outcome:
    system: str
    group: Group
    status: Status
    result: SystemPairResult | None = None

    @property
    def chrf(self) -> float | None:
        if self.status != "complete" or self.result is None:
            return None
        return summarise(self.result).chrf_corpus

    @property
    def score(self) -> float | None:
        """What the group adds to the mean: its chrF, 0 when incomplete, None when the spending
        cap kept it from running."""
        if self.status in NOT_RUN:
            return None
        return self.chrf or 0.0

    @property
    def metricx(self) -> float | None:
        if self.status != "complete" or self.result is None or self.result.metricx_pending:
            return None
        return summarise(self.result).metricx_mean


@dataclass
class FlagResult:
    statuses: dict[str, str] = field(default_factory=dict)
    overall: TierMetrics | None = None
    reason: str = ""


def group_status(result: SystemPairResult) -> Status:
    if any(says_capped(e) for e in [result.error or "", *result.errors]):
        return "capped"
    untranslated = any(u.source.strip() and not u.output.strip() for u in result.units)
    return "incomplete" if result.status != "complete" or untranslated else "complete"


def run_state(outcomes: list[Outcome]) -> Literal["scored", "failed", "capped"]:
    """Whether one system's run has a score: not when the cap stopped it, nor when no group
    finished."""
    if any(o.status in NOT_RUN for o in outcomes):
        return "capped"
    return "scored" if any(o.status == "complete" for o in outcomes) else "failed"


@dataclass
class _Run:
    suite: Suite
    cand: Candidate
    folder: Path
    make: BackendsFactory
    scorer: Scorer | None
    force: bool
    log: Callable[[str], None]
    configs: dict[str, Path] = field(default_factory=dict)
    cap: _Cap = field(default_factory=_Cap)
    spend: dict[str, Spend] = field(default_factory=dict)

    def _spec(self, system: str, part: str) -> SystemConfig:
        model = self.cand.key if system == "baseline" else None
        return SystemConfig(name=system, kind=system, config=self.configs[part], model=model)

    def _save_spend(self) -> None:
        data = {k: v.__dict__ for k, v in self.spend.items()}
        write_atomic(self.folder / "spend.json", json.dumps(data, indent=2))

    async def group(self, system: str, group: Group) -> Outcome:
        """One group's outcome. After the cap, a group finished in an earlier run still counts
        (it needs no call). What the cap cut short is never kept: a stage can carry on without
        its model, so the file can read as finished, and the next run would not redo it."""
        capped, refused = self.cap.hit, self.cap.refused
        if capped and self.force:
            return Outcome(system, group, "not attempted")
        dataset = DatasetConfig(
            kind="parallel",
            path=group.source_file.parent,
            pairs=[group.pair.label],
            sentences=group.lines,
            source_file=group.source_file,
            reference_file=group.reference_file,
        )
        bench = BenchConfig(dataset=dataset, systems=[self._spec(system, group.part)])
        where = self.folder / system / group.folder
        try:
            await run_bench(
                bench,
                where,
                force=self.force,
                backends_factory=_metered(self.make, self.spend[system], self.cap),
                scorer=self.scorer,
                log=self.log,
            )
        finally:
            self._save_spend()
        path = where / "runs" / system / f"{group.pair.slug}.json"
        result = SystemPairResult.model_validate_json(path.read_text(encoding="utf-8"))
        status = group_status(result)
        if self.cap.refused > refused:
            path.unlink()
            if capped:
                return Outcome(system, group, "not attempted")
            status = "capped"
        self.log(f"bakeoff: {self.cand.model} {system} {group.label}: {status}")
        return Outcome(system, group, status, result)

    async def flags(self) -> FlagResult:
        found = FlagResult()
        records: list[SpanRecord] = []
        part = self.suite.config.flags
        sentences = self.suite.config.sentences.dir
        for pair in part.parsed():
            capped, refused = self.cap.hit, self.cap.refused
            if capped and self.force:
                found.statuses[pair.label] = "not attempted"
                continue
            dataset = DatasetConfig(
                kind="parallel",
                path=sentences,
                pairs=[pair.label],
                sentences=part.sentences,
                seed=part.seed,
                source_file=sentences / f"{pair.src}.txt",
                reference_file=sentences / f"{pair.tgt}.txt",
            )
            bench = BenchConfig(dataset=dataset, systems=[self._spec("pipeline", "sentences")])
            where = self.folder / "flags" / pair.slug
            try:
                await run_flag_test(
                    bench,
                    self.configs["sentences"],
                    where,
                    force=self.force,
                    backends_factory=_metered(self.make, self.spend["flags"], self.cap),
                    scorer=self.scorer,
                    log=self.log,
                )
            except ConfigError:
                raise
            except Exception as e:  # a failed pair is reported, and the others still run
                status = "failed"
                if self.cap.refused > refused:
                    status = "not attempted" if capped else "capped"
                found.statuses[pair.label] = status
                self.log(f"bakeoff: {self.cand.model} flags {pair.label}: {status}: {e}")
                continue
            finally:
                self._save_spend()
            jsonl = where / "flags" / f"{pair.slug}.jsonl"
            if self.cap.refused > refused:  # it carries on without its judge: not a measurement
                jsonl.unlink()
                found.statuses[pair.label] = "not attempted" if capped else "capped"
                continue
            text = jsonl.read_text(encoding="utf-8")
            records += [SpanRecord.model_validate_json(line) for line in text.splitlines()]
            found.statuses[pair.label] = "complete"
        if records:
            found.overall = flag_metrics(records).overall
        else:
            found.reason = "no pair of the flag test finished"
        return found


def _claim(folder: Path, stamp: dict[str, Any]) -> None:
    """A model's folder holds the results of one suite and one set of model settings."""
    path = folder / "suite.json"
    if path.is_file():
        if json.loads(path.read_text(encoding="utf-8")) != stamp:
            raise ConfigError(
                f"{folder} holds results made with another suite, version or settings for "
                f"{stamp['candidate']['model']}: run into another --out folder, or remove "
                "this one to start again"
            )
        return
    write_atomic(path, json.dumps(stamp, indent=2))


def _attribution(suite: Suite) -> str:
    data = suite.config.sums.parent / "ATTRIBUTION.txt"
    return data.read_text(encoding="utf-8") + (
        "\nChanges in this results folder (the licences above ask that they be shown):\n"
        "- */runs/*.json hold the sources and references above, unchanged, beside the "
        "models' translations of them.\n"
        "- flags/*/flags/*.jsonl and flags/*/flags/*.meta.json hold FLORES-200 reference "
        "translations with deliberately injected errors (omissions, changed numbers and "
        "names, replaced locked terms, untranslated text) and sources with a planted "
        "instruction, for testing.\n"
    )


def _fmt(value: float | None, digits: int = 2) -> str:
    return "" if value is None else f"{value:.{digits}f}"


def _pairs_csv(outcomes: list[Outcome]) -> str:
    buffer = io.StringIO()
    writer = csv.DictWriter(buffer, fieldnames=PAIR_COLUMNS, lineterminator="\n")
    writer.writeheader()
    for o in outcomes:
        r = o.result
        writer.writerow(
            {
                "system": o.system,
                "part": o.group.part,
                "document": o.group.document or "",
                "pair": o.group.pair.label,
                "status": o.status,
                "score": _fmt(o.score),
                "chrf": _fmt(o.chrf),
                "metricx": _fmt(o.metricx),
                "units": "" if r is None else len(r.units),
                "scored_units": "" if r is None else sum(u.metricx is not None for u in r.units),
                "words": o.group.words,
                "tokens_in": "" if r is None else r.tokens_in,
                "tokens_out": "" if r is None else r.tokens_out,
                "calls": "" if r is None else r.calls,
                "seconds": "" if r is None else f"{r.seconds:.0f}",
                "loops": "" if r is None else r.loops,
                "truncated": "" if r is None else r.truncated,
                "error": "" if r is None else (r.error or ""),
            }
        )
    return buffer.getvalue()


@dataclass(frozen=True)
class RowContext:
    suite: Suite
    cand: Candidate
    today: datetime.date
    harness: str
    dry_run: bool


def _flag_note(flags: FlagResult, spend: Spend, cand: Candidate) -> str:
    pairs = len(flags.statuses)
    done = sum(s == "complete" for s in flags.statuses.values())
    o = flags.overall
    if o is None:
        head = f"Flag test not measured: {flags.reason}."
    else:
        caught = sum(k.caught for k in o.kinds.values())
        injected = sum(k.total for k in o.kinds.values())
        head = (
            f"Flag test ({done} of {pairs} pairs, the model judging and back-translating, "
            f"rule-made errors): precision {_fmt(o.precision) or 'not measured'}, caught "
            f"{caught} of {injected} injected errors, flagged {o.false_positives} of "
            f"{o.clean_total} clean sentences."
        )
        if o.scoring_errors:
            head += f" {o.scoring_errors} of its passages lost a check to a failed call."
    cost = (
        f" (${cand.price.cost(spend.tokens_in, spend.tokens_out):.4f})"
        if cand.price.listed()
        else ""
    )
    return (
        f"{head} Its spend is not in cost_usd: {spend.tokens_in} tokens in, "
        f"{spend.tokens_out} out{cost}."
    )


def ledger_row(
    ctx: RowContext,
    system: str,
    outcomes: list[Outcome],
    spend: Spend,
    flags: FlagResult | None,
    flag_spend: Spend,
) -> dict[str, str]:
    suite, cand = ctx.suite, ctx.cand
    n = len(outcomes)
    complete = [o for o in outcomes if o.status == "complete"]
    incomplete = [o for o in outcomes if o.status == "incomplete"]
    not_run = [o for o in outcomes if o.status in NOT_RUN]
    state = run_state(outcomes)
    score = sum(o.score or 0.0 for o in outcomes) / n if state == "scored" else None
    words = sum(o.group.words for o in complete)
    all_words = sum(o.group.words for o in outcomes)
    cost = cand.price.cost(spend.tokens_in, spend.tokens_out) if cand.price.listed() else None
    per_unit = cost / (words / 1000) if cost is not None and state == "scored" else None
    notes: list[str] = []
    if state == "capped":  # the ledger reads these two prefixes on a row with a blank score
        notes.append(
            f"capped: the spending cap stopped the run with {len(not_run)} of {n} "
            "groups not finished, so it has no score and is not ranked."
        )
    elif state == "failed":
        notes.append(f"failed: none of the {n} groups finished (pairs.csv has each error).")
    if ctx.dry_run:
        notes.append("Dry run with a stub model: not a result.")
    notes.append(
        f"Coverage: {len(complete)} of {n} groups complete ({100 * len(complete) / n:.0f}%), "
        f"{words} of {all_words} source words; {len(incomplete)} incomplete, {len(not_run)} "
        "capped or not run."
    )
    if incomplete:
        zero = ", each counted as chrF 0 in score" if state == "scored" else ""
        notes.append(f"INCOMPLETE{zero}: {', '.join(o.group.label for o in incomplete)}.")
    metricx = [m for m in (o.metricx for o in complete) if m is not None]
    if metricx:
        notes.append(
            f"MetricX-24 {sum(metricx) / len(metricx):.2f} (lower is better): mean of "
            f"{len(metricx)} of {len(complete)} complete groups, each over its own scored "
            "passages."
        )
    else:
        notes.append("MetricX not measured: no scorer scored the translations.")
    results = [o.result for o in outcomes if o.result is not None]
    loops, truncated = sum(r.loops for r in results), sum(r.truncated for r in results)
    notes.append(f"Repetition loops: {loops}; calls that ran to the output limit: {truncated}.")
    notes.append(
        f"Tokens: {spend.tokens_in} in, {spend.tokens_out} out, over {spend.calls} calls; "
        "every call of this system in this folder that answered, incomplete groups and re-runs "
        "included. A call cut off at the output limit or as a loop reports no usage, so its "
        "tokens are not counted."
    )
    if cost is None:
        notes.append("Cost not measured: candidates.yaml has no listed price for this model.")
    else:
        per = (
            f"; cost_per_unit divides it by the {words} source words of the complete groups"
            if per_unit is not None
            else ""
        )
        notes.append(
            f"Cost: those tokens at {cand.price.provider}'s listed price on "
            f"{cand.price.checked} ({cand.price.source}){per}."
        )
    if system == "pipeline":
        assert flags is not None
        notes.append(_flag_note(flags, flag_spend, cand))
    else:
        notes.append("One pass: one call a chunk, with no guide, reviewer or checks.")
    s = suite.settings
    notes.append(
        f"Through OpenRouter, pinned to {', '.join(cand.providers)} with no fallback; "
        f"temperature {s['temperature']}, output limit {s['max_output_tokens']} tokens."
    )
    if cand.sources:
        notes.append(f"Weights facts: {'; '.join(cand.sources)} (checked {cand.checked}).")
    if not cand.open_weight or not cand.self_hostable:
        notes.append("A blank weights claim is not confirmed by a page.")
    if cand.note:
        notes.append(cand.note)
    effort = s["reasoning_effort"] if cand.reasoning == "effort" else "none (no reasoning control)"
    parts = suite.config
    score_unit = (
        f"chrF (0-100), mean of {n} groups: {len(parts.sentences.pairs)} pairs of "
        f"{parts.sentences.sentences} FLORES-200 sentences and {len(parts.documents.ids)} "
        f"news documents into {len(parts.documents.pairs)} languages; an incomplete group "
        "counts 0"
    )
    row = {
        "date": ctx.today.isoformat(),
        "test": TEST,
        "role": ROLE[system],
        "model": cand.model,
        "provider": cand.lab,
        "open_weight": cand.open_weight,
        "self_hostable": cand.self_hostable,
        "reasoning_effort": effort,
        "runs": "1",
        "score": _fmt(score),
        "score_max": "100",
        "score_unit": score_unit,
        "hard_rule_violations": "",
        "cost_usd": _fmt(cost, 4),
        "cost_per_unit": _fmt(per_unit, 4),
        "unit": suite.manifest["unit"] if per_unit is not None else "",
        "grader": GRADER,
        "notes": " ".join(notes),
        "source": SOURCE,
        "suite": suite.name,
        "suite_version": str(suite.version),
        "harness_commit": ctx.harness,
        **cand.weights.model_dump(),
    }
    problems = check_rows([row])
    if problems:
        raise ConfigError(f"{cand.model}: the ledger row is not valid: {problems[0]}")
    return row


def _summary(
    system: str, row: dict[str, str], outcomes: list[Outcome], flags: FlagResult | None
) -> dict[str, Any]:
    metricx = [m for m in (o.metricx for o in outcomes) if m is not None]
    results = [o.result for o in outcomes if o.result is not None]
    precision = None
    if flags is not None and flags.overall is not None:
        precision = flags.overall.precision
    return {
        "system": system,
        "state": run_state(outcomes),
        "score": float(row["score"]) if row["score"] else None,
        "metricx": sum(metricx) / len(metricx) if metricx else None,
        "groups": len(outcomes),
        "complete": sum(o.status == "complete" for o in outcomes),
        "incomplete": [o.group.label for o in outcomes if o.status == "incomplete"],
        "not_run": sum(o.status in NOT_RUN for o in outcomes),
        "loops": sum(r.loops for r in results),
        "truncated": sum(r.truncated for r in results),
        "flag_precision": precision,
        "cost_usd": float(row["cost_usd"]) if row["cost_usd"] else None,
        "cost_per_unit": float(row["cost_per_unit"]) if row["cost_per_unit"] else None,
    }


async def run_candidate(
    suite: Suite,
    cand: Candidate,
    out: Path,
    *,
    make_backends: BackendsFactory,
    scorer: Scorer | None,
    today: datetime.date,
    harness: str,
    force: bool = False,
    dry_run: bool = False,
    log: Callable[[str], None] = print,
) -> list[dict[str, str]]:
    """Run every group and the flag test for one model into `out/<key>/`; return its rows."""
    folder = out / cand.key
    stamp = {
        "suite": suite.name,
        "suite_version": suite.version,
        "suite_digest": suite.digest,
        "candidate": cand.model_dump(mode="json"),
    }
    _claim(folder, stamp)
    run = _Run(suite, cand, folder, make_backends, scorer, force, log)
    spent = folder / "spend.json"
    saved = json.loads(spent.read_text(encoding="utf-8")) if spent.is_file() else {}
    for key in (*SYSTEMS, "flags"):
        run.spend[key] = Spend(**saved.get(key, {}))
    for part, documents in (("sentences", False), ("documents", True)):
        run.configs[part] = folder / "configs" / f"{part}.yaml"
        made = model_config(suite, cand, documents=documents, dry_run=dry_run)
        text = yaml.safe_dump(made, sort_keys=False)
        write_atomic(run.configs[part], text)
    write_atomic(folder / "ATTRIBUTION.txt", _attribution(suite))
    outcomes = [await run.group(system, g) for g in suite.groups for system in SYSTEMS]
    flags = await run.flags()
    write_atomic(folder / "pairs.csv", _pairs_csv(outcomes))
    flag_data = {
        "pairs": flags.statuses,
        "overall": None if flags.overall is None else flags.overall.model_dump(),
        "reason": flags.reason,
    }
    write_atomic(folder / "flags.json", json.dumps(flag_data, indent=2))
    ctx = RowContext(suite, cand, today, harness, dry_run)
    rows, summaries = [], []
    for system in SYSTEMS:
        mine = [o for o in outcomes if o.system == system]
        system_flags = flags if system == "pipeline" else None
        row = ledger_row(ctx, system, mine, run.spend[system], system_flags, run.spend["flags"])
        rows.append(row)
        summaries.append(_summary(system, row, mine, system_flags))
    result = {**stamp, "model": cand.model, "rows": rows, "summary": summaries}
    write_atomic(folder / "result.json", json.dumps(result, indent=2, ensure_ascii=False))
    return rows


def _cell(value: float | None, digits: int = 2) -> str:
    return "not measured" if value is None else f"{value:.{digits}f}"


def _coverage(s: dict[str, Any]) -> str:
    text = f"{s['complete']} of {s['groups']}"
    return f"{text}, **incomplete**: {', '.join(s['incomplete'])}" if s["incomplete"] else text


def _ranking(system: str, runs: list[dict[str, Any]]) -> list[str]:
    """One system's table, best score first; equal scores share a rank."""
    pipeline = system == "pipeline"
    title = "Pipeline" if pipeline else "One-pass baseline"
    ranked = [r for r in runs if r["system"] == system and r["state"] == "scored"]
    ranked.sort(key=lambda r: (-r["score"], r["model"]))
    lines = [f"## {title} (role `{ROLE[system]}`)", ""]
    if not ranked:
        return [*lines, "No run to rank.", ""]
    flag = (" flag precision |", "---|") if pipeline else ("", "")
    lines += [
        "| rank | model | chrF (score) | MetricX | groups complete | loops / output limit "
        f"|{flag[0]} $ per 1,000 words |",
        f"|---|---|---|---|---|---|{flag[1]}---|",
    ]
    for r in ranked:
        rank = 1 + sum(other["score"] > r["score"] for other in ranked)
        precision = f" {_cell(r['flag_precision'])} |" if pipeline else ""
        lines.append(
            f"| {rank} | {r['model']} | {r['score']:.2f} | {_cell(r['metricx'])} "
            f"| {_coverage(r)} | {r['loops']} / {r['truncated']} |{precision} "
            f"{_cell(r['cost_per_unit'], 4)} |"
        )
    return [*lines, ""]


def results_md(suite: Suite, runs: list[dict[str, Any]]) -> str:
    """The results page: each system ranked in a table of its own, and the runs with no score
    (capped, or no group finished) apart, unranked."""
    lines = [
        f"# {suite.name} version {suite.version}",
        "",
        "chrF is the mean over every group; an incomplete group counts 0. The pipeline and the "
        "one-pass baseline are ranked apart, never against each other. MetricX is the mean over "
        "the complete groups it scored, so it leaves out the ones that count 0 in chrF: compare it "
        "only between runs with every group complete.",
        "",
    ]
    if any(r["model"] == STUB.model for r in runs):
        lines += ["**Dry run with a stub model: not a result.**", ""]
    for system in SYSTEMS:
        lines += _ranking(system, runs)
    unscored = [r for r in runs if r["state"] != "scored"]
    if unscored:
        lines += [
            "## Not ranked",
            "",
            "| model | system | why | groups complete | capped or not run | $ spent |",
            "|---|---|---|---|---|---|",
        ]
        lines += [
            f"| {r['model']} | {r['system']} | {r['state']} | {_coverage(r)} | {r['not_run']} "
            f"| {_cell(r['cost_usd'], 4)} |"
            for r in unscored
        ]
        lines.append("")
    return "\n".join(lines)


def write_ledger(
    suite: Suite, out: Path, log: Callable[[str], None] = print, *, dry_run: bool = False
) -> list[dict]:
    """`out/model-results.csv` and `out/results.md` from every model folder of this suite and
    version, and a copy of the manifest beside them. A dry run's rows and real ones never mix."""
    rows: list[dict[str, str]] = []
    runs: list[dict[str, Any]] = []
    for path in sorted(out.glob("*/result.json")):
        data = json.loads(path.read_text(encoding="utf-8"))
        if (data["candidate"]["model"] == STUB.model) != dry_run:
            kind = "a dry run's" if dry_run else "a real run's"
            log(f"ledger: left out {path.parent.name}: not {kind} results")
            continue
        if (data["suite"], data["suite_version"]) != (suite.name, suite.version):
            log(
                f"ledger: left out {path.parent.name}: suite {data['suite']} version "
                f"{data['suite_version']}, not {suite.name} version {suite.version}"
            )
            continue
        if data["suite_digest"] != suite.digest:
            raise ConfigError(
                f"{path.parent} was made with {suite.name} version {suite.version} but other "
                "data or settings; a changed suite is a new version (docs/model-bakeoff.md)"
            )
        rows += data["rows"]
        runs += [{"model": data["model"], **s} for s in data["summary"]]
    problems = check_rows(rows)
    if problems:
        raise ConfigError(f"the ledger rows are not valid: {problems[0]}")
    write_atomic(out / "model-results.csv", to_csv(rows))
    write_atomic(out / "manifest.json", suite.config.manifest.read_text(encoding="utf-8"))
    write_atomic(out / "results.md", results_md(suite, runs))
    return rows


def pick_candidates(suite: Suite, wanted: list[str] | None) -> list[Candidate]:
    if not wanted:
        return list(suite.candidates)
    by_name = {c.model: c for c in suite.candidates} | {c.key: c for c in suite.candidates}
    unknown = [w for w in wanted if w not in by_name]
    if unknown:
        known = ", ".join(c.model for c in suite.candidates)
        raise ConfigError(
            f"model '{unknown[0]}' is not in {suite.config.candidates} (known: {known}); add it "
            "there first, with its facts and price from the route's pages"
        )
    picked = {by_name[w].key: by_name[w] for w in wanted}
    return list(picked.values())


def estimate_lines(suite: Suite, candidates: list[Candidate]) -> list[str]:
    """What a run would cost, at October's tokens per source word and each listed price."""
    words = sum(g.words for g in suite.groups)
    part = suite.config.flags
    flag_words = 0
    for pair in part.parsed():
        sources = _lines(suite.config.sentences.dir / f"{pair.src}.txt")
        picked = pick_indexes(len(sources), part.sentences, part.seed)
        flag_words += sum(len(sources[i].split()) for i in picked)
    lines, total = [], 0.0
    for cand in candidates:
        if not cand.price.listed():
            raise ConfigError(
                f"{cand.model} has no listed price in {suite.config.candidates}: add it from "
                "the route's page, with its source and date, before estimating"
            )
        p_in, p_out = OCTOBER_TOKENS_PER_WORD["pipeline"]
        b_in, b_out = OCTOBER_TOKENS_PER_WORD["baseline"]
        pipeline = cand.price.cost(words * p_in, words * p_out)
        baseline = cand.price.cost(words * b_in, words * b_out)
        flags = cand.price.cost(
            flag_words * FLAG_PASSAGES * p_in, flag_words * FLAG_PASSAGES * p_out
        )
        cost = pipeline + baseline + flags
        total += cost
        lines.append(
            f"{cand.model}: about ${cost:.2f} (pipeline ${pipeline:.2f}, baseline "
            f"${baseline:.2f}, flag test ${flags:.2f}) at {cand.price.provider}'s price on "
            f"{cand.price.checked}"
        )
    lines.append(f"total: about ${total:.2f}")
    lines.append(
        f"An estimate, not a measurement: {words:,} source words a system and {flag_words:,} in "
        "the flag test, at October's tokens per source word (bench/m6-calibration, pipeline "
        f"{OCTOBER_TOKENS_PER_WORD['pipeline'][0]} in and "
        f"{OCTOBER_TOKENS_PER_WORD['pipeline'][1]} out, baseline "
        f"{OCTOBER_TOKENS_PER_WORD['baseline'][0]} and {OCTOBER_TOKENS_PER_WORD['baseline'][1]}"
        f"), the flag test as {FLAG_PASSAGES} passages a sentence at the pipeline's rate. "
        "The owner's go-ahead on it comes before any run."
    )
    return lines


def harness_commit(given: str | None, root: Path) -> str:
    """`<owner>/<repo>@<sha>`: as given (a bare sha is this repository's), or HEAD's."""
    if given is None:
        try:
            done = subprocess.run(
                ["git", "-C", str(root), "rev-parse", "--short=7", "HEAD"],
                capture_output=True,
                text=True,
                check=True,
            )
        except (OSError, subprocess.CalledProcessError) as e:
            raise ConfigError(
                f"cannot read the commit the bake-off runs on ({e}); pass --harness-commit"
            ) from e
        given = done.stdout.strip()
    value = given if "@" in given else f"{REPO}@{given}"
    if not _HARNESS.fullmatch(value):
        raise ConfigError(f"--harness-commit must be <owner>/<repo>@<sha>, not '{given}'")
    return value


def add_bakeoff_command(bench_sub: argparse._SubParsersAction) -> None:
    p = bench_sub.add_parser(
        "bakeoff", help="run the model bake-off suite for one model or all (CGL-230)"
    )
    p.add_argument("suite", metavar="SUITE.yaml", type=Path, help="the suite file")
    p.add_argument("--out", type=Path, help="the results folder (needed to run)")
    p.add_argument(
        "--model",
        action="append",
        metavar="ID",
        help="run only this model of the candidates file (repeatable); its rows join the "
        "folder's other rows of the same suite version",
    )
    p.add_argument(
        "--estimate", action="store_true", help="print what a run would cost and call nothing"
    )
    p.add_argument(
        "--dry-run",
        action="store_true",
        help="run the whole suite with a stub model: no network, no spend, not a result",
    )
    p.add_argument("--scorer-url", metavar="URL", help="the MetricX scorer; unset: chrF only")
    p.add_argument("--force", action="store_true", help="run again the groups that finished")
    p.add_argument(
        "--harness-commit",
        metavar="OWNER/REPO@SHA",
        help="the commit the rows name (default: this checkout's HEAD)",
    )


def _say(message: str) -> None:
    print(message, file=sys.stderr, flush=True)


def _stub_backends(cfg: CoglossaConfig) -> dict[str, Backend]:
    from coglossa.testing.fake_backend import FakeBackend

    return {BACKEND: FakeBackend(name=BACKEND)}


def bakeoff_command(
    args: argparse.Namespace,
    *,
    make_backends: BackendsFactory = build_backends,
    today: datetime.date | None = None,
    log: Callable[[str], None] = _say,
) -> int:
    suite = load_suite(args.suite)
    if args.estimate:
        for line in estimate_lines(suite, pick_candidates(suite, args.model)):
            print(line)
        return 0
    if args.out is None:
        raise ConfigError("--out is needed to run the bake-off")
    if args.dry_run:
        candidates, make_backends = [STUB], _stub_backends
    else:
        candidates = pick_candidates(suite, args.model)
        unpriced = [c.model for c in candidates if not c.price.listed()]
        if unpriced:
            raise ConfigError(
                f"{unpriced[0]} has no listed price in {suite.config.candidates}: add it from the "
                "route's page, with its source and date, before a run; its rows must say what "
                "was spent"
            )
        key_env = suite.config.backend.api_key_env
        if not os.environ.get(key_env):
            raise ConfigError(
                f"{key_env} is not set: the bake-off runs only on its own capped key, after the "
                "owner's go-ahead on the estimate (docs/model-bakeoff.md)"
            )
    harness = harness_commit(args.harness_commit, suite.path.resolve().parent)
    day = today or datetime.datetime.now(datetime.UTC).date()
    scorer = http_scorer(args.scorer_url) if args.scorer_url else None

    async def go() -> None:
        try:
            for cand in candidates:
                await run_candidate(
                    suite,
                    cand,
                    args.out,
                    make_backends=make_backends,
                    scorer=scorer,
                    today=day,
                    harness=harness,
                    force=args.force,
                    dry_run=args.dry_run,
                    log=log,
                )
        finally:
            if scorer is not None:
                await scorer.aclose()

    asyncio.run(go())
    rows = write_ledger(suite, args.out, log, dry_run=args.dry_run)
    print(f"wrote {len(rows)} ledger rows to {args.out / 'model-results.csv'}")
    print(f"wrote {args.out / 'results.md'} and {args.out / 'manifest.json'}")
    return 0
