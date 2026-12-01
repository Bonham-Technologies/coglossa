"""CGL-113 through the worker: a file's repeated originals translated two ways are flagged when
it finishes, with the sweep off (the short profile, the default for short files), and a file
that finishes later is compared with the set's finished files."""

import json

from coglossa import service
from coglossa.schema import FlagCode, RunState
from tests.worker.conftest import drain, submit


def _reconcile(*texts: str) -> str:
    return json.dumps(
        {
            "spans": [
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
        }
    )


def _repeats(report):
    return [[f for f in s.flags if f.code is FlagCode.INCONSISTENT_REPEAT] for s in report.spans]


async def test_repeats_are_flagged_when_a_file_finishes_and_across_the_set(
    services, db, fake_backend, tmp_path
):
    fake_backend.script("reconcile", _reconcile("Warning!", "The cat sleeps.", "Warning"))
    first = await submit(services, tmp_path, text="Attention !\n\nLe chat dort.\n\nAttention !")
    await drain(services)
    report = await service.build_report(db, first)
    assert report.status.value == RunState.COMPLETE.value
    assert report.profile.pipeline_profile.value == "short"  # the sweep is off
    assert _repeats(report) == [[], [], []]  # only the final punctuation differs

    # a second file translates the warning differently: both files' passages are flagged
    fake_backend.script("reconcile", _reconcile("Caution!"))
    second = await submit(services, tmp_path, text="Attention !", name="other.txt")
    await drain(services)
    [[mine]] = _repeats(await service.build_report(db, second))
    assert mine.explanation == (
        "The same original is translated differently elsewhere: "
        "“Warning!” (passage 1 of story.txt, passage 3 of story.txt)."
    )
    flagged = _repeats(await service.build_report(db, first))
    assert [len(f) for f in flagged] == [1, 0, 1]
    assert "“Caution!” (passage 1 of other.txt)" in flagged[0][0].explanation
