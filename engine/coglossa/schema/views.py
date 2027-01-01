"""Read models the REST API returns (spec §8). The control plane builds them and the API
serves them unchanged, so the OpenAPI document describes exactly what the service returns.
IDs are strings: UUIDs for projects, documents, runs and spans; integers for flags."""

from datetime import datetime
from enum import StrEnum
from typing import Annotated, Any, Literal

from pydantic import BaseModel, Field

from coglossa.schema.document import KeepReason
from coglossa.schema.guide import Guide
from coglossa.schema.profile import DocumentProfile, PipelineProfile
from coglossa.schema.report import PairingCounts
from coglossa.schema.run import RunProgress, RunState
from coglossa.schema.translation import (
    Agreement,
    Candidate,
    CarriedFrom,
    Flag,
    FlagCode,
    FlagStatus,
    JudgeError,
    Reliability,
    RevisionSource,
    SpanScore,
)

# BCP-47-like: a 2–3 letter language, then optional subtags (script, region, variant).
LANGUAGE_CODE_PATTERN = r"^[A-Za-z]{2,3}(?:[-_][A-Za-z0-9]{1,8})*$"
LanguageCode = Annotated[str, Field(pattern=LANGUAGE_CODE_PATTERN, max_length=35)]


class SetLanguage(BaseModel):
    """One language a set is translated into (CGL-24)."""

    target_lang: str
    guide_version: int | None  # its set guide's version (runs.prior_guide); None: no guide yet
    # CGL-284: what people wrote for the translators in this language; "": nothing
    instructions: str = ""


class ProjectInfo(BaseModel):
    id: str
    name: str
    target_lang: str | None  # default for new runs; None for projects made by the CLI
    source_lang: str | None  # None: detected per document
    pipeline_profile: PipelineProfile | None  # None: chosen per document
    team: str | None  # CGL-26: whose members see it; None: personal to created_by
    created_by: str | None  # who made it; None for sets from before teams or auth.mode none
    created_at: datetime
    documents: int
    runs: int
    guide_version: int | None  # the first language's guide version; None: no guide yet
    languages: list[SetLanguage]  # the default language first, then by first run (CGL-24)
    last_activity_at: datetime  # the latest of created_at and its runs' created and finished times
    # Counted per file and language: each file's newest run in each of its languages. A file that
    # a newer version replaces is left out (CGL-271), but is one of `documents`.
    files_translating: int  # newest run still under way (or waiting for approval)
    files_ready: int  # newest run finished with output
    files_failed: int  # newest run failed or was cancelled
    open_flags: int  # open flags on those newest runs


class RunSummary(BaseModel):
    id: str
    project_id: str
    document_id: str
    filename: str
    state: RunState
    target_lang: str
    source_lang: str | None  # detected once profiled, else the requested override
    pipeline_profile: PipelineProfile | None  # chosen once profiled, else the override
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None
    error: str | None
    # CGL-145: a check of a translation made outside Coglossa, which it scores and flags but
    # does not translate
    translated_elsewhere: bool = False


class DocumentRun(RunSummary):
    """A run as the documents list shows it: its summary and how many passages still wait to be
    checked, by the rule of the passage list's "To check" (CGL-73)."""

    to_check: int  # passages with an open flag; 0 until there are passages


class DocumentSummary(BaseModel):
    id: str
    project_id: str
    filename: str
    format: str
    created_at: datetime
    ingested: bool
    runs: list[DocumentRun]  # newest first
    version: int = 1  # CGL-244: counts the versions of one file
    replaces: str | None = None  # CGL-244: the document this one is the new version of


class ReviewStats(BaseModel):
    spans: int
    open_flags: int
    flags_by_code: dict[str, int]  # open flags only
    edited_spans: int  # spans a person edited, unless translated again since (CGL-286)
    # CGL-121: spans a person accepted, edited or chose a text for, as the "only passages a person
    # checked" translation memory counts them (coglossa.review.approved_texts)
    approved_spans: int = 0


class RunProblem(BaseModel):
    """A problem with the whole file rather than one passage, such as a translation guide that
    couldn't be built (CGL-80). `text` is a plain sentence for the app; the error itself stays in
    the log and the report."""

    stage: str  # the stage it came from, e.g. "guide" or "config"
    text: str


class RemovedPassage(BaseModel):
    """CGL-244: a passage of a file's earlier version whose original is not in the new one."""

    number: int  # 1-based reading-order position in the earlier version
    source: str  # its original


class VersionComparison(BaseModel):
    """CGL-244: a file's new version against the earlier one it was compared with. `carried` and
    `translated` count this version's passages; text left as written is in neither."""

    from_version: int = Field(description="The earlier version.")
    carried: int = Field(
        description="Passages kept from it: the original is unchanged and a person had checked "
        "the translation."
    )
    translated: int = Field(description="Passages translated in this version.")
    sent_back_for_guide: int = Field(
        description="Of the translated ones, those a person had checked whose translation no "
        "longer follows the translation guide."
    )
    removed_total: int = Field(
        description="Passages of the earlier version whose original was removed or changed."
    )
    removed: list[RemovedPassage] = Field(
        description="Those passages, in reading order (the first 500)."
    )


class RunDetail(BaseModel):
    run: RunSummary
    progress: RunProgress
    profile: DocumentProfile | None  # None until profiled
    language_tier: Reliability | None
    notices: list[Flag]  # document-level notices (spec §6.4), once passages exist
    problems: list[RunProblem] = Field(default_factory=list)  # one per stage, in stage order
    summary: str | None  # the guide's summary, once the guide exists
    guide_version: int | None
    stats: ReviewStats
    report_available: bool  # complete or complete_with_errors
    sweep_enabled: bool  # the run's config runs the sweep for its profile (profiles.sweep)
    # CGL-244: None unless the file is a new version compared with an earlier one's translation
    versions: VersionComparison | None = None
    # CGL-285: None unless the run checks an original and its translation uploaded as two files;
    # the passages without a match are GET /runs/{id}/pairing's
    pairing: PairingCounts | None = None


class GuideVersionInfo(BaseModel):
    version: int
    target_lang: str  # each language of a set has its own guide (CGL-24)
    status: Literal["draft", "approved"]
    author: Literal["engine", "user"]
    source_run_id: str | None
    created_at: datetime


class GuideView(BaseModel):
    info: GuideVersionInfo
    guide: Guide


class GlossaryImportTerm(BaseModel):
    """One term of a glossary file, compared with the guide (CGL-88)."""

    line: int  # where it is in the file
    term: str
    rendering: str
    # new: not in the guide; identical: there with this translation; conflict: there with
    # another; duplicate: an earlier line has the same term, and that line is used
    status: Literal["new", "identical", "conflict", "duplicate"]
    current_rendering: str | None = None  # the guide's translation, or the earlier line's
    current_locked: bool = False  # whether the guide's entry is locked
    first_line: int | None = None  # duplicate: the line that is used


class GlossaryImportPreview(BaseModel):
    """What importing a glossary file would do; nothing is written (CGL-88)."""

    format: Literal["csv", "tsv", "tbx"]
    target_lang: str
    source_lang: str | None  # TBX: the language the terms were read from
    base_version: int | None  # the guide version compared with; None: no guide yet
    new: int
    identical: int
    conflicts: int
    locked_conflicts: int  # conflicts whose guide entry is locked
    duplicates: int
    skipped_entries: int  # TBX entries without a term in one of the two languages
    terms: list[GlossaryImportTerm]
    # CGL-147: the translations never to use that the file lists, on the terms it adds or has
    to_avoid: int = 0


class GlossaryImportResult(BaseModel):
    """An applied glossary import (CGL-88). With nothing to change, no version is added."""

    view: GuideView
    created_version: bool
    added: int
    updated: int  # conflicts whose guide translation the file replaced
    locked: int  # imported entries newly locked
    kept: int  # conflicts left as the guide has them
    duplicates: int


class MemoryPair(BaseModel):
    """CGL-92: past approved translations a set holds for one language pair."""

    source_lang: str
    target_lang: str
    units: int


class MemoryUnitView(BaseModel):
    """CGL-287: one past approved translation."""

    id: str
    source: str
    target: str


class MemoryFound(BaseModel):
    """CGL-287: a word or phrase looked up in a set's past translations for two languages."""

    units: int  # past translations the set has for the languages; 0: none
    count: int = 0  # those with the words in their original or translation
    pairs: list[MemoryUnitView] = Field(default_factory=list)  # the newest of them


class TermRendering(BaseModel):
    """CGL-287: how past translations most often render a term."""

    text: str
    count: int  # past translations that have it
    of: int  # past translations looked at: the newest with the term
    exact: bool  # those looked at are the term and nothing else, and it is all they say


class MemoryTerm(BaseModel):
    """CGL-287: a term in a set's past translations for two languages."""

    units: int  # past translations the set has for the languages; 0: none
    count: int = 0  # those whose original has the term, as a word and with its accents
    at_least: bool = False  # there may be more: only the newest were looked through
    rendering: TermRendering | None = None  # None: no one translation stands out
    pairs: list[MemoryUnitView] = Field(default_factory=list)


class MemoryRemoveResult(BaseModel):
    """CGL-208: what removing a language pair from a set's past translations did."""

    source_lang: str
    target_lang: str
    removed: int  # past translations deleted; 0 when the set held none for the pair


class MemoryImportResult(BaseModel):
    """CGL-92: what importing a TMX file into a set's past translations did."""

    source_lang: str
    target_lang: str
    added: int  # new to the set
    already_there: int  # the set had them already, or the file gave them more than once
    other_languages: int  # units without both languages, skipped
    left_out: int  # units missing a side, or with a side over 2,000 characters
    units: int  # the set's past translations for the pair now


class ReviewFlag(BaseModel):
    id: int
    code: FlagCode
    explanation: str
    evidence: dict[str, Any] = Field(default_factory=dict)
    status: FlagStatus
    dismiss_reason: str | None = None


class ReviewSpan(BaseModel):
    id: str
    number: int  # 1-based reading-order position; the report calls this span p<number>
    chunk_id: str
    start: str
    end: str
    source: str
    text: str  # the latest revision
    agreement: Agreement
    score: SpanScore  # describes the reviewed draft, not later edits
    flags: list[ReviewFlag]
    edited: bool  # a person changed the text
    # the text the passage's inline formatting was made for (CGL-169): the downloads keep it
    # only while `text` is exactly this; None: the passage has no formatting
    formatted_text: str | None = None
    kept: KeepReason | None = None  # left as written, never translated (CGL-111)
    # CGL-244: kept from an earlier version of the file, where a person checked it
    carried_from: CarriedFrom | None = None
    # CGL-197: the passage is a picture's description or title (its alt text), from the kind of
    # the block it starts in
    picture_description: bool = False
    # CGL-201: the passage is text in a chart (a title, a label, a series name or category) or
    # in a SmartArt diagram, from the kind of the block it starts in
    chart_text: bool = False
    diagram_text: bool = False
    # CGL-202: the passage is a comment (or a reply) someone left on the file, likewise
    comment: bool = False
    # CGL-286: `source` is the original as a person corrected it, not as it was read
    original_corrected: bool = False


class SpanPage(BaseModel):
    total: int  # spans matching the filter
    offset: int
    limit: int
    spans: list[ReviewSpan]


class FoundPassage(BaseModel):
    """A passage a search found (CGL-151): its original and current translation."""

    span_id: str
    number: int  # 1-based reading-order position in its file
    source: str
    text: str


class FoundFile(BaseModel):
    run_id: str  # the file's translation the passages are in
    document_id: str
    filename: str
    count: int  # passages found in the file
    passages: list[FoundPassage]  # the first of them, in reading order


class SetFound(BaseModel):
    """CGL-151: a search across a set's files in one language, by file name; files with no
    passage found are left out."""

    files: list[FoundFile]


class RevisionEntry(BaseModel):
    source: RevisionSource
    before: str | None
    after: str
    reason: str
    created_at: datetime


class OriginalCorrection(BaseModel):
    """CGL-286: a correction of a passage's original that its translation doesn't follow yet."""

    state: Literal["translating", "failed"] = Field(
        description="`translating`: the passage is being translated again and can't be changed "
        "meanwhile. `failed`: that didn't work, and the passage keeps the translation it had; "
        "the same correction can be sent again."
    )
    text: str = Field(description="The original as the person corrected it.")


class SpanDetail(ReviewSpan):
    chosen_from: str
    rationale: str
    issues: list[str]
    judge_errors: list[JudgeError] | None
    back_translation: str | None
    candidates: list[Candidate]  # every candidate overlapping this span's segments
    revisions: list[RevisionEntry]  # oldest first; the first is the reconciled text
    # CGL-92: the newest translation in the set's memory whose original is exactly this
    # passage's (spacing aside); None: there is none
    approved_before: str | None = None
    # CGL-286: whether a person can correct this passage's original: a model read it from a
    # picture or a recording, and its translation was made here
    can_correct_original: bool = False
    original_as_read: str | None = None  # with `original_corrected`: the text as it was read
    correction: OriginalCorrection | None = None  # one that isn't in the translation yet


class RefusedPassage(BaseModel):
    """CGL-90: a passage an uploaded XLIFF file changed, refused because someone changed it in
    Coglossa after the file was downloaded (CGL-36's `passage_changed`), because Coglossa
    leaves it as written, as code (`kept_as_written`, CGL-175), or because it is being translated
    again from a corrected original (`being_translated`, CGL-286)."""

    span_id: str
    number: int  # 1-based reading-order position (p<number>)
    code: Literal["passage_changed", "kept_as_written", "being_translated"] = "passage_changed"
    text: str  # the file's text, which was not saved
    current_text: str  # what the passage says now


class XliffImport(BaseModel):
    """CGL-90: what taking back an edited XLIFF file did."""

    changed: int  # passages the file changed: each now has a user revision
    unchanged: int  # passages the file left as they are (or left untranslated)
    refused: list[RefusedPassage]  # changed in Coglossa since the download: not overwritten


class UsedEverywhere(BaseModel):
    """CGL-113 "Use this version everywhere": the passage, and how many passages of its set that
    had the same original took its translation."""

    span: SpanDetail
    changed: int  # passages given this passage's translation
    files: int  # the files they are in


class ReviewAction(StrEnum):
    """`review_event.action` values (spec §6.5)."""

    ACCEPT = "accept"
    EDIT = "edit"
    USE_CANDIDATE = "use_candidate"
    ACCEPT_FLAG = "accept_flag"
    DISMISS_FLAG = "dismiss_flag"
    REOPEN_FLAG = "reopen_flag"
    ADD_TO_GUIDE = "add_to_guide"
    # CGL-244: a passage a person checked in the file's earlier version was kept in the new one;
    # written by the run, so its payload names no user, only who checked it there
    CARRY_OVER = "carry_over"
    # CGL-286: a person corrected an original a model misread. The payload keeps the original
    # before and after; `applied` once the passage's translation follows it
    CORRECT_ORIGINAL = "correct_original"


class TierTable(BaseModel):
    """The language tier table for the System page (spec §6.4)."""

    default: Reliability
    languages: dict[str, Reliability]
    pairs: dict[str, Reliability]  # "src>tgt"
