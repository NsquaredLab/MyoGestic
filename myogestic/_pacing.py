"""The pacing shared by the framework's fixed-rate daemon threads."""

from __future__ import annotations

import sys
import time
from collections.abc import Callable

# macOS wakes a sleep late to save power: by up to a quarter of its length, or up to half, as it
# sees fit. Sleeping two thirds of a wait, which the longer delay turns into all of it, and then
# the rest is late by half a millisecond at most instead of up to 10, for one or two more
# wake-ups. Linux wakes 0.3 ms late, so there one sleep does.
_FIRST_SLEEP = 2 / 3 if sys.platform == "darwin" else 1.0


def _sleep_until(deadline: float) -> None:
    """Sleep until ``deadline`` on the `time.perf_counter` clock."""
    while (left := deadline - time.perf_counter()) > 0:
        time.sleep(left if left < 0.001 else left * _FIRST_SLEEP)


def run_paced(step: Callable[[], float], running: Callable[[], bool]) -> None:
    """Call ``step`` until ``running`` is false, sleeping what each call returns in between.

    ``step`` returns the seconds left of its own period, 0 once it has used them up.

    The sleep ends at a deadline: a late wake-up (5 ms while another Python thread is busy)
    shortens the next sleep instead of lowering the rate. It is never cut below half a period,
    or below what ``step`` returned if that is less, so two steps do not run back to back
    because one was late. Periods lost to a slow step are dropped, not made up for.
    """
    deadline = time.perf_counter()
    while running():
        started = time.perf_counter()
        # A NumPy float32 would round the deadline to tens of ms after days of uptime.
        delay = float(step())
        now = time.perf_counter()
        period = now - started + delay
        deadline = max(now + min(delay, period / 2), deadline + period)
        _sleep_until(deadline)
