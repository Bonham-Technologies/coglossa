"""The bench config file: the dataset, the systems to compare, and the optional scorer and
injector (spec: M6)."""

import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

from coglossa.config import (
    MAX_SEGMENTS_PER_CALL,
    PLAIN_PROMPT,
    ConfigError,
    TranslatorConfig,
    TranslatorOutput,
    _check_header_names,
    _first_error,
)

_SAFE_NAME = re.compile(r"^[A-Za-z0-9._-]+$")


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


@dataclass(frozen=True)
class Pair:
    src: str
    tgt: str

    @property
    def label(self) -> str:
        return f"{self.src}>{self.tgt}"

    @property
    def slug(self) -> str:
        return f"{self.src}-{self.tgt}"


def parse_pair(text: str) -> Pair:
    src, sep, tgt = text.partition(">")
    if not sep or not src.strip() or not tgt.strip() or ">" in tgt:
        raise ValueError(f"pairs must be written src>tgt, e.g. en>es; got '{text}'")
    return Pair(src.strip(), tgt.strip())


class DatasetConfig(_Strict):
    kind: Literal["flores200", "parallel"]
    path: Path
    split: Literal["dev", "devtest"] = "devtest"
    pairs: list[str] = Field(min_length=1)
    sentences: int = Field(100, ge=1)
    seed: int = 1
    source_file: Path | None = None  # parallel only
    reference_file: Path | None = None  # parallel only

    @model_validator(mode="after")
    def _check(self) -> "DatasetConfig":
        for text in self.pairs:
            parse_pair(text)
        if self.kind == "parallel":
            if self.source_file is None:
                raise ValueError("a parallel dataset needs source_file")
            if self.reference_file is None:
                raise ValueError("a parallel dataset needs reference_file")
        return self

    def parsed_pairs(self) -> list[Pair]:
        return [parse_pair(text) for text in self.pairs]


SystemKind = Literal["pipeline", "baseline", "plain"]


class SystemConfig(_Strict):
    """`pipeline`: a whole Coglossa config. `baseline`: one model translating each chunk in one
    pass, with the built-in contextual prompt. `plain` (CGL-91): one model that answers in
    plain text, translating one segment per call (or `segments_per_call`) with `prompt`."""

    name: str
    kind: SystemKind
    config: Path
    model: str | None = None  # the model key a baseline translates with
    prompt: str | None = None  # plain only; unset: the built-in plain prompt
    segments_per_call: int | None = Field(None, ge=1, le=MAX_SEGMENTS_PER_CALL)  # plain only
    # plain only (CGL-243): a glossary (CSV, TSV or TBX, read as a set's import reads it) whose
    # entries the seat's template gets as `terms`; two systems with one model and prompt, one
    # with it and one without, measure what the terms gain
    glossary: Path | None = None
    # pipeline only (CGL-159): refine on (true) or off (false) for every profile of the config;
    # unset: as the config says. Two systems with one config compare refine on and off.
    refine: bool | None = None
    # pipeline only (CGL-92): a TMX file of past approved translations the system takes
    # examples from, as a set with that memory would; two systems with one config, one with
    # it and one without, measure what it gains. Each pair of the bench needs units in it.
    memory: Path | None = None
    # pipeline only (CGL-196): the config's route this system takes for every pair, by its name
    # or its place in `routes` (from 0), or "none" for the config's roles alone; unset: each
    # pair takes its route as a run would. Systems with one config compare routes for a pair.
    route: str | int | None = None

    @model_validator(mode="after")
    def _check(self) -> "SystemConfig":
        if not _SAFE_NAME.fullmatch(self.name):
            raise ValueError(
                f"system name '{self.name}' must use only letters, digits, '.', '_' and '-'"
            )
        if self.kind != "pipeline" and not self.model:
            what = "a baseline" if self.kind == "baseline" else "a plain system"
            raise ValueError(f"{what} needs model: the model key it translates with")
        if self.kind != "plain" and (self.prompt is not None or self.segments_per_call):
            raise ValueError("prompt and segments_per_call are for a plain system only")
        if self.kind != "plain" and self.glossary is not None:
            raise ValueError("glossary is for a plain system only")
        if self.kind != "pipeline" and self.refine is not None:
            raise ValueError("refine is for a pipeline system only")
        if self.kind != "pipeline" and self.memory is not None:
            raise ValueError("memory is for a pipeline system only")
        if self.kind != "pipeline" and self.route is not None:
            raise ValueError("route is for a pipeline system only")
        if isinstance(self.route, int) and self.route < 0:
            raise ValueError(
                f"route number {self.route}: routes are numbered from 0 in the order the config "
                "lists them"
            )
        return self

    def translator(self) -> TranslatorConfig:
        """The one translator of a baseline or plain system."""
        assert self.model is not None
        if self.kind == "plain":
            return TranslatorConfig(
                name="baseline",
                prompt=self.prompt or PLAIN_PROMPT,
                model=self.model,
                output=TranslatorOutput.PLAIN,
                segments_per_call=self.segments_per_call,
            )
        return TranslatorConfig(name="baseline", prompt="contextual", model=self.model)


class InjectorConfig(_Strict):
    config: Path
    model: str


class TierCuts(_Strict):
    a_max: float = 5.0
    b_max: float = 10.0

    @model_validator(mode="after")
    def _ordered(self) -> "TierCuts":
        if self.a_max > self.b_max:
            raise ValueError(f"a_max ({self.a_max:g}) must not be above b_max ({self.b_max:g})")
        return self


class BenchConfig(_Strict):
    dataset: DatasetConfig
    systems: list[SystemConfig] = Field(min_length=1)
    scorer_url: str | None = None
    # the scorer's token and a hosting platform's headers, as `scorer.api_key_env` and
    # `scorer.extra_headers_env` in a Coglossa config: names of the variables holding them
    scorer_api_key_env: str | None = None
    scorer_extra_headers_env: dict[str, str] = Field(default_factory=dict)
    injector: InjectorConfig | None = None
    tiers: TierCuts = Field(default_factory=TierCuts)

    @field_validator("scorer_extra_headers_env")
    @classmethod
    def _header_names(cls, value: dict[str, str]) -> dict[str, str]:
        return _check_header_names(value)

    def missing_scorer_variables(self) -> list[str]:
        """The scorer's credential variables that are not set."""
        names = [self.scorer_api_key_env, *self.scorer_extra_headers_env.values()]
        return [n for n in names if n and not os.environ.get(n)]

    @model_validator(mode="after")
    def _unique_names(self) -> "BenchConfig":
        seen: set[str] = set()
        for s in self.systems:
            if s.name in seen:
                raise ValueError(f"system name '{s.name}' is used twice")
            seen.add(s.name)
        return self


def _bench_error(e: ValidationError) -> str:
    """Task 1's one-line format, with list positions written systems[0] and pydantic's
    'Value error, ' prefix dropped from our own messages."""
    line = _first_error(e).replace(": Value error, ", ": ", 1)
    return re.sub(r"\.(\d+)(?=[.:])", r"[\1]", line)


def load_bench_config(path: Path) -> BenchConfig:
    if not path.is_file():
        raise ConfigError(f"bench config file not found: {path}")
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    except yaml.YAMLError as e:
        raise ConfigError(f"{path}: invalid YAML: {' '.join(str(e).split())}") from e
    except (OSError, UnicodeDecodeError) as e:
        raise ConfigError(f"cannot read bench config file {path}: {e}") from e
    if not isinstance(raw, dict):
        raise ConfigError(f"{path}: top level must be a mapping of sections")
    try:
        cfg = BenchConfig.model_validate(raw)
    except ValidationError as e:
        raise ConfigError(f"{path}: {_bench_error(e)}") from e
    base = path.resolve().parent

    def resolve(p: Path) -> Path:
        return (base / p).resolve()

    ds = cfg.dataset
    dataset = ds.model_copy(
        update={
            "path": resolve(ds.path),
            "source_file": resolve(ds.source_file) if ds.source_file else None,
            "reference_file": resolve(ds.reference_file) if ds.reference_file else None,
        }
    )
    systems = [
        s.model_copy(
            update={
                "config": resolve(s.config),
                "memory": resolve(s.memory) if s.memory is not None else None,
                "glossary": resolve(s.glossary) if s.glossary is not None else None,
            }
        )
        for s in cfg.systems
    ]
    injector = (
        cfg.injector.model_copy(update={"config": resolve(cfg.injector.config)})
        if cfg.injector
        else None
    )
    return cfg.model_copy(update={"dataset": dataset, "systems": systems, "injector": injector})
