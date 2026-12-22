import asyncio
import json

import pytest

from coglossa.bench.config import parse_pair
from coglossa.bench.systems import run_baseline_system, run_pipeline_system
from coglossa.bench.units import joiner
from coglossa.config import ConfigError
from coglossa.llm.types import PermanentBackendError
from coglossa.testing.fake_backend import FakeBackend
from tests.conftest import BASE_CONFIG, build_config

SENTENCES = ["It is not raining in Lagos today.", "Please speak slowly.", "We will meet again."]


async def test_pipeline_system_translates_every_sentence(tmp_path, fake_backend):
    out = await run_pipeline_system(
        build_config(),
        parse_pair("en>es"),
        SENTENCES,
        tmp_path,
        backends={"fake": fake_backend},
        scorer=None,
    )
    assert [u.first for u in out.units] == [0, 1, 2]
    assert all(u.text.startswith("[es] ") for u in out.units)
    assert out.calls > 0 and out.errors == []
    assert out.tokens_in > 0 and out.tokens_out > 0


async def test_baseline_is_one_translator_call_per_chunk(tmp_path, fake_backend):
    cfg = build_config()
    model = cfg.roles.contextual_translator.model
    out = await run_baseline_system(
        cfg, model, parse_pair("en>es"), SENTENCES, tmp_path, backends={"fake": fake_backend}
    )
    assert [u.text for u in out.units] == [f"[es] {s}" for s in SENTENCES]
    assert out.calls == 1  # three short sentences fit one chunk
    assert len(fake_backend.requests) == 1
    assert out.errors == [] and out.tokens_in > 0


async def test_unknown_baseline_model_is_a_config_error(tmp_path, fake_backend):
    with pytest.raises(ConfigError, match="model 'nope' is not defined in this config"):
        await run_baseline_system(
            build_config(),
            "nope",
            parse_pair("en>es"),
            SENTENCES,
            tmp_path,
            backends={"fake": fake_backend},
        )


async def test_failed_baseline_chunk_yields_empty_units_and_an_error(tmp_path, fake_backend):
    fake_backend.script("translate", PermanentBackendError("boom"))
    out = await run_baseline_system(
        build_config(),
        "model-b",
        parse_pair("en>es"),
        SENTENCES,
        tmp_path,
        backends={"fake": fake_backend},
    )
    assert [(u.first, u.text) for u in out.units] == [(0, ""), (1, ""), (2, "")]
    assert len(out.errors) == 1 and out.errors[0].startswith("translate: ")
    assert "\n" not in out.errors[0]


LONG = [" ".join([word] * 150) + "." for word in ("alpha", "bravo", "charlie")]


class Overlapping(FakeBackend):
    """Counts how many calls are in flight at once."""

    def __init__(self):
        super().__init__()
        self.in_flight = self.peak = 0

    async def chat(self, request):
        self.in_flight += 1
        self.peak = max(self.peak, self.in_flight)
        await asyncio.sleep(0.01)
        try:
            return await super().chat(request)
        finally:
            self.in_flight -= 1


async def test_baseline_chunks_are_translated_at_once(tmp_path):
    cfg = build_config(chunking={"target_words": 100, "max_words": 200, "reserve_tokens": 3000})
    backend = Overlapping()
    out = await run_baseline_system(
        cfg, "model-b", parse_pair("en>es"), LONG, tmp_path, backends={"fake": backend}
    )
    assert out.calls == 3 and backend.peak == 3  # three chunks, all in flight together
    assert [u.first for u in out.units] == [0, 1, 2] and out.errors == []
    assert all(u.text.startswith("[es] ") for u in out.units)


async def test_baseline_reraises_what_is_not_a_model_failure(tmp_path, fake_backend):
    fake_backend.script("translate", RuntimeError("a bug"))
    with pytest.raises(RuntimeError, match="a bug"):
        await run_baseline_system(
            build_config(),
            "model-b",
            parse_pair("en>es"),
            SENTENCES,
            tmp_path,
            backends={"fake": fake_backend},
        )


def test_joiner():
    assert [joiner(t) for t in ("zh", "zh-Hant", "ja-JP", "th", "lo", "km", "my", "yue")] == [
        ""
    ] * 8
    assert [joiner(t) for t in ("en", "es", "ko", "pt-BR", "zh_Hans")] == [" ", " ", " ", " ", ""]


async def test_a_baseline_into_chinese_joins_its_spans_without_a_space(tmp_path, fake_backend):
    out = await run_baseline_system(
        build_config(),
        "model-b",
        parse_pair("en>zh"),
        ["One. Two."],
        tmp_path,
        backends={"fake": fake_backend},
    )
    assert out.units[0].text == "[zh] One.[zh] Two."


async def test_each_system_counts_the_passages_that_kept_their_formatting(tmp_path, fake_backend):
    """CGL-108: the first and third sentences carry a formatted word."""
    out = await run_pipeline_system(
        build_config(),
        parse_pair("en>es"),
        SENTENCES,
        tmp_path / "p",
        backends={"fake": fake_backend},
        scorer=None,
    )
    assert (out.markers_kept, out.markers_total) == (2, 2)
    assert not any("<" in u.text for u in out.units)

    reply = {
        "spans": [
            {"start": "s1", "end": "s1", "text": "No llueve hoy en <1>Lagos</1>."},
            {"start": "s2", "end": "s2", "text": "Hable despacio."},
            {"start": "s3", "end": "s3", "text": "Nos veremos otra vez."},  # dropped
        ]
    }
    fake_backend.script("translate", json.dumps(reply))
    cfg = build_config()
    out = await run_baseline_system(
        cfg,
        cfg.roles.contextual_translator.model,
        parse_pair("en>es"),
        SENTENCES,
        tmp_path / "b",
        backends={"fake": fake_backend},
    )
    assert [u.text for u in out.units][0] == "No llueve hoy en Lagos."
    assert (out.markers_kept, out.markers_total) == (1, 2)


async def test_a_pipeline_system_keeps_the_checking_models_scorecard(tmp_path, fake_backend):
    """CGL-149: the judge's errors per system, by category and severity, with the penalty."""
    out = await run_pipeline_system(
        build_config(),
        parse_pair("en>es"),
        SENTENCES,
        tmp_path / "unjudged",
        backends={"fake": fake_backend},
        scorer=None,
    )
    assert out.scorecard is not None
    assert (out.scorecard.passages, out.scorecard.not_checked) == (3, 3)
    assert out.scorecard.penalty_total is None  # no judge: no penalty, never 0

    judge = {
        "spans": [
            {
                "start": "s1",
                "end": "s1",
                "errors": [
                    {
                        "category": "terminology",
                        "severity": "major",
                        "excerpt": "Lagos",
                        "explanation": "x",
                    },
                    {"category": "accuracy/omission", "severity": "minor", "explanation": "y"},
                ],
            },
            {"start": "s2", "end": "s2", "errors": []},
            {"start": "s3", "end": "s3", "errors": []},
        ]
    }
    fake_backend.script("judge", json.dumps(judge))
    roles = {**BASE_CONFIG["roles"], "judge": {"model": "model-c"}}
    models = {**BASE_CONFIG["models"], "model-c": {"backend": "fake", "context_window": 32768}}
    out = await run_pipeline_system(
        build_config(roles=roles, models=models),
        parse_pair("en>es"),
        SENTENCES,
        tmp_path / "judged",
        backends={"fake": fake_backend},
        scorer=None,
    )
    card = out.scorecard
    assert card is not None
    assert (card.judged, card.not_checked, card.judged_words) == (
        3,
        0,
        14,
    )  # 7 + 3 + 4 source words
    assert (card.minor, card.major, card.critical, card.penalty_total) == (1, 1, 0, 6)
    assert card.penalty_per_1000_words == pytest.approx(6 / 14 * 1000)


def test_cut_off_calls_counts_loops_and_truncations_by_their_markers():
    from coglossa.bench.systems import cut_off_calls
    from coglossa.llm.types import LOOP_MARKER, TRUNCATED_MARKER
    from coglossa.schema.common import LLMCallRecord

    def rec(error):
        return LLMCallRecord.model_construct(error=error)

    records = [
        rec(None),
        rec(f"gpu: repeated 'x' 40 times in a row, 900 characters in {LOOP_MARKER}"),
        rec(f"gpu: {TRUNCATED_MARKER}"),
        rec(f"gpu: {TRUNCATED_MARKER}"),
        rec("gpu: HTTP 500"),
    ]
    assert cut_off_calls(records) == (1, 2)
    assert cut_off_calls([]) == (0, 0)


async def test_a_baseline_counts_its_looping_and_cut_off_calls(tmp_path, fake_backend):
    from coglossa.llm.types import (
        LOOP_MARKER,
        TRUNCATED_MARKER,
        OutputTruncatedError,
        RepetitionLoopError,
    )

    cfg = build_config(chunking={"target_words": 100, "max_words": 200, "reserve_tokens": 3000})
    fake_backend.script(
        "translate",
        RepetitionLoopError(f"fake: repeated 'a' 9 times in a row, 90 characters in {LOOP_MARKER}"),
        OutputTruncatedError(f"fake: {TRUNCATED_MARKER}"),
    )
    out = await run_baseline_system(
        cfg, "model-b", parse_pair("en>es"), LONG, tmp_path, backends={"fake": fake_backend}
    )
    assert (out.loops, out.truncated) == (1, 1)
