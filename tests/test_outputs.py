"""Test the Output base class send-thread pattern and LSLOutlet."""

import threading
import time
from types import SimpleNamespace

import numpy as np
import pytest
from mne_lsl.lsl import StreamInlet, resolve_streams

from myogestic.outputs import Outlet
from myogestic.outputs.lsl import LSLOutlet


class RecordingOutlet(Outlet):
    """Test double that records every _send call."""

    def __init__(self, hz: float = 50):
        self.sent: list[np.ndarray] = []
        self._send_event = threading.Event()
        super().__init__(hz=hz)

    def _send(self, data: np.ndarray) -> None:
        self.sent.append(data.copy())
        self._send_event.set()


def test_output_send_loop_calls_send():
    """push() stores data, send thread picks it up and calls _send()."""
    out = RecordingOutlet(hz=100)
    assert out._latest is None
    assert len(out.sent) == 0

    data = np.array([1.0, 2.0, 3.0])
    out.push(data)

    # Wait for at least one _send call
    assert out._send_event.wait(timeout=2.0), "_send was never called"
    assert len(out.sent) >= 1
    np.testing.assert_array_equal(out.sent[0], data)

    out.stop()


def test_output_send_loop_runs_at_hz():
    """Verify the send thread fires roughly at the requested rate."""
    out = RecordingOutlet(hz=50)
    out.push(np.array([1.0]))
    time.sleep(0.2)  # 50 Hz => ~10 calls in 200ms

    count = len(out.sent)
    assert count >= 5, f"Expected >=5 sends in 200ms at 50Hz, got {count}"
    assert count <= 20, f"Expected <=20 sends in 200ms at 50Hz, got {count}"

    out.stop()


def test_output_keeps_hz_when_sleep_wakes_late(monkeypatch):
    """A late wake-up must not lengthen every period: macOS wakes 2 to 3 ms late, which turned
    `hz=100` into 83 sends a second. `test_pacing.py` covers the gaps between sends."""
    clock = [0.0]
    starts: list[float] = []

    def late_sleep(seconds: float) -> None:
        clock[0] += seconds + 0.003

    fake_time = SimpleNamespace(perf_counter=lambda: clock[0], sleep=late_sleep)
    monkeypatch.setattr("myogestic.outputs.outlet.time", fake_time)
    monkeypatch.setattr("myogestic._pacing.time", fake_time)

    class Paced(Outlet):
        def _send(self, data):
            starts.append(clock[0])
            clock[0] += 0.001
            if len(starts) == 101:
                self._running = False

    out = Paced(hz=100)
    out.push(np.zeros(1))
    out._thread.join(timeout=5.0)
    assert not out._thread.is_alive()
    assert len(starts) == 101
    assert (starts[-1] - starts[0]) / 100 == pytest.approx(0.01, abs=0.0001)


def test_output_push_overwrites():
    """Later push() replaces earlier data atomically."""
    out = RecordingOutlet(hz=20)
    out.push(np.array([1.0]))
    time.sleep(0.15)
    out.push(np.array([99.0]))
    time.sleep(0.15)

    # The last few sends should contain 99.0
    last = out.sent[-1]
    np.testing.assert_array_equal(last, np.array([99.0]))

    out.stop()


def test_output_no_send_without_push():
    """If nothing is pushed, _send is never called."""
    out = RecordingOutlet(hz=100)
    time.sleep(0.1)
    assert len(out.sent) == 0
    out.stop()


def test_output_send_exception_does_not_crash():
    """An exception in _send must not kill the send thread."""

    class FailOnceOutlet(Outlet):
        def __init__(self):
            self.call_count = 0
            self._survived = threading.Event()
            super().__init__(hz=100)

        def _send(self, data):
            self.call_count += 1
            if self.call_count == 1:
                raise ValueError("boom")
            self._survived.set()

    out = FailOnceOutlet()
    out.push(np.array([1.0]))
    assert out._survived.wait(timeout=2.0), "Send thread died after exception"
    assert out.call_count >= 2
    out.stop()


def test_output_logs_first_error_per_kind(caplog):
    """First send-loop exception of a given (class, message) is logged at
    WARNING; subsequent identical errors are suppressed so a noisy
    disconnect does not flood the log."""
    import logging

    class AlwaysFails(Outlet):
        def __init__(self):
            self.call_count = 0
            super().__init__(hz=200)

        def _send(self, data):
            self.call_count += 1
            raise ValueError("device unplugged")

    out = AlwaysFails()
    with caplog.at_level(logging.WARNING, logger="myogestic.outputs"):
        out.push(np.array([1.0]))
        time.sleep(0.2)  # enough for many _send attempts
    out.stop()

    assert out.call_count >= 2, "send loop did not retry after first failure"
    matching = [r for r in caplog.records if "device unplugged" in r.getMessage()]
    assert len(matching) == 1, f"expected exactly one WARNING per error kind, got {len(matching)}"


def test_lsl_outlet_rejects_wrong_shape(caplog):
    """A wrong-shape push surfaces ValueError via the dedup logger
    (instead of silently dropping the sample)."""
    import logging

    out = LSLOutlet("TestControl_BadShape", n_channels=3, hz=200)
    with caplog.at_level(logging.WARNING, logger="myogestic.outputs"):
        out.push(np.array([1.0, 2.0]))  # wrong: 2 != n_channels=3
        time.sleep(0.2)
    out.stop()

    matching = [r for r in caplog.records if "expected 1-D vector of length 3" in r.getMessage()]
    assert matching, "wrong-shape push did not produce the expected warning"


def test_lsl_outlet_roundtrip():
    """LSLOutlet push -> LSL network -> StreamInlet receive."""
    out = LSLOutlet("TestControl", n_channels=3, hz=50)

    # Receive side
    streams = resolve_streams(timeout=5.0, name="TestControl")
    assert len(streams) > 0, "LSLOutlet stream not found"
    inlet = StreamInlet(streams[0])

    out.push(np.array([1.0, 2.0, 3.0]))
    time.sleep(0.2)

    samples, _ = inlet.pull_chunk(timeout=1.0)
    assert len(samples) > 0, "No samples received from LSLOutlet"
    # Last sample should match pushed data
    np.testing.assert_allclose(samples[-1], [1.0, 2.0, 3.0], atol=1e-6)

    inlet.close_stream()
    out.stop()


def test_flush_sends_immediately():
    """The paced loop would not have sent this for another 100 seconds."""
    out = RecordingOutlet(hz=0.01)
    out.push(np.array([1.0, 2.0]))
    before = len(out.sent)
    out.flush()
    assert len(out.sent) == before + 1
    out.stop()


def test_flush_before_any_push_does_nothing():
    out = RecordingOutlet(hz=0.01)
    out.flush()
    assert out.sent == []
    out.stop()


def test_flush_after_stop_still_sends():
    """Teardown order must not decide whether a neutral frame reaches the wire."""
    out = RecordingOutlet(hz=0.01)
    out.push(np.array([0.0, 0.0]))
    before = len(out.sent)
    out.stop()
    out.flush()
    assert len(out.sent) == before + 1


def test_flush_survives_a_dead_transport():
    """A flush runs from a cleanup hook, where a raise would mask the real exit."""

    class Broken(Outlet):
        def _send(self, data: np.ndarray) -> None:
            raise OSError("transport closed")

    out = Broken(hz=0.01)
    out.push(np.array([1.0]))
    out.flush()  # logged once, not raised
    out.stop()


def test_a_stopped_lsl_outlet_releases_the_stream():
    """`stop` must drop the StreamOutlet, not just stop the thread feeding it.

    liblsl keeps a stream discoverable for as long as its `StreamOutlet` object is
    alive, not for as long as something pushes to it. A stopped-but-live outlet shares
    its ``source_id`` with whatever replaced it, so a consumer sees two valid producers
    of one stream and may resolve the dead one — reading a channel layout that no longer
    matches. Rebuilding a control map is what creates the second one.

    Asserted through a weak reference rather than by re-resolving the stream: discovery
    is asynchronous and this repo already carries one LSL test that is flaky under load.
    The object being collected is the fact that matters — liblsl tears the stream down
    with it — and it is deterministic.
    """
    import weakref

    from myogestic.outputs import LSLOutlet

    outlet = LSLOutlet(name="test_release", n_channels=3, hz=32.0)
    handle = weakref.ref(outlet._outlet)
    assert handle() is not None, "nothing was constructed to release"

    outlet.stop()

    assert outlet._outlet is None, "stop kept the outlet alive"
    assert handle() is None, "the StreamOutlet outlived stop — the stream stays up"


def test_sending_after_stop_does_not_raise():
    """The send thread checks `_running` between ticks, so one tick can be in flight."""
    import numpy as np

    from myogestic.outputs import LSLOutlet

    outlet = LSLOutlet(name="test_after_stop", n_channels=3, hz=32.0)
    outlet.stop()
    outlet._send(np.zeros(3, dtype=np.float32))  # must be a no-op, not a traceback


def test_no_older_value_is_sent_after_a_flush():
    """Stop pushes rest and flushes it. A send already waiting for its device used to finish
    afterwards, which left the device on the old command."""
    entered, go_on, sent = threading.Event(), threading.Event(), []
    flushing = threading.Event()

    class Slow(Outlet):
        def flush(self):
            flushing.set()
            super().flush()

        def _send(self, data):
            if data[0] == 1.0 and not entered.is_set():
                entered.set()
                go_on.wait(5.0)
            sent.append(float(data[0]))

    out = Slow(hz=50)
    out.push(np.array([1.0]))
    assert entered.wait(5.0)

    def stop():
        out.push(np.array([0.0]))
        out.flush()
        out.stop()

    stopping = threading.Thread(target=stop)
    stopping.start()
    assert flushing.wait(5.0)
    stopping.join(0.1)  # long enough to overtake the waiting send, if it can
    go_on.set()
    stopping.join(5.0)
    out._thread.join(5.0)
    assert not stopping.is_alive() and not out._thread.is_alive()
    assert sent[0] == 1.0
    assert set(sent[1:]) == {0.0}
