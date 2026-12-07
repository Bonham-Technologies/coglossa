"""CGL-159: the optional refine step. A passage the judge found a major or critical error in (or
that scores low on meaning) gets a corrected version; it is judged and scored again and kept
only when it checks out better and passes every exact check. Fake models only."""

import json

import pytest

from coglossa.llm.types import PermanentBackendError
from coglossa.schema import (
    Agreement,
    Block,
    BlockKind,
    Chunk,
    DocumentProfile,
    ErrorCategory,
    ErrorSeverity,
    Flag,
    FlagCode,
    Genre,
    GlossaryEntry,
    Guide,
    InlineMark,
    JudgeError,
    KeepReason,
    MarkKind,
    PipelineProfile,
    Provenance,
    Reliability,
    RevisionSource,
    SourceDocument,
    Span,
    SpanScore,
)
from coglossa.segment.segmenter import segment_document
from coglossa.stages.chunk import process_chunk
from coglossa.stages.context import StageContext
from coglossa.stages.refine import (
    REFINE_ALTERNATIVE,
    judged_better,
    needs_refine,
    refine_reason,
    signals_hold,
)
from coglossa.stages.score import unscored
from coglossa.stages.translate import build_chunk_inputs
from coglossa.testing.fake_scorer import FakeScorer
from coglossa.testing.synthetic import MISTRANSLATED, synthetic_response
from tests.conftest import BASE_CONFIG, make_segments

PROFILE = DocumentProfile(
    source_lang="fr",
    target_lang="en",
    mixed_language=False,
    genre=Genre.OTHER,
    tone_register="neutral",
    word_count=8,
    pipeline_profile=PipelineProfile.STANDARD,
)
GUIDE = Guide(summary="", style_guide="")
BAD = f"Il pleut {MISTRANSLATED}."
BAD_TEXT = f"[en] {BAD}"  # what the synthetic translators and reviewer make of it
FIXED = "[en] Il pleut."  # what the synthetic refine makes of it
MODELS = {
    **BASE_CONFIG["models"],
    "model-c": {"backend": "fake", "context_window": 32768},
    "model-d": {"backend": "fake", "context_window": 32768},
}
ROLES = {**BASE_CONFIG["roles"], "judge": {"model": "model-d"}, "roundtrip": {"model": "model-c"}}


def _cfg(make_config, refine=True, **profiles):
    if refine:
        profiles = {"refine": {"standard": True}, **profiles}
    return make_config(models=MODELS, roles=ROLES, profiles=profiles)


def _ci(*texts):
    segments = make_segments(*(texts or (BAD, "Le chat dort.")))
    chunk = Chunk(id="c1", segment_ids=[s.id for s in segments])
    return build_chunk_inputs([chunk], segments)[0]


def _payloads(fake_backend, task):
    out = []
    for r in fake_backend.requests:
        payload = json.loads(r.messages[1].content.split("INPUT_JSON:", 1)[1])
        if payload["task"] == task:
            out.append(payload)
    return out


def _fix(text):
    return json.dumps({"text": text})


async def _run(make_runner, cfg, ci=None, scorer=None, guide=GUIDE):
    runner = make_runner(cfg)
    ctx = StageContext(cfg=runner.cfg, runner=runner, target_lang="en")
    outcome = await process_chunk(
        ctx,
        scorer if scorer is not None else FakeScorer(),
        PROFILE,
        guide,
        ci or _ci(),
        tier=Reliability.A,
        diverse=True,
    )
    return outcome, runner


# ------------------------------------------------------------------ kept fixes (criteria 2, 3)


async def test_a_fix_that_checks_out_better_is_kept_with_scores_computed_on_it(
    make_config, make_runner, fake_backend
):
    scorer = FakeScorer()
    outcome, runner = await _run(make_runner, _cfg(make_config), scorer=scorer)
    bad, clean = outcome.spans
    assert bad.text == FIXED
    assert bad.judge_errors == []
    assert bad.back_translation == f"[fr] {FIXED}"  # back-translated anew
    assert bad.flags == []  # the critical error's low_meaning flag went with it
    assert bad.score.meaning is not None and bad.score.meaning > 86
    # the scorer was asked about the fix itself, so its scores describe the kept text
    assert any(item.hypothesis == FIXED for call in scorer.qe_calls for item in call)
    assert clean.text == "[en] Le chat dort."  # never flagged, never sent
    (sent,) = _payloads(fake_backend, "refine")
    assert sent["translation"] == BAD_TEXT and sent["source"] == BAD
    assert [e["severity"] for e in sent["errors"]] == ["critical"]
    assert [c.role for c in runner.log.records].count("refine") == 1


async def test_a_kept_fix_is_a_revision_with_a_plain_reason_and_the_earlier_text_a_version(
    make_config, make_runner
):
    outcome, _ = await _run(make_runner, _cfg(make_config))
    (revision,) = outcome.revisions
    assert revision.span_id == outcome.spans[0].id
    assert revision.source is RevisionSource.REFINE
    assert (revision.before, revision.after) == (BAD_TEXT, FIXED)
    assert revision.reason.startswith("The checker found a problem: Synthetic critical error")
    assert "checked out better" in revision.reason
    earlier = [c for c in outcome.candidates if c.translator == REFINE_ALTERNATIVE]
    assert [(c.start, c.end, c.text, c.model) for c in earlier] == [
        ("s1", "s1", BAD_TEXT, "model-a")
    ]
    assert outcome.errors == []


async def test_the_refine_role_has_its_own_model_when_set(make_config, make_runner, fake_backend):
    cfg = make_config(
        models=MODELS,
        roles={**ROLES, "refine": {"model": "model-b", "max_output_tokens": 999}},
        profiles={"refine": {"standard": True}},
    )
    _, runner = await _run(make_runner, cfg)
    (record,) = [c for c in runner.log.records if c.role == "refine"]
    assert record.model == "model-b" and record.prompt_id == "refine"
    (request,) = [r for r in fake_backend.requests if '"task": "refine"' in r.messages[1].content]
    assert request.max_tokens == 999


# ------------------------------------------------------------------ rejected fixes (criterion 2)


async def _unrefined(make_config, make_runner, ci=None, guide=GUIDE, scorer=None):
    outcome, _ = await _run(make_runner, _cfg(make_config, refine=False), ci, scorer, guide)
    return outcome


async def test_a_fix_with_as_many_errors_is_rejected_and_the_passage_stays_as_it_was(
    make_config, make_runner, fake_backend
):
    before = await _unrefined(make_config, make_runner)
    fake_backend.script("refine", _fix(f"[en] Il pleut, {MISTRANSLATED}."))
    outcome, _ = await _run(make_runner, _cfg(make_config))
    assert outcome.spans == before.spans  # text, flags and scores unchanged
    assert outcome.candidates == before.candidates
    assert outcome.revisions == [] and outcome.errors == []


async def test_a_fix_with_fewer_errors_but_a_worse_signal_is_rejected(
    make_config, make_runner, fake_backend
):
    scorer = FakeScorer(qe_overrides={FIXED: 9.0})  # the quality estimate drops for the fix
    before = await _unrefined(make_config, make_runner, scorer=FakeScorer())
    outcome, _ = await _run(make_runner, _cfg(make_config), scorer=scorer)
    assert outcome.spans[0] == before.spans[0]
    assert outcome.revisions == []


async def test_a_fix_the_judge_could_not_check_is_rejected(make_config, make_runner, fake_backend):
    before = await _unrefined(make_config, make_runner)
    passage = synthetic_response(
        {
            "task": "judge",
            "spans": [
                {"start": "s1", "end": "s1", "text": BAD_TEXT},
                {"start": "s2", "end": "s2", "text": "[en] Le chat dort."},
            ],
        }
    )
    failure = PermanentBackendError("judge down")
    # the passage is judged; judging the fix fails
    fake_backend.script("judge", json.dumps(passage), failure, failure, failure)
    outcome, _ = await _run(make_runner, _cfg(make_config))
    assert outcome.spans[0] == before.spans[0]
    assert outcome.revisions == []
    assert [e.stage for e in outcome.errors] == ["judge"]


async def test_a_fix_identical_to_the_passage_is_not_checked_again(
    make_config, make_runner, fake_backend
):
    before = await _unrefined(make_config, make_runner)
    calls = len(fake_backend.requests)
    fake_backend.requests.clear()
    fake_backend.script("refine", _fix(BAD_TEXT))
    outcome, _ = await _run(make_runner, _cfg(make_config))
    assert outcome.spans == before.spans and outcome.revisions == []
    assert len(fake_backend.requests) == calls + 1  # the refine call and no second judging


async def test_a_failed_refine_call_leaves_the_passage_and_records_an_error(
    make_config, make_runner, fake_backend
):
    before = await _unrefined(make_config, make_runner)
    fake_backend.script("refine", *[PermanentBackendError("refine down")] * 3)
    outcome, _ = await _run(make_runner, _cfg(make_config))
    assert outcome.spans == before.spans and outcome.revisions == []
    (error,) = outcome.errors
    assert (error.stage, error.role, error.chunk_id) == ("refine", "refine", "c1")
    assert error.message.startswith("c1.1: ")


# ------------------------------------------------------------------ exact checks (criterion 4)


async def test_a_fix_that_changes_a_number_is_rejected(make_config, make_runner, fake_backend):
    ci = _ci(f"Il pleut 3 fois {MISTRANSLATED}.")
    before = await _unrefined(make_config, make_runner, ci)
    fake_backend.script("refine", _fix("[en] Il pleut 4 fois."))
    outcome, _ = await _run(make_runner, _cfg(make_config), ci)
    assert outcome.spans == before.spans and outcome.revisions == []


async def test_a_fix_that_changes_a_link_is_rejected(make_config, make_runner, fake_backend):
    ci = _ci(f"Voir https://example.org/a {MISTRANSLATED}.")
    before = await _unrefined(make_config, make_runner, ci)
    fake_backend.script("refine", _fix("[en] Voir https://example.org/b."))
    outcome, _ = await _run(make_runner, _cfg(make_config), ci)
    assert outcome.spans == before.spans and outcome.revisions == []


async def test_a_fix_that_breaks_a_locked_term_is_rejected(make_config, make_runner, fake_backend):
    # the passage breaks the locked entry too, so only the exact check tells them apart: the
    # correction has no judge errors and no lower signal, yet it still does not follow it
    guide = Guide(
        summary="",
        style_guide="",
        glossary=[GlossaryEntry(term="pleut", rendering="rains", locked=True)],
    )
    before = await _unrefined(make_config, make_runner, guide=guide)
    outcome, _ = await _run(make_runner, _cfg(make_config), guide=guide)
    assert outcome.spans == before.spans and outcome.revisions == []
    (sent,) = _payloads(fake_backend, "refine")
    assert [(g["term"], g["rendering"]) for g in sent["guide"]["glossary"]] == [("pleut", "rains")]


async def test_a_fix_in_the_wrong_script_is_rejected(make_config, make_runner, fake_backend):
    before = await _unrefined(make_config, make_runner)
    fake_backend.script("refine", _fix("Идёт дождь сегодня вечером."))  # English is Latin
    outcome, _ = await _run(make_runner, _cfg(make_config))
    assert outcome.spans == before.spans and outcome.revisions == []


async def test_a_passage_with_inline_formatting_is_not_refined(
    make_config, make_runner, fake_backend
):
    text = f"Le chat {MISTRANSLATED} dort."
    block = Block(
        id="b1",
        kind=BlockKind.PARAGRAPH,
        text=text,
        provenance=Provenance(
            source_path="x.docx", index=0, marks=[InlineMark(start=3, end=7, kind=MarkKind.BOLD)]
        ),
    )
    doc = SourceDocument(source_path="x.docx", format="docx", sha256="0", blocks=[block])
    segments = segment_document(doc)
    chunk = Chunk(id="c1", segment_ids=[s.id for s in segments])
    ci = build_chunk_inputs([chunk], segments, doc.blocks)[0]
    outcome, _ = await _run(make_runner, _cfg(make_config), ci)
    assert outcome.spans[0].formatting is not None  # the markers came back whole
    assert MISTRANSLATED in outcome.spans[0].text  # flagged, yet a fix would come back plain
    assert _payloads(fake_backend, "refine") == []


# ------------------------------------------------------------------ attempts (criterion 1)


async def test_a_flagged_passage_gets_one_attempt_by_default(
    make_config, make_runner, fake_backend
):
    fake_backend.script("refine", *[_fix(f"[en] {MISTRANSLATED} pleut.")] * 3)
    outcome, _ = await _run(make_runner, _cfg(make_config))
    assert len(_payloads(fake_backend, "refine")) == 1
    assert outcome.revisions == []


async def test_the_attempt_cap_is_configurable(make_config, make_runner, fake_backend):
    fake_backend.script("refine", *[_fix(f"[en] {MISTRANSLATED} pleut.")] * 2)
    outcome, _ = await _run(make_runner, _cfg(make_config, refine_attempts=3))
    # two rejected attempts, then the synthetic fix on the third
    assert len(_payloads(fake_backend, "refine")) == 3
    (revision,) = outcome.revisions
    assert (revision.before, revision.after) == (BAD_TEXT, FIXED)


async def test_a_kept_fix_that_still_needs_work_is_refined_again_up_to_the_cap(
    make_config, make_runner, fake_backend
):
    worse = f"[en] {MISTRANSLATED} {MISTRANSLATED}."
    halfway = BAD_TEXT  # one critical error left
    fake_backend.script("refine", _fix(halfway))
    # the passage starts with two critical errors: scripted reviewer output
    fake_backend.script(
        "reconcile",
        json.dumps(
            {
                "spans": [
                    {
                        "start": "s1",
                        "end": "s1",
                        "text": worse,
                        "agreement": "agree",
                        "chosen_from": "literal",
                    },
                    {
                        "start": "s2",
                        "end": "s2",
                        "text": "[en] Le chat dort.",
                        "agreement": "agree",
                        "chosen_from": "literal",
                    },
                ]
            }
        ),
    )
    fake_backend.script(
        "judge",
        json.dumps(
            {
                "spans": [
                    {"start": "s1", "end": "s1", "errors": [_critical(), _critical()]},
                    {"start": "s2", "end": "s2", "errors": []},
                ]
            }
        ),
    )
    outcome, _ = await _run(make_runner, _cfg(make_config, refine_attempts=2))
    assert [(r.before, r.after) for r in outcome.revisions] == [(worse, halfway), (halfway, FIXED)]
    assert outcome.spans[0].text == FIXED
    earlier = [c.text for c in outcome.candidates if c.translator == REFINE_ALTERNATIVE]
    assert earlier == [worse]  # the reviewed text, once


def _critical():
    return {
        "category": "accuracy/mistranslation",
        "severity": "critical",
        "excerpt": MISTRANSLATED,
        "explanation": "Wrong.",
    }


async def test_refine_off_leaves_the_chunk_exactly_as_before(
    make_config, make_runner, fake_backend
):
    off = await _unrefined(make_config, make_runner)
    other_profile = make_config(models=MODELS, roles=ROLES, profiles={"refine": {"short": True}})
    outcome, _ = await _run(make_runner, other_profile)
    assert outcome == off
    assert _payloads(fake_backend, "refine") == []
    assert "revisions" not in off.model_dump()  # a chunk's stored result is unchanged


# ------------------------------------------------------------------ which passages are sent


def _span(errors=None, flags=(), **update):
    data = {
        "id": "c1.1",
        "chunk_id": "c1",
        "start": "s1",
        "end": "s1",
        "text": "x",
        "agreement": Agreement.AGREE,
        "chosen_from": "literal",
        "score": SpanScore(signals={"qe": 0.5}, meaning=50.0, reliability=Reliability.A),
        "flags": list(flags),
        "judge_errors": errors,
        **update,
    }
    return Span(**data)


def _err(severity, category=ErrorCategory.MISTRANSLATION):
    return JudgeError(category=category, severity=severity, excerpt="x", explanation="e")


LOW = Flag(code=FlagCode.LOW_MEANING, explanation="low")


@pytest.mark.parametrize(
    "span,sent",
    [
        (_span([_err(ErrorSeverity.MAJOR)]), True),
        (_span([_err(ErrorSeverity.CRITICAL)]), True),
        (_span([_err(ErrorSeverity.MINOR)]), False),
        (_span([_err(ErrorSeverity.MINOR)], [LOW]), True),
        (_span([], [LOW]), False),  # the checker found nothing to correct
        (_span(None, [LOW]), False),  # not judged: a fix could not be checked
        (_span([_err(ErrorSeverity.MAJOR)], text=" "), False),
        (_span([_err(ErrorSeverity.MAJOR)], kept=KeepReason.CODE), False),
        (
            _span(
                [_err(ErrorSeverity.MAJOR)],
                [Flag(code=FlagCode.ENGINE_ERROR, explanation="e")],
            ),
            False,
        ),
        (
            _span(
                [_err(ErrorSeverity.MAJOR)],
                [Flag(code=FlagCode.FORMATTING_LOST, explanation="e")],
            ),
            False,
        ),
    ],
)
def test_needs_refine(span, sent):
    assert needs_refine(span) is sent


MINOR, MAJOR, CRITICAL = ErrorSeverity.MINOR, ErrorSeverity.MAJOR, ErrorSeverity.CRITICAL


@pytest.mark.parametrize(
    "before,after,better",
    [
        ([MAJOR], [], True),
        ([MAJOR], [MINOR], True),  # less severe
        ([CRITICAL], [MAJOR], True),
        ([CRITICAL], [MAJOR, MINOR], False),
        ([MAJOR, MINOR], [MAJOR], True),  # fewer
        ([MAJOR], [MAJOR], False),
        ([MAJOR], [MINOR, MINOR], False),  # milder, but more of them
        ([MAJOR], [CRITICAL], False),
        ([MINOR], [MAJOR], False),
    ],
)
def test_judged_better(before, after, better):
    assert judged_better([_err(s) for s in before], [_err(s) for s in after]) is better


def _score(meaning=80.0, style=90.0, **signals):
    return SpanScore(
        signals={"qe": 0.8, "xsim": 0.9, "judge": 0.5, **signals},
        meaning=meaning,
        style=style,
        reliability=Reliability.A,
    )


@pytest.mark.parametrize(
    "after,holds",
    [
        (_score(), True),
        (_score(meaning=85.0, judge=0.9), True),
        (_score(qe=0.79), False),
        (_score(qe=None), False),  # a signal the passage had is missing for the fix
        (_score(meaning=79.9), False),
        (_score(style=None), False),
        (_score(roundtrip=0.1), True),  # one the passage did not have counts for nothing
    ],
)
def test_signals_hold(after, holds):
    assert signals_hold(_score(), after) is holds


def test_signals_hold_without_scores_on_the_passage():
    assert signals_hold(unscored(), _score())


def test_the_reason_names_the_worst_error_in_plain_words():
    errors = [_err(MINOR), _err(CRITICAL).model_copy(update={"explanation": "Says the opposite"})]
    reason = refine_reason(errors)
    assert reason.startswith("The checker found a problem: Says the opposite. ")
    assert refine_reason([_err(MAJOR).model_copy(update={"explanation": "Bad!"})]).startswith(
        "The checker found a problem: Bad! "
    )


async def test_an_empty_or_cut_off_correction_is_repaired_and_else_an_error(
    make_config, make_runner, fake_backend
):
    before = await _unrefined(make_config, make_runner)
    fake_backend.script("refine", _fix("  "), _fix("[en] Il pleut, “ "))
    outcome, runner = await _run(make_runner, _cfg(make_config))
    assert outcome.spans == before.spans and outcome.revisions == []
    (error,) = outcome.errors
    assert error.stage == "refine"
    repairs = [r for r in fake_backend.requests if '"task": "refine"' in r.messages[1].content]
    assert "text must not be empty" in repairs[-1].messages[-1].content


async def test_an_unexpected_error_in_refine_is_not_swallowed(
    make_config, make_runner, fake_backend
):
    fake_backend.script("refine", RuntimeError("bug"))
    with pytest.raises(RuntimeError, match="bug"):
        await _run(make_runner, _cfg(make_config))


async def test_a_fix_that_uses_a_rendering_to_avoid_is_rejected(
    make_config, make_runner, fake_backend
):
    """CGL-147: the avoided-terms check is one of the exact checks a correction must pass."""
    ci = _ci(f"Il pleut ce soir {MISTRANSLATED}.")
    entry = GlossaryEntry(term="pleut", rendering="rains")
    plain = Guide(summary="", style_guide="", glossary=[entry])
    avoiding = Guide(
        summary="", style_guide="", glossary=[entry.model_copy(update={"avoid": ["drizzles"]})]
    )
    fake_backend.script("refine", _fix("[en] It drizzles tonight."))
    accepted, _ = await _run(make_runner, _cfg(make_config), ci, guide=plain)
    assert accepted.spans[0].text == "[en] It drizzles tonight."  # fine without the avoid list
    before = await _unrefined(make_config, make_runner, ci, guide=avoiding)
    fake_backend.script("refine", _fix("[en] It drizzles tonight."))
    outcome, _ = await _run(make_runner, _cfg(make_config), ci, guide=avoiding)
    assert outcome.spans == before.spans and outcome.revisions == []
