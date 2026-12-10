"""CGL-92: past approved translations from a TMX memory."""

import pytest

import coglossa.memory as memory_module
from coglossa.config import MemoryConfig
from coglossa.ingest.pairs import PairsError
from coglossa.memory import (
    MAX_EXAMPLE_CHARS,
    MAX_UNIT_CHARS,
    IndexedUnit,
    MemoryExample,
    MemorySelection,
    Pick,
    choose_examples,
    chunk_texts,
    memory_key,
    normalize,
    read_tmx,
    to_bytes,
)
from coglossa.schema import Chunk, Segment
from coglossa.testing.fake_scorer import FakeScorer

TMX = """<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE tmx SYSTEM "tmx14.dtd">
<tmx version="1.4">
  <header srclang="en" datatype="plaintext" segtype="sentence" adminlang="en"
          creationtool="t" creationtoolversion="1" o-tmf="t"/>
  <body>
    {units}
  </body>
</tmx>
"""


def _tu(*variants: tuple[str, str]) -> str:
    tuvs = "".join(f'<tuv xml:lang="{lang}"><seg>{seg}</seg></tuv>' for lang, seg in variants)
    return f"<tu>{tuvs}</tu>"


def _write(tmp_path, units, name="memory.tmx"):
    path = tmp_path / name
    path.write_text(TMX.format(units="\n".join(units)), encoding="utf-8")
    return path


def test_tmx_import_skips_and_counts_units_in_other_languages(tmp_path):
    path = _write(
        tmp_path,
        [
            _tu(("en-US", "The cat sleeps."), ("fr-FR", "Le chat dort.")),
            _tu(("en", "Good morning."), ("de", "Guten Morgen.")),
            _tu(("es", "Hola."), ("fr", "Bonjour.")),
            _tu(("en", "Empty."), ("fr", "")),
            _tu(("en", "The cat sleeps."), ("fr", "Le chat dort.")),
        ],
    )
    read = read_tmx(path, source_lang="en", target_lang="fr")
    assert [(u.source, u.target) for u in read.units] == [("The cat sleeps.", "Le chat dort.")]
    assert read.other_languages == 2
    assert read.left_out == 1
    assert read.repeated == 1


def test_units_over_the_length_limit_are_left_out(tmp_path):
    long = "a" * (MAX_UNIT_CHARS + 1)
    path = _write(tmp_path, [_tu(("en", long), ("fr", "b")), _tu(("en", "x"), ("fr", "y"))])
    read = read_tmx(path, source_lang="en", target_lang="fr")
    assert [u.source for u in read.units] == ["x"]
    assert read.left_out == 1


def test_a_file_with_no_pair_in_the_two_languages_is_refused(tmp_path):
    path = _write(tmp_path, [_tu(("es", "Hola."), ("de", "Hallo."))])
    with pytest.raises(PairsError, match="no pairs in"):
        read_tmx(path, source_lang="en", target_lang="fr")


def test_only_tmx_files_are_read(tmp_path):
    path = tmp_path / "memory.csv"
    path.write_text("en,fr\nx,y\n", encoding="utf-8")
    with pytest.raises(PairsError, match="TMX"):
        read_tmx(path, source_lang="en", target_lang="fr")


def test_a_file_declaring_entities_is_refused(tmp_path):
    path = tmp_path / "evil.tmx"
    path.write_text(
        '<?xml version="1.0"?>\n<!DOCTYPE tmx [<!ENTITY e "boom">]>\n'
        '<tmx version="1.4"><header/><body><tu><tuv xml:lang="en"><seg>&e;</seg></tuv>'
        '<tuv xml:lang="fr"><seg>x</seg></tuv></tu></body></tmx>',
        encoding="utf-8",
    )
    with pytest.raises(PairsError):
        read_tmx(path, source_lang="en", target_lang="fr")


def test_the_key_ignores_spacing_but_not_case():
    assert normalize("  The cat \n sleeps. ") == "The cat sleeps."
    assert memory_key("The  cat") == memory_key("The cat")
    assert memory_key("The cat") != memory_key("the cat")
    assert memory_key("é") == memory_key("é")  # NFC


# Choosing examples ------------------------------------------------------------------------

SETTINGS = MemoryConfig(examples=3, min_similarity=0.5)


def _unit(i, source, target="t", vector=None, model=None):
    return IndexedUnit(str(i), source, f"{target}{i}", vector, model)


async def test_exact_matches_come_first_and_the_newest_wins():
    units = [_unit(1, "Le chat dort."), _unit(2, "Le  chat dort. "), _unit(3, "Autre.")]
    selection = await choose_examples(None, SETTINGS, units, [("c1", ["Le chat dort.", "X"])])
    assert selection.chunks == {"c1": [Pick("2", None, True)]}
    assert selection.skipped is not None and "no scorer is set up" in selection.skipped


async def test_a_whole_chunk_matches_too():
    units = [_unit(1, "A.\nB.")]
    selection = await choose_examples(None, SETTINGS, units, [("c1", ["A.", "B."])])
    assert selection.chunks["c1"] == [Pick("1", None, True)]


async def test_closest_matches_are_ranked_and_floored():
    vectors = {
        "q1": [1.0, 0.0],
        "q2": [0.0, 1.0],
        "near": [0.9, 0.436],
        "nearer": [0.99, 0.141],
        "far": [-1.0, 0.0],
        "other": [0.6, 0.8],
    }
    units = [_unit(i, s) for i, s in enumerate(["near", "nearer", "far", "other"], 1)]
    scorer = FakeScorer(vectors=vectors)
    saved = []

    async def save(model, batch):
        saved.append((model, [i for i, _ in batch]))

    selection = await choose_examples(
        scorer, SETTINGS, units, [("c1", ["q1"]), ("c2", ["q2", " "])], save_vectors=save
    )
    assert selection.skipped is None
    assert [(p.id, p.exact) for p in selection.chunks["c1"]] == [
        ("2", False),
        ("1", False),
        ("4", False),
    ]
    assert selection.chunks["c1"][0].similarity == pytest.approx(0.99, abs=1e-3)
    assert [p.id for p in selection.chunks["c2"]] == ["4"]
    assert saved == [("fake-labse", ["1", "2", "3", "4"])]
    # blank segment texts are never embedded
    assert scorer.embed_calls[-1] == ["q1", "q2"]


async def test_an_original_imported_again_is_an_example_only_in_its_newest_translation():
    vectors = {"q": [1.0, 0.0], "near": [0.99, 0.141]}
    units = [_unit(1, "near", "old"), _unit(2, "near", "new")]
    selection = await choose_examples(FakeScorer(vectors=vectors), SETTINGS, units, [("c1", ["q"])])
    assert [p.id for p in selection.chunks["c1"]] == ["2"]


async def test_older_translations_of_an_original_never_take_a_close_matchs_place():
    vectors = {"q": [1.0, 0.0], "near": [0.99, 0.141], "other": [0.9, 0.436]}
    units = [_unit(1, "near", "a"), _unit(2, "near", "b"), _unit(3, "near", "c")]
    units.append(_unit(4, "other"))
    scorer = FakeScorer(vectors=vectors)
    settings = MemoryConfig(examples=2, min_similarity=0.5)
    selection = await choose_examples(scorer, settings, units, [("c1", ["q"])])
    assert [p.id for p in selection.chunks["c1"]] == ["3", "4"]
    assert scorer.embed_calls[0] == ["near", "other"]  # the older ones are never embedded


async def test_stored_vectors_of_the_current_model_are_reused():
    units = [
        _unit(1, "kept", vector=to_bytes([1.0, 0.0]), model="fake-labse"),
        _unit(2, "stale", vector=to_bytes([1.0, 0.0]), model="old-model"),
    ]
    scorer = FakeScorer(vectors={"stale": [0.0, 1.0], "q": [1.0, 0.0]})
    selection = await choose_examples(scorer, SETTINGS, units, [("c1", ["q"])])
    assert scorer.embed_calls[0] == ["stale"]
    assert [p.id for p in selection.chunks["c1"]] == ["1"]


async def test_examples_stay_within_the_count_and_the_text_budget():
    long = "x" * (MAX_EXAMPLE_CHARS - 2)
    units = [_unit(1, "a."), _unit(2, long), _unit(3, "b."), _unit(4, "c."), _unit(5, "d.")]
    texts = ["a.", long, "b.", "c.", "d."]
    selection = await choose_examples(None, SETTINGS, units, [("c1", texts)])
    assert [p.id for p in selection.chunks["c1"]] == ["1", "3", "4"]


async def test_nothing_is_chosen_with_examples_off_or_no_units():
    off = MemoryConfig(examples=0)
    assert (await choose_examples(None, off, [_unit(1, "a")], [("c1", ["a"])])).chunks == {}
    assert (await choose_examples(None, SETTINGS, [], [("c1", ["a"])])).chunks == {}


async def test_a_scorer_without_embed_is_skipped_by_name():
    class Old:
        name = "plugin"

    selection = await choose_examples(Old(), SETTINGS, [_unit(1, "a")], [("c1", ["b"])])  # type: ignore[arg-type]
    assert "the 'plugin' scorer can't compare meanings" in (selection.skipped or "")


async def test_no_texts_to_compare_finds_no_closest_ones():
    scorer = FakeScorer(vectors={"a": [1.0]})
    selection = await choose_examples(scorer, SETTINGS, [_unit(1, "a")], [("c1", [" "])])
    assert selection.chunks == {"c1": []} and selection.skipped is None


def test_units_are_compared_in_blocks(monkeypatch):
    monkeypatch.setattr(memory_module, "_BLOCK", 2)
    units = [to_bytes(v) for v in ([0.1, 1.0], [1.0, 0.0], [0.0, 1.0], [0.9, 0.1], [0.2, 0.2])]
    found = memory_module._nearest([to_bytes([1.0, 0.0])], units, 2, 0.0)
    assert [i for i, _ in found[0]] == [1, 3]
    # a vector of another width never matches
    assert memory_module._nearest([to_bytes([1.0, 0.0])], [to_bytes([1.0])], 2, -1.0) == [
        [(0, 0.0)]
    ]


def test_the_selection_round_trips_as_ids_and_flags_only():
    selection = MemorySelection(
        chunks={"c1": [Pick("7", None, True), Pick("9", 0.91, False)], "c2": []},
        skipped="why",
    )
    dumped = selection.dump()
    assert dumped == {"skipped": "why", "chunks": {"c1": [["7", None, True], ["9", 0.91, False]]}}
    loaded = MemorySelection.load(dumped)
    assert loaded.chunks == {"c1": selection.chunks["c1"]} and loaded.skipped == "why"
    assert loaded.unit_ids() == {"7", "9"}
    assert MemorySelection.load(None).chunks == {}
    units = {"7": IndexedUnit("7", "s", "t")}
    assert loaded.examples("c1", units) == (MemoryExample("7", "s", "t", None, True),)
    assert loaded.examples("c3", units) == ()


def test_chunk_texts_leave_out_segments_not_given():
    segments = [Segment(id="s1", block_id="b1", start=0, end=1, text="a")]
    chunks = [Chunk(id="c1", segment_ids=["s1", "s2"])]
    assert chunk_texts(segments, chunks) == [("c1", ["a"])]


def test_too_many_units_in_a_file_are_refused(tmp_path, monkeypatch):
    monkeypatch.setattr(memory_module, "MAX_MEMORY_UNITS", 1)
    path = _write(tmp_path, [_tu(("en", "a"), ("fr", "b")), _tu(("en", "c"), ("fr", "d"))])
    with pytest.raises(PairsError, match="at most 1 past translations"):
        read_tmx(path, source_lang="en", target_lang="fr")
