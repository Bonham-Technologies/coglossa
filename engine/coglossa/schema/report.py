"""The canonical run report."""

from datetime import datetime
from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, Field

from coglossa.schema.common import LLMCallRecord as LLMCallRecord
from coglossa.schema.common import Usage as Usage
from coglossa.schema.document import Block, Chunk, PairedBy, Segment, Unmatched
from coglossa.schema.guide import GlossaryEntry, Guide
from coglossa.schema.profile import DocumentProfile
from coglossa.schema.scorer_api import ScorerHealth
from coglossa.schema.translation import Candidate, Flag, Reliability, Revision, Span


class RunStatus(StrEnum):
    COMPLETE = "complete"
    COMPLETE_WITH_ERRORS = "complete_with_errors"


class RunError(BaseModel):
    stage: str
    message: str
    chunk_id: str | None = None
    role: str | None = None


class DocumentInfo(BaseModel):
    source_path: str
    format: str
    sha256: str


class ConfigSnapshot(BaseModel):
    hash: str
    roles: dict[str, str]  # role label -> model key
    prompt_versions: dict[str, int]
    scorer: ScorerHealth | None = None  # models the scorer reported at startup; None: no scorer
    # CGL-196: the route of the config's `routes` whose seats the run took, by its name (else
    # routes[N]); left out when none matched, so a report without routes is what it was
    route: str | None = Field(None, exclude_if=lambda v: v is None)
    # the route the steps before profiling took (reading the file, the profile), only when it
    # was another one: the source was found by profiling. "none": the config's roles served them
    profile_route: str | None = Field(None, exclude_if=lambda v: v is None)


class PairingCounts(BaseModel):
    """How the passages of an original and its translation, uploaded as two files, were matched
    (CGL-285)."""

    paired_by: PairedBy = Field(
        description="meaning: by how similar the passages are; position: by their place in two "
        "files with the same structure, as no scorer could compare them."
    )
    floor: float = Field(description="Pairs less similar than this are flagged, not scored.")
    pairs: int = Field(description="Without text left as written, such as code, in both files.")
    below_floor: int = Field(description="Of the pairs, those less similar than the floor.")
    no_translation_found: int = Field(
        description="Passages of the original with no match in the translation."
    )
    not_in_the_original: int = Field(
        description="Passages of the translation with no match in the original."
    )


class Pairing(PairingCounts):
    """The same with the passages that have no match, in their files' order: the first 200 of
    each, long ones shortened."""

    missing: list[Unmatched] = Field(description="Of the original: no translation found.")
    added: list[Unmatched] = Field(description="Of the translation: not in the original.")


class Report(BaseModel):
    schema_version: Literal["1"] = "1"
    coglossa_version: str
    run_id: str | None = None  # set when the worker ran it
    created_at: datetime
    status: RunStatus
    document: DocumentInfo
    profile: DocumentProfile
    guide: Guide
    # CGL-284: the instructions for the translators the run ran with, as people wrote them
    instructions: str = ""
    guide_proposals: list[GlossaryEntry] = Field(default_factory=list)
    blocks: list[Block]
    segments: list[Segment]
    chunks: list[Chunk]
    candidates: list[Candidate]
    spans: list[Span]
    revisions: list[Revision] = Field(
        default_factory=list
    )  # sweep and user edits; reconciled text is the baseline
    language_tier: Reliability = Reliability.UNSCORED
    # CGL-145: the translation was made outside Coglossa (a file of pairs) and only checked here
    translated_elsewhere: bool = False
    # CGL-285: how the original and its translation were matched, when they were two files
    pairing: Pairing | None = Field(None, exclude_if=lambda v: v is None)
    notices: list[Flag] = Field(
        default_factory=list
    )  # document-level, e.g. low_reliability_language
    errors: list[RunError] = Field(default_factory=list)
    usage: Usage
    config: ConfigSnapshot
    llm_calls: list[LLMCallRecord] = Field(default_factory=list)
