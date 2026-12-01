"""CGL-91: translators that answer in plain text, one segment or a small group per call."""

import json

import pytest

from coglossa.config import ConfigError, ModelConfig
from coglossa.llm.registry import build_backends
from coglossa.llm.types import ContextOverflowError, PermanentBackendError
from coglossa.pipeline import RunOptions, run_document
from coglossa.schema import (
    Chunk,
    DocumentProfile,
    Genre,
    Guide,
    PipelineProfile,
    Report,
    RunStatus,
)
from coglossa.segment.chunking import compute_budget
from coglossa.stages.context import StageContext
from coglossa.stages.plain import check_plain_answer, group_room, plain_groups
from coglossa.stages.translate import build_chunk_inputs, translate_chunk
from coglossa.testing.fake_openai import FakeOpenAIServer
from tests.conftest import BASE_CONFIG, build_config, make_segments

PROFILE = DocumentProfile(
    source_lang="de",
    target_lang="zh-Hans",
    mixed_language=False,
    genre=Genre.OTHER,
    tone_register="neutral",
    word_count=4,
    pipeline_profile=PipelineProfile.SHORT,
)
GUIDE = Guide(summary="s", style_guide="g")
PLAIN = {"name": "mt", "prompt": "plain", "model": "model-b", "output": "plain"}


def _roles(**extra):
    return {**BASE_CONFIG["roles"], "extra_translators": [{**PLAIN, **extra}]}


def _ctx(runner):
    return StageContext(cfg=runner.cfg, runner=runner, target_lang="zh-Hans")


def _ci(*texts):
    segs = make_segments(*texts)
    return build_chunk_inputs([Chunk(id="c1", segment_ids=[s.id for s in segs])], segs)[0]


def _plain_requests(fake_backend):
    return [r for r in fake_backend.requests if len(r.messages) == 1]


@pytest.mark.parametrize(
    ("sources", "answer", "problem"),
    [
        (["Guten Tag."], "你好。", None),
        (["Guten Tag."], "  你好。\n", None),
        (["Zeile eins\nZeile zwei"], "一行两行", None),  # joining a segment's lines is fine
        (["A.", "B."], "甲。\n\n乙。", None),  # blank lines between the lines do not count
        (["Guten Tag."], "   ", "the answer is empty"),
        (["Guten Tag."], '{"text": "你好。"}', "answered in JSON"),
        (["Guten Tag."], '```json\n{"spans": []}\n```', "answered in JSON"),
        (["[1]"], "[1]", None),  # the source is JSON too
        (["Guten Tag."], "Translation:\n你好。", "2 lines for 1 sentence"),
        (["A.", "B."], "甲乙。", "1 line for 2 segments, one per line"),
        (["A.", "B."], "甲。\n乙。\n丙。", "3 lines for 2 segments"),
    ],
)
def test_check_plain_answer(sources, answer, problem):
    problems = check_plain_answer(sources, answer)
    if problem is None:
        assert problems == []
    else:
        assert len(problems) == 1 and problem in problems[0]


def test_groups_respect_size_room_and_line_breaks():
    segs = make_segments("One.", "Two.", "Three\nlines.", "Four.", "Five.", "Six.", "Seven.")
    groups = plain_groups(segs, size=3, room=100, bytes_per_token=2.5)
    assert [[s.text for s in g] for g in groups] == [
        ["One.", "Two."],
        ["Three\nlines."],
        ["Four.", "Five.", "Six."],
        ["Seven."],
    ]
    # "Four." to "Six." are 2 tokens each, "Seven." 3: a room of 4 tokens holds two of them
    assert [len(g) for g in plain_groups(segs[3:], size=9, room=4, bytes_per_token=2.5)] == [
        2,
        1,
        1,
    ]
    # a segment larger than the room still goes, alone
    assert [len(g) for g in plain_groups(segs[:2], size=9, room=0, bytes_per_token=2.5)] == [1, 1]


def test_group_room_fits_a_small_context_window():
    model = ModelConfig(backend="b", context_window=2048)
    # (2048 - 40 prompt - 128 reserve) / 2.5: the text, and an answer 1.5 times as long
    assert group_room(model, 40, None) == 752
    assert group_room(model, 40, 300) == 200  # an answer 1.5 times as long fits 300 tokens


async def test_a_plain_translator_gets_one_segment_per_call(make_config, make_runner, fake_backend):
    runner = make_runner(make_config(roles=_roles()))
    ci = _ci("Guten Tag.", "Wie geht es?")
    candidates, errors = await translate_chunk(_ctx(runner), PROFILE, GUIDE, ci)
    assert errors == []
    mt = [(c.start, c.end, c.text, c.notes) for c in candidates if c.translator == "mt"]
    assert mt == [
        ("s1", "s1", "[plain] Guten Tag.", ""),
        ("s2", "s2", "[plain] Wie geht es?", ""),
    ]
    plain = _plain_requests(fake_backend)
    assert [r.messages[0].role for r in plain] == ["user", "user"]
    assert plain[0].messages[0].content == (
        "Translate the following segment into Chinese, in Simplified Chinese characters, "
        "without additional explanation.\n\nGuten Tag."
    )
    assert all(r.structured_output.value == "none" for r in plain)
    records = [r for r in runner.log.records if r.role == "translator:mt"]
    assert [(r.prompt_id, r.prompt_version, r.ok) for r in records] == [("plain", 1, True)] * 2


async def test_a_group_is_split_back_by_lines(make_config, make_runner, fake_backend):
    runner = make_runner(make_config(roles=_roles(segments_per_call=5)))
    candidates, errors = await translate_chunk(
        _ctx(runner), PROFILE, GUIDE, _ci("Eins.", "Zwei.", "Drei.")
    )
    assert errors == []
    assert [c.text for c in candidates if c.translator == "mt"] == [
        "[plain] Eins.",
        "[plain] Zwei.",
        "[plain] Drei.",
    ]
    assert len(_plain_requests(fake_backend)) == 1


async def test_a_segment_with_any_line_break_goes_alone(make_config, make_runner, fake_backend):
    """A line separator other than "\n" (U+2028, a vertical tab) still splits a group's answer
    into lines: such a segment goes alone, so no line lands on its neighbour's segment."""
    runner = make_runner(make_config(roles=_roles(segments_per_call=5)))
    ci = _ci("Eins.", "Zwei\u2028Drei.", "Vier\vFünf.", "Sechs.")
    candidates, errors = await translate_chunk(_ctx(runner), PROFILE, GUIDE, ci)
    assert errors == []
    mt = [(c.start, c.text) for c in candidates if c.translator == "mt"]
    assert mt == [
        ("s1", "[plain] Eins."),
        ("s2", "[plain] Zwei\n[plain] Drei."),
        ("s3", "[plain] Vier\n[plain] Fünf."),
        ("s4", "[plain] Sechs."),
    ]
    assert len(_plain_requests(fake_backend)) == 4


def test_a_group_needs_exactly_one_line_per_segment():
    # even if a segment of the group spans two lines, the answer maps back one line each
    assert check_plain_answer(["A.", "B\u2028C."], "甲。\n乙。\n丙。") != []
    assert check_plain_answer(["A.", "B\u2028C."], "甲。\n乙丙。") == []


async def test_a_segment_without_text_gets_no_call(make_config, make_runner, fake_backend):
    runner = make_runner(make_config(roles=_roles(segments_per_call=5)))
    segs = make_segments("Eins.", "Zwei.")
    blank = segs[1].model_copy(update={"text": " \n "})
    ci = build_chunk_inputs([Chunk(id="c1", segment_ids=["s1", "s2"])], [segs[0], blank])[0]
    candidates, errors = await translate_chunk(_ctx(runner), PROFILE, GUIDE, ci)
    assert [e for e in errors if e.role == "translator:mt"] == []
    assert [(c.start, c.text) for c in candidates if c.translator == "mt"] == [
        ("s1", "[plain] Eins."),
        ("s2", ""),
    ]
    assert len(_plain_requests(fake_backend)) == 1


async def test_a_group_answered_in_the_wrong_shape_is_asked_one_segment_at_a_time(
    make_config, make_runner, fake_backend
):
    # the model joined two lines into one: never guess which part belongs where
    fake_backend.script("plain", "一。二。\n三。")
    runner = make_runner(make_config(roles=_roles(segments_per_call=5)))
    candidates, errors = await translate_chunk(
        _ctx(runner), PROFILE, GUIDE, _ci("Eins.", "Zwei.", "Drei.")
    )
    assert errors == []
    assert [c.text for c in candidates if c.translator == "mt"] == [
        "[plain] Eins.",
        "[plain] Zwei.",
        "[plain] Drei.",
    ]
    records = [r for r in runner.log.records if r.role == "translator:mt"]
    assert [r.ok for r in records] == [False, True, True, True]
    assert "2 lines for 3 segments" in (records[0].error or "")


async def test_a_group_too_long_for_the_model_is_asked_one_segment_at_a_time(
    make_config, make_runner, fake_backend
):
    fake_backend.script("plain", ContextOverflowError("maximum context length"))
    runner = make_runner(make_config(roles=_roles(segments_per_call=2)))
    candidates, errors = await translate_chunk(_ctx(runner), PROFILE, GUIDE, _ci("Eins.", "Zwei."))
    assert errors == []
    assert [c.text for c in candidates if c.translator == "mt"] == [
        "[plain] Eins.",
        "[plain] Zwei.",
    ]


async def test_a_segment_answered_in_the_wrong_shape_fails_only_that_translator(
    make_config, make_runner, fake_backend
):
    fake_backend.script("plain", "Here is the translation:\n\n你好。")
    runner = make_runner(make_config(roles=_roles()))
    candidates, errors = await translate_chunk(_ctx(runner), PROFILE, GUIDE, _ci("Guten Tag."))
    assert {c.translator for c in candidates} == {"literal", "contextual"}
    assert [(e.role, e.chunk_id) for e in errors] == [("translator:mt", "c1")]
    assert "2 lines for 1 sentence" in errors[0].message


async def test_a_segment_too_long_for_the_model_does_not_split_the_chunk(
    make_config, make_runner, fake_backend
):
    fake_backend.script("plain", ContextOverflowError("maximum context length"))
    runner = make_runner(make_config(roles=_roles()))
    candidates, errors = await translate_chunk(_ctx(runner), PROFILE, GUIDE, _ci("Guten Tag."))
    assert {c.translator for c in candidates} == {"literal", "contextual"}
    assert "segment s1 is too long for model 'model-b'" in errors[0].message


async def test_a_server_error_fails_the_translator_for_the_chunk(
    make_config, make_runner, fake_backend
):
    fake_backend.script("plain", "一。", PermanentBackendError("HTTP 400: bad"))
    runner = make_runner(make_config(roles=_roles()))
    _, errors = await translate_chunk(_ctx(runner), PROFILE, GUIDE, _ci("Eins.", "Zwei."))
    assert [e.role for e in errors] == ["translator:mt"] and "HTTP 400" in errors[0].message


async def test_a_plain_seat_uses_the_builtin_prompt_without_markers(make_config, make_runner):
    roles = {**BASE_CONFIG["roles"], "literal_translator": {"model": "model-a", "output": "plain"}}
    runner = make_runner(make_config(roles=roles))
    ci = _ci("Guten Tag.")
    candidates, errors = await translate_chunk(_ctx(runner), PROFILE, GUIDE, ci)
    assert errors == []
    assert [c.text for c in candidates if c.translator == "literal"] == ["[plain] Guten Tag."]
    records = [r for r in runner.log.records if r.role == "translator:literal"]
    assert records[0].prompt_id == "plain"


def test_a_small_plain_model_leaves_the_chunk_size_alone():
    """AC3: a 2K-token model as a plain translator does not shrink the others' chunks; as a
    JSON translator it could not take the seat at all."""
    small = {**BASE_CONFIG["models"], "mt-small": {"backend": "fake", "context_window": 2048}}
    large = {**BASE_CONFIG["models"], "mt-small": {"backend": "fake", "context_window": 32768}}
    roles = {**_roles(model="mt-small")}
    with_small = compute_budget(build_config(models=small, roles=roles))
    with_large = compute_budget(build_config(models=large, roles=roles))
    assert with_small == with_large
    json_roles = {**BASE_CONFIG["roles"], "extra_translators": [{**PLAIN, "output": "json"}]}
    json_roles["extra_translators"][0]["model"] = "mt-small"
    with pytest.raises(ConfigError, match="model 'mt-small' has a 2048-token context window"):
        compute_budget(build_config(models=small, roles=json_roles))


TEXT = (
    "Der Bericht beschreibt die Lage in drei Regionen des Landes sehr genau und ausführlich. " * 3
).strip()


async def test_a_plain_translator_with_its_own_template_runs_end_to_end(tmp_path):
    """AC1 and AC3 through the fake OpenAI server: a plain translator with a custom template
    on a 2K-token model covers every segment exactly once, and no call to it is too long."""
    template = tmp_path / "prompts" / "hunyuan_mt" / "v1.j2"
    template.parent.mkdir(parents=True)
    template.write_text(
        "Translate into {{ target_language }} only ({{ source_lang }} source).\n\n{{ text }}\n",
        encoding="utf-8",
    )
    paragraphs = [f"Absatz {k}. {TEXT}" for k in range(12)]
    doc = tmp_path / "doc.txt"
    doc.write_text("\n\n".join(paragraphs), encoding="utf-8")
    with (
        FakeOpenAIServer(models=("big",)) as big,
        FakeOpenAIServer(models=("mt",), context_window=2048) as small,
    ):
        cfg = build_config(
            backends={"big": {"base_url": big.base_url}, "small": {"base_url": small.base_url}},
            models={
                "big": {"backend": "big", "context_window": 32768},
                "mt": {"backend": "small", "context_window": 2048, "structured_output": "none"},
            },
            roles={
                "literal_translator": {"model": "big"},
                "contextual_translator": {"model": "big"},
                "extra_translators": [
                    {
                        "name": "hunyuan",
                        "prompt": "hunyuan_mt",
                        "model": "mt",
                        "output": "plain",
                        "segments_per_call": 50,
                    }
                ],
                "reviewer": {"model": "big"},
                "profiler_guide": {"model": "big"},
            },
            prompts_dir=str(tmp_path / "prompts"),
        )
        backends = build_backends(cfg)
        try:
            report = await run_document(
                doc, cfg, backends, RunOptions(target_lang="en", source_lang="de")
            )
        finally:
            for b in backends.values():
                await b.aclose()
        small_requests = list(small.requests)
    assert isinstance(report, Report)
    assert report.status is RunStatus.COMPLETE and report.errors == []
    mt = [c for c in report.candidates if c.translator == "hunyuan"]
    # every segment exactly once, each by its own id
    assert sorted(c.start for c in mt) == sorted(s.id for s in report.segments)
    assert all(c.start == c.end for c in mt)
    by_id = {s.id: s.text for s in report.segments}
    assert all(c.text == f"[plain] {by_id[c.start]}" for c in mt)
    assert report.config.prompt_versions["hunyuan_mt"] == 1
    # grouped, but every request fits the 2K window (the fake refuses more than 2 chars a token)
    assert 1 < len(small_requests) < len(report.segments)
    assert all(sum(len(m["content"]) for m in r["messages"]) / 2 <= 2048 for r in small_requests)
    assert all("INPUT_JSON" not in json.dumps(r) for r in small_requests)
    assert small_requests[0]["messages"][0]["content"].startswith(
        "Translate into English only (German (de) source)."
    )
