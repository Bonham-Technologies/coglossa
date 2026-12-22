"""The Backend protocol: the only way Coglossa talks to models."""

from typing import Any, Literal, Protocol

from pydantic import BaseModel, Field

from coglossa.config import StructuredOutput


class ChatMessage(BaseModel):
    role: Literal["system", "user", "assistant"]
    content: str
    # Pictures sent with the text, as data: URLs (CGL-160, the ocr role). Never in a dump: a
    # backend adds them to the request itself, and call records keep the text alone.
    images: list[str] = Field(default_factory=list, exclude=True)


class ChatRequest(BaseModel):
    model: str
    messages: list[ChatMessage]
    schema_name: str
    json_schema: dict[str, Any]
    structured_output: StructuredOutput
    temperature: float = 0.2
    max_tokens: int | None = None
    extra_body: dict[str, Any] = Field(default_factory=dict)


class ChatResponse(BaseModel):
    content: str
    tokens_in: int | None = None
    tokens_out: int | None = None
    latency_ms: int = 0


class TranscriptionRequest(BaseModel):
    """A recording for a speech model (CGL-198, the transcribe role), sent as it is: the
    engine never decodes it."""

    model: str
    filename: str
    audio: bytes = Field(repr=False)
    media_type: str = "application/octet-stream"


class TranscriptSegment(BaseModel):
    """A stretch of speech the model heard: its start and end in seconds, and its words."""

    start: float
    end: float
    text: str


class TranscriptionResponse(BaseModel):
    segments: list[TranscriptSegment]
    latency_ms: int = 0


class BackendError(Exception):
    """A model call failed."""


class TransientBackendError(BackendError):
    """Worth retrying: timeouts, connection failures, HTTP 429 and 5xx."""


class BackendTimeoutError(TransientBackendError):
    """The server didn't answer within the backend's time limit (`timeout_s`). Retried as any
    transient failure, except a recording sent to a speech model, which would only take as long
    again (CGL-251)."""

    def __init__(self, message: str, *, timeout_s: float) -> None:
        super().__init__(message)
        self.timeout_s = timeout_s


class PermanentBackendError(BackendError):
    """Retrying the same request will not help."""


class RefusedRequestError(PermanentBackendError):
    """The server refused the request itself (HTTP 400): what was sent is the problem, so the
    same request fails the same way (CGL-226; a speech model given a file that is not a
    recording, say)."""


class TooLargeRequestError(RefusedRequestError):
    """The server refused the request as too large (HTTP 413, or a 400 that speaks of size): a
    recording over the speech model server's file size limit, say (CGL-251)."""


class UntimedTranscriptError(PermanentBackendError):
    """A speech model gave the words it heard but not when they were said, so they can't be
    made into subtitle cues (CGL-226)."""


class ContextOverflowError(PermanentBackendError):
    """The prompt exceeded the model's context window."""


# What the messages of the two cut-offs below say, so a call record (which keeps only the
# message) can be counted as one (CGL-230: the bake-off counts loops and truncations).
TRUNCATED_MARKER = "output truncated (finish_reason=length)"
LOOP_MARKER = "(a repetition loop)"


class OutputTruncatedError(PermanentBackendError):
    """The model stopped because it hit its output token limit."""


class RepetitionLoopError(OutputTruncatedError):
    """Coglossa stopped the answer early: it was repeating one phrase and would have run to its
    output limit. Raised as the cut-off it saves time on, so every recovery stays the same."""


class Backend(Protocol):
    name: str

    async def chat(self, request: ChatRequest) -> ChatResponse: ...

    async def list_models(self) -> list[str]: ...

    async def aclose(self) -> None: ...


class Transcriber(Protocol):
    """A backend that can also hear recordings (CGL-198). Optional: a backend without
    `transcribe` can't serve a transcribe role, and the run says so."""

    async def transcribe(self, request: TranscriptionRequest) -> TranscriptionResponse: ...


# The request was too big for the model: the caller should send less (spec §7.2).
OVERSIZE_ERRORS: tuple[type[Exception], ...] = (ContextOverflowError, OutputTruncatedError)
