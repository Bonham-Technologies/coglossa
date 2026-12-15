"""Models shared by the LLM layer and the report."""

from typing import Any

from pydantic import BaseModel, Field


class LLMCallRecord(BaseModel):
    role: str
    backend: str
    model: str
    prompt_id: str
    prompt_version: int
    attempt: int
    ok: bool
    latency_ms: int = 0
    tokens_in: int | None = None
    tokens_out: int | None = None
    error: str | None = None
    request: dict[str, Any] | None = None  # only when audit.store_llm_io
    response: str | None = None  # only when audit.store_llm_io
    # CGL-92: the ids of the set's past translations the call was given; left out when none
    memory_units: list[str] | None = Field(None, exclude_if=lambda v: v is None)


class Usage(BaseModel):
    calls: int
    tokens_in: int
    tokens_out: int
    by_role: dict[str, dict[str, int]]
