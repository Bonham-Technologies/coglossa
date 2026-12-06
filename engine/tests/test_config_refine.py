"""CGL-159: the optional refine step's settings. Off by default, and a config that leaves it
off keeps its hash and snapshot, so runs and bench results made before are not redone."""

import pytest
from pydantic import ValidationError

from coglossa.config import (
    CoglossaConfig,
    config_hash,
    refine_role,
    validate_config,
)
from coglossa.schema import PipelineProfile
from tests.conftest import BASE_CONFIG

MODELS = {
    **BASE_CONFIG["models"],
    "model-c": {"backend": "fake", "context_window": 32768},
    "model-d": {"backend": "fake", "context_window": 32768},
}
JUDGED = {
    **BASE_CONFIG["roles"],
    "judge": {"model": "model-d"},
    "roundtrip": {"model": "model-c"},
}
ALL_OFF = {"short": False, "standard": False, "long-form": False}


def _cfg(profiles=None, roles=None) -> CoglossaConfig:
    data = {**BASE_CONFIG, "models": MODELS, "roles": roles or JUDGED}
    if profiles is not None:
        data["profiles"] = profiles
    return CoglossaConfig.model_validate(data)


def _messages(cfg, level):
    return [i.message for i in validate_config(cfg) if i.level == level]


def test_refine_is_off_for_every_profile_by_default():
    cfg = _cfg()
    assert cfg.profiles.refine == dict.fromkeys(PipelineProfile, False)
    assert not cfg.profiles.refine_on()
    assert not any(cfg.profiles.refines(p) for p in PipelineProfile)
    assert cfg.profiles.refine_attempts == 1
    assert cfg.roles.refine is None


def test_refine_is_set_per_profile_and_the_others_stay_off():
    cfg = _cfg(profiles={"refine": {"standard": True}})
    assert cfg.profiles.refines(PipelineProfile.STANDARD)
    assert not cfg.profiles.refines(PipelineProfile.SHORT)
    assert not cfg.profiles.refines(PipelineProfile.LONG_FORM)
    assert cfg.profiles.refine_on()


@pytest.mark.parametrize("attempts", [0, 6])
def test_the_attempt_cap_is_between_one_and_five(attempts):
    with pytest.raises(ValidationError):
        _cfg(profiles={"refine_attempts": attempts})
    assert _cfg(profiles={"refine_attempts": 3}).profiles.refine_attempts == 3


def test_a_config_that_leaves_refine_off_keeps_its_hash_and_snapshot():
    # the hash of the test config from before refine existed (test_config.py pins it too)
    assert config_hash(CoglossaConfig.model_validate(BASE_CONFIG)) == "dfc0dcacda21530e"
    plain = _cfg()
    spelled_out = _cfg(profiles={"refine": ALL_OFF, "refine_attempts": 1})
    assert config_hash(spelled_out) == config_hash(plain)
    assert spelled_out.model_dump(mode="json") == plain.model_dump(mode="json")
    snapshot = plain.model_dump(mode="json")
    assert "refine" not in snapshot["profiles"] and "refine_attempts" not in snapshot["profiles"]
    assert "refine" not in snapshot["roles"]
    assert CoglossaConfig.model_validate(snapshot) == plain  # an older snapshot loads as it was


def test_turning_refine_on_or_naming_its_role_changes_the_hash():
    plain = config_hash(_cfg())
    assert config_hash(_cfg(profiles={"refine": {"short": True}})) != plain
    on = _cfg(profiles={"refine": {"short": True}})
    assert config_hash(_cfg(profiles={"refine": {"short": True}, "refine_attempts": 2})) != (
        config_hash(on)
    )
    assert config_hash(_cfg(roles={**JUDGED, "refine": {"model": "model-b"}})) != plain


def test_the_refine_role_defaults_to_the_reviewer_and_is_listed_only_when_set():
    cfg = _cfg()
    assert refine_role(cfg) is cfg.roles.reviewer
    assert "refine" not in dict(cfg.roles.all_roles())
    own = _cfg(roles={**JUDGED, "refine": {"model": "model-b"}})
    assert refine_role(own) is own.roles.refine
    assert dict(own.roles.all_roles())["refine"] == "model-b"


def test_refine_needs_a_judge():
    no_judge = {k: v for k, v in JUDGED.items() if k != "judge"}
    cfg = _cfg(profiles={"refine": {"short": True}}, roles=no_judge)
    assert any("profiles.refine needs roles.judge" in m for m in _messages(cfg, "error"))
    off = _cfg(roles=no_judge)
    assert not any("refine" in m for m in _messages(off, "error"))


def test_a_refine_role_on_the_judges_model_is_a_warning():
    cfg = _cfg(roles={**JUDGED, "refine": {"model": "model-d"}})
    warnings = _messages(cfg, "warning")
    assert any("refine uses the judge's model 'model-d'" in m for m in warnings)
    assert not any("refine" in m for m in _messages(cfg, "error"))
    other = _cfg(roles={**JUDGED, "refine": {"model": "model-b"}})
    assert not any("refine" in m for m in _messages(other, "warning"))


def test_refine_on_with_the_reviewer_on_the_judges_model_warns_too():
    # one model for everything: the reviewer/judge clash is a warning, and refine names it too
    roles = {k: {"model": "model-a"} for k in JUDGED}
    single = {**BASE_CONFIG, "models": {"model-a": MODELS["model-a"]}, "roles": roles}
    cfg = CoglossaConfig.model_validate({**single, "profiles": {"refine": {"short": True}}})
    assert any("refine uses the judge's model" in m for m in _messages(cfg, "warning"))
    off = CoglossaConfig.model_validate(single)
    assert not any("refine" in m for m in _messages(off, "warning"))


def test_the_refine_role_answers_in_json():
    cfg = _cfg(roles={**JUDGED, "refine": {"model": "model-b", "output": "plain"}})
    assert any("roles.refine: output: plain" in m for m in _messages(cfg, "error"))


def test_an_extra_translator_cannot_take_the_name_of_the_earlier_version_with_refine_on():
    extra = [{"name": "reviewer", "prompt": "literal", "model": "model-b"}]
    cfg = _cfg(profiles={"refine": {"short": True}}, roles={**JUDGED, "extra_translators": extra})
    assert any("translator name 'reviewer'" in m for m in _messages(cfg, "error"))
    off = _cfg(roles={**JUDGED, "extra_translators": extra})
    assert not any("reviewer" in m for m in _messages(off, "error"))
