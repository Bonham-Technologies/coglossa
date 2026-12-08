"""CGL-159: the refine step through `run_document`. With refine on, a corrected passage is the
report's text, a refine revision and an earlier version to pick; with refine off, a run is
exactly what it was before refine existed."""

import json
from datetime import UTC, datetime

from coglossa.pipeline import RunOptions, run_document
from coglossa.schema import GlossaryEntry, Guide, RevisionSource, RunStatus
from coglossa.stages.refine import REFINE_ALTERNATIVE
from coglossa.testing.fake_backend import FakeBackend
from coglossa.testing.fake_scorer import FakeScorer
from coglossa.testing.synthetic import MISTRANSLATED
from tests.conftest import BASE_CONFIG

TEXT = f"Il pleut {MISTRANSLATED}. Le chat dort.\n\nDemain, le soleil."
MODELS = {
    **BASE_CONFIG["models"],
    "model-c": {"backend": "fake", "context_window": 32768},
    "model-d": {"backend": "fake", "context_window": 32768},
}
ROLES = {**BASE_CONFIG["roles"], "judge": {"model": "model-d"}, "roundtrip": {"model": "model-c"}}
# the prompts a run used before refine existed, in report order
PROMPTS_BEFORE = [
    "profile",
    "guide",
    "guide_merge",
    "reconcile",
    "sweep",
    "literal",
    "contextual",
    "judge",
    "back_translate",
]


async def _no_sleep(_):
    return None


async def _run(tmp_path, cfg, backend=None, guide=None):
    path = tmp_path / "story.txt"
    path.write_text(TEXT, encoding="utf-8")
    lines: list[str] = []
    report = await run_document(
        path,
        cfg,
        {"fake": backend or FakeBackend()},
        RunOptions(
            target_lang="en", source_lang="fr", guide=guide, guide_approved=guide is not None
        ),
        sleep=_no_sleep,
        now=lambda: datetime(2026, 12, 1, tzinfo=UTC),
        scorer=FakeScorer(),
        progress=lines.append,
    )
    return report, lines


def _stable(report) -> str:
    """The report as JSON, without what differs between two runs of one input (timings)."""
    data = report.model_dump(mode="json")
    for call in data["llm_calls"]:
        call["latency_ms"] = 0
    return json.dumps(data, sort_keys=True)


async def test_a_run_with_refine_on_reports_the_correction(tmp_path, make_config):
    cfg = make_config(models=MODELS, roles=ROLES, profiles={"refine": {"short": True}})
    report, _ = await _run(tmp_path, cfg)
    assert report.status is RunStatus.COMPLETE
    first = report.spans[0]
    assert first.text == "[en] Il pleut." and first.flags == [] and first.judge_errors == []
    (revision,) = report.revisions
    assert revision.span_id == first.id == "p1"
    assert revision.source is RevisionSource.REFINE
    assert revision.before == f"[en] Il pleut {MISTRANSLATED}."
    earlier = [c for c in report.candidates if c.translator == REFINE_ALTERNATIVE]
    assert [(c.start, c.text) for c in earlier] == [("s1", revision.before)]
    assert report.config.prompt_versions["refine"] == 2
    assert list(report.config.prompt_versions) == [*PROMPTS_BEFORE, "refine"]
    assert report.usage.by_role["refine"]["calls"] == 1
    assert [c.prompt_id for c in report.llm_calls].count("refine") == 1


async def test_refine_revisions_come_before_the_sweeps(tmp_path, make_config):
    cfg = make_config(
        models=MODELS,
        roles=ROLES,
        profiles={"refine": {"short": True}, "sweep": {"short": True}},
    )
    guide = Guide(
        summary="",
        style_guide="",
        glossary=[GlossaryEntry(term="chat", rendering="cat", locked=True)],
    )
    report, _ = await _run(tmp_path, cfg, guide=guide)
    assert [(r.source, r.span_id) for r in report.revisions] == [
        (RevisionSource.REFINE, "p1"),
        (RevisionSource.SWEEP, "p2"),
    ]


async def test_refine_off_runs_exactly_as_before(tmp_path, make_config):
    plain = make_config(models=MODELS, roles=ROLES)
    spelled_out = make_config(
        models=MODELS,
        roles=ROLES,
        profiles={"refine": {"short": False, "standard": False, "long-form": False}},
    )
    before, lines = await _run(tmp_path, plain)
    after, after_lines = await _run(tmp_path, spelled_out)
    assert _stable(after) == _stable(before) and after_lines == lines
    assert list(before.config.prompt_versions) == PROMPTS_BEFORE
    assert MISTRANSLATED in before.spans[0].text  # flagged, and left for a person
    assert before.revisions == [] and "refine" not in before.usage.by_role
    assert not any(c.translator == REFINE_ALTERNATIVE for c in before.candidates)
    assert "refine" not in _stable(before).replace(str(tmp_path), "")  # the test's own name


async def test_refine_on_for_another_profile_leaves_this_documents_passages(tmp_path, make_config):
    before, _ = await _run(tmp_path, make_config(models=MODELS, roles=ROLES))
    other = make_config(models=MODELS, roles=ROLES, profiles={"refine": {"standard": True}})
    after, _ = await _run(tmp_path, other)
    assert after.spans == before.spans and after.candidates == before.candidates
    assert after.revisions == [] and "refine" not in after.usage.by_role
    assert after.config.prompt_versions["refine"] == 2  # the config may refine: its prompt


async def test_the_report_names_the_refine_role_only_when_refine_is_on(tmp_path, make_config):
    """The report's roles say what ran: roles.refine alone, with refine off, adds no role, and
    refine on without roles.refine names the reviewer's model, which it then uses."""
    plain, _ = await _run(tmp_path, make_config(models=MODELS, roles=ROLES))
    unused = {**ROLES, "refine": {"model": "model-c"}}
    off, _ = await _run(tmp_path, make_config(models=MODELS, roles=unused))
    assert off.config.roles == plain.config.roles and "refine" not in off.config.roles
    on = make_config(models=MODELS, roles=ROLES, profiles={"refine": {"short": True}})
    report, _ = await _run(tmp_path, on)
    assert report.config.roles == {**plain.config.roles, "refine": ROLES["reviewer"]["model"]}
    assert {c.model for c in report.llm_calls if c.prompt_id == "refine"} == {
        ROLES["reviewer"]["model"]
    }
    named = make_config(models=MODELS, roles=unused, profiles={"refine": {"short": True}})
    report, _ = await _run(tmp_path, named)
    assert report.config.roles["refine"] == "model-c"
