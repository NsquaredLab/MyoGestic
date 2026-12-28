"""The pacing shared by the framework's fixed-rate daemon threads."""

from __future__ import annotations

import time
from collections.abc import Callable


def run_paced(step: Callable[[], float], running: Callable[[], bool]) -> None:
    """Call ``step`` until ``running`` is false, sleeping what each call returns in between.

    ``step`` returns the seconds left of its own period, 0 once it has used them up.

    The sleep ends at a deadline: one that wakes late (2 to 3 ms on macOS) shortens the next
    sleep instead of lowering the rate. It is never cut below half a period, or below what
    ``step`` returned if that is less, so two steps do not run back to back because one was
    late. Periods lost to a slow step are dropped, not made up for.
    """
    deadline = time.perf_counter()
    while running():
        started = time.perf_counter()
        # A NumPy float32 would round the deadline to tens of ms after days of uptime.
        delay = float(step())
        now = time.perf_counter()
        period = now - started + delay
        deadline = max(now + min(delay, period / 2), deadline + period)
        if deadline > now:
            time.sleep(deadline - now)
