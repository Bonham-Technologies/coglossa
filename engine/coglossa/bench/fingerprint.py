"""The output hash: a digest of only the settings that shape a system's translated text, so
that edits to thresholds, timeouts and the like do not force a re-translation."""

import dataclasses
import hashlib
import json
from pathlib import Path

from coglossa.bench.config import SystemConfig
from coglossa.bench.units import SOURCE_VERSION
from coglossa.config import CoglossaConfig, ConfigError
from coglossa.llm.agent import GUIDE_MEMORY_PROMPT, MEMORY_PROMPT
from coglossa.prompts.library import (
    BUILTIN_DIR,
    RENDER_VERSION,
    PromptLibrary,
    PromptNotFoundError,
)
from coglossa.segment.chunking import compute_budget

GEMMA_PROMPT = "translategemma"  # a built-in prompt only a seat that names it uses (CGL-161)
HY_MT2_PROMPT = "hy-mt2"  # likewise (CGL-243)
SEAT_ONLY_PROMPTS = (GEMMA_PROMPT, HY_MT2_PROMPT)


def seated_prompts(cfg: CoglossaConfig) -> set[str]:
    """The prompts of every translator seat, those of `roles` and of every route (CGL-196)."""
    seated = [routed for _, routed in cfg.route_configs()] if cfg.routes else [cfg]
    return {t.prompt for c in seated for t in c.roles.translators()}


def drop_unseated(cfg: CoglossaConfig, hashes: dict, prompt_ids: tuple[str, ...]) -> dict:
    """`hashes` without the seat-only prompts in `prompt_ids` that no seat uses, so a config
    keeps the hash it had before each of them was built in."""
    used = seated_prompts(cfg)
    for prompt_id in prompt_ids:
        if prompt_id not in used:
            hashes.pop(prompt_id, None)
    return hashes


def _backend(cfg: CoglossaConfig, key: str) -> dict:
    b = cfg.backends[key]
    return {"kind": b.kind, "base_url": b.base_url}


def prompt_hashes(cfg: CoglossaConfig, ids: list[str] | None = None) -> dict:
    """Each prompt's version and the hash of its template text, so an edit in place counts."""
    library = PromptLibrary(cfg.prompts_dir)
    if ids is None:
        dirs = [BUILTIN_DIR] + ([cfg.prompts_dir] if cfg.prompts_dir else [])
        ids = sorted({p.name for d in dirs if d.is_dir() for p in d.iterdir() if p.is_dir()})
    out = {}
    for prompt_id in ids:
        try:
            version, path = library.resolve(prompt_id)
        except PromptNotFoundError:  # a directory with no template in it
            continue
        out[prompt_id] = [version, hashlib.sha256(path.read_bytes()).hexdigest()]
    return out


def _file_hash(path: Path, what: str = "memory") -> str:
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError as e:
        raise ConfigError(f"cannot read the {what} file {path}: {e.strerror or e}") from e


def output_hash(cfg: CoglossaConfig, spec: SystemConfig) -> str:
    """16 hex characters over what shapes the translated text, and the tokens and time spent."""
    if spec.kind != "pipeline":
        model = cfg.models.get(spec.model or "")
        if model is None:
            raise ConfigError(f"model '{spec.model}' is not defined for system '{spec.name}'")
        shaping: dict = {
            "model_key": spec.model,
            "models": {spec.model: model.model_dump(mode="json")},
            "backends": {model.backend: _backend(cfg, model.backend)},
            "chunking": cfg.chunking.model_dump(mode="json"),
            # the chunk size also depends on every model of the roster (smallest window)
            "budget": dataclasses.asdict(compute_budget(cfg)),
            "prompts": prompt_hashes(cfg, [spec.translator().prompt]),
        }
        if spec.kind == "plain":  # CGL-91; a baseline's hash stays what it was
            shaping["translator"] = spec.translator().model_dump(mode="json")
            if spec.glossary is not None:  # CGL-243; without one the hash stays
                shaping["glossary"] = _file_hash(spec.glossary, "glossary")
        if cfg.routes:  # CGL-196: they shape the chunk budget; without them the hash stays
            shaping["routes"] = [r.model_dump(mode="json") for r in cfg.routes]
    else:
        shaping = {
            "backends": {k: _backend(cfg, k) for k in cfg.backends},
            "models": {k: m.model_dump(mode="json") for k, m in cfg.models.items()},
            "roles": cfg.roles.model_dump(mode="json"),
            "chunking": cfg.chunking.model_dump(mode="json"),
            "profiles": cfg.profiles.model_dump(mode="json"),
            "prompts": prompt_hashes(cfg),
        }
        if not cfg.profiles.refine_on():
            # CGL-159: a system that never refines keeps the hash it had before the prompt
            shaping["prompts"].pop("refine", None)
        if cfg.roles.ocr is None:
            # CGL-160: likewise for a system that reads no pictures and the ocr prompt
            shaping["prompts"].pop("ocr", None)
            # CGL-241: and the prompt for pictures inside documents
            shaping["prompts"].pop("ocr_picture", None)
        # CGL-161, CGL-243: likewise for a system with no seat that uses the translategemma or
        # hy-mt2 prompt
        drop_unseated(cfg, shaping["prompts"], SEAT_ONLY_PROMPTS)
        # CGL-196: each pair's route, when it takes them as a run would; a system's own route
        # (its seats are in `roles` then) counts too. Without either, the hash stays
        if cfg.routes:
            shaping["routes"] = [r.model_dump(mode="json") for r in cfg.routes]
        if spec.route is not None:
            shaping["route"] = spec.route
        if spec.memory is None:
            # CGL-92, CGL-287: likewise for a system without a memory and the prompts about one
            for prompt_id in (MEMORY_PROMPT, GUIDE_MEMORY_PROMPT):
                shaping["prompts"].pop(prompt_id, None)
        else:  # its file and settings shape the examples
            shaping["memory"] = {
                "file": _file_hash(spec.memory),
                "settings": cfg.memory.model_dump(mode="json"),
            }
    shaping["render_version"] = RENDER_VERSION
    shaping["source_version"] = SOURCE_VERSION
    blob = json.dumps(shaping, sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()[:16]
