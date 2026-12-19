"""Fail fast on unusable prompts: test-render every prompt a run uses, before any model call."""

from jinja2 import TemplateError

from coglossa.config import CoglossaConfig, ConfigError, TranslatorConfig
from coglossa.llm.agent import MEMORY_PROMPT
from coglossa.prompts.library import PromptLibrary, PromptNotFoundError
from coglossa.stages.ocr import OCR_PICTURE_PROMPT, OCR_PROMPT, ocr_vars, picture_vars
from coglossa.stages.plain import plain_vars

_LANGS = {"source_lang": "xx", "target_lang": "yy"}


def _translator_vars(t: TranslatorConfig) -> dict[str, object]:
    if t.plain:
        return plain_vars("xx", "yy", "A test sentence.")
    return {**_LANGS, "genre": "other", "register": "neutral"}


def validate_prompts(cfg: CoglossaConfig, prompts: PromptLibrary) -> None:
    """Every prompt a run may use renders: those of `roles` and of each route (CGL-196)."""
    for _, routed in cfg.route_configs() if cfg.routes else [(None, cfg)]:
        _validate(routed, prompts)


def _validate(cfg: CoglossaConfig, prompts: PromptLibrary) -> None:
    translators = cfg.roles.translators()
    checks: list[tuple[str, dict[str, object]]] = [
        ("profile", {"target_lang": "yy"}),
        *(("guide", {**_LANGS, "depth": depth}) for depth in ("light", "full", "partial")),
        ("guide_merge", dict(_LANGS)),
        *((t.prompt, _translator_vars(t)) for t in translators),
        ("reconcile", {**_LANGS, "translators": [t.name for t in translators]}),
        ("sweep", dict(_LANGS)),
    ]
    if cfg.roles.judge is not None:
        checks.append(("judge", dict(_LANGS)))
    if cfg.roles.roundtrip is not None:
        checks.append(("back_translate", {"from_lang": "yy", "to_lang": "xx"}))
    if cfg.roles.ocr is not None:
        checks.append((OCR_PROMPT, ocr_vars(1)))
        checks.append((OCR_PICTURE_PROMPT, picture_vars("page 1, picture 1")))
    if cfg.profiles.refine_on():
        checks.append(("refine", dict(_LANGS)))
    if cfg.memory.examples:  # CGL-92: added to the prompts given past translations
        checks.append((MEMORY_PROMPT, {}))
    for prompt_id, variables in checks:
        try:
            prompts.render(prompt_id, **variables)
        except (PromptNotFoundError, TemplateError, OSError, UnicodeDecodeError) as e:
            raise ConfigError(f"prompt '{prompt_id}' is unusable: {e}") from e


def run_prompt_ids(cfg: CoglossaConfig) -> list[str]:
    """Prompt ids a run may use, in report order (spec §4.6: every result names its prompt)."""
    translators = list(dict.fromkeys(t.prompt for t in cfg.roles.translators()))
    ids = ["profile", "guide", "guide_merge", "reconcile", "sweep", *translators]
    if cfg.roles.judge is not None:
        ids.append("judge")
    if cfg.roles.roundtrip is not None:
        ids.append("back_translate")
    if cfg.roles.ocr is not None:
        ids += [OCR_PROMPT, OCR_PICTURE_PROMPT]  # CGL-241: pictures inside documents
    if cfg.profiles.refine_on():  # CGL-159; a run without it names the prompts it did before
        ids.append("refine")
    return ids


def run_prompt_ids_for(cfg: CoglossaConfig, target_lang: str) -> list[str]:
    """Prompt ids a run into `target_lang` may use: those of `roles` and of every route it may
    take, whatever its source turns out to be (CGL-196). Without routes, run_prompt_ids."""
    if not cfg.routes:
        return run_prompt_ids(cfg)
    ids = [pid for routed in cfg.target_configs(target_lang) for pid in run_prompt_ids(routed)]
    return list(dict.fromkeys(ids))
