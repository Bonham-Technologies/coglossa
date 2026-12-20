"""CGL-91: a model that answers in plain text, benched alone (`kind: plain`) and as a pipeline
translator."""

import json

import pytest
import yaml
from pydantic import ValidationError

from coglossa.bench.config import BenchConfig, SystemConfig, load_bench_config
from coglossa.bench.fingerprint import output_hash
from coglossa.bench.run import load_systems, run_bench
from coglossa.config import ConfigError, TranslatorOutput
from tests.bench.test_run import ScorerDouble, factory, read, write_system_config
from tests.conftest import BASE_CONFIG, build_config

PLAIN_ROLES = {
    **BASE_CONFIG["roles"],
    "extra_translators": [{"name": "mt", "prompt": "plain", "model": "model-b", "output": "plain"}],
}


def _bench(tmp_path, mini_flores, systems):
    return BenchConfig.model_validate(
        {
            "dataset": {
                "kind": "flores200",
                "path": mini_flores,
                "split": "devtest",
                "pairs": ["en>es"],
                "sentences": 4,
            },
            "systems": systems,
        }
    )


async def test_a_plain_model_benched_alone_and_as_a_pipeline_translator(
    tmp_path, mini_flores, fake_backend
):
    plain_cfg = write_system_config(tmp_path, "plain.yaml", roles=PLAIN_ROLES)
    cfg = _bench(
        tmp_path,
        mini_flores,
        [
            {"name": "mt-alone", "kind": "plain", "config": plain_cfg, "model": "model-b"},
            {
                "name": "mt-grouped",
                "kind": "plain",
                "config": plain_cfg,
                "model": "model-b",
                "segments_per_call": 4,
            },
            {"name": "with-mt", "kind": "pipeline", "config": plain_cfg},
        ],
    )
    out = tmp_path / "out"
    await run_bench(
        cfg, out, backends_factory=factory(fake_backend), scorer=ScorerDouble(), log=lambda m: None
    )
    alone, grouped = read(out, "mt-alone", "en-es"), read(out, "mt-grouped", "en-es")
    assert alone.status == grouped.status == "complete"
    assert all(u.output.startswith("[plain] ") for u in alone.units)
    assert [u.output for u in grouped.units] == [u.output for u in alone.units]
    assert alone.calls == 4 and grouped.calls == 1  # one per sentence, or one for all four
    with_mt = read(out, "with-mt", "en-es")
    assert with_mt.status == "complete"
    summary = json.loads((out / "summary.json").read_text(encoding="utf-8"))
    assert {row["kind"] for row in summary} == {"plain", "pipeline"}


def test_a_plain_system_needs_a_model_and_alone_takes_a_prompt(tmp_path):
    with pytest.raises(ValidationError, match="a plain system needs model"):
        SystemConfig(name="x", kind="plain", config=tmp_path)
    with pytest.raises(ValidationError, match="for a plain system only"):
        SystemConfig(name="x", kind="baseline", config=tmp_path, model="m", prompt="plain")
    with pytest.raises(ValidationError, match="for a plain system only"):
        SystemConfig(name="x", kind="pipeline", config=tmp_path, segments_per_call=2)
    plain = SystemConfig(name="x", kind="plain", config=tmp_path, model="m", prompt="mine")
    t = plain.translator()
    assert (t.prompt, t.model, t.output) == ("mine", "m", TranslatorOutput.PLAIN)
    t = SystemConfig(name="x", kind="baseline", config=tmp_path, model="m").translator()
    assert (t.prompt, t.output) == ("contextual", TranslatorOutput.JSON)


def test_a_plain_systems_prompt_must_exist(tmp_path):
    sys_cfg = write_system_config(tmp_path)
    path = tmp_path / "bench.yaml"
    path.write_text(
        yaml.safe_dump(
            {
                "dataset": {"kind": "flores200", "path": "f", "pairs": ["en>es"]},
                "systems": [
                    {
                        "name": "mt",
                        "kind": "plain",
                        "config": str(sys_cfg),
                        "model": "model-b",
                        "prompt": "nope",
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    with pytest.raises(ConfigError, match="system 'mt': no template for prompt 'nope'"):
        load_systems(load_bench_config(path))


def test_the_output_hash_of_a_plain_system_covers_its_prompt_and_grouping(tmp_path):
    cfg = build_config()
    base = SystemConfig(name="b", kind="baseline", config=tmp_path, model="model-b")
    plain = SystemConfig(name="p", kind="plain", config=tmp_path, model="model-b")
    grouped = plain.model_copy(update={"segments_per_call": 4})
    hashes = {output_hash(cfg, s) for s in (base, plain, grouped)}
    assert len(hashes) == 3


async def test_a_plain_system_takes_the_builtin_translategemma_template(
    tmp_path, mini_flores, fake_backend
):
    """CGL-161: the template is accepted for a plain system, and the model gets the delimiter
    format with bare codes."""
    plain_cfg = write_system_config(tmp_path, "plain.yaml", roles=PLAIN_ROLES)
    system = {
        "name": "gemma",
        "kind": "plain",
        "config": plain_cfg,
        "model": "model-b",
        "prompt": "translategemma",
    }
    cfg = _bench(tmp_path, mini_flores, [system])
    assert set(load_systems(cfg)) == {"gemma"}
    out = tmp_path / "out"
    await run_bench(
        cfg, out, backends_factory=factory(fake_backend), scorer=ScorerDouble(), log=lambda m: None
    )
    result = read(out, "gemma", "en-es")
    assert result.status == "complete"
    assert all(u.output.startswith("[plain] ") and "<<<" not in u.output for u in result.units)
    sent = [r.messages[0].content for r in fake_backend.requests if len(r.messages) == 1]
    assert sent and all(s.startswith("<<<source>>>en<<<target>>>es<<<text>>>") for s in sent)


def test_the_translategemma_template_changes_a_plain_systems_hash(tmp_path):
    cfg = build_config()
    plain = SystemConfig(name="p", kind="plain", config=tmp_path, model="model-b")
    gemma = plain.model_copy(update={"prompt": "translategemma"})
    assert output_hash(cfg, plain) != output_hash(cfg, gemma)


# CGL-243: a plain system's glossary, so a seat can be benched with and without the terms
PLAIN_HASH = "fd97acfe006a6d44"  # build_config()'s model-b, plain prompt, as on main
GLOSSARY = "term,translation\nParis,París\ncommittee,comité\n"


def test_a_glossary_is_for_a_plain_system_only(tmp_path):
    for kind in ("baseline", "pipeline"):
        model = {"model": "m"} if kind == "baseline" else {}
        with pytest.raises(ValidationError, match="glossary is for a plain system only"):
            SystemConfig(name="x", kind=kind, config=tmp_path, glossary=tmp_path / "g.csv", **model)


def test_the_glossary_path_is_relative_to_the_bench_config(tmp_path):
    path = tmp_path / "bench.yaml"
    system = {"name": "mt", "kind": "plain", "config": "c.yaml", "model": "m", "glossary": "g.csv"}
    path.write_text(
        yaml.safe_dump(
            {"dataset": {"kind": "flores200", "path": "f", "pairs": ["en>es"]}, "systems": [system]}
        ),
        encoding="utf-8",
    )
    assert load_bench_config(path).systems[0].glossary == tmp_path / "g.csv"


def test_a_plain_systems_hash_counts_its_glossary_only_when_it_has_one(tmp_path):
    cfg = build_config()
    plain = SystemConfig(name="p", kind="plain", config=tmp_path, model="model-b")
    # recorded on main before the glossary existed: a plain system without one keeps it
    assert output_hash(cfg, plain) == PLAIN_HASH
    glossary = tmp_path / "g.csv"
    glossary.write_text(GLOSSARY, encoding="utf-8")
    with_terms = plain.model_copy(update={"glossary": glossary})
    first = output_hash(cfg, with_terms)
    assert first != output_hash(cfg, plain)
    glossary.write_text(GLOSSARY + "vote,voto\n", encoding="utf-8")
    assert output_hash(cfg, with_terms) != first


@pytest.mark.parametrize(
    ("name", "content", "message"),
    [
        ("missing.csv", None, "system 'mt': cannot read the glossary file"),
        ("g.pdf", "a,b\n", "system 'mt': glossary file .*g.pdf: g.pdf is not a glossary"),
        ("g.tbx", "<tbx><text", "system 'mt': glossary file .*g.tbx: "),
    ],
)
def test_an_unreadable_glossary_stops_the_bench_before_any_call(
    tmp_path, mini_flores, name, content, message
):
    path = tmp_path / name
    if content is not None:
        path.write_text(content, encoding="utf-8")
    plain_cfg = write_system_config(tmp_path, "plain.yaml", roles=PLAIN_ROLES)
    system = {"name": "mt", "kind": "plain", "config": plain_cfg, "model": "model-b"}
    cfg = _bench(tmp_path, mini_flores, [{**system, "glossary": path}])
    with pytest.raises(ConfigError, match=message):
        load_systems(cfg)


async def test_a_plain_seat_benched_with_and_without_a_glossary(
    tmp_path, mini_flores, fake_backend
):
    glossary = tmp_path / "terms.csv"
    glossary.write_text(GLOSSARY, encoding="utf-8")
    plain_cfg = write_system_config(tmp_path, "plain.yaml", roles=PLAIN_ROLES)
    system = {"kind": "plain", "config": plain_cfg, "model": "model-b", "prompt": "hy-mt2"}
    cfg = _bench(
        tmp_path,
        mini_flores,
        [{"name": "bare", **system}, {"name": "terms", **system, "glossary": glossary}],
    )
    out = tmp_path / "out"
    await run_bench(
        cfg, out, backends_factory=factory(fake_backend), scorer=ScorerDouble(), log=lambda m: None
    )
    bare, terms = read(out, "bare", "en-es"), read(out, "terms", "en-es")
    assert bare.status == terms.status == "complete"
    assert [u.output for u in bare.units] == [u.output for u in terms.units]
    sent = [r.messages[0].content for r in fake_backend.requests if len(r.messages) == 1]
    with_terms = [s for s in sent if s.startswith("Reference the following translations:\n")]
    # the terms system's requests for the sampled sentences that hold a term, and no others
    texts = [s.rsplit("\n\n", 1)[1] for s in sent]
    found = sum("Paris" in t or "committee" in t for t in texts)
    assert len(sent) == 8 and found % 2 == 0 and len(with_terms) == found // 2 >= 1
    assert all(
        ("Paris translates to París\n" in s) == ("Paris" in s.rsplit("\n\n", 1)[1])
        for s in with_terms
    )
