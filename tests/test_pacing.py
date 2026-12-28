"""`run_paced`, on a fake clock: which rate it keeps and which gaps it guarantees."""

from itertools import pairwise
from types import SimpleNamespace

import numpy as np
import pytest

from myogestic._pacing import run_paced


@pytest.fixture
def paced(monkeypatch):
    """Run ``n`` steps and return their ``(start, end)`` times in ms.

    Step ``i`` takes ``work[i]`` and its sleep wakes ``late[i]`` too late; both fall back to
    a default. The clock starts high, as a real one does after days of uptime.
    """

    def run(n, period=10.0, work=None, late=None, default_work=1.0, default_late=0.0, cast=float):
        work, late = work or {}, late or {}
        clock = [600_000.0]
        steps: list[tuple[float, float]] = []

        def sleep(seconds):
            assert seconds > 0
            clock[0] += seconds + late.get(len(steps) - 1, default_late) / 1000

        def step():
            i, start = len(steps), clock[0]
            assert i < n, "stepped after running() was false"
            clock[0] += work.get(i, default_work) / 1000
            steps.append((start, clock[0]))
            length = period(i) if callable(period) else period
            return cast(max(0.0, length / 1000 - (clock[0] - start)))

        fake = SimpleNamespace(perf_counter=lambda: clock[0], sleep=sleep)
        monkeypatch.setattr("myogestic._pacing.time", fake)
        run_paced(step, lambda: len(steps) < n)
        return [((a - 600_000.0) * 1000, (b - 600_000.0) * 1000) for a, b in steps]

    return run


def _starts(steps):
    return [start for start, _ in steps]


def _rests(steps):
    """From the end of each step to the start of the next."""
    return [after[0] - before[1] for before, after in pairwise(steps)]


def test_late_wake_ups_do_not_lower_the_rate(paced):
    """macOS wakes 2 to 3 ms late: sleeping what is left of each period ran 10 ms at 13."""
    starts = _starts(paced(101, default_late=3.0))
    assert (starts[-1] - starts[0]) / 100 == pytest.approx(10.0, abs=0.05)


def test_one_very_late_wake_up_is_not_made_up_for_at_once(paced):
    """A step right after another reads the same input again, and a device may miss it."""
    steps = paced(6, late={0: 9.5})
    assert min(_rests(steps)) >= 5.0 - 1e-6
    # One shorter period, then the usual ones: the lateness is not carried along.
    assert np.diff(_starts(steps)[2:]) == pytest.approx([10.0] * 3, abs=1e-3)


def test_a_late_step_that_also_ran_long_still_rests_until_its_period_ends(paced):
    """Woken 5 ms late, 6 ms of waiting for a device: the next step must not follow at once,
    where sleeping what is left of the period would have waited 4 ms."""
    steps = paced(6, late={0: 5.0}, work={1: 6.0})
    assert _rests(steps)[1] == pytest.approx(4.0, abs=1e-3)


def test_periods_lost_to_a_slow_step_are_dropped(paced):
    starts = _starts(paced(8, work={2: 55.0}))
    assert np.diff(starts) == pytest.approx([10, 10, 55, 10, 10, 10, 10], abs=1e-3)


def test_a_late_idle_poll_does_not_cause_two_quick_steps(paced):
    """The step's own period may change, as the predict loop's does when it starts."""
    steps = paced(6, period=lambda i: 10.0 if i == 0 else 20.0, late={0: 25.0})
    assert min(_rests(steps)[1:]) >= 10.0 - 1e-6


def test_a_step_without_a_period_is_not_capped(paced):
    assert _rests(paced(20, period=0.0)) == pytest.approx([0.0] * 19, abs=1e-6)


def test_a_numpy_rate_keeps_the_pause(paced):
    """float32 cannot hold a clock reading to the millisecond after days of uptime."""
    starts = _starts(paced(50, cast=np.float32))
    assert np.diff(starts) == pytest.approx([10.0] * 49, abs=0.01)


@pytest.mark.parametrize(("share", "cap"), [(1 / 4, 0.005), (1 / 2, 0.010)])
def test_steps_are_even_when_sleeps_wake_late(monkeypatch, share, cap):
    """What macOS does to every sleep, at the two levels it gives an app in use. It moves an
    app from one to the other on its own. One sleep per step was late by 5 or 10 ms here."""
    clock, starts = [600_000.0], []

    def sleep(seconds):
        clock[0] += seconds + min(share * seconds, cap)

    def step():
        starts.append((clock[0] - 600_000.0) * 1000)
        clock[0] += 0.001
        return 0.030

    fake = SimpleNamespace(perf_counter=lambda: clock[0], sleep=sleep)
    monkeypatch.setattr("myogestic._pacing.time", fake)
    monkeypatch.setattr("myogestic._pacing._FIRST_SLEEP", 2 / 3)  # on every platform, here
    run_paced(step, lambda: len(starts) < 20)
    assert starts == pytest.approx([31.0 * i for i in range(20)], abs=0.6)
