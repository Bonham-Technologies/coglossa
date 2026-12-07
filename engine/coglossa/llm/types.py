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


class BackendError(Exception):
    """A model call failed."""


class TransientBackendError(BackendError):
    """Worth retrying: timeouts, connection failures, HTTP 429 and 5xx."""


class PermanentBackendError(BackendError):
    """Retrying the same request will not help."""


class ContextOverflowError(PermanentBackendError):
    """The prompt exceeded the model's context window."""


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


# The request was too big for the model: the caller should send less (spec §7.2).
OVERSIZE_ERRORS: tuple[type[Exception], ...] = (ContextOverflowError, OutputTruncatedError)
