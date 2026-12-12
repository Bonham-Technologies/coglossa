"""CGL-196: a run takes the seats of the route its pair matches, and its report names the models
that made its calls."""

import json
from datetime import UTC, datetime

from coglossa.config import CoglossaConfig
from coglossa.pipeline import RunOptions, run_document
from coglossa.schema import Report
from coglossa.testing.pictures import RED, solid
from tests.conftest import BASE_CONFIG

MODELS = {
    **BASE_CONFIG["models"],
    "gemma": {"backend": "fake", "context_window": 32768},
    "judge-m": {"backend": "fake", "context_window": 32768},
    "guide-m": {"backend": "fake", "context_window": 32768},
    "vision": {"backend": "fake", "context_window": 8192},
    "vision-2": {"backend": "fake", "context_window": 8192},
}
GEMMA_SEAT = {"model": "gemma", "output": "plain", "prompt": "translategemma"}
FIXED = datetime(2026, 12, 12, tzinfo=UTC)


async def _no_sleep(_):
    return None


def _cfg(routes, **roles) -> CoglossaConfig:
    return CoglossaConfig.model_validate(
        {
            **BASE_CONFIG,
            "models": MODELS,
            "roles": {**BASE_CONFIG["roles"], **roles},
            "routes": routes,
        }
    )


async def _run(path, cfg, fake_backend, **opts) -> Report:
    report = await run_document(
        path, cfg, {"fake": fake_backend}, RunOptions(**opts), sleep=_no_sleep, now=lambda: FIXED
    )
    assert isinstance(report, Report)
    return report


def _profile_answer(source_lang: str) -> str:
    return json.dumps(
        {
            "source_lang": source_lang,
            "mixed_language": False,
            "genre": "other",
            "tone_register": "neutral",
        }
    )


def _models_by_role(report: Report) -> dict[str, set[str]]:
    used: dict[str, set[str]] = {}
    for call in report.llm_calls:
        used.setdefault(call.role, set()).add(call.model)
    return used


async def test_a_run_into_a_routed_language_uses_and_names_the_routes_models(
    tmp_path, fake_backend
):
    path = tmp_path / "a.txt"
    path.write_text("Il pleut. Le chat dort.", encoding="utf-8")
    cfg = _cfg(
        [{"name": "african", "target": ["am", "ha"], "roles": {"literal_translator": GEMMA_SEAT}}]
    )
    report = await _run(path, cfg, fake_backend, source_lang="fr", target_lang="ha")
    assert report.config.roles["translator:literal"] == "gemma"
    assert report.config.roles["translator:contextual"] == "model-b"
    assert report.config.route == "african"
    assert report.config.profile_route is None
    assert _models_by_role(report)["translator:literal"] == {"gemma"}
    assert "translategemma" in report.config.prompt_versions
    dumped = json.loads(report.model_dump_json())["config"]
    assert dumped["route"] == "african" and "profile_route" not in dumped

    other = await _run(path, cfg, fake_backend, source_lang="fr", target_lang="de")
    assert other.config.roles["translator:literal"] == "model-a"
    assert "route" not in json.loads(other.model_dump_json())["config"]
    assert other.config.hash == report.config.hash  # one config, one hash


async def test_a_report_without_routes_is_what_it_was(tmp_path, fake_backend, make_config):
    path = tmp_path / "a.txt"
    path.write_text("Il pleut.", encoding="utf-8")
    report = await _run(path, make_config(), fake_backend, source_lang="fr", target_lang="en")
    config = json.loads(report.model_dump_json())["config"]
    assert set(config) == {"hash", "roles", "prompt_versions", "scorer"}
    assert config["roles"] == {
        "translator:literal": "model-a",
        "translator:contextual": "model-b",
        "reviewer": "model-a",
        "profiler_guide": "model-b",
    }


async def test_a_detected_source_routes_the_guide_on_and_the_profile_keeps_its_model(
    tmp_path, fake_backend
):
    path = tmp_path / "a.txt"
    path.write_text("Chove. O gato dorme.", encoding="utf-8")
    fake_backend.script("profile", _profile_answer("PT_br"))  # free model output: any spelling
    cfg = _cfg(
        [
            {
                "name": "from-pt",
                "source": ["pt"],
                "roles": {"profiler_guide": {"model": "guide-m"}, "judge": {"model": "judge-m"}},
            }
        ],
        judge={"model": "model-b"},
    )
    report = await _run(path, cfg, fake_backend, target_lang="en")
    used = _models_by_role(report)
    assert used["profiler"] == {"model-b"}  # before the source was known
    assert used["guide"] == {"guide-m"}
    assert used["judge"] == {"judge-m"}
    assert report.config.roles["profiler_guide"] == "guide-m"
    assert report.config.roles["profiler"] == "model-b"
    assert report.config.roles["judge"] == "judge-m"
    assert report.config.route == "from-pt"
    assert report.config.profile_route == "none"  # roles served it until profiling


async def test_a_supplied_profile_names_no_separate_profiler(tmp_path, fake_backend):
    from coglossa.schema import DocumentProfile, PipelineProfile

    path = tmp_path / "a.txt"
    path.write_text("Chove.", encoding="utf-8")
    cfg = _cfg([{"source": ["pt"], "roles": {"profiler_guide": {"model": "guide-m"}}}])
    profile = DocumentProfile(
        source_lang="pt",
        target_lang="en",
        mixed_language=False,
        genre="other",
        tone_register="neutral",
        word_count=1,
        pipeline_profile=PipelineProfile.SHORT,
    )
    report = await _run(path, cfg, fake_backend, target_lang="en", profile=profile)
    assert report.config.roles["profiler_guide"] == "guide-m"
    assert "profiler" not in report.config.roles


async def test_the_picture_reader_the_report_names_is_the_one_that_read_the_file(
    tmp_path, fake_backend
):
    path = tmp_path / "page.png"
    path.write_bytes(solid(RED))
    cfg = _cfg(
        [{"name": "from-fr", "source": ["fr"], "roles": {"ocr": {"model": "vision-2"}}}],
        ocr={"model": "vision"},
    )
    # the source is found by profiling, after the picture was read with the roles' reader
    fake_backend.script("profile", _profile_answer("fr"))
    report = await _run(path, cfg, fake_backend, target_lang="en")
    assert _models_by_role(report)["ocr"] == {"vision"}
    assert report.config.roles["ocr"] == "vision"
    given = await _run(path, cfg, fake_backend, source_lang="fr", target_lang="en")
    assert _models_by_role(given)["ocr"] == {"vision-2"}
    assert given.config.roles["ocr"] == "vision-2"
    text = tmp_path / "a.txt"
    text.write_text("Il pleut.", encoding="utf-8")
    fake_backend.script("profile", _profile_answer("fr"))
    plain = await _run(text, cfg, fake_backend, target_lang="en")
    # nothing was read from pictures: named as the pair's seats have it, as without routes
    assert plain.config.roles["ocr"] == "vision-2"
