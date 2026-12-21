"""CGL-196: routes give a language pair, or every pair into some languages, its own models for
any role."""

import pytest
import yaml

from coglossa.config import (
    CoglossaConfig,
    ConfigError,
    config_hash,
    language_matches,
    load_config,
    validate_config,
)
from coglossa.prompts.check import run_prompt_ids, run_prompt_ids_for, validate_prompts
from coglossa.prompts.library import PromptLibrary
from coglossa.segment.chunking import compute_budget, compute_run_budget
from tests.conftest import BASE_CONFIG

MODELS = {
    **BASE_CONFIG["models"],
    "model-c": {"backend": "fake", "context_window": 32768},
    "gemma": {"backend": "fake", "context_window": 8192},
    "judge-m": {"backend": "fake", "context_window": 32768},
}
GEMMA_SEAT = {"model": "gemma", "output": "plain", "prompt": "translategemma"}


def _cfg(routes, **overrides) -> CoglossaConfig:
    data = {**BASE_CONFIG, "models": MODELS, "routes": routes, **overrides}
    return CoglossaConfig.model_validate(data)


def _messages(cfg: CoglossaConfig, level: str = "error") -> list[str]:
    return [i.message for i in validate_config(cfg) if i.level == level]


@pytest.mark.parametrize(
    ("route_code", "lang", "matches"),
    [
        ("pt", "pt", True),
        ("pt", "pt-BR", True),
        ("pt", "PT_br", True),
        ("PT", "pt-br", True),
        ("pt-BR", "pt-BR", True),
        ("pt-BR", "pt_br", True),
        ("pt_BR", "PT-BR", True),
        ("pt-BR", "pt", False),
        ("pt-BR", "pt-PT", False),
        ("pt", "ptx", False),
        ("am", " Am ", True),
        ("zh-Hant", "zh-hant-TW", False),
    ],
)
def test_a_route_code_matches_its_spellings_and_a_base_code_every_variant(
    route_code, lang, matches
):
    assert language_matches(route_code, lang) is matches


def test_a_target_route_replaces_only_the_seats_it_names():
    cfg = _cfg([{"target": ["am", "ha"], "roles": {"literal_translator": GEMMA_SEAT}}])
    routed = cfg.for_pair("en", "ha")
    assert routed.roles.literal_translator.model == "gemma"
    assert routed.roles.contextual_translator == cfg.roles.contextual_translator
    assert routed.roles.reviewer == cfg.roles.reviewer
    assert routed.routes == []
    assert cfg.route_for("en", "ha") == 0
    assert cfg.for_pair("en", "fr").roles == cfg.roles
    assert cfg.route_for("en", "fr") is None
    assert cfg.for_pair(None, "am").roles.literal_translator.model == "gemma"


def test_routes_match_in_order_and_a_source_route_needs_a_known_source():
    cfg = _cfg(
        [
            {
                "name": "pt-pair",
                "source": ["pt"],
                "target": ["en"],
                "roles": {"judge": {"model": "judge-m"}},
            },
            {"name": "into-en", "target": ["en"], "roles": {"reviewer": {"model": "model-c"}}},
        ],
        roles={**BASE_CONFIG["roles"], "judge": {"model": "model-c"}},
    )
    assert cfg.route_for("pt-BR", "en") == 0
    assert cfg.route_for(None, "en") == 1  # the source is not known yet
    assert cfg.route_for("fr", "en") == 1
    assert cfg.route_label(0) == "pt-pair"
    assert cfg.for_pair("pt", "en").roles.reviewer.model == "model-a"  # first match only


def test_a_route_without_a_name_is_labelled_by_its_place():
    cfg = _cfg([{"source": ["fr"], "roles": {"reviewer": {"model": "model-c"}}}])
    assert cfg.route_label(0) == "routes[0]"
    assert cfg.route_for("fr", "de") == 0  # a source-only route matches every target


def test_extra_translators_unset_inherit_and_an_empty_list_clears_them():
    extra = [{"name": "third", "prompt": "contextual", "model": "model-c"}]
    roles = {**BASE_CONFIG["roles"], "extra_translators": extra}
    cfg = _cfg(
        [
            {"target": ["am"], "roles": {"reviewer": {"model": "model-c"}}},
            {"target": ["ha"], "roles": {"extra_translators": []}},
        ],
        roles=roles,
    )
    assert [t.name for t in cfg.for_pair("en", "am").roles.translators()] == [
        "literal",
        "contextual",
        "third",
    ]
    assert [t.name for t in cfg.for_pair("en", "ha").roles.translators()] == [
        "literal",
        "contextual",
    ]


def test_a_config_without_routes_dumps_and_hashes_as_before(make_config):
    base = make_config()
    assert "routes" not in base.model_dump(mode="json")
    assert config_hash(base) == "dfc0dcacda21530e"
    assert config_hash(make_config(routes=None)) == "dfc0dcacda21530e"
    assert make_config(routes=None).routes == []
    routed = _cfg([{"target": ["am"], "roles": {"literal_translator": GEMMA_SEAT}}])
    unrouted = _cfg([])
    assert config_hash(routed) != config_hash(unrouted)
    assert CoglossaConfig.model_validate(routed.model_dump(mode="json")) == routed
    dumped = routed.model_dump(mode="json")["routes"]
    assert dumped == [{"target": ["am"], "roles": {"literal_translator": {**GEMMA_SEAT}}}]
    assert routed.for_pair("en", "fr") is not routed  # the resolution carries no routes
    assert unrouted.for_pair("en", "fr") is unrouted


@pytest.mark.parametrize(
    ("route", "message"),
    [
        ({"roles": {"reviewer": {"model": "model-c"}}}, "names no source or target"),
        ({"target": ["am"], "roles": {}}, "changes no role"),
        ({"target": [], "roles": {"reviewer": {"model": "model-c"}}}, "at least 1"),
        ({"target": [False], "roles": {"reviewer": {"model": "model-c"}}}, 'quote it (e.g. "no")'),
        ({"target": [" "], "roles": {"reviewer": {"model": "model-c"}}}, "empty language code"),
        (
            {"name": "none", "target": ["am"], "roles": {"reviewer": {"model": "model-c"}}},
            "'none'",
        ),
        (
            {"name": "a b", "target": ["am"], "roles": {"reviewer": {"model": "model-c"}}},
            "letters, digits",
        ),
    ],
)
def test_a_route_that_cannot_work_is_refused(tmp_path, route, message):
    path = tmp_path / "c.yaml"
    path.write_text(yaml.safe_dump({**BASE_CONFIG, "models": MODELS, "routes": [route]}), "utf-8")
    with pytest.raises(ConfigError, match=message.replace("(", r"\(").replace(")", r"\)")):
        load_config(path)


def test_route_names_are_unique(tmp_path):
    route = {"name": "x", "target": ["am"], "roles": {"reviewer": {"model": "model-c"}}}
    path = tmp_path / "c.yaml"
    path.write_text(yaml.safe_dump({**BASE_CONFIG, "models": MODELS, "routes": [route, route]}))
    with pytest.raises(ConfigError, match="route name 'x' is used twice"):
        load_config(path)


def test_the_reliability_rules_are_checked_per_route():
    roles = {**BASE_CONFIG["roles"], "judge": {"model": "judge-m"}}
    cfg = _cfg(
        [
            {"name": "african", "target": ["am"], "roles": {"judge": {"model": "model-a"}}},
            # only the combination is wrong: this reviewer is the inherited judge's model
            {"target": ["ha"], "roles": {"reviewer": {"model": "judge-m"}}},
            {"target": ["yo"], "roles": {"literal_translator": {"model": "unknown"}}},
        ],
        roles=roles,
    )
    assert _messages(cfg) == [
        "route african: judge must use a different model from reviewer (scores are less "
        "reliable otherwise)",
        "route routes[1]: judge must use a different model from reviewer (scores are less "
        "reliable otherwise)",
        "route routes[2]: role 'translator:literal' references unknown model 'unknown'",
    ]


def test_a_base_problem_is_not_repeated_for_every_route():
    roles = {**BASE_CONFIG["roles"], "judge": {"model": "model-a"}}  # same as the reviewer
    cfg = _cfg([{"target": ["am"], "roles": {"literal_translator": GEMMA_SEAT}}], roles=roles)
    assert _messages(cfg) == [
        "judge must use a different model from reviewer (scores are less reliable otherwise)"
    ]


def test_a_route_whose_models_leave_no_room_for_a_chunk_is_named():
    models = {**MODELS, "tiny": {"backend": "fake", "context_window": 4096}}
    cfg = _cfg(
        [{"name": "small", "target": ["am"], "roles": {"reviewer": {"model": "tiny"}}}],
        models=models,
    )
    errors = _messages(cfg)
    assert len(errors) == 1
    assert errors[0].startswith("route small: model 'tiny' has a 4096-token context window")


def test_the_chunk_budget_fits_every_route_a_run_may_take():
    models = {**MODELS, "small": {"backend": "fake", "context_window": 16384}}
    cfg = _cfg(
        [
            {"source": ["fr"], "target": ["en"], "roles": {"reviewer": {"model": "small"}}},
            {"target": ["de"], "roles": {"reviewer": {"model": "small"}}},
        ],
        models=models,
    )
    base = compute_budget(cfg.for_pair("es", "en"))
    small = compute_budget(cfg.with_route(0))
    assert small.max_tokens < base.max_tokens
    # into en with the source not known yet, the fr route may apply after profiling
    assert compute_run_budget(cfg.pre_source_configs(None, "en")) == small
    assert compute_run_budget(cfg.pre_source_configs("es", "en")) == base
    assert compute_run_budget(cfg.pre_source_configs("fr", "en")) == small
    assert compute_run_budget(cfg.pre_source_configs(None, "it")) == base
    # a config without routes gets the budget it always had
    plain = _cfg([])
    assert compute_run_budget(plain.pre_source_configs(None, "en")) == compute_budget(plain)


def test_a_run_records_the_prompts_of_every_route_it_may_take():
    cfg = _cfg(
        [
            {"source": ["fr"], "roles": {"literal_translator": GEMMA_SEAT}},
            {"target": ["am"], "roles": {"judge": {"model": "judge-m"}}},
            {"target": ["de"], "roles": {"roundtrip": {"model": "judge-m"}}},
        ]
    )
    base = run_prompt_ids(cfg)
    assert run_prompt_ids_for(cfg, "en") == [*base, "translategemma"]
    assert run_prompt_ids_for(cfg, "am") == [*base, "translategemma", "judge"]
    assert run_prompt_ids_for(_cfg([]), "am") == base
    library = PromptLibrary(None)
    assert set(library.versions(run_prompt_ids_for(cfg, "am"))) >= {"judge", "translategemma"}


def test_every_route_prompt_is_checked_at_start(tmp_path):
    cfg = _cfg(
        [{"target": ["am"], "roles": {"literal_translator": {**GEMMA_SEAT, "prompt": "nope"}}}]
    )
    with pytest.raises(ConfigError, match="prompt 'nope' is unusable"):
        validate_prompts(cfg, PromptLibrary(None))


def test_a_picture_reader_is_the_oldest_pair_that_has_or_may_reach_one():
    """CGL-214: the runs of a file (oldest first) share the ocr seat of the oldest pair whose
    seats have one before profiling, or that may reach a route with one once profiling finds
    its source; None: no run of the file can read pictures."""
    models = {**MODELS, "vision": {"backend": "fake", "context_window": 8192}}
    cfg = _cfg(
        [
            {"name": "hausa", "target": ["ha"], "roles": {"ocr": {"model": "vision"}}},
            {"name": "amharic", "source": ["am"], "roles": {"ocr": {"model": "model-c"}}},
        ],
        models=models,
    )
    assert cfg.picture_reader([("fr", "en")]) is None
    assert cfg.picture_reader([("fr", "en"), ("fr", "ha")]).roles.ocr.model == "vision"
    assert cfg.picture_reader([(None, "en")]).roles.ocr.model == "model-c"
    assert cfg.picture_reader([(None, "en"), (None, "ha")]).roles.ocr.model == "model-c"
    assert cfg.picture_reader([("am", "en")]).roles.ocr.model == "model-c"
    # the oldest pair's reader wins, so a language added later never changes it
    assert cfg.picture_reader([(None, "ha"), (None, "en")]).roles.ocr.model == "vision"
    assert cfg.picture_reader([("fr", "en"), (None, "de")]).roles.ocr.model == "model-c"
    # a route an earlier one shadows for every source it names is never reached
    shadowed = _cfg(
        [
            {"target": ["en"], "roles": {"reviewer": {"model": "model-c"}}},
            {"source": ["am"], "roles": {"ocr": {"model": "vision"}}},
        ],
        models=models,
    )
    assert shadowed.picture_reader([(None, "en")]) is None
    assert shadowed.picture_reader([(None, "de")]).roles.ocr.model == "vision"
    plain = _cfg([], models=models)
    assert plain.picture_reader([(None, "en")]) is None
    with_ocr = _cfg([], models=models, roles={**BASE_CONFIG["roles"], "ocr": {"model": "vision"}})
    assert with_ocr.picture_reader([(None, "en")]) is with_ocr


def test_a_speech_reader_is_found_as_a_picture_reader_is():
    """CGL-252: recordings follow the picture rule (CGL-214): the oldest pair's own transcribe
    seat, else the first route that pair may take once profiling finds its source."""
    models = {**MODELS, "ears": {"backend": "fake", "context_window": 4096}}
    cfg = _cfg(
        [
            {"name": "hausa", "target": ["ha"], "roles": {"transcribe": {"model": "ears"}}},
            {"name": "japanese", "source": ["ja"], "roles": {"transcribe": {"model": "model-c"}}},
        ],
        models=models,
    )
    assert cfg.audio_reader([("fr", "en")]) is None
    assert cfg.audio_reader([("fr", "en"), ("fr", "ha")]).roles.transcribe.model == "ears"
    assert cfg.audio_reader([(None, "en")]).roles.transcribe.model == "model-c"
    assert cfg.audio_reader([("ja", "en")]).roles.transcribe.model == "model-c"
    assert cfg.audio_reader([(None, "ha"), (None, "en")]).roles.transcribe.model == "ears"
    # the two kinds of reader are found apart
    assert cfg.picture_reader([(None, "en")]) is None
    plain = _cfg([], models=models, roles={**BASE_CONFIG["roles"], "transcribe": {"model": "ears"}})
    assert plain.audio_reader([(None, "en")]) is plain
