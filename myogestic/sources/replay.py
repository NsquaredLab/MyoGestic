"""Replay source — plays a recorded session back as if it were a live stream."""

from __future__ import annotations

import time
from pathlib import Path

import numpy as np

from myogestic.session import Session, open_session_store
from myogestic.stream import StreamInfo


class ReplaySource:
    """Replays a recorded session as if it were a live stream.

    Accepts either a folder-format session or a `.mg.zip` archive —
    delegates to `open_session_store` so both layouts work transparently.

    Parameters
    ----------
    session_path
        Session folder or ``.mg.zip`` archive to read.
    stream_name
        Which recorded stream to replay. `connect` raises `ValueError` listing
        what the session does contain if this is not one of them.
    speed
        Playback rate multiplier. ``1.0`` replays in real time; ``2.0`` is twice
        as fast, ``0.5`` half. Only the pacing changes — every sample is still
        delivered.

    Examples
    --------
    >>> from myogestic import Stream
    >>> from myogestic.sources import ReplaySource
    >>> source = ReplaySource("sessions/demo.mg.zip", "emg")
    >>> stream = Stream("emg", source, window_ms=1000)
    """

    def __init__(self, session_path: str, stream_name: str, speed: float = 1.0):
        self._path = Path(session_path)
        self._stream_name = stream_name
        self._speed = float(speed)  # a NumPy float32 would round the clock in `read`
        self._pos = 0
        self._last_read_time: float | None = None  # None until the first read
        self._chunk_size = 64
        self._session: Session | None = None

    def connect(self) -> StreamInfo:
        """Open the recorded session and return its [`StreamInfo`][].

        Raises [`ValueError`][] if the requested stream name is not
        present in the session.
        """
        sess = open_session_store(self._path)
        # Hold the session: reads are lazy off its zarr/ZipStore, so it must stay
        # open until disconnect() — and we must close it there, or the
        # .mg.zip stays locked on Windows.
        self._session = sess
        if self._stream_name not in sess.stores:
            sess.close()
            self._session = None
            raise ValueError(
                f"Stream {self._stream_name!r} not in session "
                f"{self._path} (have: {list(sess.stores)})"
            )
        self._data = sess.stores[self._stream_name]
        self._ts = sess.ts_stores[self._stream_name]
        info = sess.stream_info(self._stream_name)
        self._fs = info.fs
        self._last_read_time = None
        return info

    def read(self) -> tuple[np.ndarray | None, np.ndarray | None]:
        """Return the next recorded chunk, paced to wall-clock time x ``speed``.

        Returns ``(None, None)`` when no samples are due yet; loops back
        to the start of the recording once the end is reached.
        """
        now = time.perf_counter()
        session, last = self._session, self._last_read_time
        rate = self._fs * self._speed
        if last is None:
            owed = float(self._chunk_size)
        else:
            # A second's worth at most: the replay pauses in a longer stall. Two samples at
            # least, for a stream slower than that.
            owed = min((now - last) * rate, max(rate, 2.0))
        total = self._data.shape[0]
        if session is None or owed < 1 or total == 0:
            return None, None

        start = self._pos if self._pos < total else 0  # loop
        end = min(start + int(owed), total)
        data = np.array(self._data[start:end])
        ts = np.array(self._ts[start:end])
        if self._session is not session:  # reconnected on another thread meanwhile
            return None, None
        self._pos = end
        # What was owed and not returned, down to a part of a sample, counts towards the next
        # read. The first chunk is extra.
        self._last_read_time = now if last is None else now - (owed - len(data)) / rate
        return data, ts

    def disconnect(self) -> None:
        """Close the session and rewind the replay position.

        Closing releases the ``ZipStore`` — on Windows an open handle keeps the
        ``.mg.zip`` locked, so the file couldn't be deleted or re-recorded
        until the source was garbage-collected.
        """
        if self._session is not None:
            self._session.close()
            self._session = None
        self._pos = 0
