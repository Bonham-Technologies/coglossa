"""CGL-145: a translation made elsewhere is scored and flagged as a translated passage is,
with no translator or reviewer, so no candidates and no agreement signal."""

import json

import pytest

from coglossa.schema import (
    Block,
    BlockKind,
    Chunk,
    DocumentProfile,
    FlagCode,
    Genre,
    Guide,
    KeepReason,
    PipelineProfile,
    Provenance,
    Reliability,
)
from coglossa.stages.context import StageContext
from coglossa.stages.elsewhere import ELSEWHERE, check_chunk, given_translations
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
    """CGL-195: an XLIFF unit that already has a translation is left as written, so its chunk is
    translated (the unit kept) rather than checked, and the units around it are not empty."""
    blocks = [
        Block(
            id="b1",
            kind=BlockKind.PARAGRAPH,
            text="Yes",
            provenance=Provenance(
                source_path="j.xlf", index=0, keep=KeepReason.TRANSLATED, translation="Oui"
            ),
        )
    ]
    assert given_translations(blocks, make_segments("Yes")) == {}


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
