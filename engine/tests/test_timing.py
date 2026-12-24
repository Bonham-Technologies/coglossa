"""The scaling helper (`tests/_timing.py`) passes linear work and flags quadratic work."""

import pytest

from tests import _timing
from tests._timing import assert_scales_linearly, scaling_ratio


def _linear(size: int):
    data = list(range(size))
    return lambda: sum(x * x for x in data)


def _quadratic(size: int):
    data = list(range(size))
    # every item against every other: the shape of the regressions these tests guard against
    return lambda: sum(1 for a in data for b in data if a == b)


def test_linear_work_passes():
    assert_scales_linearly(_linear, 100_000)
    assert 1.2 < scaling_ratio(_linear, 100_000) < 3.0


def test_a_deliberately_quadratic_stub_is_caught():
    assert scaling_ratio(_quadratic, 400) > 3.0
    with pytest.raises(AssertionError, match="quadratic"):
        assert_scales_linearly(_quadratic, 400)


def _timed(monkeypatch, *ratios):
    """Makes the clock report `ratios`, one a round: each round's quickest run at the small
    size takes 1 second and at the large size that many."""
    took = iter([t for ratio in ratios for t in (1.0, ratio)])
    monkeypatch.setattr(_timing, "quickest", lambda run, repeats: next(took))
    return took


def test_a_ratio_a_busy_machine_spoilt_is_measured_again(monkeypatch):
    left = _timed(monkeypatch, 3.6, 3.2, 2.1, 9.9)
    assert_scales_linearly(_linear, 1, repeats=1)
    assert list(left) == [1.0, 9.9]  # and no more than needed


def test_a_ratio_that_stays_high_fails_after_a_bounded_number_of_rounds(monkeypatch):
    left = _timed(monkeypatch, *[4.0] * _timing.ROUNDS, 2.0)
    with pytest.raises(AssertionError, match="4.0 times slower"):
        assert_scales_linearly(_linear, 1, repeats=1)
    assert list(left) == [1.0, 2.0]
