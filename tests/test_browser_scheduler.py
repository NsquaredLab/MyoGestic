"""The browser's per-frame scheduler keeps each step's rate, on a fake clock."""

from itertools import pairwise
from types import SimpleNamespace

import pytest

from myogestic import _browser


@pytest.mark.parametrize(("hz", "expected"), [(32, 32), (50, 50), (100, 60)])
def test_a_step_keeps_its_rate_between_frames(monkeypatch, hz, expected):
    """At 60 frames a second a 50 Hz step is due between two frames. Counting the next period
    from the frame it ran in, not from when it was due, gave 30 Hz."""
    clock = [100.0]
    monkeypatch.setattr(_browser, "time", SimpleNamespace(monotonic=lambda: clock[0]))
    scheduler, calls = _browser._BrowserScheduler(), []

    def step():
        calls.append(clock[0])
        clock[0] += 0.001  # the step's own work, which its delay already leaves out
        return 1 / hz - 0.001

    scheduler.register(step)
    for frame in range(600):
        clock[0] = 100.0 + frame / 60
        scheduler.tick_all()
    assert len(calls) / 10 == pytest.approx(expected, abs=0.3)


@pytest.mark.parametrize("jitter", [0.001, 0.004])
@pytest.mark.parametrize("hz", [58, 60, 61, 75])
def test_a_step_near_the_frame_rate_runs_on_nearly_every_frame(monkeypatch, hz, jitter):
    """Frames come a little early or late. A step due just after one frame must not wait for
    a full period again at the next, which halved the rate."""
    clock = [100.0]
    monkeypatch.setattr(_browser, "time", SimpleNamespace(monotonic=lambda: clock[0]))
    scheduler, calls = _browser._BrowserScheduler(), []

    def step():
        calls.append(clock[0])
        clock[0] += 0.001
        return 1 / hz - 0.001

    scheduler.register(step)
    for frame in range(600):
        clock[0] = 100.0 + round(frame / 60 + (jitter if frame % 2 else 0.0), 4)
        scheduler.tick_all()
    assert len(calls) / 10 > 0.95 * min(hz, 60)


def test_a_step_that_failed_rests_for_a_second(monkeypatch, capsys):
    """Also when it ran late."""
    clock = [0.0]
    monkeypatch.setattr(_browser, "time", SimpleNamespace(monotonic=lambda: clock[0]))
    scheduler, calls = _browser._BrowserScheduler(), []

    def step():
        calls.append(clock[0])
        raise RuntimeError("no device")

    scheduler.register(step)
    for t in (0.98, 1.0, 1.02, 1.5, 1.97, 1.99):
        clock[0] = t
        scheduler.tick_all()
    assert calls == [0.98, 1.99]
    assert "no device" in capsys.readouterr().err


@pytest.mark.parametrize("delay", [0.1, 1.0])
def test_a_hidden_tab_is_not_caught_up(monkeypatch, delay):
    """The minute it missed gives one call too many, not one per frame."""
    clock = [100.0]
    monkeypatch.setattr(_browser, "time", SimpleNamespace(monotonic=lambda: clock[0]))
    scheduler, calls = _browser._BrowserScheduler(), []
    scheduler.register(lambda: calls.append(clock[0]) or delay)
    for start in (100.0, 160.0):  # a minute in the background in between
        for frame in range(180):
            clock[0] = start + frame / 60
            scheduler.tick_all()
    back = [t for t in calls if t >= 160.0]
    assert back[0] == 160.0
    assert min(b - a for a, b in pairwise(back[1:])) > delay - 2 / 60
    assert len(back) <= 3 / delay + 1
