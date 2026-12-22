"""The model bake-off suite (CGL-230): configs, spend, the ledger rows, one model at a time,
and a dry run of the committed suite with a stub model, no network and no spend."""

import argparse
import csv
import datetime
import hashlib
import json
import shutil
from pathlib import Path

import httpx
import pytest
import yaml

from coglossa.bench import bakeoff
from coglossa.bench.bakeoff import (
    MeteredBackend,
    Spend,
    _Cap,
    bakeoff_command,
    estimate_lines,
    group_status,
    harness_commit,
    load_suite,
    model_config,
    pick_candidates,
    results_md,
    run_candidate,
    write_ledger,
)
from coglossa.bench.ledger import COLUMNS, check_rows, read_csv
from coglossa.bench.metrics import SystemPairResult, UnitResult
from coglossa.cli import main
from coglossa.config import ConfigError
from coglossa.llm.types import ChatMessage, ChatRequest, PermanentBackendError
from coglossa.testing.fake_backend import FakeBackend
from tests.bench.test_bakeoff_manifest import SCHEMA, validate
from tests.bench.test_run import ScorerDouble

BAKEOFF = Path(__file__).resolve().parents[3] / "bench" / "bakeoff"
TODAY = datetime.date(2026, 12, 21)
HARNESS = "Bonham-Technologies/coglossa@abcdef1"
SENTENCES = {
    "en": [
        "Marie arrived in Paris on 14 July 1998.",
        "The river flows north for 300 km.",
        "It is not raining in Lagos today.",
    ],
    "es": [
        "Marie llegó a París el 14 de julio de 1998.",
        "El río fluye al norte 300 km.",
        "Hoy no llueve en Lagos.",
    ],
    "km": ["ម៉ារី បានមកដល់ ប៉ារីស។", "ទន្លេ ហូរ ទៅ ខាងជើង។", "ថ្ងៃនេះ មិន ភ្លៀង ទេ។"],
}
DOCUMENT = {
    "en": [
        "Dundee Stars beat Belfast Giants 5-3.",
        "The Giants had led twice.",
        "Dundee scored three late goals.",
    ],
    "es": [
        "Dundee Stars venció a Belfast Giants 5-3.",
        "Los Giants habían ido por delante.",
        "Dundee marcó tres goles al final.",
    ],
}


def _write(path: Path, lines: list[str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(f"{line}\n" for line in lines), encoding="utf-8")


def _sums(data: Path) -> None:
    files = sorted(p for p in data.rglob("*") if p.is_file() and p.name != "SHA256SUMS")
    text = "".join(
        f"{hashlib.sha256(p.read_bytes()).hexdigest()}  {p.relative_to(data).as_posix()}\n"
        for p in files
    )
    (data / "SHA256SUMS").write_text(text, encoding="utf-8")


OPEN = {
    "model": "lab/open-model",
    "key": "open",
    "lab": "Lab",
    "open_weight": "yes",
    "self_hostable": "yes",
    "sources": ["https://example.org/card"],
    "checked": "2026-12-20",
    "providers": ["deepinfra"],
    "weights": {"licence": "Apache-2.0", "params_total": "30B", "params_active": "3B"},
    "price": {
        "provider": "deepinfra",
        "input_usd_per_mtok": 1.0,
        "output_usd_per_mtok": 2.0,
        "source": "https://example.org/price",
        "checked": "2026-12-20",
    },
}
CLOSED = {
    "model": "other/closed-model",
    "key": "closed",
    "lab": "Other",
    "open_weight": "no",
    "self_hostable": "no",
    "sources": ["https://example.org/closed"],
    "checked": "2026-12-20",
    "providers": ["other"],
    "reasoning": "none",
}


def make_suite(root: Path, *, candidates=(OPEN, CLOSED), **changes) -> Path:
    """A small suite like the committed one: 2 sentence pairs, 1 document into 1 language."""
    data = root / "v1"
    for lang, lines in SENTENCES.items():
        _write(data / "sentences" / f"{lang}.txt", lines)
    for lang, lines in DOCUMENT.items():
        _write(data / "documents" / "doc1" / f"{lang}.txt", lines)
    (data / "ATTRIBUTION.txt").write_text("Written for this test.\n", encoding="utf-8")
    _sums(data)
    shutil.copy(BAKEOFF / "manifest.json", root / "manifest.json")
    suite = {
        "manifest": "manifest.json",
        "sums": "v1/SHA256SUMS",
        "candidates": "candidates.yaml",
        "backend": {"base_url": "http://127.0.0.1:9/v1", "api_key_env": "BAKEOFF_TEST_KEY"},
        "context_window": 32768,
        "quantizations": ["bf16", "fp8"],
        "sentences": {"dir": "v1/sentences", "sentences": 3, "pairs": ["en>es", "en>km"]},
        "documents": {
            "dir": "v1/documents",
            "ids": ["doc1"],
            "pairs": ["en>es"],
            "chunking": {"target_words": 100, "max_words": 200},
        },
        "flags": {"pairs": ["en>es"], "sentences": 2},
        **changes,
    }
    (root / "suite.yaml").write_text(yaml.safe_dump(suite), encoding="utf-8")
    cands = {"candidates": list(candidates)}
    (root / "candidates.yaml").write_text(yaml.safe_dump(cands), encoding="utf-8")
    return root / "suite.yaml"


@pytest.fixture(autouse=True)
def _test_key(monkeypatch):
    """A placeholder key: no test sends a request, but configs need the variable set."""
    monkeypatch.setenv("BAKEOFF_TEST_KEY", "not-a-real-key")


@pytest.fixture
def suite(tmp_path):
    return load_suite(make_suite(tmp_path / "suite"))


def stub(backend: FakeBackend | None = None):
    backend = backend or FakeBackend(name="openrouter")
    return lambda cfg: {"openrouter": backend}


async def run(suite, out, cand=None, *, backend=None, scorer=None, force=False):
    return await run_candidate(
        suite,
        cand or suite.candidates[0],
        out,
        make_backends=stub(backend),
        scorer=scorer,
        today=TODAY,
        harness=HARNESS,
        force=force,
        log=lambda m: None,
    )


def pairs_csv(folder: Path) -> list[dict[str, str]]:
    with (folder / "pairs.csv").open(newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


class KhmerFails(FakeBackend):
    async def chat(self, request):
        if any('"target_lang": "km"' in m.content for m in request.messages):
            raise PermanentBackendError("openrouter: HTTP 500: no khmer today")
        return await super().chat(request)


NO_CREDIT = 'openrouter: HTTP 402: {"error": "key limit reached"}'
# as OpenRouter's documentation gives a spent budget or key limit
KEY_LIMIT = (
    'openrouter: HTTP 403: {"error":{"code":403,"message":"Budget exceeded. $5.00 of $5.00 '
    'used.","metadata":{"limit_source":"openrouter_key_limit"}}}'
)


class CapAfter(FakeBackend):
    """Answers `n` calls, then says the key's spending cap is reached."""

    def __init__(self, n: int, answer: str = NO_CREDIT) -> None:
        super().__init__(name="openrouter")
        self.n = n
        self.answer = answer
        self.calls = 0

    async def chat(self, request):
        self.calls += 1
        if self.calls > self.n:
            raise PermanentBackendError(self.answer)
        return await super().chat(request)


# --- the generated configs


def test_an_open_weight_model_is_pinned_to_its_host_with_no_fallback(suite):
    cfg = model_config(suite, suite.candidates[0], documents=False)
    model = cfg["models"]["open"]
    assert model["name"] == "lab/open-model"
    assert model["extra_body"]["provider"] == {
        "order": ["deepinfra"],
        "only": ["deepinfra"],
        "allow_fallbacks": False,
        "require_parameters": True,
        "quantizations": ["bf16", "fp8"],
    }
    assert model["extra_body"]["reasoning"] == {"effort": "low"}
    assert (model["temperature"], model["max_output_tokens"]) == (0.2, 16384)
    assert set(cfg["roles"]) == set(bakeoff.ROLES)
    assert {r["model"] for r in cfg["roles"].values()} == {"open"}
    assert cfg["backends"]["openrouter"]["api_key_env"] == "BAKEOFF_TEST_KEY"
    assert "chunking" not in cfg


def test_a_closed_model_goes_to_its_lab_alone_and_documents_get_small_chunks(suite):
    cfg = model_config(suite, suite.candidates[1], documents=True, dry_run=True)
    body = cfg["models"]["closed"]["extra_body"]
    assert body["provider"]["order"] == ["other"] and "quantizations" not in body["provider"]
    assert "reasoning" not in body  # the model has no reasoning control
    assert cfg["chunking"] == {"target_words": 100, "max_words": 200}
    assert "api_key_env" not in cfg["backends"]["openrouter"]  # a dry run names no key


# --- spend


def _request() -> ChatRequest:
    return ChatRequest(
        model="m",
        messages=[ChatMessage(role="user", content="hi")],
        schema_name="x",
        json_schema={},
        structured_output="json_schema",
    )


async def test_the_meter_counts_answers_and_stops_after_the_cap():
    spend, cap = Spend(), _Cap()
    inner = CapAfter(1)
    metered = MeteredBackend(inner, spend, cap)
    await metered.chat(_request())
    assert (spend.calls, spend.tokens_in, spend.tokens_out) == (1, 10, 10)
    with pytest.raises(PermanentBackendError, match="HTTP 402"):
        await metered.chat(_request())
    assert cap.hit
    with pytest.raises(PermanentBackendError, match="not sent"):
        await metered.chat(_request())
    assert inner.calls == 2  # nothing more reached the server
    assert await metered.list_models() == ["fake-model"]
    await metered.aclose()
    assert inner.closed


async def test_another_error_does_not_stop_the_run():
    spend, cap = Spend(), _Cap()
    backend = KhmerFails(name="openrouter")
    request = _request().model_copy(
        update={"messages": [ChatMessage(role="user", content='"target_lang": "km"')]}
    )
    with pytest.raises(PermanentBackendError):
        await MeteredBackend(backend, spend, cap).chat(request)
    assert not cap.hit and spend.calls == 0


# --- one model's run


async def test_a_run_writes_rows_pairs_and_flags(suite, tmp_path):
    out = tmp_path / "out"
    rows = await run(suite, out, scorer=ScorerDouble())
    folder = out / "open"
    assert [r["role"] for r in rows] == ["translation", "translation-baseline"]
    assert check_rows(rows) == []
    pipeline = rows[0]
    assert pipeline["model"] == "lab/open-model" and pipeline["runs"] == "1"
    assert (pipeline["licence"], pipeline["params_total"]) == ("Apache-2.0", "30B")
    assert pipeline["harness_commit"] == HARNESS and pipeline["date"] == "2026-12-21"
    assert pipeline["unit"] == "1,000 words translated"
    groups = pairs_csv(folder)
    assert len(groups) == 6  # 3 groups, 2 systems
    assert {g["status"] for g in groups} == {"complete"}
    chrfs = [float(g["chrf"]) for g in groups if g["system"] == "pipeline"]
    assert float(pipeline["score"]) == pytest.approx(sum(chrfs) / 3, abs=0.01)
    assert "MetricX-24" in pipeline["notes"] and "Flag test (1 of 1 pairs" in pipeline["notes"]
    spend = json.loads((folder / "spend.json").read_text("utf-8"))
    tokens = spend["pipeline"]["tokens_in"] + spend["pipeline"]["tokens_out"]
    words = sum(len(s.split()) for s in SENTENCES["en"]) * 2 + sum(
        len(s.split()) for s in DOCUMENT["en"]
    )
    cost = spend["pipeline"]["tokens_in"] * 1e-6 + spend["pipeline"]["tokens_out"] * 2e-6
    assert tokens > 0
    assert float(pipeline["cost_usd"]) == pytest.approx(cost, abs=1e-4)
    assert float(pipeline["cost_per_unit"]) == pytest.approx(cost / (words / 1000), abs=1e-4)
    flags = json.loads((folder / "flags.json").read_text("utf-8"))
    assert flags["pairs"] == {"en>es": "complete"} and flags["overall"]["clean_total"] == 2
    assert "Its spend is not in cost_usd" in pipeline["notes"]
    assert "lost a check" not in pipeline["notes"]
    assert "injected errors" in (folder / "ATTRIBUTION.txt").read_text("utf-8")
    configs = yaml.safe_load((folder / "configs" / "documents.yaml").read_text("utf-8"))
    assert configs["chunking"]["target_words"] == 100
    # run again: everything finished is kept, nothing is spent, and the rows are the same
    again = await run(suite, out, scorer=ScorerDouble())
    assert again == rows
    assert json.loads((folder / "spend.json").read_text("utf-8")) == spend


async def test_an_incomplete_group_is_flagged_and_scores_zero(suite, tmp_path):
    out = tmp_path / "out"
    rows = await run(suite, out, backend=KhmerFails(name="openrouter"))
    groups = pairs_csv(out / "open")
    khmer = [g for g in groups if g["pair"] == "en>km"]
    assert {g["status"] for g in khmer} == {"incomplete"}
    assert {(g["score"], g["chrf"]) for g in khmer} == {("0.00", "")}  # counted 0, not measured
    assert all("no khmer" in g["error"] for g in khmer)
    for row, system in zip(rows, ("pipeline", "baseline"), strict=True):
        done = [float(g["chrf"]) for g in groups if g["system"] == system and g["chrf"]]
        assert len(done) == 2
        assert float(row["score"]) == pytest.approx(sum(done) / 3, abs=0.01)
        assert "Coverage: 2 of 3 groups complete (67%)" in row["notes"]
        assert "1 incomplete, 0 capped or not run" in row["notes"]
        assert "INCOMPLETE, each counted as chrF 0 in score: en>km." in row["notes"]
        assert not row["notes"].startswith(("capped:", "failed:"))
    assert "MetricX not measured" in rows[0]["notes"]
    write_ledger(suite, out)
    assert "| 2 of 3, **incomplete**: en>km |" in (out / "results.md").read_text("utf-8")


@pytest.mark.parametrize(
    ("status", "output", "errors", "expected"),
    [
        ("complete", "hola", [], "complete"),
        ("complete", " ", [], "incomplete"),  # a sentence with no translation, and no error
        ("failed", "", [], "incomplete"),
        ("complete", "hola", ["openrouter: HTTP 402: limit"], "capped"),
        ("complete", "hola", [KEY_LIMIT], "capped"),
        ("complete", "hola", ["judge: HTTP 500"], "complete"),
    ],
)
def test_the_status_of_a_group(status, output, errors, expected):
    unit = UnitResult(first=0, last=0, source="hi", reference="hola", output=output, chrf=0.0)
    result = SystemPairResult(
        system="pipeline", pair="en>es", status=status, units=[unit], errors=errors
    )
    assert group_status(result) == expected


async def test_a_run_in_which_no_group_finished_has_no_score(suite, tmp_path):
    class AllFail(FakeBackend):
        async def chat(self, request):
            raise PermanentBackendError("openrouter: HTTP 500: down")

    out = tmp_path / "out"
    rows = await run(suite, out, backend=AllFail(name="openrouter"))
    for row in rows:
        assert row["notes"].startswith("failed: none of the 3 groups finished")
        assert (row["score"], row["cost_per_unit"], row["unit"]) == ("", "", "")
        assert row["score_max"] == "100" and float(row["cost_usd"]) == 0
        assert "counted as chrF 0" not in row["notes"]
    assert check_rows(rows) == []
    write_ledger(suite, out)
    text = (out / "results.md").read_text("utf-8")
    assert text.count("No run to rank.") == 2
    assert "| lab/open-model | pipeline | failed | 0 of 3, **incomplete**: " in text


@pytest.mark.parametrize(
    ("error", "capped"),
    [
        (NO_CREDIT, True),
        (KEY_LIMIT, True),
        ("openrouter: HTTP 403: Key limit exceeded (total limit).", True),
        ('openrouter: HTTP 403: {"limit_source":"openrouter_workspace_budget"}', True),
        ("openrouter: HTTP 403: the input was flagged by moderation", False),
        ("openrouter: HTTP 429: rate limit exceeded", False),
        ("openrouter: HTTP 500: down", False),
    ],
)
def test_what_says_the_spending_cap_is_reached(error, capped):
    assert bakeoff.says_capped(error) is capped


@pytest.mark.parametrize("answer", [NO_CREDIT, KEY_LIMIT])
async def test_the_spending_cap_stops_the_run_and_leaves_it_out_of_the_ranking(
    suite, tmp_path, answer
):
    out = tmp_path / "out"
    backend = CapAfter(5, answer)
    rows = await run(suite, out, backend=backend)
    calls = backend.calls
    groups = pairs_csv(out / "open")
    statuses = [g["status"] for g in groups]
    assert statuses[0] == "capped"
    assert set(statuses[1:]) == {"not attempted"}
    assert {(g["score"], g["chrf"]) for g in groups} == {("", "")}  # not a zero
    assert calls == 6  # five answers, then the refusal; nothing was sent after it
    for row in rows:
        assert row["notes"].startswith(
            "capped: the spending cap stopped the run with 3 of 3 groups"
        )
        assert row["score"] == "" and row["cost_usd"] != ""
        assert row["cost_per_unit"] == "" and row["unit"] == ""
        assert check_rows([row]) == []
    flags = json.loads((out / "open" / "flags.json").read_text("utf-8"))
    assert flags["pairs"] == {"en>es": "not attempted"} and flags["overall"] is None
    assert "Flag test not measured" in rows[0]["notes"]


async def test_a_run_capped_after_some_groups_finished_is_still_not_ranked(suite, tmp_path):
    """Its finished groups keep their numbers in pairs.csv; their mean is not a score."""
    counted = CapAfter(10**9)
    await run(suite, tmp_path / "whole", backend=counted)
    out = tmp_path / "out"
    for calls in range(6, counted.calls):  # the first cap that lets both systems finish a group
        shutil.rmtree(out, ignore_errors=True)
        rows = await run(suite, out, backend=CapAfter(calls))
        done = [g for g in pairs_csv(out / "open") if g["status"] == "complete"]
        if {g["system"] for g in done} == {"pipeline", "baseline"}:
            break
    assert all(float(g["score"]) > 0 for g in done) and len(done) < 6
    for row in rows:
        assert row["score"] == "" and row["notes"].startswith("capped: ")
        assert row["cost_per_unit"] == "" and "Coverage: 1 of 3 groups" in row["notes"]
    write_ledger(suite, out)
    text = (out / "results.md").read_text("utf-8")
    ranked, _, unranked = text.partition("## Not ranked")
    assert "lab/open-model" not in ranked
    assert "| lab/open-model | pipeline | capped | 1 of 3 | 2 |" in unranked
    assert "| lab/open-model | baseline | capped | 1 of 3 | 2 |" in unranked


async def test_a_run_the_cap_stopped_anywhere_can_be_finished_later(suite, tmp_path):
    """Wherever the cap falls, what it cut short is done again and no flag pair it reached counts
    as measured: a stage that carries on without its model leaves a file that looks finished."""
    counted = CapAfter(10**9)
    whole = await run(suite, tmp_path / "whole", backend=counted)
    for calls in range(1, counted.calls):
        out = tmp_path / str(calls)
        await run(suite, out, backend=CapAfter(calls))
        flags = json.loads((out / "open" / "flags.json").read_text("utf-8"))
        assert flags["pairs"]["en>es"] in {"capped", "not attempted"} and not flags["overall"]
        rows = await run(suite, out)
        assert {g["status"] for g in pairs_csv(out / "open")} == {"complete"}, calls
        assert [r["score"] for r in rows] == [r["score"] for r in whole]
        assert "Flag test (1 of 1 pairs" in rows[0]["notes"]


async def test_groups_finished_earlier_count_when_a_later_run_is_capped(suite, tmp_path):
    out = tmp_path / "out"
    await run(suite, out, backend=KhmerFails(name="openrouter"))
    rows = await run(suite, out, backend=CapAfter(0))  # it only tries Khmer again
    statuses = {(g["system"], g["pair"], g["part"]): g["status"] for g in pairs_csv(out / "open")}
    assert statuses.pop(("pipeline", "en>km", "sentences")) == "capped"
    assert statuses.pop(("baseline", "en>km", "sentences")) == "not attempted"
    assert set(statuses.values()) == {"complete"}
    assert all("2 of 3 groups complete" in r["notes"] and r["score"] == "" for r in rows)
    assert "Flag test (1 of 1 pairs" in rows[0]["notes"]


async def test_a_forced_run_that_is_capped_keeps_what_it_did_not_reach(suite, tmp_path):
    out = tmp_path / "out"
    whole = await run(suite, out)
    await run(suite, out, backend=CapAfter(0), force=True)
    statuses = [g["status"] for g in pairs_csv(out / "open")]
    assert statuses == ["capped"] + ["not attempted"] * 5
    backend = CapAfter(10**9)
    rows = await run(suite, out, backend=backend)
    assert [r["score"] for r in rows] == [r["score"] for r in whole]
    assert 0 < backend.calls < 20  # the one group the cap cut short, not the whole suite


def _summary_of(model: str, system: str, score: float | None, **changes) -> dict:
    return {
        "model": model,
        "system": system,
        "state": "scored" if score is not None else "capped",
        "score": score,
        "metricx": None,
        "groups": 22,
        "complete": 22,
        "incomplete": [],
        "not_run": 0,
        "loops": 0,
        "truncated": 0,
        "flag_precision": 0.5 if system == "pipeline" else None,
        "cost_usd": 0.1,
        "cost_per_unit": 0.01,
        **changes,
    }


def test_each_system_is_ranked_alone_and_capped_runs_are_not(suite):
    text = results_md(
        suite,
        [
            _summary_of("a/low", "pipeline", 40.0),
            _summary_of("a/low", "baseline", 60.0),
            _summary_of("b/high", "pipeline", 50.0),
            _summary_of("b/high", "baseline", 45.0),
            _summary_of("c/tied", "pipeline", 50.0),
            _summary_of("d/capped", "pipeline", None, complete=20, not_run=2),
        ],
    )
    pipeline, _, rest = text.partition("## One-pass baseline (role `translation-baseline`)")
    baseline, _, unranked = rest.partition("## Not ranked")

    def ranks(part: str) -> list[tuple[str, str]]:
        cells = [line.split(" | ") for line in part.splitlines() if line.startswith("| ")]
        return [(c[0].strip("| "), c[1]) for c in cells if c[0].strip("| ").isdigit()]

    assert "## Pipeline (role `translation`)" in pipeline
    assert ranks(pipeline) == [("1", "b/high"), ("1", "c/tied"), ("3", "a/low")]
    assert ranks(baseline) == [("1", "a/low"), ("2", "b/high")]
    assert "| d/capped | pipeline | capped | 20 of 22 | 2 | 0.1000 |" in unranked
    for table in (pipeline, baseline, unranked):  # every row has its header's cells
        widths = {line.count("|") for line in table.splitlines() if line.startswith("|")}
        assert len(widths) == 1


async def test_a_flag_pair_that_fails_is_reported_and_the_rows_still_written(
    suite, tmp_path, monkeypatch
):
    async def broken(*args, **kwargs):
        raise RuntimeError("judge exploded")

    monkeypatch.setattr(bakeoff, "run_flag_test", broken)
    rows = await run(suite, tmp_path / "out")
    flags = json.loads((tmp_path / "out" / "open" / "flags.json").read_text("utf-8"))
    assert flags["pairs"] == {"en>es": "failed"}
    assert "Flag test not measured: no pair of the flag test finished" in rows[0]["notes"]


async def test_flag_passages_whose_judge_failed_are_counted_in_the_notes(suite, tmp_path):
    class NoJudge(FakeBackend):
        async def chat(self, request):
            if request.schema_name == "JudgeOutput":
                raise PermanentBackendError("openrouter: HTTP 500: no judge today")
            return await super().chat(request)

    rows = await run(suite, tmp_path / "out", backend=NoJudge(name="openrouter"))
    flags = json.loads((tmp_path / "out" / "open" / "flags.json").read_text("utf-8"))
    lost = flags["overall"]["scoring_errors"]
    assert lost > 0
    assert f"{lost} of its passages lost a check to a failed call." in rows[0]["notes"]


async def test_a_flag_test_config_error_stops_the_run(suite, tmp_path, monkeypatch):
    async def refused(*args, **kwargs):
        raise ConfigError("bad config")

    monkeypatch.setattr(bakeoff, "run_flag_test", refused)
    with pytest.raises(ConfigError, match="bad config"):
        await run(suite, tmp_path / "out")


async def test_a_model_without_a_price_has_no_cost(tmp_path):
    cand = {**OPEN, "price": {}}
    suite = load_suite(make_suite(tmp_path / "suite", candidates=(cand,)))
    rows = await run(suite, tmp_path / "out")
    assert rows[0]["cost_usd"] == "" and rows[0]["unit"] == ""
    assert "Cost not measured" in rows[0]["notes"]
    assert "Its spend is not in cost_usd" in rows[0]["notes"]
    with pytest.raises(ConfigError, match="no listed price"):
        estimate_lines(suite, suite.candidates)


async def test_a_closed_model_with_unconfirmed_claims_says_so(tmp_path):
    cand = {**CLOSED, "open_weight": "", "self_hostable": "", "sources": [], "note": "Hi."}
    suite = load_suite(make_suite(tmp_path / "suite", candidates=(cand,)))
    rows = await run(suite, tmp_path / "out")
    assert rows[0]["reasoning_effort"] == "none (no reasoning control)"
    assert "A blank weights claim is not confirmed" in rows[0]["notes"]
    assert rows[0]["notes"].endswith("Hi.")


async def test_a_folder_holds_one_suite_and_one_set_of_settings(suite, tmp_path):
    out = tmp_path / "out"
    await run(suite, out)
    changed = suite.candidates[0].model_copy(update={"providers": ["parasail"]})
    with pytest.raises(ConfigError, match="another suite, version or settings"):
        await run(suite, out, changed)


# --- the ledger of a results folder


def test_one_model_at_a_time_joins_the_rows_of_the_same_suite_version(suite, tmp_path, monkeypatch):
    monkeypatch.setenv("BAKEOFF_TEST_KEY", "not-a-real-key")
    priced = {**CLOSED, "price": {**OPEN["price"], "provider": "other"}}
    suite = load_suite(make_suite(tmp_path / "priced", candidates=(OPEN, priced)))
    out = tmp_path / "out"
    for model in ("open", "other/closed-model"):
        args = _args(suite.path, out, model=[model])
        assert bakeoff_command(args, make_backends=stub(), today=TODAY, log=lambda m: None) == 0
    header, rows = read_csv(out / "model-results.csv")
    assert header == list(COLUMNS)
    assert [(r["model"], r["role"]) for r in rows] == [
        ("other/closed-model", "translation"),
        ("other/closed-model", "translation-baseline"),
        ("lab/open-model", "translation"),
        ("lab/open-model", "translation-baseline"),
    ]
    text = (out / "results.md").read_text("utf-8")
    assert text.count("| lab/open-model | ") == 2 and "## Not ranked" not in text
    assert "Dry run" not in text
    assert json.loads((out / "manifest.json").read_text("utf-8"))["suite_version"] == 1


async def test_rows_of_another_version_are_left_out_and_a_changed_suite_is_refused(suite, tmp_path):
    out = tmp_path / "out"
    await run(suite, out)
    old = out / "older"
    old.mkdir()
    result = json.loads((out / "open" / "result.json").read_text("utf-8"))
    (old / "result.json").write_text(json.dumps({**result, "suite_version": 0}), "utf-8")
    logs: list[str] = []
    rows = write_ledger(suite, out, logs.append)
    assert len(rows) == 2
    assert logs == [
        "ledger: left out older: suite coglossa-translation version 0, not "
        "coglossa-translation version 1"
    ]
    (old / "result.json").write_text(json.dumps({**result, "suite_digest": "x"}), "utf-8")
    with pytest.raises(ConfigError, match="other data or settings"):
        write_ledger(suite, out, logs.append)


def test_a_dry_runs_rows_and_real_ones_never_mix(suite, tmp_path):
    out = tmp_path / "out"
    args = _args(suite.path, out, model=["open"])
    assert bakeoff_command(args, make_backends=stub(), today=TODAY, log=lambda m: None) == 0
    logs: list[str] = []
    dry = _args(suite.path, out, dry_run=True)
    assert bakeoff_command(dry, today=TODAY, log=logs.append) == 0
    _, rows = read_csv(out / "model-results.csv")
    assert {r["model"] for r in rows} == {"stub/fake"}
    assert "ledger: left out open: not a dry run's results" in logs
    logs.clear()
    assert bakeoff_command(args, make_backends=stub(), today=TODAY, log=logs.append) == 0
    _, rows = read_csv(out / "model-results.csv")
    assert {r["model"] for r in rows} == {"lab/open-model"}
    assert "ledger: left out stub: not a real run's results" in logs


def test_an_invalid_row_is_never_written(suite, tmp_path):
    folder = tmp_path / "out" / "bad"
    folder.mkdir(parents=True)
    result = {
        "suite": suite.name,
        "suite_version": suite.version,
        "suite_digest": suite.digest,
        "candidate": {"model": "m"},
        "model": "m",
        "rows": [dict.fromkeys(COLUMNS, "")],
        "summary": [],
    }
    (folder / "result.json").write_text(json.dumps(result), "utf-8")
    with pytest.raises(ConfigError, match="not valid"):
        write_ledger(suite, tmp_path / "out")
    assert not (tmp_path / "out" / "model-results.csv").exists()


# --- the command


def _args(suite_path, out, **changes) -> argparse.Namespace:
    values = {
        "suite": suite_path,
        "out": out,
        "model": None,
        "estimate": False,
        "dry_run": False,
        "scorer_url": None,
        "force": False,
        "harness_commit": "abcdef1",
    }
    return argparse.Namespace(**{**values, **changes})


def test_the_estimate_prices_every_model_and_calls_nothing(capsys):
    suite_path = BAKEOFF / "suite.yaml"
    assert main(["bench", "bakeoff", str(suite_path), "--estimate"]) == 0
    out = capsys.readouterr().out.splitlines()
    assert out[0].startswith("google/gemma-4-26b-a4b-it: about $")
    assert out[1].startswith("qwen/qwen3.6-35b-a3b: about $")
    assert out[2].startswith("total: about $")
    assert "October's tokens per source word" in out[3] and "flag test" in out[3]
    # a few dollars at most for one model at a mid-tier price ($1 in, $4 out per million)
    suite = load_suite(suite_path)
    dear = suite.candidates[0].model_copy(
        update={
            "price": suite.candidates[0].price.model_copy(
                update={"input_usd_per_mtok": 1.0, "output_usd_per_mtok": 4.0}
            )
        }
    )
    cost = float(estimate_lines(suite, [dear])[0].split("$")[1].split(" ")[0])
    assert 0.5 < cost < 5


def test_the_command_refuses_without_an_out_folder_or_the_key(tmp_path, capsys, monkeypatch):
    suite_path = make_suite(tmp_path / "suite", candidates=(OPEN,))
    monkeypatch.delenv("BAKEOFF_TEST_KEY", raising=False)
    assert main(["bench", "bakeoff", str(suite_path)]) == 1
    assert "--out is needed" in capsys.readouterr().err
    assert main(["bench", "bakeoff", str(suite_path), "--out", str(tmp_path / "o")]) == 1
    assert "BAKEOFF_TEST_KEY is not set" in capsys.readouterr().err
    assert main(["bench", "bakeoff", str(suite_path), "--estimate", "--model", "nope"]) == 1
    assert "model 'nope' is not in" in capsys.readouterr().err


def test_a_model_with_no_price_is_refused_before_any_call(suite, tmp_path):
    def never(cfg):
        raise AssertionError("no backend is built")

    args = _args(suite.path, tmp_path / "out", model=["closed"])
    with pytest.raises(ConfigError, match="other/closed-model has no listed price"):
        bakeoff_command(args, make_backends=never, today=TODAY, log=lambda m: None)
    assert not (tmp_path / "out").exists()


def test_candidates_are_picked_by_model_or_key(suite):
    assert pick_candidates(suite, None) == suite.candidates
    assert pick_candidates(suite, ["closed", "lab/open-model", "open"]) == [
        suite.candidates[1],
        suite.candidates[0],
    ]


def test_the_harness_commit(tmp_path):
    assert harness_commit("abcdef1", tmp_path) == HARNESS
    assert harness_commit("me/repo@0123456789", tmp_path) == "me/repo@0123456789"
    with pytest.raises(ConfigError, match="must be <owner>/<repo>@<sha>"):
        harness_commit("main", tmp_path)
    head = harness_commit(None, BAKEOFF)
    assert head.startswith("Bonham-Technologies/coglossa@") and len(head.split("@")[1]) == 7
    with pytest.raises(ConfigError, match="pass --harness-commit"):
        harness_commit(None, tmp_path / "not-a-folder")


def test_a_dry_run_of_the_committed_suite_needs_no_network_and_spends_nothing(
    tmp_path, capsys, monkeypatch
):
    """AC6: the whole suite end to end through the command, with a stub model."""

    def no_network(*args, **kwargs):
        raise AssertionError("the dry run made an HTTP call")

    monkeypatch.setattr(httpx.Client, "send", no_network)
    monkeypatch.setattr(httpx.AsyncClient, "send", no_network)
    monkeypatch.delenv("OPENROUTER_BAKEOFF_KEY", raising=False)
    out = tmp_path / "out"
    argv = ["bench", "bakeoff", str(BAKEOFF / "suite.yaml"), "--out", str(out), "--dry-run"]
    assert main([*argv, "--harness-commit", "abcdef1"]) == 0
    assert f"wrote 2 ledger rows to {out / 'model-results.csv'}" in capsys.readouterr().out
    header, rows = read_csv(out / "model-results.csv")
    assert header == list(COLUMNS) and check_rows(rows) == []
    assert [r["role"] for r in rows] == ["translation", "translation-baseline"]
    for row in rows:
        assert row["model"] == "stub/fake" and row["runs"] == "1"
        assert row["notes"].startswith("Dry run with a stub model: not a result.")
        assert row["cost_usd"] == "0.0000"
        assert row["suite"] == "coglossa-translation" and row["suite_version"] == "1"
    assert validate(json.loads((out / "manifest.json").read_text("utf-8")), SCHEMA) == []
    assert "**Dry run with a stub model: not a result.**" in (out / "results.md").read_text("utf-8")
    groups = pairs_csv(out / "stub")
    assert len(groups) == 44  # 10 sentence pairs and 2 documents into 6 languages, 2 systems
    assert {g["status"] for g in groups} == {"complete"}
    assert sum(g["part"] == "documents" for g in groups) == 24
    flags = json.loads((out / "stub" / "flags.json").read_text("utf-8"))
    assert len(flags["pairs"]) == 6 and flags["overall"]["precision"] is not None
    assert "Flag test (6 of 6 pairs" in rows[0]["notes"]


# --- loading a suite


def test_a_missing_or_broken_suite_is_refused(tmp_path):
    with pytest.raises(ConfigError, match="suite file not found"):
        load_suite(tmp_path / "nope.yaml")
    bad = tmp_path / "bad.yaml"
    bad.write_text("a: [", encoding="utf-8")
    with pytest.raises(ConfigError, match="invalid YAML"):
        load_suite(bad)
    bad.write_text("manifest: x\n", encoding="utf-8")
    with pytest.raises(ConfigError, match="bad.yaml: "):
        load_suite(bad)


@pytest.mark.parametrize(
    ("changes", "error"),
    [
        ({"flags": {"pairs": ["en>ja"], "sentences": 2}}, "is not one of the sentence pairs"),
        ({"flags": {"pairs": ["en>es"], "sentences": 9}}, "more sentences than"),
        (
            {"sentences": {"dir": "v1/sentences", "sentences": 3, "pairs": ["en>es", "en>es"]}},
            "listed twice",
        ),
        (
            {"sentences": {"dir": "v1/sentences", "sentences": 4, "pairs": ["en>es"]}},
            "must have the same lines",
        ),
        ({"manifest": "nope.json"}, "cannot read the manifest"),
        ({"sums": "nope"}, "cannot read"),
    ],
)
def test_a_suite_with_bad_settings_is_refused(tmp_path, changes, error):
    with pytest.raises(ConfigError, match=error):
        load_suite(make_suite(tmp_path / "suite", **changes))


def test_changed_or_unlisted_data_is_refused(tmp_path):
    path = make_suite(tmp_path / "suite")
    data = tmp_path / "suite" / "v1"
    (data / "sentences" / "es.txt").write_text("changed\n", encoding="utf-8")
    with pytest.raises(ConfigError, match="the suite's data changed"):
        load_suite(path)
    _sums(data)
    (data / "extra.txt").write_text("x", encoding="utf-8")
    with pytest.raises(ConfigError, match="extra.txt is not listed"):
        load_suite(path)


def test_a_manifest_without_the_shared_fields_is_refused(tmp_path):
    path = make_suite(tmp_path / "suite")
    manifest = tmp_path / "suite" / "manifest.json"
    data = json.loads(manifest.read_text("utf-8"))
    del data["settings"]["reasoning_effort"]
    manifest.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(ConfigError, match="has no 'reasoning_effort'"):
        load_suite(path)


@pytest.mark.parametrize(
    ("candidates", "error"),
    [
        (
            (
                {
                    **OPEN,
                    "providers": ["somewhere"],
                    "price": {**OPEN["price"], "provider": "somewhere"},
                },
            ),
            "a host the suite does not allow",
        ),
        (({**CLOSED, "providers": ["a", "b"]},), "pinned to its own lab alone"),
        (({**OPEN, "providers": ["deepinfra", "parasail"]},), "pinned to one host"),
        ((OPEN, {**OPEN, "key": "again"}), "listed twice"),
        (({**CLOSED, "self_hostable": "yes"},), "self-hostable without open weights"),
        (({**CLOSED, "weights": {"licence": "MIT"}},), "closed-weight model has no weights"),
        (({**OPEN, "key": "a b"},), "must use only letters"),
        (({**OPEN, "price": {**OPEN["price"], "provider": "x"}},), "host it is not pinned to"),
        (({**OPEN, "open_weight": True},), "open_weight"),
    ],
)
def test_bad_candidates_are_refused(tmp_path, candidates, error):
    with pytest.raises(ConfigError, match=error):
        load_suite(make_suite(tmp_path / "suite", candidates=candidates))
