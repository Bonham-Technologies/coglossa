"""The context check (CGL-278): a server that quietly cuts a long prompt does not pass."""

import re

import pytest
import yaml

from coglossa.doctor import run_doctor
from coglossa.llm.types import (
    ChatRequest,
    ChatResponse,
    ContextOverflowError,
    OutputTruncatedError,
    PermanentBackendError,
)
from coglossa.schema import CheckStatus, DoctorCheck
from coglossa.testing.fake_backend import FakeBackend

CODE = re.compile(r"\b\d{6}\b")


class CuttingBackend(FakeBackend):
    """A server that accepts any prompt, and whose model sees only what `keep` leaves of it and
    answers with the codes it finds there."""

    def __init__(self, keep, answer=" ".join) -> None:
        super().__init__(name="local")
        self.keep, self.answer = keep, answer

    async def chat(self, request: ChatRequest) -> ChatResponse:
        prompt = "\n".join(m.content for m in request.messages)
        if '"probe"' not in prompt:
            return await super().chat(request)
        self.requests.append(request)
        return ChatResponse(content=self.answer(CODE.findall(self.keep(prompt))))


async def _model(tmp_path, backend, **model) -> DoctorCheck:
    raw = {
        "backends": {"local": {"base_url": "http://unused/v1"}},
        "models": {"fake-model": {"backend": "local", "context_window": 32768, **model}},
        "roles": {
            r: {"model": "fake-model"}
            for r in ("literal_translator", "contextual_translator", "reviewer", "profiler_guide")
        },
        "storage": {"path": str(tmp_path / "files")},
    }
    path = tmp_path / "coglossa.yaml"
    path.write_text(yaml.safe_dump(raw), encoding="utf-8")
    report = await run_doctor(path, backends_factory=lambda cfg: {"local": backend})
    return next(c for c in report.checks if c.name == "model fake-model")


@pytest.mark.parametrize(
    ("keep", "missing"),
    [
        (lambda p: p[len(p) // 4 :], "start"),
        (lambda p: p[: len(p) // 3] + p[-len(p) // 3 :], "middle"),
        (lambda p: p[: -len(p) // 4], "end"),
        (lambda p: p[-len(p) // 4 :], "start and middle"),
        (lambda p: p[: len(p) // 4], "middle and end"),
    ],
)
async def test_a_server_that_cuts_a_long_prompt_fails(tmp_path, keep, missing):
    check = await _model(tmp_path, CuttingBackend(keep))
    assert check.status is CheckStatus.FAIL
    assert "about 29491 tokens" in check.message
    assert f"did not see its {missing}," in check.message
    assert check.fix == (
        "set the server's own context length to at least 32768 tokens (for Ollama, "
        "OLLAMA_CONTEXT_LENGTH), or lower models.fake-model.context_window to what it reads"
    )


@pytest.mark.parametrize(
    "answer",
    [
        " ".join,
        lambda codes: "The codes are:\n" + "\n".join(f"- **{c}**" for c in codes),
        lambda codes: ", ".join(f"{c[:3]},{c[3:]}" for c in codes),
        lambda codes: f"<think>I see {codes[1]}</think>{codes}",
    ],
)
async def test_a_server_that_reads_the_whole_prompt_passes(tmp_path, answer):
    check = await _model(tmp_path, CuttingBackend(lambda p: p, answer))
    assert check.status is CheckStatus.PASS
    assert "read a prompt of about 29491 tokens to its end" in check.message


async def test_the_codes_are_new_each_time(tmp_path):
    backend = CuttingBackend(lambda p: p)
    await _model(tmp_path, backend)
    await _model(tmp_path, backend)
    seen = [set(CODE.findall(r.messages[-1].content)) for r in backend.requests]
    probes = [codes for codes in seen if codes]
    assert [len(codes) for codes in probes] == [3, 3]
    assert probes[0] != probes[1]


@pytest.mark.parametrize(
    ("model", "room"),
    [
        ({"context_window": 131072}, 2048),
        ({"context_window": 32768}, 1638),
        ({"context_window": 2048}, 102),
        ({"context_window": 32768, "max_output_tokens": 500}, 500),
    ],
)
async def test_a_model_that_reasons_first_has_room_to(tmp_path, model, room):
    """The answer gets half of what the prompt leaves of the window, so the server does not
    refuse the two together, and no more than the model may write."""
    backend = CuttingBackend(lambda p: p)
    await _model(tmp_path, backend, **model)
    assert backend.requests[-1].max_tokens == room


@pytest.mark.parametrize(
    "reply",
    [
        "OK",
        "",
        "123",
        OutputTruncatedError("local: cut off at max_tokens"),
        PermanentBackendError("local: chat completion has no text content"),
    ],
)
async def test_an_answer_that_shows_nothing_is_a_warning(tmp_path, reply):
    backend = FakeBackend(name="local")
    backend.script("probe", reply)
    check = await _model(tmp_path, backend)
    assert check.status is CheckStatus.WARN
    assert "context probe inconclusive" in check.message
    assert "fake-model" in check.fix


async def test_a_missing_code_from_a_model_that_only_translates_is_a_warning(tmp_path):
    """Such a model isn't asked to follow instructions elsewhere, so it may drop a code itself."""
    raw = {
        "backends": {"local": {"base_url": "http://unused/v1"}},
        "models": {
            "fake-model": {"backend": "local", "context_window": 32768},
            "plain-model": {"backend": "local", "context_window": 32768},
        },
        "roles": {
            "literal_translator": {"model": "fake-model"},
            "contextual_translator": {"model": "fake-model"},
            "extra_translators": [
                {"name": "mt", "prompt": "plain", "model": "plain-model", "output": "plain"}
            ],
            "reviewer": {"model": "fake-model"},
            "profiler_guide": {"model": "fake-model"},
        },
        "storage": {"path": str(tmp_path / "files")},
    }
    path = tmp_path / "coglossa.yaml"
    path.write_text(yaml.safe_dump(raw), encoding="utf-8")
    backend = CuttingBackend(lambda p: p[len(p) // 4 :])
    backend._models = ["fake-model", "plain-model"]
    report = await run_doctor(path, backends_factory=lambda cfg: {"local": backend})
    checks = {c.name: c for c in report.checks}
    assert checks["model fake-model"].status is CheckStatus.FAIL
    plain = checks["model plain-model"]
    assert plain.status is CheckStatus.WARN
    assert "left out the code at its start:" in plain.message
    assert "plain-model" in plain.fix


async def test_a_server_that_refuses_the_prompt_still_fails(tmp_path):
    backend = FakeBackend(name="local")
    backend.script("probe", ContextOverflowError("local: HTTP 400: too long"))
    check = await _model(tmp_path, backend)
    assert check.status is CheckStatus.FAIL
    assert (
        "the server rejected a prompt of about 29491 tokens; context_window 32768 is larger "
        "than it accepts" in check.message
    )
    assert check.fix == "lower models.fake-model.context_window"
