"""CGL-92: the memory settings; a config that leaves them alone keeps its hash."""

import pytest
from pydantic import ValidationError

from coglossa.config import CoglossaConfig, MemoryConfig, config_hash
from coglossa.prompts.check import validate_prompts
from coglossa.prompts.library import PromptLibrary
from tests.conftest import BASE_CONFIG


def _cfg(memory=None) -> CoglossaConfig:
    data = dict(BASE_CONFIG)
    if memory is not None:
        data["memory"] = memory
    return CoglossaConfig.model_validate(data)


def test_the_defaults_give_five_examples_at_a_close_match():
    assert _cfg().memory == MemoryConfig(examples=5, min_similarity=0.8)
    assert CoglossaConfig.model_validate({**BASE_CONFIG, "memory": None}).memory == MemoryConfig()


def test_a_config_without_memory_settings_keeps_its_hash_and_snapshot():
    # the hash of the test config from before the memory existed (test_config_subtitles too)
    assert config_hash(_cfg()) == "dfc0dcacda21530e"
    assert config_hash(_cfg({"examples": 5, "min_similarity": 0.8})) == config_hash(_cfg())
    assert "memory" not in _cfg().model_dump(mode="json")
    assert config_hash(_cfg({"examples": 2})) != config_hash(_cfg())


@pytest.mark.parametrize("memory", [{"examples": -1}, {"examples": 21}, {"min_similarity": 1.5}])
def test_nonsense_values_are_refused(memory):
    with pytest.raises(ValidationError):
        _cfg(memory)


def test_the_memory_prompt_is_checked_only_when_the_memory_is_on(tmp_path):
    bad = tmp_path / "memory"
    bad.mkdir()
    (bad / "v1.j2").write_text("{{ nope }}", encoding="utf-8")
    prompts = PromptLibrary(tmp_path)
    validate_prompts(_cfg({"examples": 0}), prompts)
    with pytest.raises(Exception, match="prompt 'memory' is unusable"):
        validate_prompts(_cfg(), prompts)
