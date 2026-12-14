"""CGL-198: `coglossa doctor` sends the transcribe role's speech model a short test clip."""

import io
import wave

import yaml

from coglossa.doctor import run_doctor, sample_clip
from coglossa.schema import CheckStatus
from coglossa.testing.audio import hear
from coglossa.testing.fake_openai import FakeOpenAIServer

FIX = (
    "give roles.transcribe a speech-to-text model (such as Whisper) on a server that serves "
    "the OpenAI Transcriptions API (/v1/audio/transcriptions), such as vLLM"
)


def _config(tmp_path, base_url, *, routes=None):
    cfg = {
        "backends": {"local": {"base_url": base_url, "max_concurrency": 2, "timeout_s": 5}},
        "models": {
            "fake-model": {"backend": "local", "context_window": 4096},
            "ears": {"backend": "local", "name": "whisper", "context_window": 2048},
        },
        "roles": {
            "literal_translator": {"model": "fake-model"},
            "contextual_translator": {"model": "fake-model"},
            "reviewer": {"model": "fake-model"},
            "profiler_guide": {"model": "fake-model"},
        },
        "storage": {"path": str(tmp_path / "files")},
    }
    if routes is None:
        cfg["roles"]["transcribe"] = {"model": "ears"}
    else:
        cfg["routes"] = routes
    path = tmp_path / "coglossa.yaml"
    path.write_text(yaml.safe_dump(cfg), encoding="utf-8")
    return path


def _by_name(report):
    return {c.name: c for c in report.checks}


def test_the_test_clip_is_a_second_of_silence_as_speech_models_take():
    with wave.open(io.BytesIO(sample_clip())) as clip:
        assert (clip.getnchannels(), clip.getsampwidth(), clip.getframerate()) == (1, 2, 16_000)
        assert clip.getnframes() == 16_000
        assert set(clip.readframes(clip.getnframes())) == {0}


async def test_a_speech_model_that_hears_the_clip_passes(tmp_path):
    with FakeOpenAIServer(models=("fake-model", "whisper"), transcripts=lambda _: []) as server:
        checks = _by_name(await run_doctor(_config(tmp_path, server.base_url), probe_context=True))
        (sent,) = server.transcriptions
        chats = [r["model"] for r in server.requests]
    assert checks["transcribe"].status is CheckStatus.PASS
    assert checks["transcribe"].message == "model 'ears' transcribed a short test recording"
    assert sent["fields"] == {
        "model": "whisper",
        "response_format": "verbose_json",
        "timestamp_granularities[]": "segment",
    }
    assert sent["filename"] == "coglossa-doctor.wav" and sent["media_type"] == "audio/wav"
    assert sent["audio"] == sample_clip()
    # a speech model takes no chat: no test completion, JSON or context probe is sent to it
    assert "whisper" not in chats
    model = checks["model ears"]
    assert model.status is CheckStatus.PASS
    assert model.message == (
        "test completion: see the transcribe check; JSON output not checked: it only hears "
        "recordings"
    )


async def test_what_the_speech_model_heard_is_quoted(tmp_path):
    with FakeOpenAIServer(models=("fake-model", "whisper"), transcripts=hear) as server:
        checks = _by_name(await run_doctor(_config(tmp_path, server.base_url), probe_context=False))
    assert checks["transcribe"].message == (
        "model 'ears' transcribed a short test recording: 'Bonjour à tous. Il pleut "
        "aujourd'hui. Merci.'"
    )


async def test_a_long_answer_is_cut_short(tmp_path):
    words = [{"start": 0, "end": 1, "text": "mot " * 60}]
    with FakeOpenAIServer(models=("fake-model", "whisper"), transcripts=lambda _: words) as s:
        checks = _by_name(await run_doctor(_config(tmp_path, s.base_url), probe_context=False))
    message = checks["transcribe"].message
    assert message.endswith("...'") and len(message.split(": '", 1)[1]) == 121


async def test_a_model_that_is_not_a_speech_model_is_explained(tmp_path):
    with FakeOpenAIServer(models=("fake-model", "whisper")) as server:  # no transcriptions
        checks = _by_name(await run_doctor(_config(tmp_path, server.base_url), probe_context=False))
    check = checks["transcribe"]
    assert check.status is CheckStatus.FAIL
    assert check.message.startswith(
        "model 'ears' was sent a short test recording and couldn't take it, so it probably "
        "can't turn speech into text: "
    )
    assert "does not support Transcriptions API" in check.message
    assert check.fix == FIX


async def test_a_routes_speech_model_is_checked_once(tmp_path):
    routes = [
        {"target": ["de"], "roles": {"transcribe": {"model": "ears"}}},
        {"target": ["it"], "roles": {"transcribe": {"model": "ears"}}},
    ]
    with FakeOpenAIServer(models=("fake-model", "whisper"), transcripts=lambda _: []) as server:
        path = _config(tmp_path, server.base_url, routes=routes)
        checks = _by_name(await run_doctor(path, probe_context=False))
        assert len(server.transcriptions) == 1
    assert "transcribe" not in checks
    assert checks["route routes[0]: transcribe"].status is CheckStatus.PASS


async def test_a_speech_model_another_role_also_uses_gets_the_usual_checks(tmp_path):
    with FakeOpenAIServer(models=("fake-model", "whisper"), transcripts=lambda _: []) as server:
        path = _config(tmp_path, server.base_url)
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
        data["roles"]["judge"] = {"model": "ears"}
        path.write_text(yaml.safe_dump(data), encoding="utf-8")
        checks = _by_name(await run_doctor(path, probe_context=False))
    assert "test completion succeeded" in checks["model ears"].message
    assert checks["transcribe"].status is CheckStatus.PASS
