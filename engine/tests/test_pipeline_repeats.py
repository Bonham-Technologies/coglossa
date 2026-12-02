"""CGL-113 in the pipeline: a file's repeated originals translated two ways are flagged after
the sweep, and also when the sweep is off (the short profile)."""

import json
from datetime import UTC, datetime

import pytest

from coglossa.pipeline import RunOptions, run_document
from coglossa.schema import FlagCode, Guide, PipelineProfile

TEXT = "Attention !\n\nLe chat dort.\n\nAttention !"


def _reconcile(*texts: str) -> str:
    spans = [
        {
            "start": f"s{n}",
            "end": f"s{n}",
            "text": text,
            "agreement": "agree",
            "chosen_from": "literal",
            "rationale": "",
            "issues": [],
            "cultural_or_wordplay": False,
            "proposed_terms": [],
        }
        for n, text in enumerate(texts, start=1)
    ]
    return json.dumps({"spans": spans})


async def _no_sleep(_):
    return None


@pytest.mark.parametrize("profile", [PipelineProfile.SHORT, PipelineProfile.STANDARD])
async def test_a_repeated_original_translated_two_ways_is_flagged(
    tmp_path, make_config, fake_backend, profile
):
    fake_backend.script("reconcile", _reconcile("Warning!", "The cat sleeps.", "Caution!"))
    path = tmp_path / "doc.txt"
    path.write_text(TEXT, encoding="utf-8")
    lines: list[str] = []
    report = await run_document(
        path,
        make_config(),
        {"fake": fake_backend},
        RunOptions(
            target_lang="en",
            source_lang="fr",
            guide=Guide(summary="", style_guide=""),
            guide_approved=True,
            pipeline_profile=profile,
        ),
        sleep=_no_sleep,
        now=lambda: datetime(2026, 12, 1, tzinfo=UTC),
        progress=lines.append,
    )
    assert ("sweep: off for the short profile" in lines) is (profile is PipelineProfile.SHORT)
    repeats = [[f for f in s.flags if f.code is FlagCode.INCONSISTENT_REPEAT] for s in report.spans]
    assert [len(f) for f in repeats] == [1, 0, 1]
    assert repeats[0][0].evidence["others"][0]["places"] == [{"number": 3, "span_id": "p3"}]
    assert "“Caution!” (passage 3)" in repeats[0][0].explanation
    assert "“Warning!” (passage 1)" in repeats[2][0].explanation
