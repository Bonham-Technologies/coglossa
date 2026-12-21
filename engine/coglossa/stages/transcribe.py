"""Hearing recordings with the customer's own speech-to-text model (CGL-198).

With a `transcribe` role, a WAV, MP3 or M4A file is sent as it is to that model's server (the
OpenAI Transcriptions API, as vLLM serves it for speech models such as Whisper), and each timed
segment it hears becomes one subtitle cue: a block with the cue's place and start time as its
locator ("cue 3 at 00:01:02,500") and how long it lasts, exactly as an SRT file's cues are read
(coglossa.ingest.subtitles). From there the run is a subtitle run: the reading-speed check, and
an SRT or WebVTT download written from the cues (coglossa.export.subtitles). Each block heard
this way is marked `from_audio`, and every passage made from one carries a plain note to check
it against the recording. A recording in which no speech is heard is refused. Without a
`transcribe` role nothing changes: ingest_file refuses recordings as needing a speech model."""

from pathlib import Path

from coglossa.ingest.audio import AUDIO_TYPES, srt_time
from coglossa.ingest.base import IngestError, file_sha256
from coglossa.ingest.registry import check_supported, finish_document
from coglossa.ingest.subtitles import SRT, read_cues
from coglossa.llm.agent import AGENT_FAILURES
from coglossa.llm.types import (
    BackendTimeoutError,
    RefusedRequestError,
    TooLargeRequestError,
    TranscriptSegment,
    TransientBackendError,
    UntimedTranscriptError,
)
from coglossa.schema import Block, BlockKind, Flag, FlagCode, Provenance, SourceDocument
from coglossa.stages.context import StageContext
from coglossa.text import clean_text

TRANSCRIBE_ROLE = "transcribe"
TRANSCRIBED = (
    "Transcribed from the recording by a speech model, which can mishear words; check it "
    "against the recording."
)


def transcribed_flag() -> Flag:
    return Flag(code=FlagCode.TRANSCRIBED_FROM_AUDIO, explanation=TRANSCRIBED)


def cue_text(text: str) -> str:
    """A segment's words as one line of a cue: characters a subtitle file can't hold taken out
    (so a segment of only those is no cue, CGL-226), spaces and line breaks run together (a
    blank line would end the cue in a subtitle file), and an arrow that would read as a cue's
    times written as a single one."""
    return " ".join(clean_text(text).split()).replace("-->", "->")


def _shows_text(text: str) -> bool:
    """A cue of `text` has something to read in an SRT file: not only formatting tags such as
    `<i></i>` or `{\\an8}`, which a subtitle file's reader drops, so that the download written
    from the cues (coglossa.export.subtitles) has a cue for every block."""
    return bool(read_cues(f"1\n00:00:00,000 --> 00:00:01,000\n{text}\n", "heard", SRT))


def cue_blocks(path: Path, segments: list[TranscriptSegment]) -> list[Block]:
    """One block per segment with words, numbered as cues from 1 in the order heard."""
    blocks: list[Block] = []
    for seg in sorted(segments, key=lambda s: s.start):
        text = cue_text(seg.text)
        if not text or not _shows_text(text):
            continue
        n = len(blocks) + 1
        start, end = round(seg.start * 1000), round(seg.end * 1000)
        provenance = Provenance(
            source_path=str(path),
            index=n - 1,
            locator=f"cue {n} at {srt_time(start)}",
            duration_ms=end - start if end > start else None,
            from_audio=True,
        )
        blocks.append(Block(id=f"b{n}", kind=BlockKind.PARAGRAPH, text=text, provenance=provenance))
    return blocks


def _seconds(limit: float) -> str:
    """A time limit in plain words: "120 seconds", "1.5 seconds", "1 second"."""
    return f"{limit:g} second{'' if limit == 1 else 's'}"


async def transcribe_file(path: Path, ctx: StageContext) -> SourceDocument:
    """A recording's speech as subtitle cues, heard by the transcribe role's model."""
    role = ctx.cfg.roles.transcribe
    assert role is not None  # read_file calls this only with one
    check_supported(path, audio=True)
    ext = path.suffix.lower()
    try:
        audio = path.read_bytes()
    except OSError as e:
        raise IngestError(f"{path.name} cannot be read: {e.strerror or e}", retryable=True) from e
    try:
        segments = await ctx.runner.run_transcription(
            role=TRANSCRIBE_ROLE,
            model_key=role.model,
            audio=audio,
            filename=path.name,
            media_type=AUDIO_TYPES[ext],
        )
    except BackendTimeoutError as e:
        raise IngestError(
            f"{path.name}: the recording took longer to hear than the speech model's time limit "
            f"of {_seconds(e.timeout_s)}; ask your administrator to raise that limit, or use a "
            f"shorter recording ({e})",
            retryable=False,  # CGL-251: the same recording takes as long again
        ) from e
    except TransientBackendError as e:
        raise IngestError(
            f"{path.name}: the speech model didn't answer, so the recording couldn't be "
            f"heard; try again later ({e})",
            retryable=True,
        ) from e
    except UntimedTranscriptError as e:
        raise IngestError(
            f"{path.name}: the speech model gave the words it heard but not when they were "
            "said, so they can't be made into subtitles; ask your administrator to set up a "
            "speech model that gives the times of what it hears",
            retryable=True,  # the model's setup, not the file: once it gives times, a retry works
        ) from e
    except TooLargeRequestError as e:
        raise IngestError(
            f"{path.name}: the recording is too large for the speech model's server to take; ask "
            "your administrator to raise the server's file size limit, or use a smaller or "
            f"shorter recording ({e})",
            retryable=False,  # CGL-251: the same file is as large again
        ) from e
    except RefusedRequestError as e:
        raise IngestError(
            f"{path.name}: the speech model couldn't take this file as a recording; check that "
            "it is a WAV, MP3 or M4A recording and not another kind of file given that name "
            f"({e})",
            retryable=False,  # an HTTP 400 is about what was sent: the same file fails again
        ) from e
    except AGENT_FAILURES as e:
        raise IngestError(
            f"{path.name}: the speech model couldn't hear the recording ({e})", retryable=True
        ) from e
    blocks = cue_blocks(path, segments)
    if not blocks:
        raise IngestError(f"{path.name}: no speech was heard in the recording")
    doc = SourceDocument(
        source_path=str(path), format=ext.lstrip("."), sha256=file_sha256(path), blocks=blocks
    )
    return finish_document(path, doc)
