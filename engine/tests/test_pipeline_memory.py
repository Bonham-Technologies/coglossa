"""CGL-92: past approved translations through `run_document`: the translators and the reviewer
get the closest ones as examples, the call log names them, and without a scorer that can embed
only exact matches are given, with no similarity made up."""

import json

import pytest

from coglossa.config import CoglossaConfig
from coglossa.llm.agent import MEMORY_PROMPT
from coglossa.llm.types import ContextOverflowError
from coglossa.memory import IndexedUnit
from coglossa.pipeline import RunOptions, run_document
from coglossa.prompts.library import PromptLibrary
from coglossa.schema import RunStatus
from coglossa.segment.chunking import MEMORY_EXAMPLE_BYTES, compute_budget
from coglossa.testing.fake_backend import FakeBackend
from coglossa.testing.fake_scorer import FakeScorer

TEXT = "Il pleut. Le chat dort.\n\nDemain, le soleil."
UNITS = [
    IndexedUnit("1", "Le chat dort.", "The cat is asleep."),
    IndexedUnit("2", "Il pleut beaucoup.", "It is pouring."),
    IndexedUnit("3", "Bonjour tout le monde.", "Hello, everyone."),
]
# unit 2 is close to "Il pleut."; the rest point elsewhere
VECTORS = {
    "Il pleut.": [1.0, 0.0, 0.0],
    "Il pleut beaucoup.": [0.96, 0.28, 0.0],
    "Le chat dort.": [0.0, 1.0, 0.0],
    "Demain, le soleil.": [0.0, 0.0, 1.0],
    "Bonjour tout le monde.": [0.0, 0.6, -0.8],
}
MEMORY_TEXT = PromptLibrary().render(MEMORY_PROMPT).text
WRITERS = ("translator:literal", "translator:contextual", "reviewer")


async def _no_sleep(_):
    return None


async def _run(tmp_path, cfg, *, memory=UNITS, scorer=None, backend=None):
    path = tmp_path / "story.txt"
    path.write_text(TEXT, encoding="utf-8")
    backend = backend or FakeBackend()
    lines: list[str] = []
    report = await run_document(
        path,
        cfg,
        {"fake": backend},
        RunOptions(target_lang="en", source_lang="fr"),
        sleep=_no_sleep,
        scorer=scorer,
        progress=lines.append,
        memory=memory,
    )
    return report, backend, lines


def _requests(backend, task):
    found = []
    for r in backend.requests:
        payload = json.loads(r.messages[1].content.split("INPUT_JSON:", 1)[1])
        if payload["task"] == task:
            found.append((r.messages[0].content, payload))
    return found


@pytest.fixture
def cfg(make_config) -> CoglossaConfig:
    return make_config(memory={"examples": 2, "min_similarity": 0.5})


async def test_translators_and_the_reviewer_get_the_closest_units(tmp_path, cfg):
    report, backend, lines = await _run(tmp_path, cfg, scorer=FakeScorer(vectors=VECTORS))
    assert report.status is RunStatus.COMPLETE and report.errors == []
    for task in ("translate", "reconcile"):
        requests = _requests(backend, task)
        assert requests
        for system, payload in requests:
            assert system.endswith(MEMORY_TEXT)
            # the exact match first, marked; then the closest; at most `examples`
            assert payload["memory"] == [
                {
                    "source": "Le chat dort.",
                    "translation": "The cat is asleep.",
                    "previously_approved": True,
                },
                {
                    "source": "Il pleut beaucoup.",
                    "translation": "It is pouring.",
                    "previously_approved": False,
                },
            ]
    used = {c.role: c.memory_units for c in report.llm_calls}
    assert all(used[role] == ["1", "2"] for role in WRITERS)
    assert set(used.pop("guide")) == {"1", "2"}  # those sharing a term with the text (CGL-287)
    assert all(
        c.memory_units is None for c in report.llm_calls if c.role not in (*WRITERS, "guide")
    )
    assert "memory: 2 past translation(s) given as examples" in lines
    # the units' text never goes to the call log's own fields
    assert all(
        "Il pleut beaucoup" not in json.dumps(c.model_dump(exclude={"request", "response"}))
        for c in report.llm_calls
    )


async def test_without_a_memory_a_run_is_what_it_was(tmp_path, cfg):
    report, backend, _ = await _run(tmp_path, cfg, memory=None, scorer=FakeScorer())
    _, empty_backend, _ = await _run(tmp_path, cfg, memory=[], scorer=FakeScorer())
    for b in (backend, empty_backend):
        sent = [r for task in ("guide", "translate", "reconcile") for r in _requests(b, task)]
        for system, payload in sent:
            assert "memory" not in payload and MEMORY_TEXT not in system
    assert all(c.memory_units is None for c in report.llm_calls)
    assert all("memory_units" not in c.model_dump() for c in report.llm_calls)


async def test_examples_turned_off_give_none(tmp_path, make_config):
    cfg = make_config(memory={"examples": 0})
    _, backend, _ = await _run(tmp_path, cfg, scorer=FakeScorer(vectors=VECTORS))
    assert all("memory" not in p for _, p in _requests(backend, "translate"))
    assert all("memory" not in p for _, p in _requests(backend, "guide"))


@pytest.mark.parametrize(
    ("scorer", "why"),
    [
        (None, "no scorer is set up"),
        (FakeScorer(fail=True), "the scorer is unavailable"),
        (FakeScorer(embed_status=503), "the scorer is unavailable"),
        (FakeScorer(embed_status=404), "too old to compare meanings"),
        (FakeScorer(embed_status=405), "too old to compare meanings"),
        (FakeScorer(supports_similarity=False), "no embedding model loaded"),
    ],
)
async def test_without_a_scorer_that_embeds_only_exact_matches_are_given(
    tmp_path, cfg, scorer, why
):
    report, backend, lines = await _run(tmp_path, cfg, scorer=scorer)
    # the memory adds no error (a scorer that fails outright fails the scores, as before)
    assert [e for e in report.errors if e.stage != "score"] == []
    for _, payload in _requests(backend, "translate"):
        assert [m["source"] for m in payload["memory"]] == ["Le chat dort."]
        assert payload["memory"][0]["previously_approved"] is True
    skipped = [line for line in lines if line.startswith("memory: Closest matches")]
    assert len(skipped) == 1 and why in skipped[0] and "only exact matches" in skipped[0]


async def test_a_chunk_split_for_size_keeps_its_examples(tmp_path, cfg):
    backend = FakeBackend()
    backend.script("translate", ContextOverflowError("maximum context length exceeded"))
    report, backend, _ = await _run(
        tmp_path, cfg, scorer=FakeScorer(vectors=VECTORS), backend=backend
    )
    assert report.status is RunStatus.COMPLETE
    translated = _requests(backend, "translate")
    assert len(translated) > 2  # the chunk was split and each half translated
    assert all(len(p["memory"]) == 2 for _, p in translated)


def test_a_run_with_a_memory_keeps_room_for_its_examples(make_config):
    cfg = make_config()
    without, with_memory = compute_budget(cfg), compute_budget(cfg, memory=True)
    assert with_memory.max_tokens < without.max_tokens
    assert MEMORY_EXAMPLE_BYTES >= 4 * 4_000  # MAX_EXAMPLE_CHARS at 4 bytes a character


def test_a_window_too_small_for_examples_chunks_as_without_them(make_config):
    models = {
        "model-a": {"backend": "fake", "context_window": 9000},
        "model-b": {"backend": "fake", "context_window": 9000},
    }
    cfg = make_config(models=models)
    assert compute_budget(cfg, memory=True) == compute_budget(cfg)
