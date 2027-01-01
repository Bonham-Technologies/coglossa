"""CGL-92: `coglossa bench run` measures what a memory gains: a pipeline system's `memory` is a
TMX file the pipeline takes examples from, so one config runs with it and without it."""

import json

import pytest
from pydantic import ValidationError

from coglossa.bench.config import BenchConfig, Pair, SystemConfig, load_bench_config
from coglossa.bench.run import run_bench
from coglossa.bench.systems import memory_units
from coglossa.config import ConfigError
from coglossa.testing.fake_backend import FakeBackend
from tests.bench.test_refine import MODELS, ROLES, Scorer
from tests.bench.test_run import factory, read, write_system_config

TMX = """<?xml version="1.0" encoding="UTF-8"?>
<tmx version="1.4"><header srclang="en"/><body>
<tu><tuv xml:lang="en"><seg>The cat sleeps.</seg></tuv>
<tuv xml:lang="es"><seg>El gato duerme.</seg></tuv></tu>
<tu><tuv xml:lang="en"><seg>Hello.</seg></tuv><tuv xml:lang="de"><seg>Hallo.</seg></tuv></tu>
</body></tmx>
"""


def _memory(tmp_path):
    path = tmp_path / "memory.tmx"
    path.write_text(TMX, encoding="utf-8")
    return path


def _bench(tmp_path, *systems):
    (tmp_path / "s.txt").write_text("The cat sleeps.\nIt rains.\n", encoding="utf-8")
    (tmp_path / "r.txt").write_text("El gato duerme.\nLlueve.\n", encoding="utf-8")
    sys_cfg = write_system_config(tmp_path, models=MODELS, roles=ROLES)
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


def test_memory_is_a_setting_of_a_pipeline_system_only(tmp_path):
    assert SystemConfig(name="p", kind="pipeline", config="x.yaml").memory is None
    with pytest.raises(ValidationError, match="memory is for a pipeline system only"):
        SystemConfig(name="b", kind="baseline", config="x.yaml", model="m", memory="m.tmx")


def test_the_memory_path_is_resolved_against_the_bench_file(tmp_path):
    path = tmp_path / "bench.yaml"
    path.write_text(
        "dataset: {kind: flores200, path: d, pairs: ['en>es']}\n"
        "systems:\n"
        "  - {name: with, kind: pipeline, config: c.yaml, memory: tm/past.tmx}\n"
        "  - {name: without, kind: pipeline, config: c.yaml}\n",
        encoding="utf-8",
    )
    cfg = load_bench_config(path)
    assert cfg.systems[0].memory == tmp_path.resolve() / "tm/past.tmx"
    assert cfg.systems[1].memory is None


def test_units_are_keyed_by_their_place_in_the_file(tmp_path):
    units = memory_units(_memory(tmp_path), Pair("en", "es"))
    assert [(u.id, u.source, u.target) for u in units] == [
        ("u1", "The cat sleeps.", "El gato duerme.")
    ]
    with pytest.raises(ConfigError, match="memory file: .*no pairs in"):
        memory_units(_memory(tmp_path), Pair("en", "fr"))


async def test_bench_runs_one_config_with_and_without_a_memory(tmp_path):
    cfg = _bench(tmp_path, {"name": "without"}, {"name": "with", "memory": _memory(tmp_path)})
    out = tmp_path / "out"
    backend = FakeBackend()
    ticks = iter(range(100))
    rows = await run_bench(
        cfg,
        out,
        backends_factory=factory(backend),
        scorer=Scorer(),
        clock=lambda: float(next(ticks)),
        log=lambda m: None,
    )
    assert all(r.status == "complete" for r in rows)
    assert (
        read(out, "with", "en-es").fingerprint.output
        != read(out, "without", "en-es").fingerprint.output
    )
    given = [
        payload["memory"]
        for r in backend.requests
        if "INPUT_JSON:" in r.messages[-1].content
        and "memory" in (payload := json.loads(r.messages[1].content.split("INPUT_JSON:", 1)[1]))
        and payload["task"] != "guide"  # CGL-287: given them for its terms, not for a passage
    ]
    assert given and all(m[0]["previously_approved"] for m in given)
