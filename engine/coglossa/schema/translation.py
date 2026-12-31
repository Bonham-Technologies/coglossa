"""Agent outputs, candidates, final spans, scores and flags."""

from enum import StrEnum
from typing import Any

from pydantic import BaseModel, Field

from coglossa.schema.document import InlineMark, KeepReason
from coglossa.schema.guide import GlossaryEntry


class SpanText(BaseModel):
    start: str = Field(description="First segment id covered, e.g. s12")
    end: str = Field(description="Last segment id covered (same as start for one segment)")
    text: str
    notes: str = ""


class TranslationOutput(BaseModel):
    spans: list[SpanText]


class InjectOutput(BaseModel):
    text: str = Field(description="The sentence rewritten with exactly one deliberate error")


class Agreement(StrEnum):
    AGREE = "agree"
    MINOR = "minor"
    MAJOR = "major"
    UNKNOWN = "unknown"  # set by the engine when review did not happen


class ReconciledSpan(BaseModel):
    start: str
    end: str
    text: str
    agreement: Agreement
    chosen_from: str = Field(description="Translator name, 'merged', or 'rewritten'")
    rationale: str = ""
    issues: list[str] = Field(default_factory=list)
    cultural_or_wordplay: bool = False
    proposed_terms: list[GlossaryEntry] = Field(default_factory=list)


class ReconcileOutput(BaseModel):
    spans: list[ReconciledSpan]


class Candidate(BaseModel):
    chunk_id: str
    translator: str
    model: str
    start: str
    end: str
    text: str
    notes: str = ""


class FlagCode(StrEnum):
    LOW_MEANING = "low_meaning"
    STYLE_DRIFT = "style_drift"
    AGENT_DISAGREEMENT = "agent_disagreement"
    TERMINOLOGY_VIOLATION = "terminology_violation"
    POSSIBLE_OMISSION = "possible_omission"
    CULTURAL_OR_WORDPLAY = "cultural_or_wordplay"
    ENGINE_ERROR = "engine_error"
    LOW_RELIABILITY_LANGUAGE = "low_reliability_language"
    UNSCORED = "unscored"
    NUMBER_MISMATCH = "number_mismatch"
    UNTRANSLATED = "untranslated"  # copied through or in the wrong script (CGL-107)
    UNREAD_CONTENT = "unread_content"  # a document notice: parts of the file left out (CGL-87)
    FORMATTING_LOST = "formatting_lost"  # inline formatting did not come back (CGL-108)
    LITERAL_MISMATCH = "literal_mismatch"  # an address or placeholder changed (CGL-111)
    EMPTY_CUES = "empty_cues"  # a document notice: subtitle cues left empty (CGL-136)
    INCONSISTENT_REPEAT = "inconsistent_repeat"  # one original, two translations (CGL-113)
    # a document notice: a Windows-1252 subtitle file downloaded as UTF-8 (CGL-138)
    SUBTITLES_AS_UTF8 = "subtitles_as_utf8"
    # the passage was read by a model from a picture of its page, so it may misread (CGL-160)
    READ_FROM_PICTURE = "read_from_picture"
    # the passage was heard by a speech model in a recording, so it may mishear (CGL-198)
    TRANSCRIBED_FROM_AUDIO = "transcribed_from_audio"
    # a document notice: the translation was made outside Coglossa, which checked it (CGL-145)
    TRANSLATED_ELSEWHERE = "translated_elsewhere"
    AVOIDED_TERM = "avoided_term"  # uses a rendering the guide says to avoid (CGL-147)
    # a subtitle cue over the configured characters per line, lines or characters per second
    # (CGL-148)
    SUBTITLE_TOO_LONG = "subtitle_too_long"
    # the judge found a reply that answers or obeys the text instead of translating it (CGL-162)
    NOT_A_TRANSLATION = "not_a_translation"
    # a document notice: paragraphs the same-file Word download leaves in the original (CGL-240)
    KEPT_IN_WORD_FILE = "kept_in_word_file"
    # a document notice: paragraphs or cells the PowerPoint, Excel or OpenDocument download leaves
    # in the original, as they have no translation (CGL-273)
    KEPT_IN_SAME_FILE = "kept_in_same_file"
    # an original and a translation matched from two files that may not belong together (CGL-285)
    PAIR_MAY_NOT_MATCH = "pair_may_not_match"


class FlagStatus(StrEnum):
    OPEN = "open"
    ACCEPTED = "accepted"  # a reviewer confirmed the passage is fine as it is
    DISMISSED = "dismissed"  # a reviewer rejected the flag; dismiss_reason says why
    # the sweep fixed it (a Revision) or the guide no longer requires it; or a person corrected
    # the misread original (CGL-286)
    RESOLVED = "resolved"


class Flag(BaseModel):
    code: FlagCode
    explanation: str
    evidence: dict[str, Any] = Field(default_factory=dict)
    status: FlagStatus = FlagStatus.OPEN
    dismiss_reason: str | None = None


class Reliability(StrEnum):
    A = "A"
    B = "B"
    C = "C"
    UNSCORED = "unscored"


class ErrorSeverity(StrEnum):
    MINOR = "minor"
    MAJOR = "major"
    CRITICAL = "critical"


class ErrorCategory(StrEnum):
    MISTRANSLATION = "accuracy/mistranslation"
    OMISSION = "accuracy/omission"
    ADDITION = "accuracy/addition"
    TERMINOLOGY = "terminology"
    FLUENCY = "fluency"
    STYLE = "style/register"
    LOCALE = "locale"
    # a reply that answers, obeys or comments on the text instead of translating it; always
    # critical (CGL-162)
    NOT_A_TRANSLATION = "accuracy/not_a_translation"


ACCURACY_CATEGORIES = frozenset(
    {
        ErrorCategory.MISTRANSLATION,
        ErrorCategory.OMISSION,
        ErrorCategory.ADDITION,
        ErrorCategory.TERMINOLOGY,
        ErrorCategory.NOT_A_TRANSLATION,
    }
)


class JudgeError(BaseModel):
    category: ErrorCategory
    severity: ErrorSeverity
    excerpt: str = Field(
        "",
        description="Exact text from the translation that contains the error; empty for omissions",
    )
    explanation: str


class SpanJudgement(BaseModel):
    start: str
    end: str
    errors: list[JudgeError] = Field(default_factory=list)


class JudgeOutput(BaseModel):
    spans: list[SpanJudgement]


class SpanScore(BaseModel):
    signals: dict[str, float | None]
    meaning: float | None = None
    style: float | None = None
    reliability: Reliability = Reliability.UNSCORED


class SpanFormatting(BaseModel):
    """A passage's inline formatting (CGL-108): marks over `text`, the translation they were
    found in. They hold only while the passage's text is still that text, so an edit or a sweep
    leaves the passage plain."""

    text: str
    marks: list[InlineMark]


# A passage's chosen_from when its translation was made outside Coglossa and only checked: a
# file of pairs (CGL-145) or a translation a translation tool's XLIFF file holds (CGL-203)
ELSEWHERE = "elsewhere"
# A passage's chosen_from when it was kept from an earlier version of its file (CGL-244)
CARRIED = "carried"


class CarriedFrom(BaseModel):
    """Where a passage kept from an earlier version of its file came from (CGL-244). Its scores
    and a person's latest check of its text can come from different versions, so each says its
    own. Everyone who sees the set or a report reads this, so it doesn't say who checked the text
    or when: only the stored review event does (store.outputs)."""

    from_version: int = Field(description="The version of the file it was copied from.")
    origin_version: int = Field(
        description="The version its scores were computed in. They were copied, never recomputed."
    )
    checked_version: int = Field(description="The version in which a person last checked its text.")
    scored_before_edit: bool = Field(
        default=False,
        description="The text was changed after it was scored: the scores describe the text "
        "before the change.",
    )
    from_run_id: str = Field(description="The earlier version's run it was copied from.")
    from_span_id: str = Field(description="The passage of that run.")


class Span(BaseModel):
    id: str  # "p1", "p2", … in reading order
    chunk_id: str
    start: str
    end: str
    text: str
    agreement: Agreement
    chosen_from: str
    rationale: str = ""
    issues: list[str] = Field(default_factory=list)
    score: SpanScore
    flags: list[Flag] = Field(default_factory=list)
    judge_errors: list[JudgeError] | None = None  # None: not judged; []: judged, no errors
    back_translation: str | None = None  # None: not back-translated
    formatting: SpanFormatting | None = None  # None: no inline formatting kept
    kept: KeepReason | None = None  # left as written, never translated (CGL-111)
    # CGL-244: kept from an earlier version of the file, where a person checked it. Left out of
    # dumps for every other passage, so a report is what it was without versions.
    carried_from: CarriedFrom | None = Field(default=None, exclude_if=lambda v: v is None)
    # CGL-286: the original a person corrected and the passage was translated from; the run's
    # segments keep the text as it was read. Left out of dumps for every other passage.
    corrected_source: str | None = Field(default=None, exclude_if=lambda v: v is None)


class CarriedPassage(BaseModel):
    """A passage of a file's new version that is kept from the earlier one (CGL-244): the text a
    person checked with what the earlier run stored about it. Everything is copied when the run
    decides what it keeps, so a later change to the earlier version changes nothing here."""

    start: str
    end: str
    text: str
    agreement: Agreement
    rationale: str = ""
    issues: list[str] = Field(default_factory=list)
    score: SpanScore
    flags: list[Flag] = Field(default_factory=list)
    judge_errors: list[JudgeError] | None = None
    back_translation: str | None = None
    formatting: SpanFormatting | None = None
    origin: CarriedFrom
    check_event: int  # the review event of the person's latest check: who and when are only there


def kept_formatting(span: Span) -> SpanFormatting | None:
    """The span's formatting while its text is still the one the marks were made for."""
    f = span.formatting
    return f if f is not None and f.text == span.text else None


class RevisionSource(StrEnum):
    ENGINE = "engine"  # the reviewer's reconciled text
    SWEEP = "sweep"  # consistency fixes after all chunks (spec §4.1)
    REFINE = "refine"  # a correction that checked out better than the reviewed text (CGL-159)
    USER = "user"  # edits in the review view (M4)
    CARRIED = "carried"  # kept from an earlier version of the file (CGL-244)
    CORRECTED = "corrected"  # translated again after a person corrected the original (CGL-286)


class Revision(BaseModel):
    """One change to a span's text. Span.text is always the latest revision."""

    span_id: str
    source: RevisionSource
    before: str | None = None
    after: str
    reason: str
