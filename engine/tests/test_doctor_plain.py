"""CGL-91: `coglossa doctor` asks a plain-text translator to translate one sentence."""

import re

import yaml

from coglossa.doctor import run_doctor
from coglossa.llm.types import ChatResponse, PermanentBackendError
from coglossa.schema import CheckStatus
from coglossa.testing.fake_backend import FakeBackend
from coglossa.testing.fake_openai import FakeOpenAIServer

FIX = (
    "make prompt 'plain' ask for the translation alone; if model 'mt' is a general chat model, "
    "remove output: plain from this translator"
)


def _config(tmp_path, base_url, *, mt_prompt="plain", **extra):
    cfg = {
        "backends": {"local": {"base_url": base_url, "max_concurrency": 2, "timeout_s": 5}},
        "models": {
            "fake-model": {"backend": "local", "context_window": 4096},
            "mt": {"backend": "local", "context_window": 2048},  # json_schema by default
        },
        "roles": {
            "literal_translator": {"model": "fake-model"},
            "contextual_translator": {"model": "fake-model"},
            "extra_translators": [
                {"name": "hunyuan", "prompt": mt_prompt, "model": "mt", "output": "plain"}
            ],
            "reviewer": {"model": "fake-model"},
            "profiler_guide": {"model": "fake-model"},
        },
        "storage": {"path": str(tmp_path / "files")},
        **extra,
    }
    path = tmp_path / "coglossa.yaml"
    path.write_text(yaml.safe_dump(cfg), encoding="utf-8")
    return path


def _by_name(report):
    return {c.name: c for c in report.checks}


async def _doctor(tmp_path, backend, **config):
    path = _config(tmp_path, "http://unused/v1", **config)
    return _by_name(
        await run_doctor(path, probe_context=False, backends_factory=lambda cfg: {"local": backend})
    )


async def test_a_plain_translator_that_answers_with_a_translation_passes(tmp_path):
    with FakeOpenAIServer(models=("fake-model", "mt")) as server:
        checks = _by_name(await run_doctor(_config(tmp_path, server.base_url)))
        sent = [r for r in server.requests if "INPUT_JSON" not in str(r["messages"])]
    check = checks["translator hunyuan"]
    assert check.status is CheckStatus.PASS
    assert check.message == (
        "translates one sentence in plain text: "
        "'[plain] The library opens at nine o'clock every morning.'"
    )
    assert [m["content"] for m in sent[0]["messages"]] == [
        "Translate the following segment into French, without additional explanation.\n\n"
        "The library opens at nine o'clock every morning."
    ]
    # only a plain translator uses the model: its JSON output is not checked
    assert checks["model mt"].status is CheckStatus.PASS
    assert "JSON output not checked: only plain-text translators" in checks["model mt"].message
    assert "json_schema output works" in checks["model fake-model"].message


async def test_a_model_no_role_uses_still_gets_its_json_check(tmp_path):
    """Only a model that plain translators alone use skips the JSON check; one no role uses
    (a bench baseline's, say) is checked as before."""
    backend = FakeBackend(name="local", models=("fake-model", "mt", "spare"))
    path = _config(tmp_path, "http://unused/v1")
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    raw["models"]["spare"] = {"backend": "local", "context_window": 4096}
    path.write_text(yaml.safe_dump(raw), encoding="utf-8")
    report = await run_doctor(
        path, probe_context=False, backends_factory=lambda cfg: {"local": backend}
    )
    checks = _by_name(report)
    assert "json_schema output works" in checks["model spare"].message
    assert "JSON output not checked" in checks["model mt"].message


async def test_an_explanation_with_the_translation_is_the_wrong_shape(tmp_path):
    backend = FakeBackend(name="local", models=("fake-model", "mt"))
    backend.script(
        "plain", "Sure! Here is the translation:\n\nLa bibliothèque ouvre à neuf heures."
    )
    check = (await _doctor(tmp_path, backend))["translator hunyuan"]
    assert check.status is CheckStatus.FAIL
    assert check.message == (
        "asked to translate one sentence into French in plain text, it answered with 2 lines "
        "for 1 sentence, so it probably added an explanation or notes, or joined or split "
        "lines: 'Sure! Here is the translation: La bibliothèque ouvre à neuf heures.'"
    )
    assert check.fix == FIX


async def test_a_json_answer_is_the_wrong_shape(tmp_path):
    backend = FakeBackend(name="local", models=("fake-model", "mt"))
    backend.script("plain", '{"spans": [{"text": "' + "La bibliothèque " * 10 + '"}]}')
    check = (await _doctor(tmp_path, backend))["translator hunyuan"]
    assert check.status is CheckStatus.FAIL
    assert 'it answered in JSON instead of plain text: \'{"spans"' in check.message
    assert check.message.endswith("...'")  # a long answer is cut short


async def test_the_sentence_given_back_unchanged_is_a_warning(tmp_path):
    backend = FakeBackend(name="local", models=("fake-model", "mt"))
    backend.script("plain", "The library opens at nine o'clock every morning.")
    check = (await _doctor(tmp_path, backend))["translator hunyuan"]
    assert check.status is CheckStatus.WARN
    assert check.fix == "check that prompt 'plain' passes the target language to the model"


async def test_a_failed_call(tmp_path):
    backend = FakeBackend(name="local", models=("fake-model", "mt"))
    backend.script("plain", PermanentBackendError("HTTP 400: bad request"))
    check = (await _doctor(tmp_path, backend))["translator hunyuan"]
    assert check.status is CheckStatus.FAIL
    assert check.message == "asked to translate one sentence, it failed: HTTP 400: bad request"


async def test_an_unusable_prompt_points_at_the_prompts_check(tmp_path):
    backend = FakeBackend(name="local", models=("fake-model", "mt"))
    checks = await _doctor(tmp_path, backend, mt_prompt="missing")
    assert checks["prompts"].status is CheckStatus.FAIL
    assert checks["translator hunyuan"].message == (
        "its prompt 'missing' cannot be used (see the prompts check)"
    )


async def test_no_translator_check_when_its_model_fails(tmp_path):
    backend = FakeBackend(name="local", models=("fake-model",))  # mt is not served
    checks = await _doctor(tmp_path, backend)
    assert checks["model mt"].status is CheckStatus.FAIL
    assert "translator hunyuan" not in checks


async def test_doctor_reports_plain_on_a_reviewer_as_a_config_error(tmp_path):
    path = _config(tmp_path, "http://unused/v1")
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    raw["roles"]["reviewer"]["output"] = "plain"
    path.write_text(yaml.safe_dump(raw), encoding="utf-8")
    report = await run_doctor(path)
    assert not report.ok
    assert "roles.reviewer: output: plain is for translators only" in report.checks[0].message


class DelimiterModel(FakeBackend):
    """CGL-161: a TranslateGemma server as vLLM's recipe runs it: the user message must be
    `<<<source>>>xx<<<target>>>yy<<<text>>>…` with bare language codes, or the chat template
    refuses the request."""

    FORMAT = re.compile(r"<<<source>>>([a-z]{2,3})<<<target>>>([a-z]{2,3})<<<text>>>(.+)", re.S)

    async def chat(self, request):
        if request.model != "mt":
            return await super().chat(request)
        self.requests.append(request)
        found = self.FORMAT.fullmatch(request.messages[-1].content)
        if len(request.messages) != 1 or found is None:
            raise PermanentBackendError("HTTP 400: unsupported prompt format or language code")
        assert found.groups() == ("en", "fr", "The library opens at nine o'clock every morning.")
        return ChatResponse(
            content="La bibliothèque ouvre à neuf heures.", tokens_in=1, tokens_out=1
        )


async def test_a_translategemma_seat_passes_against_a_server_that_expects_its_format(tmp_path):
    backend = DelimiterModel(name="local", models=("fake-model", "mt"))
    checks = await _doctor(tmp_path, backend, mt_prompt="translategemma")
    # the model's generic test completion is not sent: the server would refuse it
    assert checks["model mt"].status is CheckStatus.PASS
    check = checks["translator hunyuan"]
    assert check.status is CheckStatus.PASS
    assert check.message == (
        "translates one sentence in plain text: 'La bibliothèque ouvre à neuf heures.'"
    )
    assert [r.messages[0].content for r in backend.requests if r.model == "mt"] == [
        "<<<source>>>en<<<target>>>fr<<<text>>>The library opens at nine o'clock every morning."
    ]
    # the same server refuses the built-in plain prompt, so the format is what passes
    refused = await _doctor(tmp_path, DelimiterModel(name="local", models=("fake-model", "mt")))
    assert refused["translator hunyuan"].status is CheckStatus.FAIL


async def test_the_prompts_check_names_an_unknown_variable_of_a_plain_template(tmp_path):
    # CGL-243: doctor renders the template with sample terms and says what it cannot fill
    prompts = tmp_path / "prompts"
    (prompts / "mine").mkdir(parents=True)
    (prompts / "mine" / "v1.j2").write_text(
        "{% for t in terms %}{{ t.source }} = {{ t.rendering }}\n{% endfor %}\n{{ text }}",
        encoding="utf-8",
    )
    backend = FakeBackend(name="local", models=("fake-model", "mt"))
    checks = await _doctor(tmp_path, backend, mt_prompt="mine", prompts_dir=str(prompts))
    assert checks["prompts"].status is CheckStatus.FAIL
    assert checks["prompts"].message.startswith(
        "prompt 'mine' is unusable: it uses an unknown variable ("
    )
    assert "rendering" in checks["prompts"].message
    assert "terms, context_before, style" in checks["prompts"].message


async def test_a_plain_template_using_terms_passes_the_prompts_check(tmp_path):
    prompts = tmp_path / "prompts"
    (prompts / "mine").mkdir(parents=True)
    (prompts / "mine" / "v1.j2").write_text(
        "{% for t in terms %}{{ t.source }} = {{ t.target }}\n{% endfor %}\n{{ text }}",
        encoding="utf-8",
    )
    backend = FakeBackend(name="local", models=("fake-model", "mt"))
    checks = await _doctor(tmp_path, backend, mt_prompt="mine", prompts_dir=str(prompts))
    assert checks["prompts"].status is CheckStatus.PASS
