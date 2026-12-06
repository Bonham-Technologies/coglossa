"""CGL-160: the optional ocr role, and how a picture reaches a model."""

import json

import httpx
import pytest

from coglossa.config import CoglossaConfig, StructuredOutput, config_hash, validate_config
from coglossa.llm.openai_compat import OpenAICompatBackend
from coglossa.llm.types import ChatMessage, ChatRequest
from tests.conftest import BASE_CONFIG, build_config

VISION = {**BASE_CONFIG["models"], "vision": {"backend": "fake", "context_window": 8192}}


def _with_ocr(**role) -> CoglossaConfig:
    roles = {**BASE_CONFIG["roles"], "ocr": {"model": "vision", **role}}
    return build_config(models=VISION, roles=roles)


def test_the_ocr_role_is_optional_and_leaves_an_existing_configs_hash_alone():
    cfg = build_config()
    assert cfg.roles.ocr is None
    assert "ocr" not in cfg.model_dump()["roles"]
    assert "ocr" not in dict(cfg.roles.all_roles())
    explicit = build_config(roles={**BASE_CONFIG["roles"], "ocr": None})
    assert config_hash(explicit) == config_hash(cfg)


def test_an_ocr_role_is_a_role_in_use():
    cfg = _with_ocr()
    assert dict(cfg.roles.all_roles())["ocr"] == "vision"
    assert config_hash(cfg) != config_hash(build_config(models=VISION))
    assert validate_config(cfg) == []


def test_an_ocr_role_naming_an_unknown_model_is_an_error():
    roles = {**BASE_CONFIG["roles"], "ocr": {"model": "nope"}}
    messages = [i.message for i in validate_config(build_config(roles=roles))]
    assert "role 'ocr' references unknown model 'nope'" in messages


@pytest.mark.parametrize(
    "setting", [{"output": "plain"}, {"prompt": "mine"}, {"segments_per_call": 2}]
)
def test_translator_settings_are_refused_on_the_ocr_role(setting):
    issues = validate_config(_with_ocr(**setting))
    assert [(i.level, i.message) for i in issues] == [
        (
            "error",
            "roles.ocr: output, prompt and segments_per_call are settings of a translator; the "
            "ocr role takes only model and max_output_tokens",
        )
    ]


def test_an_ocr_roles_output_limit_is_its_own():
    cfg = _with_ocr(max_output_tokens=1000)
    assert cfg.roles.ocr is not None and cfg.output_limit(cfg.roles.ocr) == 1000


async def test_a_picture_goes_with_the_text_as_a_content_list():
    sent = []

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append(json.loads(request.content))
        body = {"choices": [{"message": {"content": "Bonjour"}, "finish_reason": "stop"}]}
        return httpx.Response(200, json=body)

    backend = OpenAICompatBackend(
        "gpu", "http://x/v1", stream=False, transport=httpx.MockTransport(handler)
    )
    message = ChatMessage(role="user", content="Read this.", images=["data:image/png;base64,AA=="])
    assert message.model_dump() == {"role": "user", "content": "Read this."}
    request = ChatRequest(
        model="eyes",
        messages=[message, ChatMessage(role="user", content="plain")],
        schema_name="PlainText",
        json_schema={},
        structured_output=StructuredOutput.NONE,
    )
    assert (await backend.chat(request)).content == "Bonjour"
    await backend.aclose()
    assert sent[0]["messages"] == [
        {
            "role": "user",
            "content": [
                {"type": "text", "text": "Read this."},
                {"type": "image_url", "image_url": {"url": "data:image/png;base64,AA=="}},
            ],
        },
        {"role": "user", "content": "plain"},
    ]
