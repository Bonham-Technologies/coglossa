"""CGL-196: `coglossa bench run` compares routes for one pair. A pipeline system's `route` runs
its config with that route's seats for every pair (a name, or its place from 0), or with no
route at all ("none"); unset, each pair takes its route as a run would."""

import pytest
from pydantic import ValidationError

from coglossa.bench.config import BenchConfig, SystemConfig
from coglossa.bench.fingerprint import output_hash
from coglossa.bench.run import load_systems, run_bench
from coglossa.config import CoglossaConfig, ConfigError
from coglossa.testing.fake_backend import FakeBackend
from tests.bench.test_run import factory, read, write_system_config
from tests.conftest import BASE_CONFIG

MODELS = {
    **BASE_CONFIG["models"],
    "gemma": {"backend": "fake", "context_window": 32768},
}
GEMMA_SEAT = {"model": "gemma", "output": "plain", "prompt": "translategemma"}
ROUTES = [{"name": "gemma", "target": ["ha"], "roles": {"literal_translator": GEMMA_SEAT}}]


def _bench(tmp_path, *systems, routes=ROUTES, pairs=("en>es",)):
    (tmp_path / "s.txt").write_text("The cat sleeps.\nIt rains.\n", encoding="utf-8")
    (tmp_path / "r.txt").write_text("El gato duerme.\nLlueve.\n", encoding="utf-8")
    sys_cfg = write_system_config(tmp_path, models=MODELS, routes=routes)
    return BenchConfig.model_validate(
        {
            "dataset": {
                "kind": "parallel",
                "path": tmp_path,
                "pairs": list(pairs),
                "source_file": tmp_path / "s.txt",
                "reference_file": tmp_path / "r.txt",
            },
            "systems": [{"kind": "pipeline", "config": sys_cfg, **s} for s in systems],
        }
    )


def test_route_is_a_setting_of_a_pipeline_system_only():
    assert SystemConfig(name="p", kind="pipeline", config="x.yaml").route is None
    with pytest.raises(ValidationError, match="route is for a pipeline system only"):
        SystemConfig(name="b", kind="baseline", config="x.yaml", model="m", route="gemma")
    with pytest.raises(ValidationError, match="route number -1"):
        SystemConfig(name="p", kind="pipeline", config="x.yaml", route=-1)


def test_a_systems_route_applies_to_every_pair_and_none_ignores_routes(tmp_path):
    cfg = _bench(
        tmp_path,
        {"name": "as-configured"},
        {"name": "base", "route": "none"},
        {"name": "by-name", "route": "gemma"},
        {"name": "by-place", "route": 0},
    )
    configs = load_systems(cfg)
    assert configs["as-configured"].routes  # each pair takes its route when it runs
    assert (
        configs["base"].routes == [] and configs["base"].roles.literal_translator.model == "model-a"
    )
    for name in ("by-name", "by-place"):
        assert configs[name].routes == []
        assert configs[name].roles.literal_translator.model == "gemma"


@pytest.mark.parametrize(
    ("route", "message"),
    [("missing", "has no route named 'missing'"), (3, "has no route 3: it has 1 route")],
)
def test_a_route_the_config_lacks_is_refused_before_anything_runs(tmp_path, route, message):
    cfg = _bench(tmp_path, {"name": "p", "route": route})
    with pytest.raises(ConfigError, match=f"system 'p': .*{message}"):
        load_systems(cfg)


def test_the_output_hash_tells_the_route_settings_apart():
    data = {**BASE_CONFIG, "models": MODELS}
    unrouted = CoglossaConfig.model_validate(data)
    routed = CoglossaConfig.model_validate({**data, "routes": ROUTES})
    spec = SystemConfig(name="p", kind="pipeline", config="x.yaml")
    # a config without routes keeps the hash it had (test_fingerprint pins it)
    assert output_hash(unrouted, spec) == output_hash(unrouted.with_route(None), spec)
    hashes = {
        output_hash(routed, spec),  # unset: the routes themselves count
        output_hash(routed.with_route(None), spec.model_copy(update={"route": "none"})),
        output_hash(routed.with_route(0), spec.model_copy(update={"route": "gemma"})),
        output_hash(routed.with_route(0), spec.model_copy(update={"route": 0})),
        output_hash(unrouted, spec),
    }
    assert len(hashes) == 5
    other = CoglossaConfig.model_validate({**data, "routes": [{**ROUTES[0], "target": ["am"]}]})
    assert output_hash(other, spec) != output_hash(routed, spec)


def test_a_routes_translategemma_seat_puts_its_prompt_in_the_hash(tmp_path):
    from tests.bench.test_fingerprint import write_prompts

    prompts = write_prompts(tmp_path / "a", translategemma="one")
    data = {**BASE_CONFIG, "models": MODELS, "routes": ROUTES, "prompts_dir": str(prompts)}
    cfg = CoglossaConfig.model_validate(data)
    spec = SystemConfig(name="p", kind="pipeline", config="x.yaml")
    before = output_hash(cfg, spec)
    (prompts / "translategemma" / "v1.j2").write_text("two", encoding="utf-8")
    assert output_hash(cfg, spec) != before


async def test_bench_compares_routes_for_one_pair(tmp_path):
    cfg = _bench(
        tmp_path,
        {"name": "base", "route": "none"},
        {"name": "gemma", "route": "gemma"},
        pairs=("en>es",),
    )
    out = tmp_path / "out"
    backend = FakeBackend()
    rows = await run_bench(cfg, out, backends_factory=factory(backend), log=lambda m: None)
    assert {r.system: r.status for r in rows} == {"base": "complete", "gemma": "complete"}
    assert (
        read(out, "base", "en-es").fingerprint.output
        != read(out, "gemma", "en-es").fingerprint.output
    )
    plain = [r for r in backend.requests if "INPUT_JSON" not in r.messages[-1].content]
    assert plain and {r.model for r in plain} == {"gemma"}  # only the routed system's seat
