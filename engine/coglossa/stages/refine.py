"""Refine stage (CGL-159), optional per pipeline profile and off by default: estimate, correct,
verify (TEaR, NAACL 2025 Findings; MQM-APE, COLING 2025).

A passage the judge found a major or critical error in, or one flagged for a low meaning score,
gets one model call with its source, its translation, the guide and the judge's errors, and
returns a corrected passage. The correction is judged, back-translated and scored again, like the
reviewed text was, and kept only when it checks out better: fewer or less severe judge errors, no
available signal or score lower, and no exact check failing (numbers, links and placeholders,
locked guide entries, renderings the guide says to avoid, text left untranslated). A kept
correction becomes the passage's text with the scores and flags computed on it, and a revision
with a plain reason; the reviewed text stays as a version a reviewer can pick. Otherwise the
passage stays as it was, flags and all.

A passage with inline formatting is never sent: the correction comes back as plain text, so it
would fail the formatting check (CGL-108) whatever it said."""

import asyncio
from collections.abc import Sequence
from dataclasses import dataclass, field

from pydantic import BaseModel, Field

from coglossa.config import REFINE_ALTERNATIVE, refine_role
from coglossa.llm.agent import AGENT_FAILURES
from coglossa.schema import (
    Candidate,
    DocumentProfile,
    ErrorSeverity,
    FlagCode,
    Guide,
    JudgeError,
    ReconciledSpan,
    Reliability,
    Revision,
    RevisionSource,
    RunError,
    Span,
    SpanScore,
)
from coglossa.schema.translation import CARRIED
from coglossa.scoring.client import Scorer
from coglossa.stages.context import StageContext
from coglossa.stages.guide import guide_slice
from coglossa.stages.reconcile import ReconcileResult
from coglossa.stages.score import score_chunk, span_source_text
from coglossa.stages.translate import CUT_OFF, ChunkInput, looks_cut_off

# The exact checks a correction must pass; formatting is checked before the call (above).
EXACT_CHECKS = frozenset(
    {
        FlagCode.NUMBER_MISMATCH,
        FlagCode.LITERAL_MISMATCH,
        FlagCode.TERMINOLOGY_VIOLATION,
        FlagCode.UNTRANSLATED,
        FlagCode.AVOIDED_TERM,  # CGL-147
    }
)
# Flags about how the reviewer chose the passage, not about its wording: a kept correction keeps
# them. Every other flag is computed on the correction.
REVIEW_FLAGS = frozenset({FlagCode.AGENT_DISAGREEMENT, FlagCode.CULTURAL_OR_WORDPLAY})
_SERIOUS = frozenset({ErrorSeverity.MAJOR, ErrorSeverity.CRITICAL})
_RANK = {ErrorSeverity.MINOR: 0, ErrorSeverity.MAJOR: 1, ErrorSeverity.CRITICAL: 2}
_NOT_SENT = frozenset({FlagCode.ENGINE_ERROR, FlagCode.FORMATTING_LOST})
ALTERNATIVE_NOTE = "The version before it was corrected."


class RefineFix(BaseModel):
    text: str = Field(description="The full corrected translation of the passage")


@dataclass
class RefineResult:
    spans: list[Span]  # same order as the input; a kept correction replaces its passage
    alternatives: list[Candidate] = field(default_factory=list)  # the reviewed text of each
    revisions: list[Revision] = field(default_factory=list)  # one per kept correction
    errors: list[RunError] = field(default_factory=list)


def needs_refine(span: Span) -> bool:
    """A passage the judge found something to correct in: a major or critical error, or any
    error in a passage flagged for its meaning score. Not one that was never judged (a
    correction could not be checked), left as written, failed, or formatted, nor one kept from
    an earlier version of the file, whose text a person checked (CGL-244)."""
    if not span.text.strip() or span.kept is not None or not span.judge_errors:
        return False
    if span.chosen_from == CARRIED:
        return False
    if span.formatting is not None or any(f.code in _NOT_SENT for f in span.flags):
        return False
    return any(e.severity in _SERIOUS for e in span.judge_errors) or any(
        f.code is FlagCode.LOW_MEANING for f in span.flags
    )


def _levels(errors: Sequence[JudgeError]) -> tuple[int, int, int]:
    """How many errors are critical, at least major, and at all."""
    ranks = [_RANK[e.severity] for e in errors]
    return sum(r >= 2 for r in ranks), sum(r >= 1 for r in ranks), len(ranks)


def judged_better(before: Sequence[JudgeError], after: Sequence[JudgeError]) -> bool:
    """`after` has fewer or less severe errors: no more at any level of severity, and fewer at
    one. One major error is not bettered by two minor ones."""
    old, new = _levels(before), _levels(after)
    return new != old and all(n <= o for n, o in zip(new, old, strict=True))


def signals_hold(before: SpanScore, after: SpanScore) -> bool:
    """No signal or score the passage had is missing or lower for the correction."""
    pairs = [(v, after.signals.get(k)) for k, v in before.signals.items()]
    pairs += [(before.meaning, after.meaning), (before.style, after.style)]
    return all(old is None or (new is not None and new >= old) for old, new in pairs)


def refine_reason(errors: Sequence[JudgeError]) -> str:
    """The revision's reason, for a reviewer: the worst error the judge found, in its words."""
    worst = max(errors, key=lambda e: _RANK[e.severity])
    said = worst.explanation.strip()
    if not said.endswith((".", "!", "?", "…")):
        said += "."
    return (
        f"The checker found a problem: {said} The corrected text checked out better, so it "
        "replaced the earlier one, which is still offered as another version."
    )


async def refine_spans(
    ctx: StageContext,
    scorer: Scorer | None,
    profile: DocumentProfile,
    guide: Guide,
    ci: ChunkInput,
    spans: list[Span],
    candidates: list[Candidate],
    *,
    tier: Reliability,
    diverse: bool,
) -> RefineResult:
    """Refines a finished chunk's passages, up to profiles.refine_attempts times each.
    `candidates` are the translators', which score the agreement as they did for the passage."""
    spans = list(spans)
    reviewed: dict[int, str] = {}
    revisions: list[Revision] = []
    errors: list[RunError] = []
    for _ in range(ctx.cfg.profiles.refine_attempts):
        todo = [i for i, span in enumerate(spans) if needs_refine(span)]
        if not todo:
            break
        answers = await asyncio.gather(
            *(_correct(ctx, profile, guide, ci, spans[i]) for i in todo), return_exceptions=True
        )
        fixes: list[tuple[int, str]] = []
        for i, answer in zip(todo, answers, strict=True):
            if isinstance(answer, AGENT_FAILURES):
                errors.append(
                    RunError(
                        stage="refine",
                        chunk_id=ci.chunk.id,
                        role="refine",
                        message=f"{spans[i].id}: {answer}",
                    )
                )
            elif isinstance(answer, BaseException):
                raise answer
            elif answer != spans[i].text:
                fixes.append((i, answer))
        if not fixes:
            continue
        checked = await score_chunk(
            ctx,
            scorer,
            profile,
            guide,
            ci,
            candidates,
            ReconcileResult(
                spans=[_as_reviewed(spans[i], text) for i, text in fixes],
                engine_error=None,
                errors=[],
            ),
            tier=tier,
            diverse=diverse,
        )
        errors.extend(checked.run_errors)
        for j, (i, text) in enumerate(fixes):
            span = spans[i]
            found = checked.judge_errors[j]
            flags = checked.flags[j]
            if (
                found is None
                or not judged_better(span.judge_errors or [], found)
                or not signals_hold(span.score, checked.scores[j])
                or any(f.code in EXACT_CHECKS for f in flags)
            ):
                continue
            reviewed.setdefault(i, span.text)
            revisions.append(
                Revision(
                    span_id=span.id,
                    source=RevisionSource.REFINE,
                    before=span.text,
                    after=text,
                    reason=refine_reason(span.judge_errors or []),
                )
            )
            spans[i] = span.model_copy(
                update={
                    "text": text,
                    "score": checked.scores[j],
                    "flags": [f for f in span.flags if f.code in REVIEW_FLAGS] + flags,
                    "judge_errors": found,
                    "back_translation": checked.back_translations[j],
                }
            )
    alternatives = [
        Candidate(
            chunk_id=spans[i].chunk_id,
            translator=REFINE_ALTERNATIVE,
            model=ctx.cfg.roles.reviewer.model,
            start=spans[i].start,
            end=spans[i].end,
            text=text,
            notes=ALTERNATIVE_NOTE,
        )
        for i, text in sorted(reviewed.items())
    ]
    return RefineResult(spans=spans, alternatives=alternatives, revisions=revisions, errors=errors)


def _as_reviewed(span: Span, text: str) -> ReconciledSpan:
    """The correction in the reviewer's place, to be judged and scored as the passage was."""
    return ReconciledSpan(
        start=span.start,
        end=span.end,
        text=text,
        agreement=span.agreement,
        chosen_from=span.chosen_from,
        rationale=span.rationale,
        issues=span.issues,
    )


async def _correct(
    ctx: StageContext, profile: DocumentProfile, guide: Guide, ci: ChunkInput, span: Span
) -> str:
    source = span_source_text(ci, span.start, span.end)
    role = refine_role(ctx.cfg)

    def check(out: RefineFix) -> list[str]:
        if not out.text.strip():
            return ["text must not be empty"]
        return [CUT_OFF] if looks_cut_off(out.text) else []

    out = await ctx.runner.run(
        role="refine",
        model_key=role.model,
        max_output_tokens=ctx.cfg.output_limit(role),
        prompt_id="refine",
        prompt_vars={
            "source_lang": profile.source_lang,
            "target_lang": profile.target_lang,
            "instructions": ctx.instructions,
        },
        payload={
            "task": "refine",
            "source_lang": profile.source_lang,
            "target_lang": profile.target_lang,
            "source": source,
            "translation": span.text,
            "errors": [e.model_dump(mode="json") for e in span.judge_errors or []],
            "guide": guide_slice(guide, source).prompt_dump(),
        },
        output_type=RefineFix,
        validate=check,
    )
    return out.text.strip()
