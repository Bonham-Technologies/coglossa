"""CGL-159: `coglossa bench run` compares a pipeline with refine on and off. A pipeline system's
`refine` turns refine on or off for every profile of its config, so one config can run twice."""

import json

import pytest
from pydantic import ValidationError

from coglossa.bench.config import BenchConfig, SystemConfig
from coglossa.bench.run import load_systems, run_bench
from coglossa.config import ConfigError, config_hash
from coglossa.testing.fake_backend import FakeBackend
from coglossa.testing.fake_scorer import FakeScorer
from coglossa.testing.synthetic import MISTRANSLATED
from tests.bench.test_run import factory, read, write_system_config
from tests.conftest import BASE_CONFIG

MODELS = {k: {"backend": "fake", "context_window": 32768} for k in ("model-a", "model-b", "c", "d")}
ROLES = {**BASE_CONFIG["roles"], "judge": {"model": "d"}, "roundtrip": {"model": "c"}}


class Scorer(FakeScorer):
    """The pipeline's scorer and MetricX for the bench: health names a QE model."""

    async def health(self):
        from coglossa.testing.fake_scorer import FAKE_HEALTH

        return FAKE_HEALTH

    async def aclose(self):
        pass


def _bench(tmp_path, *systems, roles=ROLES):
    # the bench document formats a word of every other sentence, from the first: the second
    # is plain, so it can be refined
    (tmp_path / "s.txt").write_text(
        f"The cat sleeps.\nIt rains {MISTRANSLATED}.\n", encoding="utf-8"
    )
    (tmp_path / "r.txt").write_text("El gato duerme.\nLlueve.\n", encoding="utf-8")
    sys_cfg = write_system_config(tmp_path, models=MODELS, roles=roles)
    return BenchConfig.model_validate(
        {
            "dataset": {
                "kind": "parallel",
                "path": tmp_path,
                "pairs": ["en>es"],
                "source_file": tmp_path / "s.txt",
                "reference_file": tmp_path / "r.txt",
            },
            "systems": [{"kind": "pipeline", "config": sys_cfg, **s} for s in systems],
        }
    )


def test_refine_is_a_setting_of_a_pipeline_system_only(tmp_path):
    assert SystemConfig(name="p", kind="pipeline", config="x.yaml").refine is None
    with pytest.raises(ValidationError, match="refine is for a pipeline system only"):
        SystemConfig(name="b", kind="baseline", config="x.yaml", model="m", refine=True)


def test_a_systems_refine_setting_applies_to_every_profile(tmp_path):
    cfg = _bench(
        tmp_path,
        {"name": "as-configured"},
        {"name": "off", "refine": False},
        {"name": "on", "refine": True},
    )
    configs = load_systems(cfg)
    assert not configs["as-configured"].profiles.refine_on()
    assert config_hash(configs["off"]) == config_hash(configs["as-configured"])
    assert all(configs["on"].profiles.refine.values())


def test_a_system_that_cannot_refine_is_refused_before_anything_runs(tmp_path):
    no_judge = {k: v for k, v in ROLES.items() if k != "judge"}
    cfg = _bench(tmp_path, {"name": "on", "refine": True}, roles=no_judge)
    with pytest.raises(ConfigError, match="system 'on': .*profiles.refine needs roles.judge"):
        load_systems(cfg)


async def test_bench_reports_quality_tokens_and_time_with_refine_on_and_off(tmp_path):
    cfg = _bench(tmp_path, {"name": "plain", "refine": False}, {"name": "refined", "refine": True})
    out = tmp_path / "out"
    ticks = iter(range(100))
    rows = await run_bench(
        cfg,
        out,
        backends_factory=factory(FakeBackend()),
        scorer=Scorer(),
        clock=lambda: float(next(ticks)),
        log=lambda m: None,
    )
    by_system = {r.system: r for r in rows}
    plain, refined = by_system["plain"], by_system["refined"]
    for row in (plain, refined):
        assert row.status == "complete" and row.metricx_mean is not None
        assert row.chrf_corpus is not None and row.seconds > 0
    assert refined.tokens_in > plain.tokens_in and refined.tokens_out > plain.tokens_out
    assert MISTRANSLATED not in read(out, "refined", "en-es").units[1].output
    assert MISTRANSLATED in read(out, "plain", "en-es").units[1].output
    assert (
        read(out, "plain", "en-es").fingerprint.output
        != read(out, "refined", "en-es").fingerprint.output
    )
    md = (out / "summary.md").read_text(encoding="utf-8")
    assert "| plain | en>es |" in md and "| refined | en>es |" in md
    summary = json.loads((out / "summary.json").read_text(encoding="utf-8"))
    assert {r["system"] for r in summary} == {"plain", "refined"}
