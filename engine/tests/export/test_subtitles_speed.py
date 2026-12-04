"""CGL-143: the subtitle download re-breaks lines and shares text between cues in time that
grows with the text, not with the text times the number of line breaks or cuts. The
reference functions below are the earlier, slower code: the new code must give exactly what
they gave."""

import time
from collections.abc import Callable, Sequence
from unittest import mock

from hypothesis import given, settings
from hypothesis import strategies as st

from coglossa.export import subtitles
from coglossa.export.subtitles import (
    _in_word_at,
    _may_cut,
    _mostly_spaceless,
    _protected,
    _rebreak,
    split_marked,
)


def _reference_rebreak(text: str, source: str, literals: Sequence[str]) -> str:
    if "\n" in text or "\n" not in source:
        return text
    breaks = [i for i, c in enumerate(source) if c == "\n"]
    tag = _protected(text, literals)
    spaces = [i for i, c in enumerate(text) if c == " " and not tag[i]]
    if len(spaces) < len(breaks):
        return text
    chars = list(text)
    for b in breaks:
        ideal = round(len(text) * b / len(source))
        free = [i for i in spaces if chars[i] == " "]
        chars[min(free, key=lambda i: abs(i - ideal))] = "\n"
    return "".join(chars)


def _reference_cuts(text: str, weights: Sequence[int]) -> list[tuple[int, int]]:
    total = sum(weights) or 1
    spaces = [i for i, c in enumerate(text) if c.isspace()]
    cuttable = (
        [0, *(i for i in range(1, len(text)) if _may_cut(text, i) and not _in_word_at(text, i))]
        + [len(text)]
        if _mostly_spaceless(text) or (not spaces and any(subtitles._spaceless(c) for c in text))
        else None
    )
    cuts, start, done = [], 0, 0
    for weight in weights[:-1]:
        done += weight
        ideal = round(len(text) * done / total)
        if cuttable is not None:
            at = min((i for i in cuttable if i >= start), key=lambda i: (abs(i - ideal), -i))
            cuts.append((start, at))
            start = at
            continue
        later = [i for i in spaces if i >= start]
        at = min(later, key=lambda i: abs(i - ideal)) if later else len(text)
        cuts.append((start, at))
        start = min(at + 1, len(text))
    cuts.append((start, len(text)))
    return cuts


def _reference_split(text: str, weights: Sequence[int]) -> list[str]:
    return [text[a:b].strip() for a, b in _reference_cuts(text, weights)]


_words = st.lists(
    st.text(alphabet="ab我们市场<>ไก่ 1", min_size=0, max_size=6), min_size=0, max_size=30
)


@settings(max_examples=300, deadline=None)
@given(
    words=_words,
    seps=st.lists(st.sampled_from([" ", "  ", "\n", ""]), min_size=0, max_size=30),
    source=st.text(alphabet="ab \n", min_size=0, max_size=60),
    literals=st.lists(st.sampled_from(["<i>", "</i>", "a b", "<v Anne>"]), max_size=3),
)
def test_rebreak_gives_what_it_gave_before(words, seps, source, literals):
    text = "".join(w + (seps[i] if i < len(seps) else " ") for i, w in enumerate(words))
    text = text.replace("\n", " ")  # _rebreak only breaks a text written on one line
    assert _rebreak(text, source, literals) == _reference_rebreak(text, source, literals)


# texts in a script with spaces too, so that the space branch of split_marked is reached, ties
# between two spaces as far from the ideal cut included
_spaced_words = st.lists(st.text(alphabet="ab1<>", min_size=0, max_size=6), max_size=30)


def _cuts(text: str, weights: Sequence[int]) -> list[tuple[int, int]]:
    """Where split_marked cut `text`: each part's (start, end), as it clipped the marks."""
    cuts: list[tuple[int, int]] = []

    def clip(marks, a, b):
        cuts.append((a, b))
        return []

    with mock.patch.object(subtitles, "clip_marks", clip):
        split_marked(text, [], weights)
    return cuts


@settings(max_examples=300, deadline=None)
@given(
    words=st.one_of(_words, _spaced_words),
    sep=st.sampled_from([" ", "  ", "", "\t"]),
    weights=st.lists(st.integers(min_value=0, max_value=9), min_size=1, max_size=12),
)
def test_split_marked_cuts_where_it_cut_before(words, sep, weights):
    text = sep.join(words)
    # the places it cut, not only the trimmed parts: a cut at either of two spaces in a row
    # gives the same parts but starts the next part elsewhere
    assert _cuts(text, weights) == _reference_cuts(text, weights)
    got = [part for part, _ in split_marked(text, [], weights)]
    assert got == _reference_split(text, weights)


def _quickest(run: Callable[[], object], times: int = 3) -> float:
    """The shortest of `times` runs, in seconds: a busy machine slows some runs, not all."""
    took = []
    for _ in range(times):
        started = time.perf_counter()
        run()
        took.append(time.perf_counter() - started)
    return min(took)


def test_twenty_thousand_words_over_three_thousand_breaks_is_quick():
    text = " ".join(f"w{i % 97}" for i in range(20_000))
    source = "\n".join(["mot " * 6] * 3_001)  # 3,000 line breaks
    assert _quickest(lambda: _rebreak(text, source, [])) < 0.5
    assert _rebreak(text, source, []).count("\n") == 3_000


def test_two_thousand_parts_take_about_as_long_as_two():
    # compared with two parts of the same text, not timed against a fixed limit: reading the
    # text is linear and, under coverage, slow enough on its own to near any fixed limit;
    # the earlier code took about a second more for the 2,000 parts of the first text
    for text in (" ".join(f"w{i % 97}" for i in range(5_000)), "我们去了市场" * 1_000):
        two = _quickest(lambda text=text: split_marked(text, [], [1, 1]))
        many = _quickest(lambda text=text: split_marked(text, [], [1] * 2_000))
        assert many < 2 * two + 0.1
        parts = split_marked(text, [], [1] * 2_000)
        assert len(parts) == 2_000 and all(p for p, _ in parts)
