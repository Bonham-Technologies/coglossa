"""Scaling checks for tests that guard against slow (quadratic or worse) code.

A fixed wall-clock bound ("under 5 seconds") fails on a busy machine with no code change, and
is loose enough on a quiet one to let a slowdown through. These helpers compare the time at a
size `n` with the time at `2n` instead: linear code takes about twice as long, quadratic code
about four times. Time is the process's CPU time, not the wall clock, so a busy machine that
deschedules the test does not count against it; each size is also timed several times and
the quickest run counts. A busy machine still slows the runs it lets through (it shares its caches
and its cores), so a ratio that isn't clearly linear is measured again, a bounded number of times,
with every run so far counting towards the quickest. Pick `n` so that the work takes tens of
milliseconds: shorter than that and timer noise decides the ratio.
"""

import gc
import time
from collections.abc import Callable

# Linear code gives about 2 and quadratic code about 4: 3 sits between them.
MAX_RATIO = 3.0
# A ratio in here needs no second look: quadratic code very rarely reads this low, even on a busy
# machine. The lower end leaves room for work with a fixed cost, whose ratio is under 2.
CLEARLY_LINEAR = (1.2, 2.5)
ROUNDS = 5


def quickest(run: Callable[[], object], repeats: int = 5) -> float:
    """The shortest of `repeats` runs of `run`, in seconds."""
    took = []
    # no garbage collection inside the timing: its cost depends on how much else the test
    # process holds, not on the work being timed
    gc.collect()
    gc.disable()
    try:
        for _ in range(repeats):
            started = time.process_time()
            run()
            took.append(time.process_time() - started)
    finally:
        gc.enable()
    return min(took)


def scaling_ratio(
    make: Callable[[int], Callable[[], object]], n: int, repeats: int = 7, rounds: int = ROUNDS
) -> float:
    """How many times longer the work takes at `2 * n` than at `n`.

    `make(size)` builds the input for that size and returns a function that does only the
    work to be timed, so building the input is never part of the measurement. The two sizes
    are timed in turn, so a burst of load on the machine slows both and not just one. After
    `repeats` runs of each, a ratio that is not clearly linear is measured for up to `rounds`
    rounds in all: more runs can only bring the quickest of each size nearer to its true time.
    """
    small, large = make(n), make(2 * n)
    small_took, large_took = [], []
    ratio = 0.0
    for _ in range(rounds):
        for _ in range(repeats):
            small_took.append(quickest(small, 1))
            large_took.append(quickest(large, 1))
        ratio = min(large_took) / min(small_took)
        if CLEARLY_LINEAR[0] <= ratio <= CLEARLY_LINEAR[1]:
            break
    return ratio


def assert_scales_linearly(
    make: Callable[[int], Callable[[], object]],
    n: int,
    repeats: int = 7,
    max_ratio: float = MAX_RATIO,
) -> None:
    """Fail when doubling the size makes the work take `max_ratio` times as long or more."""
    ratio = scaling_ratio(make, n, repeats)
    assert ratio < max_ratio, (
        f"doubling the size (n={n}) made the work {ratio:.1f} times slower; "
        f"linear code gives about 2, quadratic about 4"
    )
