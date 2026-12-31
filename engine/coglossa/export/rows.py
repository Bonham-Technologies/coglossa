"""What every export shows (spec §7.5): the spans with their source text in reading order,
and the translated text of each source block. Exports read the Report, whose span text is
always the latest revision, so they reflect every sweep and reviewer change."""

import math
from dataclasses import dataclass, field
from pathlib import PurePosixPath

from coglossa.schema import (
    Block,
    BlockKind,
    Flag,
    FlagCode,
    FlagStatus,
    InlineMark,
    Report,
    Span,
    kept_formatting,
)
from coglossa.segment.markup import join_marked
from coglossa.segment.sentences import sentence_gap
from coglossa.stages.sweep import span_sources

BREAK_MARKER = "* * *"
_RTL_LANGUAGES = frozenset(
    {"ar", "arc", "ckb", "dv", "fa", "he", "iw", "ps", "sd", "ug", "ur", "yi"}
)
_RTL_SCRIPTS = frozenset({"arab", "hebr", "syrc", "thaa", "nkoo", "adlm", "rohg"})


# CGL-197: how the downloads people read (the HTML report, the bilingual Word file) name a
# passage that is a picture's description or title, as the web app does
PICTURE_DESCRIPTION = "Picture description"
# CGL-202: how they name a passage that is a comment someone left on the file
COMMENT = "Comment"
# CGL-201: and a passage that is text in a chart or a SmartArt diagram
KIND_LABELS = {
    BlockKind.ALT_TEXT: PICTURE_DESCRIPTION,
    BlockKind.CHART_TEXT: "Chart text",
    BlockKind.DIAGRAM_TEXT: "Diagram text",
    BlockKind.COMMENT: COMMENT,
    BlockKind.PICTURE_TEXT: "Text in a picture",  # CGL-241
}

# CGL-286: what a download says beside an original a person corrected, never who
ORIGINAL_CORRECTED = "Original corrected by a person"

# The plain title of each flag, as the web app's passage panel shows it (web/src/lib/flags.ts):
# downloads never show an engine code to the people who read them.
FLAG_TITLES: dict[FlagCode, str] = {
    FlagCode.POSSIBLE_OMISSION: "Something may be missing",
    FlagCode.LOW_MEANING: "The meaning may have shifted",
    FlagCode.STYLE_DRIFT: "The style doesn't match the rest",
    FlagCode.TERMINOLOGY_VIOLATION: "Doesn't follow your translation guide",
    FlagCode.NUMBER_MISMATCH: "A number doesn't match the original",
    FlagCode.UNTRANSLATED: "This passage may not have been translated",
    FlagCode.LITERAL_MISMATCH: "A link, email or placeholder was changed",
    FlagCode.AVOIDED_TERM: "This passage uses a term the guide says to avoid",
    FlagCode.NOT_A_TRANSLATION: "This may be an answer, not a translation",
    FlagCode.INCONSISTENT_REPEAT: "Translated differently elsewhere",
    FlagCode.PAIR_MAY_NOT_MATCH: "This may not be the matching passage",
    FlagCode.AGENT_DISAGREEMENT: "The translators disagreed",
    FlagCode.CULTURAL_OR_WORDPLAY: "Wordplay or a cultural reference",
    FlagCode.LOW_RELIABILITY_LANGUAGE: "Less-practised language: check carefully",
    FlagCode.UNSCORED: "Couldn't be checked",
    FlagCode.ENGINE_ERROR: "Some checking didn't finish",
    FlagCode.UNREAD_CONTENT: "Not everything was translated",
    FlagCode.FORMATTING_LOST: "Formatting couldn't be kept",
    FlagCode.EMPTY_CUES: "Some subtitles came back empty",
    FlagCode.SUBTITLES_AS_UTF8: "Subtitles saved as UTF-8",
    FlagCode.READ_FROM_PICTURE: "Read from a picture of the page",
    FlagCode.TRANSCRIBED_FROM_AUDIO: "Transcribed from the recording",
    FlagCode.TRANSLATED_ELSEWHERE: "Translated outside Coglossa",
    FlagCode.SUBTITLE_TOO_LONG: "This subtitle may be too long to read",
    FlagCode.KEPT_IN_WORD_FILE: "Some paragraphs keep their original words in the same Word file",
    FlagCode.KEPT_IN_SAME_FILE: "Some text keeps its original words in the same-file download",
}

# The flags the web app words from their evidence (web/src/lib/flags.ts, `flagExplanation`).
_SCORE_KINDS = {FlagCode.LOW_MEANING: "meaning", FlagCode.STYLE_DRIFT: "style"}


def _is_number(v: object) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


def flag_wording(flag: Flag) -> str:
    """What a download says about a flag, as the web app's passage panel does (CGL-185): the
    plain title, then, for a score under its threshold, "The checker rated the meaning 62 out of
    100; passages under 86 get a second look." and the judge's note; any other flag keeps its
    own explanation after its title, unless the explanation already opens with it. No raw
    score, threshold or engine code."""
    title = FLAG_TITLES[flag.code]
    kind = _SCORE_KINDS.get(flag.code)
    score = flag.evidence.get(kind) if kind else None
    threshold = flag.evidence.get("threshold")
    if not (_is_number(score) and _is_number(threshold) and score < threshold):
        # Some explanations already open with the title ("This passage may not have been
        # translated: …"); don't say it twice (CGL-238).
        if flag.explanation.casefold().startswith(title.casefold()):
            return flag.explanation
        return f"{title}: {flag.explanation}"
    # Never show a rounded score that reaches the threshold: 85.6 under 86 reads 85, not 86.
    shown = round(score) if round(score) < threshold else math.floor(score)
    text = f"{title}: The checker rated the {kind} {shown} out of 100; passages under "
    text += f"{threshold:g} get a second look."
    errors = [e for e in flag.evidence.get("judge_errors") or [] if isinstance(e, dict)]
    errors = [e for e in errors if isinstance(e.get("explanation"), str) and e["explanation"]]
    pick = next(
        (e for e in errors if e.get("severity") == "critical"), errors[0] if errors else None
    )
    return f"{text} {pick['explanation']}" if pick else text


@dataclass(frozen=True)
class ExportRow:
    number: int  # 1-based reading-order position (the report's p<number>)
    source: str
    span: Span
    picture: bool = False  # the passage is a picture's description or title (CGL-197)
    comment: bool = False  # the passage is a comment left on the file (CGL-202)
    label: str | None = None  # what kind of passage it is, when not body text (`KIND_LABELS`)
    corrected: bool = False  # `source` is what a person corrected, not what was read (CGL-286)

    @property
    def open_flags(self) -> list[Flag]:
        return [f for f in self.span.flags if f.status is FlagStatus.OPEN]


def export_rows(report: Report) -> list[ExportRow]:
    sources = span_sources(report.spans, report.segments, report.profile.source_lang)
    kinds = {b.id: b.kind for b in report.blocks}
    block_of = {seg.id: seg.block_id for seg in report.segments}
    rows = []
    for n, (source, span) in enumerate(zip(sources, report.spans, strict=True), start=1):
        kind = kinds.get(block_of.get(span.start, ""))
        rows.append(
            ExportRow(
                number=n,
                source=source,
                span=span,
                picture=kind is BlockKind.ALT_TEXT,
                comment=kind is BlockKind.COMMENT,
                label=KIND_LABELS.get(kind) if kind is not None else None,
                corrected=span.corrected_source is not None,
            )
        )
    return rows


@dataclass(frozen=True)
class TranslatedBlock:
    block: Block
    text: str
    marks: list[InlineMark] = field(default_factory=list)  # the passages' formatting (CGL-108)


# CGL-273: formats where a line end inside a paragraph is usually a wrapped line, not a break
_WRAPPED_FORMATS = frozenset({"txt", "md"})


def translated_blocks(report: Report) -> list[TranslatedBlock]:
    """Each source block with the translation of the spans that start in it (a span merged
    across blocks belongs to the block it starts in), and the inline formatting the spans
    kept. Two spans are joined with the line breaks that stand between their originals (CGL-273),
    else as sentences of the target language (no space in Chinese or Japanese, CGL-118). Breaks
    keep a marker; blocks left without text (their sentences went to an earlier block's span, or
    were not translated) are left out."""
    segments = {seg.id: seg for seg in report.segments}
    sources = {block.id: block.text for block in report.blocks}
    lang = report.profile.target_lang
    wrapped = report.document.format in _WRAPPED_FORMATS
    texts: dict[str, list[tuple[str, list[InlineMark]]]] = {}
    ends: dict[str, int] = {}  # where the original of each block's last span with text ends
    for span in report.spans:
        if span.text.strip():
            first, last = segments[span.start], segments[span.end]
            source, parts = sources.get(first.block_id, ""), texts.setdefault(first.block_id, [])
            if parts:
                at = ends[first.block_id]
                breaks = 0 if wrapped else source.count("\n", at, first.start)
                parts.append(("\n" * breaks or sentence_gap(parts[-1][0], lang), []))
            formatting = kept_formatting(span)
            parts.append((span.text, formatting.marks if formatting is not None else []))
            same = last.block_id == first.block_id
            ends[first.block_id] = last.end if same else len(source)
    out: list[TranslatedBlock] = []
    for block in report.blocks:
        if block.kind is BlockKind.BREAK:
            out.append(TranslatedBlock(block=block, text=BREAK_MARKER))
        elif block.id in texts:
            text, marks = join_marked(texts[block.id], "")
            out.append(TranslatedBlock(block=block, text=text, marks=marks))
    return out


def source_name(report: Report) -> PurePosixPath:
    """The source document's path, whichever separator it was uploaded with."""
    return PurePosixPath(report.document.source_path.replace("\\", "/"))


def export_basename(report: Report) -> str:
    stem = source_name(report).stem or "document"
    return f"{stem}.{report.profile.target_lang}"


def is_rtl(lang: str) -> bool:
    """Right-to-left by language or by an explicit script subtag (az-Arab)."""
    parts = lang.replace("_", "-").lower().split("-")
    return parts[0] in _RTL_LANGUAGES or any(p in _RTL_SCRIPTS for p in parts[1:])
