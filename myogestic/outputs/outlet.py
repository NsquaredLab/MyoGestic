"""The [`Outlet`][] base class — the send-side counterpart to ``Source``.

[`LSLOutlet`][myogestic.outputs.LSLOutlet] subclasses this; so does any sink you
write for a transport of your own.

This is a *paced sender*, not a way to drive a device. Anything that moves is a
[`myogestic.controls.Target`][] — three methods, and the control map's declared
ranges, clamping and rest-on-teardown come with it. A target may write *through*
one of these: [`myogestic.remote.RemoteTarget`][] builds one
[`LSLOutlet`][myogestic.outputs.LSLOutlet] per control it drives.
"""

from __future__ import annotations

import logging
import sys
import threading
import time

import numpy as np

from myogestic._pacing import run_paced

log = logging.getLogger("myogestic.outputs")

# Pyodide reports sys.platform == "emscripten" and forbids OS threads.
# When detected, the send loop runs as an asyncio task on the browser
# event loop instead of a daemon thread.
_IS_BROWSER = sys.platform == "emscripten"


class Outlet:
    """Base class for "send the latest pushed vector at ``hz``" outputs.

    Subclass to define a new transport: override `_send` with the
    actual write (LSL `push_sample`, UDP `sendto`, serial `write`, gRPC
    RPC, ...). The base class handles everything else:

    - A daemon **output thread** is started in ``__init__`` and runs
      for the lifetime of the outlet. Each tick it reads the latest
      pushed vector and calls `_send`.
    - [`push`][] is the caller-facing API: write the latest value to
      an atomic slot (CPython's GIL guarantees atomic reference
      assignment). It is **latest-wins, not queued** - if you push
      faster than ``hz``, intermediate values are overwritten and
      never sent.
    - Exceptions raised by `_send` are caught, deduplicated per
      ``(error class, message)`` pair, and logged once. A flapping
      destination logs one line per failure mode and the send thread
      keeps running.

    Subclassing checklist:

    1. Call ``super().__init__(hz=...)`` from your ``__init__`` (after
       opening the underlying socket / serial port / channel - the
       send thread starts immediately).
    2. Implement ``_send(self, data: np.ndarray) -> None``. Treat
       ``data`` as read-only; validate shape; raise on misuse rather
       than silently mis-sending.
    3. Override [`stop`][] if you need to close a resource (see
       [`LSLOutlet.stop`][myogestic.outputs.LSLOutlet.stop] for an example).

    Outputs are **user-owned**: instantiate them at module scope, call
    ``.push(data)`` from inside ``@pipeline.predict``. Do not register
    them with ``App``; the framework does not track them.

    Parameters
    ----------
    hz
        Send rate of the daemon thread in Hz, kept on average: after a late
        send the next one follows sooner, though a quick send is always
        followed by at least half a period of rest. Default 50. Tune to match
        your destination's appetite - LSL subscribers handle high rates well,
        a serial UART or a gRPC server may not.

    Examples
    --------
    >>> from myogestic.outputs import Outlet
    >>> import socket, numpy as np
    >>>
    >>> class MyOutlet(Outlet):
    ...     def __init__(self, addr, hz=50):
    ...         self._sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    ...         self._addr = addr
    ...         super().__init__(hz=hz)
    ...     def _send(self, data):
    ...         self._sock.sendto(data.astype(np.float32).tobytes(),
    ...                           self._addr)
    """

    def __init__(self, hz: float = 50):
        self._latest: np.ndarray | None = None
        self._hz = hz
        self._running = True
        # One send at a time, so a flush cannot be followed by an older value.
        self._send_lock = threading.Lock()
        # Dedup key per (exception class name, str(exception)).
        self._seen_send_errors: set[tuple[str, str]] = set()
        if _IS_BROWSER:
            # Pyodide: no threads, and asyncio tasks don't dispatch while
            # immapp.run blocks Python. Register one step with the
            # per-frame scheduler that the App's GUI callback ticks.
            from myogestic._browser import register

            register(lambda: self._send_step() if self._running else 1.0)
        else:
            self._thread = threading.Thread(target=self._send_loop, daemon=True)
            self._thread.start()

    def push(self, data: np.ndarray) -> None:
        """Set the latest-value slot. Atomic; latest-wins; non-blocking.

        Call from inside ``@pipeline.predict``. The send thread picks
        the value up on its next tick. If you push faster than ``hz``,
        intermediate values are dropped.
        """
        self._latest = data  # GIL guarantees atomic ref assignment

    def _send_step(self) -> float:
        """Run one send-loop iteration and return seconds-to-sleep.

        Shared by the threaded and async loop variants; only the pacing
        primitive differs at the call site.
        """
        t_start = time.perf_counter()
        with self._send_lock:
            if self._latest is not None:
                try:
                    self._send(self._latest)
                except Exception as e:
                    # Never crash the send loop.
                    key = (type(e).__name__, str(e))
                    if key not in self._seen_send_errors:
                        self._seen_send_errors.add(key)
                        log.warning(
                            "%s.send failed: %s: %s",
                            type(self).__name__,
                            type(e).__name__,
                            e,
                        )
        elapsed = time.perf_counter() - t_start
        return max(0.0, (1.0 / self._hz) - elapsed)

    def _send_loop(self) -> None:
        """Daemon-thread variant."""
        run_paced(self._send_step, lambda: self._running)

    def _send(self, data: np.ndarray) -> None:
        """Transport-specific write. Override in subclass.

        Called by the send thread every ``1/hz`` seconds with the
        latest pushed vector. Raise on misuse (wrong shape, wrong
        dtype) - the base class will log the first occurrence per
        ``(error class, message)`` pair and keep the thread running.
        """
        raise NotImplementedError

    def flush(self) -> None:
        """Send the latest pushed value **now**, instead of on the next tick.

        The send loop is paced, so a value pushed immediately before teardown is
        normally never sent at all: the thread is mid-sleep, and [`stop`][] ends the
        loop before it wakes. Anything guaranteeing rest-on-stop - the neutral
        "release everything" frame - must flush rather than push.

        Errors are swallowed and logged exactly as on a normal tick, and a flush
        before the first [`push`][] does nothing. It waits for a send already under way, so
        that one's older value is not written after this one.
        """
        self._send_step()

    def stop(self) -> None:
        """Stop the send thread.

        Subclasses that hold resources (sockets, serial ports) should
        override and call ``super().stop()`` first.
        """
        self._running = False
