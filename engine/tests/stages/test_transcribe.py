"""CGL-198: recordings heard by the transcribe role's speech model as subtitle cues."""

import json
from datetime import UTC, datetime

import httpx
import pytest

from coglossa.export.subtitles import heard_subtitles, translated_subtitles
from coglossa.ingest.audio import AudioNeedsSpeechModelError, VideoNotReadError
from coglossa.ingest.base import IngestError, UnsupportedFormatError
from coglossa.ingest.registry import check_extension, ingest_file
from coglossa.ingest.subtitles import SRT, read_cues
from coglossa.llm.agent import AgentRunner, CallLog
from coglossa.llm.openai_compat import OpenAICompatBackend
from coglossa.llm.types import (
    BackendTimeoutError,
    PermanentBackendError,
    RefusedRequestError,
    TransientBackendError,
    UntimedTranscriptError,
)
from coglossa.pipeline import RunOptions, run_document
from coglossa.prompts.library import PromptLibrary
from coglossa.schema import FlagCode, Report
from coglossa.stages.context import StageContext
from coglossa.stages.ocr import read_file
from coglossa.stages.transcribe import TRANSCRIBED
from coglossa.testing.audio import wav
from tests.conftest import BASE_CONFIG, build_config

SPEECH_MODELS = {**BASE_CONFIG["models"], "ears": {"backend": "fake", "context_window": 4096}}
SPEECH_ROLES = {**BASE_CONFIG["roles"], "transcribe": {"model": "ears"}}


def speech_config(**overrides):
    return build_config(models=SPEECH_MODELS, roles=SPEECH_ROLES, **overrides)


@pytest.fixture
def ctx(make_runner):
    cfg = speech_config()
    return StageContext(cfg=cfg, runner=make_runner(cfg), target_lang="en")


def _recording(tmp_path, name="talk.wav", data=None):
    path = tmp_path / name
    path.write_bytes(wav() if data is None else data)
    return path


async def _no_sleep(_):
    return None


@pytest.mark.parametrize("name", ["talk.wav", "Talk.MP3", "memo.m4a"])
def test_a_recording_needs_a_speech_model(name):
    with pytest.raises(AudioNeedsSpeechModelError) as caught:
        check_extension(name)
    assert str(caught.value) == (
        f"{name} is a recording, and turning speech into text needs a speech model, which is "
        "not set up here; use a file with text in it, or ask your administrator to add a "
        "speech model"
    )
    assert caught.value.retryable  # once a speech model is set up, a retry hears it
    check_extension(name, audio=True)


@pytest.mark.parametrize("name", ["film.mp4", "clip.MOV", "show.mkv", "call.webm", "old.avi"])
def test_a_video_is_refused_with_a_hint_to_save_its_sound(name):
    with pytest.raises(VideoNotReadError) as caught:
        check_extension(name, audio=True)
    assert str(caught.value) == (
        f"{name} is a video, and videos are not read; save its sound as an audio file (WAV, MP3 "
        "or M4A) and add that instead"
    )
    with pytest.raises(VideoNotReadError) as without:
        check_extension(name, pictures=True)
    assert str(without.value).endswith(
        "its sound, saved as an audio file (WAV, MP3 or M4A), can be read once your "
        "administrator adds a speech model"
    )
    assert isinstance(caught.value, UnsupportedFormatError) and not caught.value.retryable


def test_recordings_are_listed_as_supported_only_with_a_speech_model():
    with pytest.raises(UnsupportedFormatError) as caught:
        check_extension("notes.rtf", audio=True)
    assert ".m4a" in str(caught.value) and ".wav" in str(caught.value)
    with pytest.raises(UnsupportedFormatError) as without:
        check_extension("notes.rtf")
    assert ".wav" not in str(without.value)


def test_ingest_file_refuses_a_recording(tmp_path):
    with pytest.raises(AudioNeedsSpeechModelError):
        ingest_file(_recording(tmp_path))


async def test_a_recording_without_a_speech_model_is_refused_even_with_an_ocr_role(
    tmp_path, make_runner
):
    models = {**BASE_CONFIG["models"], "vision": {"backend": "fake", "context_window": 4096}}
    cfg = build_config(models=models, roles={**BASE_CONFIG["roles"], "ocr": {"model": "vision"}})
    ctx = StageContext(cfg=cfg, runner=make_runner(cfg), target_lang="en")
    with pytest.raises(AudioNeedsSpeechModelError):
        await read_file(_recording(tmp_path), ctx)


async def test_each_segment_heard_is_a_timed_cue(tmp_path, ctx, fake_backend):
    path = _recording(tmp_path, "réunion.mp3", b"ID3 bytes the engine never decodes")
    doc = await read_file(path, ctx)
    assert doc.format == "mp3"
    assert [b.text for b in doc.blocks] == ["Bonjour à tous.", "Il pleut aujourd'hui.", "Merci."]
    assert [b.provenance.locator for b in doc.blocks] == [
        "cue 1 at 00:00:00,000",
        "cue 2 at 00:00:02,500",
        "cue 3 at 00:01:01,000",
    ]
    assert [b.provenance.duration_ms for b in doc.blocks] == [2500, 2750, 2500]
    assert all(b.provenance.from_audio for b in doc.blocks)
    assert [b.id for b in doc.blocks] == ["b1", "b2", "b3"]
    (sent,) = fake_backend.transcriptions
    assert sent.model == "ears" and sent.filename == "réunion.mp3"
    assert sent.audio == b"ID3 bytes the engine never decodes"  # sent as it is
    assert sent.media_type == "audio/mpeg"
    (call,) = ctx.runner.log.records
    assert (call.role, call.prompt_id, call.prompt_version, call.ok) == (
        "transcribe",
        "none",
        0,
        True,
    )
    assert call.request == {"file": "réunion.mp3", "bytes": 34}  # never the recording
    assert json.loads(call.response or "")[0]["text"] == " Bonjour à tous."


async def test_a_call_record_keeps_nothing_heard_without_store_io(tmp_path, make_runner):
    cfg = speech_config()
    ctx = StageContext(cfg=cfg, runner=make_runner(cfg, store_io=False), target_lang="en")
    await read_file(_recording(tmp_path), ctx)
    (call,) = ctx.runner.log.records
    assert call.request is None and call.response is None


async def test_segments_are_tidied_into_one_line_cues(tmp_path, ctx, fake_backend):
    fake_backend.script(
        "transcribe",
        json.dumps(
            [
                {"start": 4.0, "end": 5.0, "text": " later -->\n\n  words "},
                {"start": 1.0, "end": 1.0, "text": "no length"},
                {"start": 2.0, "end": 3.0, "text": "   "},
            ]
        ),
    )
    doc = await read_file(_recording(tmp_path), ctx)
    assert [(b.text, b.provenance.locator, b.provenance.duration_ms) for b in doc.blocks] == [
        ("no length", "cue 1 at 00:00:01,000", None),
        ("later -> words", "cue 2 at 00:00:04,000", 1000),
    ]


async def test_a_segment_of_only_formatting_tags_is_no_cue_and_still_downloads(
    tmp_path, ctx, fake_backend
):
    fake_backend.script(
        "transcribe",
        json.dumps(
            [
                {"start": 0.0, "end": 1.0, "text": "<i></i>"},
                {"start": 1.0, "end": 2.0, "text": "{\\an8}"},
                {"start": 2.0, "end": 3.0, "text": "Merci."},
            ]
        ),
    )
    doc = await read_file(_recording(tmp_path), ctx)
    assert [(b.text, b.provenance.locator) for b in doc.blocks] == [
        ("Merci.", "cue 1 at 00:00:02,000")
    ]
    assert heard_subtitles(doc.blocks, "srt") == "1\n00:00:02,000 --> 00:00:03,000\nMerci.\n\n"


async def test_a_segment_of_only_control_characters_is_no_cue_and_still_downloads(
    tmp_path, ctx, fake_backend
):
    # CGL-226: characters a subtitle file (and XML, and Postgres) can't hold are taken out first
    fake_backend.script(
        "transcribe",
        json.dumps(
            [
                {"start": 0.0, "end": 1.0, "text": "\u0001\u0002"},
                {"start": 1.0, "end": 2.0, "text": "\u0000 \u001b\u000b"},
                {"start": 2.0, "end": 3.0, "text": "Mer\u0000ci.\u000cAu revoir."},
            ]
        ),
    )
    doc = await read_file(_recording(tmp_path), ctx)
    assert [(b.text, b.provenance.locator) for b in doc.blocks] == [
        ("Merci. Au revoir.", "cue 1 at 00:00:02,000")
    ]
    for fmt in ("srt", "vtt"):
        heard = heard_subtitles(doc.blocks, fmt)
        assert len(read_cues(heard, "talk.wav", fmt)) == len(doc.blocks)
    assert heard_subtitles(doc.blocks, SRT) == (
        "1\n00:00:02,000 --> 00:00:03,000\nMerci. Au revoir.\n\n"
    )


async def test_words_heard_without_their_times_are_refused_in_plain_words(
    tmp_path, ctx, fake_backend
):
    fake_backend.script(
        "transcribe", UntimedTranscriptError("fake: the transcription has no times")
    )
    with pytest.raises(IngestError) as caught:
        await read_file(_recording(tmp_path), ctx)
    assert str(caught.value) == (
        "talk.wav: the speech model gave the words it heard but not when they were said, so "
        "they can't be made into subtitles; ask your administrator to set up a speech model "
        "that gives the times of what it hears"
    )
    assert caught.value.retryable  # once the speech model gives times, a retry hears it
    assert len(ctx.runner.log.records) == 1  # asking again gets the same answer


async def test_a_file_the_speech_model_refuses_is_said_plainly_and_not_retried(
    tmp_path, ctx, fake_backend
):
    fake_backend.script(
        "transcribe", RefusedRequestError("fake: HTTP 400: Invalid audio file"), "[]"
    )
    with pytest.raises(IngestError) as caught:
        await read_file(_recording(tmp_path, "notes.mp3"), ctx)
    assert str(caught.value) == (
        "notes.mp3: the speech model couldn't take this file as a recording; check that it is "
        "a WAV, MP3 or M4A recording and not another kind of file given that name "
        "(fake: HTTP 400: Invalid audio file)"
    )
    assert not caught.value.retryable  # the same file gets the same answer
    assert len(ctx.runner.log.records) == 1


def _served_by(handler, **kw) -> StageContext:
    """A run whose speech model is an OpenAI-compatible server answering with `handler`."""
    cfg = speech_config()
    backend = OpenAICompatBackend(
        "fake", "http://speech/v1", transport=httpx.MockTransport(handler), **kw
    )
    runner = AgentRunner(
        cfg, {"fake": backend}, PromptLibrary(cfg.prompts_dir), CallLog(), sleep=_no_sleep
    )
    return StageContext(cfg=cfg, runner=runner, target_lang="en")


async def test_a_recording_that_takes_too_long_to_hear_is_sent_once_and_said_plainly(tmp_path):
    # CGL-251: the same recording would only take as long again, so it is not sent again
    sent = []

    def slow(request):
        sent.append(request)
        raise httpx.ReadTimeout("slow", request=request)

    ctx = _served_by(slow, timeout_s=120.0)
    with pytest.raises(IngestError) as caught:
        await read_file(_recording(tmp_path, "meeting.m4a"), ctx)
    assert str(caught.value) == (
        "meeting.m4a: the recording took longer to hear than the speech model's time limit of "
        "120 seconds; ask your administrator to raise that limit, or use a shorter recording "
        "(fake: timeout calling audio/transcriptions)"
    )
    assert "try again later" not in str(caught.value)
    assert not caught.value.retryable  # the same recording takes as long again
    assert len(sent) == 1
    assert [c.ok for c in ctx.runner.log.records] == [False]


@pytest.mark.parametrize(("limit", "named"), [(1.5, "1.5 seconds"), (1.0, "1 second")])
async def test_a_time_limit_is_named_as_it_is_set(tmp_path, ctx, fake_backend, limit, named):
    fake_backend.script(
        "transcribe", BackendTimeoutError("fake: timeout calling x", timeout_s=limit), "[]"
    )
    with pytest.raises(IngestError, match=f"time limit of {named}; ask") as caught:
        await read_file(_recording(tmp_path), ctx)
    assert len(fake_backend.transcriptions) == 1
    assert not caught.value.retryable


async def test_a_speech_model_that_is_unavailable_is_still_asked_again(tmp_path):
    # only a timeout stops the retries: a busy or restarting server is asked again (CGL-251)
    answers = [httpx.Response(503, text="busy"), httpx.Response(200, json={"segments": []})]
    ctx = _served_by(lambda request: answers.pop(0))
    with pytest.raises(IngestError, match="no speech was heard"):
        await read_file(_recording(tmp_path), ctx)
    assert [c.ok for c in ctx.runner.log.records] == [False, True]


@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(400, json={"error": {"message": "Maximum file size exceeded"}}),
        httpx.Response(413, text="Request Entity Too Large"),
    ],
)
async def test_a_recording_too_large_for_the_server_is_said_plainly(tmp_path, response):
    ctx = _served_by(lambda request: response)
    with pytest.raises(IngestError) as caught:
        await read_file(_recording(tmp_path, "interview.mp3"), ctx)
    message = str(caught.value)
    assert message.startswith(
        "interview.mp3: the recording is too large for the speech model's server to take; ask "
        "your administrator to raise the server's file size limit, or use a smaller or shorter "
        f"recording (fake: HTTP {response.status_code}: "
    )
    assert message.endswith(")")
    assert "another kind of file" not in message
    assert not caught.value.retryable  # the same file is as large again
    assert len(ctx.runner.log.records) == 1


async def test_a_recording_with_no_speech_is_refused(tmp_path, ctx, fake_backend):
    fake_backend.script("transcribe", "[]")
    with pytest.raises(IngestError, match=r"^talk.wav: no speech was heard in the recording$"):
        await read_file(_recording(tmp_path), ctx)


async def test_a_speech_model_that_does_not_answer_can_be_retried(tmp_path, ctx, fake_backend):
    fake_backend.script("transcribe", *[TransientBackendError("fake: timeout")] * 3)
    with pytest.raises(IngestError) as caught:
        await read_file(_recording(tmp_path), ctx)
    assert str(caught.value).startswith(
        "talk.wav: the speech model didn't answer, so the recording couldn't be heard"
    )
    assert caught.value.retryable
    assert [c.ok for c in ctx.runner.log.records] == [False] * 3
    assert ctx.runner.log.records[0].error == "fake: timeout"


async def test_a_speech_model_that_refuses_the_recording_says_so(tmp_path, ctx, fake_backend):
    fake_backend.script("transcribe", PermanentBackendError("fake: HTTP 400: too long"))
    with pytest.raises(IngestError) as caught:
        await read_file(_recording(tmp_path), ctx)
    assert str(caught.value) == (
        "talk.wav: the speech model couldn't hear the recording (fake: HTTP 400: too long)"
    )


async def test_a_backend_that_cannot_transcribe_says_so(tmp_path, fake_backend):
    class ChatOnly:
        name = "chat-only"

        async def chat(self, request):  # pragma: no cover - never asked to chat here
            raise AssertionError

    cfg = speech_config()
    runner = AgentRunner(cfg, {"fake": ChatOnly()}, PromptLibrary(cfg.prompts_dir), CallLog())
    ctx = StageContext(cfg=cfg, runner=runner, target_lang="en")
    with pytest.raises(IngestError, match="this kind of backend can't send recordings"):
        await read_file(_recording(tmp_path), ctx)


async def test_a_recording_runs_end_to_end_as_subtitles(tmp_path, fake_backend):
    report = await run_document(
        _recording(tmp_path, "talk.m4a"),
        speech_config(),
        {"fake": fake_backend},
        RunOptions(target_lang="en", source_lang="fr"),
        sleep=_no_sleep,
        now=lambda: datetime(2026, 12, 14, tzinfo=UTC),
    )
    assert isinstance(report, Report)
    assert report.document.format == "m4a"
    assert report.config.roles["transcribe"] == "ears"
    assert report.spans
    for span in report.spans:
        notes = [f.explanation for f in span.flags if f.code is FlagCode.TRANSCRIBED_FROM_AUDIO]
        assert notes == [TRANSCRIBED]
    srt = translated_subtitles(report, b"", "srt").decode("utf-8")
    assert srt.startswith("1\n00:00:00,000 --> 00:00:02,500\n[en] ")
    assert "3\n00:01:01,000 --> 00:01:03,500\n" in srt
    assert "Bonjour" in srt  # the translation of each cue, "[en] <original>" from the fake
    vtt = translated_subtitles(report, b"", "vtt").decode("utf-8")
    assert vtt.startswith("WEBVTT\n\n00:00:00.000 --> 00:00:02.500\n[en] ")
    assert "00:01:01.000 --> 00:01:03.500\n" in vtt


def test_a_heard_cue_with_marks_of_a_web_vtt_tag_is_written_as_text():
    from coglossa.schema import Block, BlockKind, Provenance

    block = Block(
        id="b1",
        kind=BlockKind.PARAGRAPH,
        text="1 < 2 & so",
        provenance=Provenance(source_path="a.wav", index=0, locator="cue 1 at 00:00:01,000"),
    )
    assert heard_subtitles([block], "vtt") == (
        "WEBVTT\n\n00:00:01.000 --> 00:00:01.001\n1 &lt; 2 &amp; so\n\n"
    )
    assert heard_subtitles([block], "srt") == "1\n00:00:01,000 --> 00:00:01,001\n1 < 2 & so\n\n"


async def test_a_recording_the_disk_cannot_read_can_be_retried(tmp_path, ctx, monkeypatch):
    path = _recording(tmp_path)

    def broken(self):
        raise PermissionError(13, "Permission denied")

    monkeypatch.setattr(type(path), "read_bytes", broken)
    with pytest.raises(IngestError, match="^talk.wav cannot be read: Permission denied$") as e:
        await read_file(path, ctx)
    assert e.value.retryable
