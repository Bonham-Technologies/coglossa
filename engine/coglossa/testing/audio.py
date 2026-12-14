"""Recordings for tests of the transcribe role (CGL-198): a short WAV made with the stdlib, and
the transcript a fake speech model gives for any recording. No real speech is decoded: the
engine sends a recording's bytes to the model's server as they are."""

import io
import wave

# What the fake speech model hears in any recording: (start s, end s, words)
SPOKEN: tuple[tuple[float, float, str], ...] = (
    (0.0, 2.5, "Bonjour à tous."),
    (2.5, 5.25, "Il pleut aujourd'hui."),
    (61.0, 63.5, "Merci."),
)


def wav(seconds: float = 0.2, rate: int = 16_000) -> bytes:
    """A mono 16-bit WAV of silence."""
    out = io.BytesIO()
    with wave.open(out, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(b"\0\0" * int(seconds * rate))
    return out.getvalue()


def hear(audio: bytes) -> list[dict[str, object]]:
    """The fake speech model's segments for any recording, as verbose_json gives them."""
    return [{"start": a, "end": b, "text": f" {text}"} for a, b, text in SPOKEN]
