"""CGL-160: `coglossa doctor` sends the ocr role's model a test picture."""

import io

import yaml
from PIL import Image

from coglossa.doctor import PICTURE_WORDS, run_doctor, sample_picture
from coglossa.schema import CheckStatus
from coglossa.testing.fake_backend import FakeBackend
from coglossa.testing.fake_openai import FakeOpenAIServer

FIX = (
    "give roles.ocr a model that reads pictures (a vision model, such as Qwen2.5-VL or olmOCR) "
    "on a server that accepts pictures"
)


def _config(tmp_path, base_url, *, ocr_model="eyes"):
    cfg = {
        "backends": {"local": {"base_url": base_url, "max_concurrency": 2, "timeout_s": 5}},
        "models": {
            "fake-model": {"backend": "local", "context_window": 4096},
            "eyes": {"backend": "local", "context_window": 4096},
        },
        "roles": {
            "literal_translator": {"model": "fake-model"},
            "contextual_translator": {"model": "fake-model"},
            "reviewer": {"model": "fake-model"},
            "profiler_guide": {"model": "fake-model"},
            "ocr": {"model": ocr_model},
        },
        "storage": {"path": str(tmp_path / "files")},
    }
    path = tmp_path / "coglossa.yaml"
    path.write_text(yaml.safe_dump(cfg), encoding="utf-8")
    return path


def _by_name(report):
    return {c.name: c for c in report.checks}


def _reads_the_test_picture(png: bytes) -> str:
    return "LANTERN 52" if png == sample_picture() else "nothing"


def test_the_test_picture_shows_its_words_in_black_on_white():
    with Image.open(io.BytesIO(sample_picture())) as image:
        assert image.size == (640, 200)
        colours = {c for _, c in image.getcolors(256)}  # type: ignore[union-attr]
    assert 0 in colours and 255 in colours
    assert PICTURE_WORDS == ("LANTERN", "52")


async def test_a_model_that_reads_the_test_picture_passes(tmp_path):
    with FakeOpenAIServer(models=("fake-model", "eyes"), pictures=_reads_the_test_picture) as s:
        checks = _by_name(await run_doctor(_config(tmp_path, s.base_url), probe_context=False))
        sent = [r for r in s.requests if isinstance(r["messages"][0]["content"], list)]
    assert checks["ocr"].status is CheckStatus.PASS
    assert checks["ocr"].message == "model 'eyes' read a test picture: 'LANTERN 52'"
    assert len(sent) == 1 and sent[0]["model"] == "eyes"
    # only the ocr role uses the model: its JSON output is not checked
    assert checks["model eyes"].status is CheckStatus.PASS
    assert "JSON output not checked: it only reads pictures" in checks["model eyes"].message
    assert "json_schema output works" in checks["model fake-model"].message
    assert checks["prompts"].status is CheckStatus.PASS


async def test_a_server_that_refuses_pictures_is_explained(tmp_path):
    with FakeOpenAIServer(models=("fake-model", "eyes")) as server:  # a text-only server
        checks = _by_name(await run_doctor(_config(tmp_path, server.base_url), probe_context=False))
    check = checks["ocr"]
    assert check.status is CheckStatus.FAIL
    assert check.message.startswith(
        "model 'eyes' was sent a test picture and couldn't take it, so it probably can't read "
        "pictures: "
    )
    assert "does not accept image input" in check.message
    assert check.fix == FIX


async def test_a_model_that_cannot_see_the_picture_is_explained(tmp_path):
    backend = FakeBackend(name="local", models=("fake-model", "eyes"), pictures=lambda _: "Hi!")
    report = await run_doctor(
        _config(tmp_path, "http://unused/v1"),
        probe_context=False,
        backends_factory=lambda cfg: {"local": backend},
    )
    check = _by_name(report)["ocr"]
    assert check.status is CheckStatus.FAIL
    assert check.message == (
        "model 'eyes' was asked to read the words 'LANTERN 52' in a test picture and answered "
        "'Hi!', so it probably can't read pictures"
    )
    assert check.fix == FIX
    assert not report.ok


async def test_a_long_answer_is_shortened(tmp_path):
    backend = FakeBackend(name="local", models=("fake-model", "eyes"), pictures=lambda _: "x" * 300)
    report = await run_doctor(
        _config(tmp_path, "http://unused/v1"),
        probe_context=False,
        backends_factory=lambda cfg: {"local": backend},
    )
    assert "'" + "x" * 117 + "...'" in _by_name(report)["ocr"].message


async def test_a_model_other_roles_use_keeps_its_json_check(tmp_path):
    backend = FakeBackend(name="local", models=("fake-model", "eyes"))
    report = await run_doctor(
        _config(tmp_path, "http://unused/v1", ocr_model="fake-model"),
        probe_context=False,
        backends_factory=lambda cfg: {"local": backend},
    )
    checks = _by_name(report)
    assert "json_schema output works" in checks["model fake-model"].message
    assert "ocr" in checks  # the fake reads the white test picture as nothing it knows
    assert checks["ocr"].status is CheckStatus.FAIL


async def test_a_model_that_is_not_served_gets_no_picture(tmp_path):
    backend = FakeBackend(name="local", models=("fake-model",))
    report = await run_doctor(
        _config(tmp_path, "http://unused/v1"),
        probe_context=False,
        backends_factory=lambda cfg: {"local": backend},
    )
    checks = _by_name(report)
    assert checks["model eyes"].status is CheckStatus.FAIL
    assert "ocr" not in checks
    assert not any(r.messages[0].images for r in backend.requests)


async def test_an_unusable_prompt_is_reported(tmp_path):
    prompts = tmp_path / "prompts" / "ocr"
    prompts.mkdir(parents=True)
    (prompts / "v9.j2").write_text("Page {{ missing_variable }}", encoding="utf-8")
    path = _config(tmp_path, "http://unused/v1")
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    raw["prompts_dir"] = str(tmp_path / "prompts")
    path.write_text(yaml.safe_dump(raw), encoding="utf-8")
    backend = FakeBackend(name="local", models=("fake-model", "eyes"))
    report = await run_doctor(
        path, probe_context=False, backends_factory=lambda cfg: {"local": backend}
    )
    checks = _by_name(report)
    assert checks["prompts"].status is CheckStatus.FAIL
    assert checks["ocr"].status is CheckStatus.FAIL
    assert checks["ocr"].message == "its prompt 'ocr' cannot be used (see the prompts check)"
