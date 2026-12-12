"""CGL-196: `coglossa doctor` checks each route's seats for the pairs the route serves."""

import yaml

from coglossa.doctor import run_doctor
from coglossa.llm.types import ChatRequest, ChatResponse, PermanentBackendError
from coglossa.schema import CheckStatus
from coglossa.testing.fake_backend import FakeBackend

MT_SEAT = {"model": "mt", "output": "plain"}


class PickyBackend(FakeBackend):
    """A dedicated translation model that refuses a language it does not serve, as
    TranslateGemma's chat template does."""

    def __init__(self, refused: tuple[str, ...] = ("Hausa",)) -> None:
        super().__init__(name="local", models=("fake-model", "mt", "judge-m"))
        self.refused = refused
        self.plain_prompts: list[str] = []

    async def chat(self, request: ChatRequest) -> ChatResponse:
        prompt = request.messages[-1].content
        if "INPUT_JSON" not in prompt:
            self.plain_prompts.append(prompt)
            for language in self.refused:
                if f"into {language}" in prompt:
                    raise PermanentBackendError(f"HTTP 400: unsupported language: {language}")
        return await super().chat(request)


def _config(tmp_path, routes, **roles):
    cfg = {
        "backends": {"local": {"base_url": "http://unused/v1", "timeout_s": 5}},
        "models": {
            "fake-model": {"backend": "local", "context_window": 4096},
            "mt": {"backend": "local", "context_window": 4096},
            "judge-m": {"backend": "local", "context_window": 4096},
        },
        "roles": {
            "literal_translator": {"model": "fake-model"},
            "contextual_translator": {"model": "fake-model"},
            "reviewer": {"model": "fake-model"},
            "profiler_guide": {"model": "fake-model"},
            **roles,
        },
        "routes": routes,
        "storage": {"path": str(tmp_path / "files")},
    }
    path = tmp_path / "coglossa.yaml"
    path.write_text(yaml.safe_dump(cfg), encoding="utf-8")
    return path


async def _doctor(path, backend):
    report = await run_doctor(
        path, probe_context=False, backends_factory=lambda cfg: {"local": backend}
    )
    return {c.name: c for c in report.checks}


async def test_a_routed_seat_whose_model_cannot_serve_a_pair_is_named(tmp_path):
    backend = PickyBackend()
    path = _config(
        tmp_path,
        [{"name": "african", "target": ["am", "ha"], "roles": {"literal_translator": MT_SEAT}}],
    )
    checks = await _doctor(path, backend)
    check = checks["route african: translator literal"]
    assert check.status is CheckStatus.FAIL
    assert check.message == (
        "model 'mt' can't translate English into Hausa: HTTP 400: unsupported language: Hausa; "
        "it translates English into Amharic"
    )
    assert check.fix == (
        "take ha out of route african's target, or give this seat a model that translates it"
    )
    # a model only plain seats use, here only a route's: its JSON output is not checked
    assert "JSON output not checked: only plain-text translators" in checks["model mt"].message
    assert sorted(p.split("\n\n")[0] for p in backend.plain_prompts) == [
        "Translate the following segment into Amharic, without additional explanation.",
        "Translate the following segment into Hausa, without additional explanation.",
    ]


async def test_a_routed_seat_that_serves_every_pair_passes(tmp_path):
    path = _config(
        tmp_path,
        [{"source": ["fr"], "target": ["am"], "roles": {"literal_translator": MT_SEAT}}],
    )
    checks = await _doctor(path, PickyBackend())
    check = checks["route routes[0]: translator literal"]
    assert check.status is CheckStatus.PASS
    assert check.message.startswith("translates French into Amharic in plain text: '[plain] ")


async def test_a_seat_the_route_inherits_is_checked_for_its_pairs_once(tmp_path):
    extra = [{"name": "mt", "prompt": "plain", "model": "mt", "output": "plain"}]
    backend = PickyBackend()
    path = _config(
        tmp_path,
        [
            {"name": "a", "target": ["ha"], "roles": {"judge": {"model": "judge-m"}}},
            {"name": "b", "target": ["ha"], "roles": {"roundtrip": {"model": "judge-m"}}},
        ],
        extra_translators=extra,
    )
    checks = await _doctor(path, backend)
    assert checks["translator mt"].status is CheckStatus.PASS  # into French, as before
    for name in ("route a: translator mt", "route b: translator mt"):
        assert checks[name].status is CheckStatus.FAIL
        assert "can't translate English into Hausa" in checks[name].message
    hausa = [p for p in backend.plain_prompts if "into Hausa" in p]
    assert len(hausa) == 1  # one model, prompt and pair is asked once


async def test_a_source_only_route_is_checked_against_the_other_routes_targets(tmp_path):
    backend = PickyBackend()
    path = _config(
        tmp_path,
        [
            {"name": "from-fr", "source": ["fr"], "roles": {"literal_translator": MT_SEAT}},
            {"target": ["ha"], "roles": {"judge": {"model": "judge-m"}}},
        ],
    )
    checks = await _doctor(path, backend)
    check = checks["route from-fr: translator literal"]
    assert check.status is CheckStatus.FAIL
    assert "can't translate French into Hausa" in check.message


async def test_a_source_only_route_with_no_target_to_try_says_so(tmp_path):
    path = _config(
        tmp_path, [{"name": "from-fr", "source": ["fr"], "roles": {"literal_translator": MT_SEAT}}]
    )
    checks = await _doctor(path, PickyBackend())
    check = checks["route from-fr: translator literal"]
    assert check.status is CheckStatus.PASS
    assert check.message == (
        "languages not checked: the route names no target language, and no other route names "
        "one to try"
    )


async def test_a_routes_reliability_problem_is_reported_with_its_name(tmp_path):
    path = _config(
        tmp_path,
        [{"name": "african", "target": ["am"], "roles": {"judge": {"model": "fake-model"}}}],
        judge={"model": "judge-m"},
    )
    report = await run_doctor(
        path, probe_context=False, backends_factory=lambda cfg: {"local": PickyBackend()}
    )
    assert report.checks[0].status is CheckStatus.FAIL
    assert (
        "route african: judge must use a different model from reviewer" in report.checks[0].message
    )
