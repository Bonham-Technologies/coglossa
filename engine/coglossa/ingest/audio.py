"""Recordings of speech (CGL-198): WAV, MP3 and M4A files are heard by the customer's own
speech-to-text model (the `transcribe` role, coglossa.stages.transcribe), whose timed segments
become subtitle cues; without that role they are refused as needing a speech model. A video is
never read: its sound has to be saved as an audio file first. The engine never decodes a
recording itself; the model's server is sent its bytes as they are."""

from collections.abc import Sequence
from pathlib import PurePosixPath

from coglossa.ingest.base import IngestError, UnsupportedFormatError
from coglossa.languages import language_name

AUDIO_EXTENSIONS = (".wav", ".mp3", ".m4a")
AUDIO_FORMATS = frozenset(e.lstrip(".") for e in AUDIO_EXTENSIONS)
# The media type a recording is sent to the model's server with
AUDIO_TYPES = {".wav": "audio/wav", ".mp3": "audio/mpeg", ".m4a": "audio/mp4"}
VIDEO_EXTENSIONS = (
    ".mp4",
    ".m4v",
    ".mov",
    ".mkv",
    ".webm",
    ".avi",
    ".wmv",
    ".flv",
    ".mpg",
    ".mpeg",
    ".3gp",
)


def srt_time(ms: int) -> str:
    """A cue time in milliseconds as an SRT file writes it: 00:01:02,500."""
    hours, rest = divmod(max(0, ms), 3_600_000)
    minutes, rest = divmod(rest, 60_000)
    seconds, ms = divmod(rest, 1000)
    return f"{hours:02d}:{minutes:02d}:{seconds:02d},{ms:03d}"


def srt_ms(time: str) -> int:
    """An SRT cue time (00:01:02,500) in milliseconds."""
    clock, ms = time.split(",")
    hours, minutes, seconds = (int(p) for p in clock.split(":"))
    return ((hours * 60 + minutes) * 60 + seconds) * 1000 + int(ms)


def _suffix(name: str) -> str:
    return PurePosixPath(name).suffix.lower()


def is_audio(name: str) -> bool:
    return _suffix(name) in AUDIO_EXTENSIONS


def is_audio_format(fmt: str) -> bool:
    """A document's format (its extension without the dot) is a recording's."""
    return fmt in AUDIO_FORMATS


def is_video(name: str) -> bool:
    return _suffix(name) in VIDEO_EXTENSIONS


class AudioNeedsSpeechModelError(IngestError):
    """A recording, and no speech model to hear it (CGL-198). `targets`: a speech model is set
    up, but none hears a recording translated from `source` (None: left to detection) into
    these languages (CGL-252), so the message names them rather than saying none is set up."""

    retryable = True  # a speech model can be set up, and a retry then hears it

    def __init__(
        self, name: str, *, source: str | None = None, targets: Sequence[str] = ()
    ) -> None:
        if not targets:
            super().__init__(
                f"{name} is a recording, and turning speech into text needs a speech model, "
                "which is not set up here; use a file with text in it, or ask your "
                "administrator to add a speech model"
            )
            return
        into = _or(list(dict.fromkeys(language_name(t) for t in targets)))  # pt-BR, pt-PT: once
        if source is None:
            missing, ask = f"translations into {into}", "one"
        else:
            spoken = language_name(source)
            missing, ask = f"{spoken} into {into}", f"one for {spoken}"
        super().__init__(
            f"{name} is a recording, and turning speech into text needs a speech model, which "
            f"is not set up for {missing}; use a file with text in it, or ask your "
            f"administrator to add {ask}"
        )


def _or(words: list[str]) -> str:
    return words[0] if len(words) == 1 else f"{', '.join(words[:-1])} or {words[-1]}"


class VideoNotReadError(UnsupportedFormatError):
    """A video file: only its sound, saved as an audio file, can be read (CGL-198)."""

    def __init__(self, name: str, *, audio: bool) -> None:
        hint = (
            "save its sound as an audio file (WAV, MP3 or M4A) and add that instead"
            if audio
            else "its sound, saved as an audio file (WAV, MP3 or M4A), can be read once your "
            "administrator adds a speech model"
        )
        super().__init__(f"{name} is a video, and videos are not read; {hint}")
