"""CGL-198: the worker hears recordings with the transcribe role's speech model."""

import pytest

from coglossa import service
from coglossa.export.subtitles import translated_subtitles
from coglossa.ingest.audio import AudioNeedsSpeechModelError, VideoNotReadError
from coglossa.llm.types import RefusedRequestError, TransientBackendError
from coglossa.schema import FlagCode, RunState
from coglossa.stages.transcribe import TRANSCRIBED
from coglossa.store import runs
from coglossa.testing.audio import wav
from tests.conftest import BASE_CONFIG
from tests.worker.conftest import drain, make_services

MODELS = {**BASE_CONFIG["models"], "ears": {"backend": "fake", "context_window": 4096}}
ROLES = {**BASE_CONFIG["roles"], "transcribe": {"model": "ears"}}


async def _upload(svc, name, data, target="en"):
    opts = service.RunOptions(target_lang=target, source_lang="fr")
    return await service.submit_bytes(
        svc.db, svc.storage, svc.queue, svc.cfg, svc.prompts, name, data, opts, project="talks"
    )


async def test_a_recording_runs_end_to_end(db, fake_backend, tmp_path):
    svc = make_services(db, fake_backend, tmp_path, models=MODELS, roles=ROLES)
    run_id = await _upload(svc, "réunion.wav", wav())
    await drain(svc)
    report = await service.build_report(svc.db, run_id)
    assert report.document.format == "wav"
    assert [b.provenance.from_audio for b in report.blocks] == [True, True, True]
    assert report.spans
    assert all(
        [f.explanation for f in s.flags if f.code is FlagCode.TRANSCRIBED_FROM_AUDIO]
        == [TRANSCRIBED]
        for s in report.spans
    )
    calls = [c for c in report.llm_calls if c.role == "transcribe"]
    assert len(calls) == 1 and calls[0].prompt_id == "none"
    srt = translated_subtitles(report, b"", "srt").decode("utf-8")
    assert srt.startswith("1\n00:00:00,000 --> 00:00:02,500\n[en] ")


async def test_a_recording_is_refused_at_upload_without_a_speech_model(db, fake_backend, tmp_path):
    svc = make_services(db, fake_backend, tmp_path)
    with pytest.raises(AudioNeedsSpeechModelError):
        await _upload(svc, "talk.mp3", b"ID3")
    with pytest.raises(VideoNotReadError, match="save its sound as an audio file"):
        await _upload(
            make_services(db, fake_backend, tmp_path, models=MODELS, roles=ROLES), "a.mp4", b"x"
        )


async def test_a_speech_model_that_does_not_answer_fails_the_run_so_it_can_be_retried(
    db, fake_backend, tmp_path
):
    svc = make_services(db, fake_backend, tmp_path, models=MODELS, roles=ROLES)
    fake_backend.script("transcribe", *[TransientBackendError("fake: timeout")] * 3)
    run_id = await _upload(svc, "memo vocal.m4a", b"m4a bytes")
    await drain(svc)
    async with svc.db.session() as s:
        run = await runs.get_run(s, run_id)
    assert run.state == RunState.FAILED
    assert run.error.startswith("memo vocal.m4a: the speech model didn't answer")
    assert (await service.run_progress(svc.db, run_id)).retryable is True


async def test_a_file_the_speech_model_refuses_fails_the_run_without_a_retry(
    db, fake_backend, tmp_path
):
    # CGL-226: an HTTP 400 is about the file (a renamed one, say): the same file fails the same way
    svc = make_services(db, fake_backend, tmp_path, models=MODELS, roles=ROLES)
    fake_backend.script("transcribe", RefusedRequestError("fake: HTTP 400: Invalid audio file"))
    run_id = await _upload(svc, "notes.wav", b"not a recording")
    await drain(svc)
    async with svc.db.session() as s:
        run = await runs.get_run(s, run_id)
    assert run.state == RunState.FAILED
    assert run.error.startswith("notes.wav: the speech model couldn't take this file")
    assert (await service.run_progress(svc.db, run_id)).retryable is False


async def test_a_routes_speech_model_hears_the_recording_and_is_named(db, fake_backend, tmp_path):
    routes = [{"target": ["de"], "roles": {"transcribe": {"model": "ears"}}}]
    svc = make_services(db, fake_backend, tmp_path, models=MODELS, routes=routes)
    with pytest.raises(AudioNeedsSpeechModelError):
        await _upload(svc, "talk.wav", wav())  # into English: no route, no speech model
    run_id = await _upload(svc, "talk.wav", wav(), target="de")
    await drain(svc)
    report = await service.build_report(svc.db, run_id)
    assert report.config.roles["transcribe"] == "ears"
    assert fake_backend.transcriptions[0].model == "ears"
