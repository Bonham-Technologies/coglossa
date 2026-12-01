"""CGL-91: the settings of a translator that answers in plain text, and where they may go."""

import pytest

from coglossa.config import PLAIN_PROMPT, TranslatorOutput, config_hash, validate_config
from coglossa.languages import label, language_name
from coglossa.prompts.check import validate_prompts
from coglossa.prompts.library import PromptLibrary
from tests.conftest import BASE_CONFIG, build_config

MODELS = {**BASE_CONFIG["models"], "model-c": {"backend": "fake", "context_window": 32768}}


def _errors(**roles):
    cfg = build_config(models=MODELS, roles={**BASE_CONFIG["roles"], **roles})
    return [i.message for i in validate_config(cfg) if i.level == "error"]


def test_a_seat_with_output_plain_uses_the_builtin_plain_prompt():
    cfg = build_config(
        roles={
            **BASE_CONFIG["roles"],
            "literal_translator": {"model": "model-a", "output": "plain"},
            "contextual_translator": {
                "model": "model-b",
                "output": "plain",
                "prompt": "hunyuan",
                "segments_per_call": 4,
            },
        }
    )
    literal, contextual = cfg.roles.translators()
    assert (literal.name, literal.prompt, literal.plain) == ("literal", PLAIN_PROMPT, True)
    assert literal.segments_per_call is None
    assert (contextual.prompt, contextual.segments_per_call) == ("hunyuan", 4)
    assert validate_config(cfg) == []


def test_json_seats_are_as_before():
    literal, contextual = build_config().roles.translators()
    assert (literal.prompt, literal.output) == ("literal", TranslatorOutput.JSON)
    assert (contextual.prompt, contextual.plain) == ("contextual", False)


def test_the_new_settings_leave_an_existing_configs_hash_alone():
    cfg = build_config()
    assert "output" not in cfg.roles.model_dump()["reviewer"]
    explicit = build_config(
        roles={**BASE_CONFIG["roles"], "reviewer": {"model": "model-a", "output": "json"}}
    )
    assert config_hash(explicit) == config_hash(cfg)
    plain = build_config(
        roles={
            **BASE_CONFIG["roles"],
            "literal_translator": {"model": "model-a", "output": "plain"},
        }
    )
    assert config_hash(plain) != config_hash(cfg)


@pytest.mark.parametrize("role", ["reviewer", "profiler_guide", "judge", "roundtrip"])
def test_only_translators_may_answer_in_plain_text(role):
    errors = _errors(**{role: {"model": "model-c", "output": "plain"}})
    assert errors == [
        f"roles.{role}: output: plain is for translators only; the {role} must answer in JSON, "
        "so give it a model that can"
    ]


def test_plain_settings_on_a_json_role_are_refused():
    errors = _errors(reviewer={"model": "model-a", "prompt": "plain", "segments_per_call": 2})
    assert errors == [
        "roles.reviewer: prompt and segments_per_call are settings of a translator with "
        "output: plain; remove them"
    ]


def test_plain_settings_on_a_json_translator_are_refused():
    errors = _errors(
        literal_translator={"model": "model-a", "prompt": "mine"},
        extra_translators=[
            {"name": "x", "prompt": "contextual", "model": "model-a", "segments_per_call": 3}
        ],
    )
    assert errors == [
        "roles.literal_translator: prompt applies only with output: plain; a translator with a "
        "JSON prompt of your own goes under extra_translators",
        "translator 'x': segments_per_call applies only with output: plain",
    ]


def test_segments_per_call_is_bounded():
    with pytest.raises(ValueError, match="less than or equal to 50"):
        build_config(
            roles={
                **BASE_CONFIG["roles"],
                "literal_translator": {
                    "model": "model-a",
                    "output": "plain",
                    "segments_per_call": 51,
                },
            }
        )


def test_a_plain_prompt_is_checked_with_the_text_it_gets(tmp_path):
    mine = tmp_path / "mine" / "v1.j2"
    mine.parent.mkdir()
    mine.write_text("Into {{ target_language }}: {{ text }}", encoding="utf-8")
    cfg = build_config(
        prompts_dir=str(tmp_path),
        roles={
            **BASE_CONFIG["roles"],
            "extra_translators": [
                {"name": "mt", "prompt": "mine", "model": "model-b", "output": "plain"}
            ],
        },
    )
    validate_prompts(cfg, PromptLibrary(cfg.prompts_dir))  # renders: `text` is given


def test_language_names_for_a_one_line_prompt():
    assert language_name("ha") == "Hausa"
    assert language_name("zh-Hans") == "Chinese, in Simplified Chinese characters"
    assert language_name("qqq") == "qqq"
    assert label("zh-Hans") == "Chinese, in Simplified Chinese characters (zh-Hans)"
    assert label("qqq") == "qqq"
