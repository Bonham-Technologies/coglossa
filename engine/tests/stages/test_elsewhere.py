"""CGL-145: a translation made elsewhere is scored and flagged as a translated passage is,
with no translator or reviewer, so no candidates and no agreement signal. CGL-203: so is a
translation a translation tool's XLIFF file holds, beside units left as written."""

import dataclasses
import json

import pytest

from coglossa.schema import (
    Block,
    BlockKind,
    Chunk,
    DocumentProfile,
    Flag,
    FlagCode,
    Genre,
    Guide,
    KeepReason,
    PipelineProfile,
    Provenance,
    Reliability,
)
from coglossa.stages.chunk import engine_error_outcome
from coglossa.stages.context import StageContext
from coglossa.stages.elsewhere import ELSEWHERE, check_chunk, given_translations, to_translate
from coglossa.stages.translate import build_chunk_inputs
from coglossa.testing.fake_scorer import FakeScorer
from tests.conftest import BASE_CONFIG, make_segments

PROFILE = DocumentProfile(
    source_lang="fr",
    target_lang="en",
    mixed_language=False,
    genre=Genre.NEWS,
    tone_register="plain",
    word_count=6,
    pipeline_profile=PipelineProfile.SHORT,
)
GUIDE = Guide(summary="s", style_guide="g")
GIVEN = {"s1": "It rains.", "s2": "The 3 cats sleep."}


@pytest.fixture
def scored_config(make_config):
    models = {
        **BASE_CONFIG["models"],
        "model-c": {"backend": "fake", "context_window": 32768},
        "model-d": {"backend": "fake", "context_window": 32768},
    }
    return make_config(
        models=models,
        roles={
            **BASE_CONFIG["roles"],
            "judge": {"model": "model-d"},
            "roundtrip": {"model": "model-c"},
        },
    )


def _ci():
    segs = make_segments("Il pleut.", "Les 2 chats dorment.")
    return build_chunk_inputs([Chunk(id="c1", segment_ids=["s1", "s2"])], segs)[0]


def _tasks(fake_backend):
    return [
        json.loads(r.messages[1].content.split("INPUT_JSON:", 1)[1])["task"]
        for r in fake_backend.requests
    ]


def test_given_translations_come_from_the_pairs_blocks():
    blocks = [
        Block(
            id="b1",
            kind=BlockKind.PARAGRAPH,
            text="Il pleut.",
            provenance=Provenance(source_path="p.csv", index=0, translation="It rains."),
        ),
        Block(
            id="b2",
            kind=BlockKind.PARAGRAPH,
            text="Rien.",
            provenance=Provenance(source_path="p.csv", index=1),
        ),
    ]
    segments = make_segments("Il pleut.", "Rien.")
    segments[1] = segments[1].model_copy(update={"block_id": "b2"})
    assert given_translations(blocks, segments) == {"s1": "It rains."}
    assert given_translations([], segments) == {}


def test_a_translation_left_as_written_is_not_checked():
    """CGL-195: an XLIFF unit locked with its translation is left as written: it shows that
    translation (`ChunkKeep.texts`) and is never checked."""
    blocks = [
        Block(
            id="b1",
            kind=BlockKind.PARAGRAPH,
            text="Yes",
            provenance=Provenance(
                source_path="j.xlf", index=0, keep=KeepReason.LOCKED, translation="Oui"
            ),
        )
    ]
    assert given_translations(blocks, make_segments("Yes")) == {}


def _xliff_ci(*units: tuple[str, str | None, KeepReason | None], literals=()):
    """A chunk of a translation tool's units (CGL-203): (source, its translation, keep)."""
    segments = [
        s.model_copy(update={"block_id": f"b{k + 1}"})
        for k, s in enumerate(make_segments(*(u[0] for u in units)))
    ]
    blocks = [
        Block(
            id=s.block_id,
            kind=BlockKind.PARAGRAPH,
            text=s.text,
            provenance=Provenance(
                source_path="j.xlf",
                index=k,
                translation=translation,
                keep=keep,
                literals=list(literals),
                separate=True,
            ),
        )
        for k, (s, (_, translation, keep)) in enumerate(zip(segments, units, strict=True))
    ]
    chunk = Chunk(id="c1", segment_ids=[s.id for s in segments])
    return blocks, build_chunk_inputs([chunk], segments, blocks)[0]


async def test_a_chunk_of_kept_and_given_units_gives_each_its_own_passage(
    scored_config, make_runner, fake_backend
):
    """CGL-203: a unit left as written keeps its passage (the file's text, unscored) and is not
    sent to any model; the units around it are checked."""
    blocks, ci = _xliff_ci(
        ("Il pleut.", "It rains.", None),
        ("Le chat dort.", "The cat sleeps.", KeepReason.LOCKED),
        ("Demain, le soleil.", "Tomorrow, sun.", None),
    )
    given = given_translations(blocks, ci.segments)
    assert given == {"s1": "It rains.", "s3": "Tomorrow, sun."}
    outcome = await check_chunk(
        StageContext(cfg=scored_config, runner=make_runner(scored_config), target_lang="en"),
        FakeScorer(),
        PROFILE,
        GUIDE,
        ci,
        given,
        tier=Reliability.A,
        diverse=True,
    )
    assert [(s.id, s.start, s.text, s.chosen_from, s.kept) for s in outcome.spans] == [
        ("c1.1", "s1", "It rains.", ELSEWHERE, None),
        ("c1.2", "s2", "The cat sleeps.", "original", KeepReason.LOCKED),
        ("c1.3", "s3", "Tomorrow, sun.", ELSEWHERE, None),
    ]
    assert [s.score.meaning is not None for s in outcome.spans] == [True, False, True]
    assert outcome.proposed_terms == [[], [], []]
    sent = " ".join(m.content for r in fake_backend.requests for m in r.messages)
    assert "Le chat dort" not in sent and "The cat sleeps" not in sent


def _with_unlikely(ci, segment_id, text):
    flag = Flag(code=FlagCode.PAIR_MAY_NOT_MATCH, explanation="x")
    return dataclasses.replace(ci, unlikely={segment_id: (text, flag)})


async def test_a_pair_that_may_not_match_sits_among_the_checked_ones(
    scored_config, make_runner, fake_backend
):
    """CGL-285: no model and no scorer sees it, and it keeps its place, its text and its flag."""
    blocks, ci = _xliff_ci(
        ("Il pleut.", "It rains.", None),
        ("Le chat dort.", "The bank is shut.", None),
        ("Demain, le soleil.", "Tomorrow, sun.", None),
    )
    scorer = FakeScorer()
    outcome = await check_chunk(
        StageContext(cfg=scored_config, runner=make_runner(scored_config), target_lang="en"),
        scorer,
        PROFILE,
        GUIDE,
        _with_unlikely(ci, "s2", "The bank is shut."),
        given_translations(blocks, ci.segments),
        tier=Reliability.A,
        diverse=True,
    )
    assert [(s.id, s.start, s.text, s.chosen_from) for s in outcome.spans] == [
        ("c1.1", "s1", "It rains.", ELSEWHERE),
        ("c1.2", "s2", "The bank is shut.", ELSEWHERE),
        ("c1.3", "s3", "Tomorrow, sun.", ELSEWHERE),
    ]
    assert [s.score.meaning is not None for s in outcome.spans] == [True, False, True]
    assert [f.code for f in outcome.spans[1].flags] == [FlagCode.PAIR_MAY_NOT_MATCH]
    sent = " ".join(m.content for r in fake_backend.requests for m in r.messages)
    assert "Le chat dort" not in sent and "The bank is shut" not in sent
    assert "The bank is shut." not in str([scorer.qe_calls, scorer.similarity_calls])


async def test_a_pair_that_may_not_match_still_says_it_was_read_from_a_picture(
    scored_config, make_runner
):
    """CGL-285: a misread picture is a likely reason for the poor match, so the note stays."""
    blocks, ci = _xliff_ci(
        ("Il pleut.", "It rains.", None), ("Le chat dort.", "The bank is shut.", None)
    )
    ci = dataclasses.replace(ci, pictured=frozenset({"s1", "s2"}))
    outcome = await check_chunk(
        StageContext(cfg=scored_config, runner=make_runner(scored_config), target_lang="en"),
        FakeScorer(),
        PROFILE,
        GUIDE,
        _with_unlikely(ci, "s2", "The bank is shut."),
        given_translations(blocks, ci.segments),
        tier=Reliability.A,
        diverse=True,
    )
    assert [[f.code for f in s.flags] for s in outcome.spans] == [
        [FlagCode.READ_FROM_PICTURE],
        [FlagCode.PAIR_MAY_NOT_MATCH, FlagCode.READ_FROM_PICTURE],
    ]


def test_a_chunk_that_failed_still_shows_the_pair_that_may_not_match():
    """CGL-285: the failure is the checked pairs', whose translations stay too."""
    blocks, ci = _xliff_ci(
        ("Il pleut.", "It rains.", None), ("Le chat dort.", "The bank is shut.", None)
    )
    outcome = engine_error_outcome(
        _with_unlikely(ci, "s2", "The bank is shut."),
        "the judge broke",
        given=given_translations(blocks, ci.segments),
    )
    assert [(s.text, [f.code for f in s.flags]) for s in outcome.spans] == [
        ("It rains.", [FlagCode.ENGINE_ERROR]),
        ("The bank is shut.", [FlagCode.PAIR_MAY_NOT_MATCH]),
    ]


async def test_a_chunk_of_kept_units_only_calls_no_model(scored_config, make_runner, fake_backend):
    blocks, ci = _xliff_ci(("Le chat dort.", "The cat sleeps.", KeepReason.FINAL))
    outcome = await check_chunk(
        StageContext(cfg=scored_config, runner=make_runner(scored_config), target_lang="en"),
        FakeScorer(),
        PROFILE,
        GUIDE,
        ci,
        {},
        tier=Reliability.A,
        diverse=True,
    )
    assert [(s.text, s.kept) for s in outcome.spans] == [("The cat sleeps.", KeepReason.FINAL)]
    assert fake_backend.requests == []


async def test_a_segment_neither_kept_nor_given_is_refused(scored_config, make_runner):
    """Chunking never puts a unit to translate in a chunk that is checked (CGL-203); were one
    there, the chunk fails rather than show it as an empty translation made elsewhere."""
    blocks, ci = _xliff_ci(("Il pleut.", "It rains.", None), ("Le chat dort.", None, None))
    with pytest.raises(ValueError, match="s2"):
        await check_chunk(
            StageContext(cfg=scored_config, runner=make_runner(scored_config), target_lang="en"),
            FakeScorer(),
            PROFILE,
            GUIDE,
            ci,
            given_translations(blocks, ci.segments),
            tier=Reliability.A,
            diverse=True,
        )


async def test_a_given_translation_with_a_code_the_source_lacks_is_flagged(
    scored_config, make_runner
):
    """CGL-203: the target's codes are checked like any translation's: one the source doesn't
    have is a literal mismatch."""
    blocks, ci = _xliff_ci(
        ("Cliquez ⟦1⟧ici⟦/1⟧.", "Click ⟦1⟧here⟦/1⟧⟦2⟧.", None), literals=("⟦1⟧", "⟦/1⟧")
    )
    outcome = await check_chunk(
        StageContext(cfg=scored_config, runner=make_runner(scored_config), target_lang="en"),
        FakeScorer(),
        PROFILE,
        GUIDE,
        ci,
        given_translations(blocks, ci.segments),
        tier=Reliability.A,
        diverse=True,
    )
    assert FlagCode.LITERAL_MISMATCH in [f.code for f in outcome.spans[0].flags]


async def test_a_pair_gets_every_signal_but_agreement_and_no_translator_is_asked(
    scored_config, make_runner, fake_backend
):
    runner = make_runner(scored_config)
    reached: list[str] = []

    async def on_stage(stage: str) -> None:
        reached.append(stage)

    outcome = await check_chunk(
        StageContext(cfg=scored_config, runner=runner, target_lang="en"),
        FakeScorer(),
        PROFILE,
        GUIDE,
        _ci(),
        GIVEN,
        tier=Reliability.A,
        diverse=True,
        on_stage=on_stage,
    )
    assert reached == ["translate", "reconcile"]
    assert sorted(set(_tasks(fake_backend))) == ["back_translate", "judge"]
    assert {r.role for r in runner.log.records} == {"judge", "roundtrip"}
    assert outcome.candidates == [] and outcome.errors == [] and not outcome.engine_error
    assert [(s.start, s.end, s.text, s.chosen_from) for s in outcome.spans] == [
        ("s1", "s1", "It rains.", ELSEWHERE),
        ("s2", "s2", "The 3 cats sleep.", ELSEWHERE),
    ]
    weights = scored_config.scoring.weights_by_tier["A"]
    for span in outcome.spans:
        signals = span.score.signals
        assert signals["agreement"] is None
        assert all(signals[k] is not None for k in ("qe", "xsim", "roundtrip", "judge"))
        present = [("qe", weights.qe), ("xsim", weights.xsim)]
        present += [("roundtrip", weights.roundtrip), ("judge", weights.judge)]
        expected = 100 * sum(signals[k] * w for k, w in present) / sum(w for _, w in present)
        assert span.score.meaning == pytest.approx(round(expected, 1))
        assert span.score.reliability is Reliability.A
        assert span.back_translation is not None and span.judge_errors == []
    codes = [[f.code for f in s.flags] for s in outcome.spans]
    assert codes == [[], [FlagCode.NUMBER_MISMATCH]]  # the exact checks run on the pair
    assert outcome.proposed_terms == [[], []]


async def test_a_signal_that_cannot_be_computed_is_null_and_lowers_reliability(
    scored_config, make_runner
):
    outcome = await check_chunk(
        StageContext(cfg=scored_config, runner=make_runner(scored_config), target_lang="en"),
        None,  # no scorer: qe, xsim and the roundtrip's scores are missing
        PROFILE,
        GUIDE,
        _ci(),
        GIVEN,
        tier=Reliability.A,
        diverse=True,
    )
    score = outcome.spans[0].score
    assert (score.signals["qe"], score.signals["xsim"], score.signals["roundtrip"]) == (
        None,
        None,
        None,
    )
    assert score.signals["judge"] is not None and score.meaning is not None
    assert score.reliability is Reliability.B


def test_only_the_chunks_coglossa_translates_want_past_translations():
    """CGL-203: a chunk that is checked gets no past translations as examples."""
    blocks, ci = _xliff_ci(
        ("Il pleut.", "It rains.", None),
        ("Le chat dort.", None, None),
        ("Fin.", "The end.", KeepReason.FINAL),
    )
    chunks = [Chunk(id="c1", segment_ids=["s1"]), Chunk(id="c2", segment_ids=["s2", "s3"])]
    assert [c.id for c in to_translate(chunks, ci.segments, blocks)] == ["c2"]
