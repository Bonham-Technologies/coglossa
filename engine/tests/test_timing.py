"""The scaling helper (`tests/_timing.py`) passes linear work and flags quadratic work."""

import pytest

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
    assert scaling_ratio(_quadratic, 1_000) > 3.0
    with pytest.raises(AssertionError, match="quadratic"):
        assert_scales_linearly(_quadratic, 1_000)
