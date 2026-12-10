"""Real-time signal viewer.

The public widget is intentionally short; plotting/control internals live in
`myogestic.widgets.signals` helper modules so opening this file gives the reader
the widget flow first.

    from myogestic.widgets import SignalViewer

    viewer = SignalViewer("emg")          # construct once

    @app.ui
    def my_ui(ctx):
        viewer.ui(ctx)                     # render each frame
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import TYPE_CHECKING

from imgui_bundle import imgui

from myogestic.widgets.signals._channel_grid import resolve_scope
from myogestic.widgets.signals._controls import (
    render_channel_controls,
    render_controls,
    render_display_window,
)
from myogestic.widgets.signals._plot import render_plot
from myogestic.widgets.signals._scan import _disconnected_ui
from myogestic.widgets.signals._state import (
    build_signal_frame,
    get_viewer_state,
    resolve_enabled,
)

if TYPE_CHECKING:
    from myogestic.core import Context


class SignalViewer:
    """Real-time multi-channel signal viewer.

    Construct once with the stable config, then call [`ui`][] with the
    live ``ctx`` each frame. Includes decimation, pause, a lockable Y
    range, visual-only display filters, a spatial channel picker, stats,
    stream retargeting, and label markers. Hovering a trace names it.

    The plot takes the whole tile but a narrow rail on its right, which holds
    the title, the sample rate and the controls. Lane names and the time span
    are drawn over the trace rather than beside it.

    Parameters
    ----------
    stream_name
        The stable widget ID / stream to view. When ``selectable=True``,
        the user may switch the active stream from the UI — each stream's
        channel selection is tracked separately and restored when the user
        switches back.
    widget_id
        Explicit state / ImGui id scope. Defaults to ``stream_name``. Give each
        viewer its OWN id to show one stream through several panels (e.g. one
        per electrode grid) — otherwise they share a single state and render
        identically. Pair with ``channel_scope`` to give each its own channels,
        and prefer a stable, unique string (grid labels can repeat).
    exclude
        Stream names omitted from the selectable viewer, such as target feedback.
    channel_scope
        The columns this viewer may **ever** show — a hard restriction, unlike
        ``initial_channels`` (which only seeds the opening selection). All /
        None / Invert, the ``N/total`` count, the channel grid and
        shift-click ranges are all bounded by it, so a per-electrode-grid panel
        stays its own array however the user clicks. ``None`` (default) is
        unrestricted; an explicit scope that matches no valid column renders
        "no channels in scope" rather than quietly widening back to the whole
        stream. Positional, so with ``selectable=True`` it is re-applied
        (clamped) to whichever stream is shown. Note it also drives the default
        selection: a 64-channel scope opens on its first 16 unless you pass
        ``initial_channels`` too.
    title
        The name at the top of the rail. Defaults to the stream's name. Set it
        per panel when several viewers share a stream, or every tile reads alike,
        and keep it short: the rail truncates it, and its tooltip has the whole.
    show_connect
        Offer a Connect button in the empty state while the stream is detached.
        Turn it **off** in an app where another widget owns connecting — a
        `StreamPanel` or a `DevicePicker` — or the app ends up with two controls
        named Connect that do different things: this one attaches whatever
        source the stream already holds, a picker's builds a new one from its
        dropdown. They agree only until somebody changes the dropdown.

        Left on by default: an app that is just `App` + `Stream` + a viewer has
        no other way to attach, and nothing attaches on its own.
    stream_type
        The LSL type (``"EMG"``, ``"EEG"`` …) of the other streams the empty state
        offers next to the app's own. ``None`` (default) takes the type the scan
        reports for the app's stream, and offers every stream when it cannot tell.
        Set it when the network carries many outlets of other kinds — a Virtual
        Hand link publishes one per control — so stepping does not wade through them.
    show_controls
        Whether the rail carries the controls (default ``True``). ``False`` leaves
        it with only the title and the sample rate: a tile to watch, not to adjust.
        Fixed for the viewer's life; nothing in the panel toggles it.
    show_title
        Whether the rail starts with the title and the sample rate (default
        ``True``). Pass ``False`` inside a tab or a titled container that already
        names the panel. With ``show_controls=False`` too there is no rail at all
        and the plot takes the whole tile. A detached stream's empty state puts
        the title in a row above it instead.
    n_pixels
        Optional hard cap on the points drawn per channel. ``None`` (default)
        means no cap — draw density tracks the plot width via the runtime
        "Detail" slider, which is the normal control. Set it only to force a
        ceiling (e.g. a slow machine with very high channel counts).
    scale_mode
        ``"auto"`` to follow the signal, ``"manual"`` to open locked on
        ``y_range``. The toolbar's lock button switches between them.
    window_s
        The *initial* display window in seconds — the user can still drag
        the slider afterwards. Defaults to 5 s. The stream's ``buffer_ms``
        must be at least this large.
    initial_channels
        Which channels open enabled, e.g. ``range(16)`` for "the first
        16" — do not pass a bare ``int`` (ambiguous with a single channel
        index). It seeds only the very first selection this viewer resolves;
        a different stream later shown through a ``selectable`` viewer falls
        back to the ``None`` policy. Once a selection exists (here or
        restored from a prior visit), the user's own toggle edits are never
        overwritten. ``None`` (default) falls back to
        `resolve_initial`'s
        policy: every channel when ``n_channels <= 32``, else the first 16.

    Examples
    --------
    >>> from myogestic.widgets import SignalViewer
    >>> viewer = SignalViewer("emg", selectable=True)
    >>> viewer.ui(ctx)
    """

    def __init__(
        self,
        stream_name: str,
        *,
        size: tuple[float, float] = (-1, -1),
        n_pixels: int | None = None,
        channel_height: float = 0.0,
        show_diagnostics: bool = False,
        show_connect: bool = True,
        stream_type: str | None = None,
        selectable: bool = False,
        exclude: Iterable[str] = (),
        scale_mode: str = "auto",
        y_range: tuple[float, float] = (-1.0, 1.0),
        show_markers: bool = False,
        window_s: float = 5.0,
        initial_channels: Iterable[int] | None = None,
        widget_id: str | None = None,
        title: str | None = None,
        show_controls: bool = True,
        show_title: bool = True,
        channel_scope: Iterable[int] | None = None,
    ) -> None:
        self._stream_name = stream_name
        # Snapshot the scope: `Iterable` admits a generator, and this is re-read
        # every frame — a lazy one would be exhausted after the first. Order is
        # kept because the default selection takes a prefix of it.
        self._channel_scope = None if channel_scope is None else tuple(channel_scope)
        self._widget_id = widget_id
        self._title = title
        self._show_controls = show_controls
        self._show_title = show_title
        self._show_connect = show_connect
        self._stream_type = stream_type
        self._size = size
        self._n_pixels = n_pixels
        self._channel_height = channel_height
        self._show_diagnostics = show_diagnostics
        self._selectable = selectable
        self._excluded = frozenset(exclude)
        self._scale_mode = scale_mode
        self._y_range = y_range
        self._show_markers = show_markers
        self._window_s = window_s
        self._initial_channels = initial_channels

    def ui(self, ctx: Context) -> None:
        """Render the viewer. Call once per frame inside ``@app.ui``."""
        stream_name = self._stream_name
        # Everything below keys off `wid` (state dict + every ImGui id), while the
        # STREAM is looked up by `stream_name` — so N viewers can share one stream
        # (a panel per electrode grid) without sharing each other's state.
        wid = self._widget_id or stream_name
        v = get_viewer_state(
            ctx,
            wid,
            n_pixels=self._n_pixels,
            scale_mode=self._scale_mode,
            y_range=self._y_range,
            show_markers=self._show_markers,
            window_s=self._window_s,
            stream_name=stream_name,
            show_controls=self._show_controls,
        )
        active_stream = v.selected_stream or stream_name
        if active_stream in self._excluded:
            active_stream = stream_name
            v.selected_stream = stream_name
        stream = ctx.streams.get(active_stream)

        connected = stream is not None and stream.status == "connected" and stream.info is not None
        n_channels = stream.info.n_channels if connected else 0
        scope = resolve_scope(self._channel_scope, n_channels)
        enabled = (
            resolve_enabled(v, active_stream, n_channels, self._initial_channels, scope)
            if connected
            else set()
        )
        rail = render_controls(
            ctx,
            wid,
            active_stream,
            stream,
            v,
            self._selectable,
            enabled,
            scope,
            title=self._title,
            show_title=self._show_title,
            exclude=self._excluded,
        )
        if stream is None:
            imgui.text(f"{active_stream}: not found")
            return
        if not connected:
            _disconnected_ui(
                active_stream,
                stream,
                show_connect=self._show_connect,
                stream_type=self._stream_type,
            )
            return
        if not scope:
            imgui.text_disabled(f"{active_stream}: no channels in scope (stream has {n_channels})")
            if v.show_controls:
                render_display_window(wid, stream, v, None, enabled, self._show_diagnostics)
            return

        hovered_ch = -1
        if v.show_controls:
            _, _, hovered_ch = render_channel_controls(wid, stream, v, n_channels, scope)
        v.last_hovered = hovered_ch

        frame = build_signal_frame(stream, v, enabled)
        if frame is None:
            imgui.text_disabled(f"{active_stream}: waiting for samples")
            if v.show_controls:
                render_display_window(wid, stream, v, None, enabled, self._show_diagnostics)
            return

        ch_names = stream.info.channel_names

        # `render_plot` derives per-channel ranges from the drawn trace itself
        # (`resolve_channel_ranges`), so none need to be precomputed here.
        channel_ranges = None

        if enabled:
            # A positive width is the caller's to keep; an auto width leaves the rail its room.
            width = self._size[0] if self._size[0] > 0 else self._size[0] - rail
            render_plot(
                ctx=ctx,
                stream_name=wid,
                stream=stream,
                v=v,
                frame=frame,
                channel_ranges=channel_ranges,
                enabled=enabled,
                ch_names=ch_names,
                hovered_ch=hovered_ch,
                size=(width, self._size[1]),
                channel_height=self._channel_height,
            )
        else:
            imgui.text(
                "No channels shown. Pick some under Channels."
                if v.show_controls
                else "No channels shown."
            )

        if v.show_controls:
            render_display_window(wid, stream, v, frame, enabled, self._show_diagnostics)


__all__ = ["SignalViewer"]
