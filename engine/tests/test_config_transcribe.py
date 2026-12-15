"""CGL-198: the optional transcribe role, and how a recording reaches a speech model."""

import httpx
import pytest

from coglossa.config import CoglossaConfig, config_hash, report_roles, validate_config
from coglossa.llm.openai_compat import OpenAICompatBackend
from coglossa.llm.types import PermanentBackendError, TranscriptionRequest, UntimedTranscriptError
from tests.conftest import BASE_CONFIG, build_config

SPEECH = {**BASE_CONFIG["models"], "ears": {"backend": "fake", "context_window": 2048}}


def _with_transcribe(**role) -> CoglossaConfig:
    roles = {**BASE_CONFIG["roles"], "transcribe": {"model": "ears", **role}}
    return build_config(models=SPEECH, roles=roles)


def test_the_transcribe_role_is_optional_and_leaves_an_existing_configs_hash_alone():
    cfg = build_config()
    assert cfg.roles.transcribe is None
    assert "transcribe" not in cfg.model_dump()["roles"]
    assert "transcribe" not in dict(cfg.roles.all_roles())
    assert not cfg.reads_audio()
    explicit = build_config(roles={**BASE_CONFIG["roles"], "transcribe": None})
    assert config_hash(explicit) == config_hash(cfg)


def test_a_transcribe_role_is_a_role_in_use():
    cfg = _with_transcribe()
    assert dict(cfg.roles.all_roles())["transcribe"] == "ears"
    assert report_roles(cfg)["transcribe"] == "ears"
    assert cfg.reads_audio()
    assert config_hash(cfg) != config_hash(build_config(models=SPEECH))
    assert validate_config(cfg) == []


def test_a_speech_model_leaves_the_chunks_alone():
    from coglossa.segment.chunking import compute_budget

    assert compute_budget(_with_transcribe()) == compute_budget(build_config(models=SPEECH))


def test_a_route_may_give_the_transcribe_seat():
    routes = [{"target": ["de"], "roles": {"transcribe": {"model": "ears"}}}]
    cfg = build_config(models=SPEECH, routes=routes)
    assert cfg.reads_audio()
    assert cfg.for_pair("en", "de").roles.transcribe is not None
    assert cfg.for_pair("en", "fr").roles.transcribe is None


def test_a_transcribe_role_naming_an_unknown_model_is_an_error():
    roles = {**BASE_CONFIG["roles"], "transcribe": {"model": "nope"}}
    messages = [i.message for i in validate_config(build_config(roles=roles))]
    assert "role 'transcribe' references unknown model 'nope'" in messages


@pytest.mark.parametrize(
    "setting",
    [{"output": "plain"}, {"prompt": "mine"}, {"segments_per_call": 2}, {"max_output_tokens": 9}],
)
def test_settings_of_a_model_that_writes_are_refused_on_the_transcribe_role(setting):
    issues = validate_config(_with_transcribe(**setting))
    assert [(i.level, i.message) for i in issues] == [
        (
            "error",
            "roles.transcribe: output, prompt, segments_per_call and max_output_tokens are "
            "settings of a model that writes; the transcribe role takes only model",
        )
    ]


def _backend(handler) -> OpenAICompatBackend:
    return OpenAICompatBackend("gpu", "http://x/v1", transport=httpx.MockTransport(handler))


def _request() -> TranscriptionRequest:
    return TranscriptionRequest(
        model="whisper", filename="talk.mp3", audio=b"ID3 not decoded", media_type="audio/mpeg"
    )


async def test_a_recording_goes_as_it_is_to_the_transcriptions_api():
    sent: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append(request)
        body = {
            "text": " Bonjour. Au revoir.",
            "segments": [
                {"id": 0, "start": 0.0, "end": 1.5, "text": " Bonjour."},
                {"id": 1, "start": 1.5, "end": 3.0, "text": " Au revoir."},
            ],
        }
        return httpx.Response(200, json=body)

    backend = _backend(handler)
    resp = await backend.transcribe(_request())
    await backend.aclose()
    assert [(s.start, s.end, s.text) for s in resp.segments] == [
        (0.0, 1.5, " Bonjour."),
        (1.5, 3.0, " Au revoir."),
    ]
    (request,) = sent
    assert request.method == "POST" and request.url.path == "/v1/audio/transcriptions"
    assert request.headers["content-type"].startswith("multipart/form-data; boundary=")
    body = request.content
    for field, value in [
        ("model", b"whisper"),
        ("response_format", b"verbose_json"),
        ("timestamp_granularities[]", b"segment"),
    ]:
        assert f'name="{field}"\r\n\r\n'.encode() + value in body
    assert b'name="file"; filename="talk.mp3"' in body
    assert b"Content-Type: audio/mpeg\r\n\r\nID3 not decoded" in body


async def test_a_transcript_without_segments_is_one_cue_and_silence_is_none():
    answers = iter(
        [{"text": " Bonjour.", "duration": 2.0}, {"text": "", "segments": []}, {"nope": 1}]
    )
    backend = _backend(lambda _: httpx.Response(200, json=next(answers)))
    whole = await backend.transcribe(_request())
    assert [(s.start, s.end, s.text) for s in whole.segments] == [(0.0, 2.0, " Bonjour.")]
    assert (await backend.transcribe(_request())).segments == []
    assert (await backend.transcribe(_request())).segments == []
    await backend.aclose()


async def test_a_malformed_transcript_is_a_permanent_error():
    backend = _backend(lambda _: httpx.Response(200, json={"segments": [{"start": "x"}]}))
    with pytest.raises(PermanentBackendError, match="malformed transcription response"):
        await backend.transcribe(_request())
    await backend.aclose()


@pytest.mark.parametrize(
    "segment",
    [
        {"start": "nan", "end": 1, "text": "a"},
        {"start": 0, "end": "inf", "text": "a"},
        {"start": 1e300, "end": 1e301, "text": "a"},
        {"start": True, "end": 2, "text": "a"},
        {"start": None, "end": 2, "text": "a"},
        {"start": 0, "end": 2, "text": None},
        {"start": 0, "end": 2, "text": 7},
    ],
)
async def test_a_time_or_text_a_subtitle_cannot_show_is_a_permanent_error(segment):
    backend = _backend(lambda _: httpx.Response(200, json={"segments": [segment]}))
    with pytest.raises(PermanentBackendError, match="malformed transcription response"):
        await backend.transcribe(_request())
    await backend.aclose()


async def test_times_before_the_start_or_ends_before_starts_are_tidied():
    segments = [{"start": -0.5, "end": 1.0, "text": "a"}, {"start": 3.0, "end": 2.0, "text": "b"}]
    backend = _backend(lambda _: httpx.Response(200, json={"segments": segments}))
    resp = await backend.transcribe(_request())
    await backend.aclose()
    assert [(s.start, s.end) for s in resp.segments] == [(0.0, 1.0), (3.0, 3.0)]


async def test_a_server_that_answers_in_plain_text_is_refused_as_untimed():
    # CGL-226: words with no times would be a one-millisecond cue at the start
    answers = iter(["Bonjour à tous.", "  "])
    backend = _backend(
        lambda _: httpx.Response(
            200, text=next(answers), headers={"content-type": "text/plain; charset=utf-8"}
        )
    )
    with pytest.raises(UntimedTranscriptError):
        await backend.transcribe(_request())
    assert (await backend.transcribe(_request())).segments == []
    await backend.aclose()


def test_the_speech_model_is_recorded_only_for_a_file_it_heard():
    from coglossa.schema import Block, BlockKind, Provenance

    def block(heard: bool) -> Block:
        provenance = Provenance(source_path="a", index=0, from_audio=heard)
        return Block(id="b1", kind=BlockKind.PARAGRAPH, text="x", provenance=provenance)

    from coglossa.config import read_by_transcribe

    cfg = _with_transcribe()
    assert read_by_transcribe(cfg, [block(True)]) == "ears"
    assert read_by_transcribe(cfg, [block(False)]) is None
    assert read_by_transcribe(build_config(), [block(True)]) is None
