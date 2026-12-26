"""CGL-285: matching the passages of an original and its translation, in order, by how close
their meanings are. The vectors stand for a real model's: one direction for each meaning, and a
merged text is the normalised sum of its parts."""

import tracemalloc

import numpy as np
import pytest

from coglossa.ingest import align as aligner
from coglossa.ingest.align import Match, Side, align
from tests._timing import scaling_ratio

DIMS = 64


def unit(*parts: tuple[int, float]) -> np.ndarray:
    vector = np.zeros(DIMS, dtype=np.float32)
    for direction, size in parts:
        vector[direction] += size
    return vector / np.linalg.norm(vector)


def side(meanings, codes=None, *, merged=()) -> Side:
    """`meanings`: a direction, or a mix [(direction, size), …], for each passage; None for one
    with no letters, whose code is in `codes`. `merged`: the passages also read with the next."""
    rows = [
        np.zeros(DIMS, dtype=np.float32)
        if x is None
        else unit(*x)
        if isinstance(x, list)
        else unit((x, 1.0))
        for x in meanings
    ]
    vectors = np.array(rows, dtype=np.float32).reshape(len(rows), DIMS)
    joined, holds = np.zeros_like(vectors), np.zeros(len(rows), dtype=bool)
    for k in merged:
        total = vectors[k] + vectors[k + 1]
        joined[k], holds[k] = total / np.linalg.norm(total), True
    return Side(vectors, np.array(codes or [-1] * len(rows), dtype=np.int64), joined, holds)


def places(found: list[Match]) -> list[tuple[tuple[int, ...], tuple[int, ...]]]:
    return [(m.original, m.translation) for m in found]


def one_to_one(*pairs: tuple[int, int]) -> list[tuple[tuple[int, ...], tuple[int, ...]]]:
    return [((a,), (b,)) for a, b in pairs]


def test_every_passage_pairs_with_its_own_translation():
    found = align(side(range(6)), side(range(6)))
    assert places(found) == one_to_one(*((k, k) for k in range(6)))
    assert {m.similarity for m in found} == {1.0}


def test_a_deleted_passage_is_left_out_and_the_ones_after_it_stay_right():
    found = align(side(range(8)), side([0, 1, 2, 4, 5, 6, 7], merged=range(6)))
    assert places(found) == one_to_one((0, 0), (1, 1), (2, 2), (4, 3), (5, 4), (6, 5), (7, 6))


def test_an_added_passage_is_left_out():
    found = align(side(range(5)), side([0, 1, 40, 2, 3, 4], merged=range(5)))
    assert places(found) == one_to_one((0, 0), (1, 1), (2, 3), (3, 4), (4, 5))


def test_a_short_deleted_passage_is_never_merged_into_its_neighbour():
    # merged with the short one, the original reads as its translation nearly as well as alone:
    # that is no reason to merge, so the short one is missing
    originals = side([0, [(1, 1.0), (0, 0.98)], 2], merged=[0, 1])
    found = align(originals, side([0, 2], merged=[0]))
    assert places(found) == one_to_one((0, 0), (2, 1))


def test_a_passage_split_in_two_is_one_pair_and_so_are_two_merged():
    whole, halves = [(1, 1.0), (2, 1.0)], [1, 2]
    split = align(side([0, whole, 3]), side([0, *halves, 3], merged=[0, 1, 2]))
    assert places(split) == [((0,), (0,)), ((1,), (1, 2)), ((2,), (3,))]
    merged = align(side([0, *halves, 3], merged=[0, 1, 2]), side([0, whole, 3]))
    assert places(merged) == [((0,), (0,)), ((1, 2), (1,)), ((3,), (2,))]
    assert [m.similarity for m in merged] == [1.0, 1.0, 1.0]


def test_a_swapped_passage_is_never_paired_across_another():
    found = align(side([0, 1, 2, 3]), side([0, 2, 1, 3]))
    pairs = places(found)
    assert len(pairs) == 3 and pairs == sorted(pairs)
    assert pairs[0] == ((0,), (0,)) and pairs[-1] == ((3,), (3,))


def test_a_weak_pair_is_kept_with_its_similarity_and_an_unrelated_one_is_not():
    weak = [(1, 0.4), (30, (1 - 0.4**2) ** 0.5)]
    found = align(side([0, 1, 2]), side([0, weak, 2]))
    assert [m.similarity for m in found] == [1.0, 0.4, 1.0]
    unrelated = [(1, 0.2), (30, (1 - 0.2**2) ** 0.5)]
    found = align(side([0, 1, 2]), side([0, unrelated, 2]))
    assert places(found) == one_to_one((0, 0), (2, 2))


def test_passages_without_letters_pair_only_with_the_same_ones_and_are_no_anchor():
    # the "7" of the translation is not where the original's is: meaning decides, not the number
    originals = side([None, 0, 1, 2], [7, -1, -1, -1])
    translations = side([0, 1, None, 2], [-1, -1, 7, -1])
    assert places(align(originals, translations)) == one_to_one((1, 0), (2, 1), (3, 3))
    same = align(side([None, 0, None], [7, -1, 8]), side([None, 0, None], [7, -1, 9]))
    assert places(same) == one_to_one((0, 0), (1, 1))
    assert [m.similarity for m in same] == [1.0, 1.0]


def test_repeated_identical_passages_pair_in_order():
    found = align(side([5] * 6), side([5] * 6))
    assert places(found) == one_to_one(*((k, k) for k in range(6)))
    fewer = places(align(side([5] * 6), side([5] * 4)))
    assert len(fewer) == 4 and fewer == sorted(fewer)
    assert len({a for a, _ in fewer}) == len({b for _, b in fewer}) == 4


@pytest.mark.parametrize("n,m", [(0, 0), (0, 3), (3, 0)])
def test_an_empty_side_pairs_nothing(n, m):
    assert align(side(range(n)), side(range(m))) == []


def test_one_passage_against_many():
    many = side([k % 60 + 1 for k in range(500)])
    many.vectors[377] = unit((0, 1.0))
    assert places(align(side([0]), many)) == [((0,), (377,))]
    assert places(align(many, side([0]))) == [((377,), (0,))]


def rows(n: int, seed: int = 0) -> np.ndarray:
    made = np.random.default_rng(seed).standard_normal((n, DIMS)).astype(np.float32)
    return made / np.linalg.norm(made, axis=1, keepdims=True)


def of(vectors: np.ndarray) -> Side:
    n = len(vectors)
    return Side(vectors, np.full(n, -1), np.zeros_like(vectors), np.zeros(n, dtype=bool))


def test_a_match_that_leaves_the_band_is_followed_by_widening_it():
    # 400 passages are missing from the start and 400 new ones follow the end, so both files are
    # as long and the true pairs lie far from the diagonal
    vectors = rows(1000)
    added = rows(400, seed=1)
    found = align(of(vectors), of(np.concatenate([vectors[400:], added])))
    strong = [m for m in found if m.similarity > 0.9]
    assert places(strong) == one_to_one(*((k, k - 400) for k in range(400, 1000)))


def test_the_band_grows_the_work_with_the_passages_not_their_square():
    def make(n: int):
        a, b = of(rows(n)), of(rows(n))
        return lambda: align(a, b)

    assert scaling_ratio(make, 600) < 3.0


def test_the_largest_files_are_matched_in_bounded_memory_even_when_nothing_matches():
    n = aligner.MAX_PASSAGES
    a, b = of(rows(n)), of(rows(n, seed=1))
    tracemalloc.start()
    try:
        align(a, b)
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert peak < 120 * 2**20
