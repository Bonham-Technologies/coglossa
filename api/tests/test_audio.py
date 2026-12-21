"""CGL-198: recordings over HTTP, heard by a fake speech model and downloaded as subtitles."""

import yaml
from coglossa.config import load_config
from coglossa.stages.transcribe import TRANSCRIBED
from coglossa.testing.audio import hear, wav
from coglossa.testing.fake_openai import FakeOpenAIServer
from coglossa.testing.fake_scorer import FakeScorerServer
from coglossa.testing.seed import SEED_CONFIG
from coglossa.worker.app import run_worker

from coglossa_api.app import create_app
from tests.conftest import serve
from tests.test_integration import _config


async def test_me_says_whether_recordings_can_be_heard(api, make_api):
    assert (await api.client.get("/api/me")).json()["reads_audio"] is False
    roles = {**SEED_CONFIG["roles"], "transcribe": {"model": "model-a"}}
    async with make_api(roles=roles) as with_speech:
        assert (await with_speech.client.get("/api/me")).json()["reads_audio"] is True
    routes = [{"target": ["ha"], "roles": {"transcribe": {"model": "model-a"}}}]
    async with make_api(routes=routes) as routed:
        assert (await routed.client.get("/api/me")).json()["reads_audio"] is True


async def test_recordings_and_videos_are_refused_in_plain_words(api):
    project = await api.client.post("/api/projects", json={"name": "p", "target_lang": "en"})
    url = f"/api/projects/{project.json()['id']}/runs"
    recording = await api.client.post(url, files={"file": ("talk.mp3", b"ID3", "audio/mpeg")})
    assert recording.status_code == 422
    assert "talk.mp3 is a recording, and turning speech into text needs a speech model" in (
        recording.text
    )
    video = await api.client.post(url, files={"file": ("film.mp4", b"x", "video/mp4")})
    assert video.status_code == 422
    assert "film.mp4 is a video, and videos are not read" in video.text
    assert api.queue.jobs == []


async def test_a_recording_left_to_profiling_is_taken_where_a_source_route_hears_it(make_api):
    """CGL-252: the only speech model sits on a route that names a source. /api/me says
    recordings are heard, and the upload check agrees: a recording whose source is left to
    detection is accepted, as a picture is; one in a language that no route hears is refused
    naming that language."""
    seat = {"model": "model-a"}
    routes = [{"source": ["ja"], "roles": {"transcribe": seat, "ocr": seat}}]
    async with make_api(routes=routes) as routed:
        assert (await routed.client.get("/api/me")).json()["reads_audio"] is True
        project = await routed.client.post("/api/projects", json={"name": "p", "target_lang": "en"})
        url = f"/api/projects/{project.json()['id']}/runs"
        picture = await routed.client.post(url, files={"file": ("page.png", b"x", "image/png")})
        assert picture.status_code == 202, picture.text
        heard = await routed.client.post(url, files={"file": ("talk.mp3", b"ID3", "audio/mpeg")})
        assert heard.status_code == 202, heard.text
        given = await routed.client.post(
            url,
            files={"file": ("talk.mp3", b"ID3", "audio/mpeg")},
            data={"source_lang": "ja"},
        )
        assert given.status_code == 202, given.text
        spanish = await routed.client.post(
            url,
            files={"file": ("talk.mp3", b"ID3", "audio/mpeg")},
            data={"source_lang": "es"},
        )
        assert spanish.status_code == 422
        assert "not set up for Spanish into English" in spanish.text
        assert "not set up here" not in spanish.text
        assert len(routed.queue.jobs) == 3


async def test_a_recording_is_heard_and_downloads_as_subtitles(db, tmp_path, monkeypatch, pg_url):
    monkeypatch.setenv("COGLOSSA_DATABASE_URL", pg_url)
    with (
        FakeOpenAIServer(models=("fake-model", "whisper"), transcripts=hear) as llm,
        FakeScorerServer() as scorer,
    ):
        data = _config(tmp_path, llm, scorer)
        data["models"]["ears"] = {"backend": "local", "name": "whisper", "context_window": 2048}
        data["roles"]["transcribe"] = {"model": "ears"}
        path = tmp_path / "coglossa.yaml"
        path.write_text(yaml.safe_dump(data), encoding="utf-8")
        cfg, _ = load_config(path)
        async with serve(create_app(cfg, path)) as client:
            project = (
                await client.post(
                    "/api/projects",
                    json={"name": "talks", "target_lang": "en", "source_lang": "fr"},
                )
            ).json()
            uploaded = await client.post(
                f"/api/projects/{project['id']}/runs",
                files={"file": ("réunion.wav", wav(), "audio/wav")},
            )
            assert uploaded.status_code == 202, uploaded.text
            run_id = uploaded.json()["id"]

            await run_worker(cfg, burst=True, install_signal_handlers=False)

            detail = (await client.get(f"/api/runs/{run_id}")).json()
            assert detail["run"]["state"] == "complete", detail
            report = (await client.get(f"/api/runs/{run_id}/report")).json()
            notes = {
                f["explanation"]
                for s in report["spans"]
                for f in s["flags"]
                if f["code"] == "transcribed_from_audio"
            }
            assert notes == {TRANSCRIBED}
            srt = await client.get(f"/api/runs/{run_id}/exports/srt")
            assert srt.status_code == 200
            assert srt.headers["content-type"].startswith("application/x-subrip")
            assert srt.text.startswith("1\n00:00:00,000 --> 00:00:02,500\n[en] ")
            vtt = await client.get(f"/api/runs/{run_id}/exports/vtt")
            assert vtt.status_code == 200
            assert vtt.text.startswith("WEBVTT\n\n00:00:00.000 --> 00:00:02.500\n[en] ")
    (sent,) = llm.transcriptions
    assert sent["fields"]["model"] == "whisper"
    assert sent["media_type"] == "audio/wav" and sent["audio"] == wav()
