from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from imgui_bundle import icons_fontawesome_6 as fa
from imgui_bundle import imgui

from myogestic.widgets.common import (
    ACCENT,
    PALETTE,
    begin_floating,
    begin_popover,
    close_control,
    fit_text,
    hairline,
    mono_font,
    muted,
    panel_header,
    pop_selected,
    primary,
    push_selected,
    segmented,
    ui_px,
)
from myogestic.widgets.signals._channel_grid import (
    describe_channel,
    normalize_layout,
    rect_to_channels,
    reduce_selection,
)
from myogestic.widgets.signals._plot import render_footer
from myogestic.widgets.signals._scan import _scan_panel
from myogestic.widgets.signals._state import _DETAIL_FULL, _DETAIL_MIN, select_stream

if TYPE_CHECKING:
    from myogestic.core import Context
    from myogestic.stream import ChannelGrid, Stream
    from myogestic.widgets.signals._state import SignalFrame, ViewerState


def _slider_label(text: str) -> None:
    """Put a muted label in the Display popup's shared control column."""
    left = imgui.get_cursor_pos_x()
    imgui.align_text_to_frame_padding()
    imgui.text_colored(muted(), text)
    imgui.same_line()
    imgui.set_cursor_pos_x(left + ui_px(80))
    imgui.set_next_item_width(-1)


def _button_width(label: str) -> float:
    """Measure a button using the current font and frame padding."""
    return imgui.calc_text_size(label).x + imgui.get_style().frame_padding.x * 2


def _window_button(label: str, widget_id: str, is_open: bool, size: imgui.ImVec2) -> bool:
    """Toggle a window from the rail, retaining the selected cue while it is open.

    Returns whether the window is open after this frame's click.
    """
    if is_open:
        push_selected()
    clicked = imgui.button(f"{label}##{widget_id}", size)
    if is_open:
        pop_selected()
    return is_open != clicked


#: Frames a rail window is held beside its button: an auto-sizing window, and the
#: auto-sizing list inside the Channels one, each measure their content a frame late.
_SETTLE_FRAMES = 4


def _item_rect() -> tuple[float, float, float, float]:
    """The last item's rect as ``(x0, y0, x1, y1)``."""
    lo, hi = imgui.get_item_rect_min(), imgui.get_item_rect_max()
    return lo.x, lo.y, hi.x, hi.y


def _open_beside(rect: tuple[float, float, float, float] | None, opened_at: int) -> None:
    """Place the next window to the left of a rail button, for its first few frames.

    From a button in the lower half of the app it grows upward, from its bottom
    edge, so it stays inside the app rather than running off the bottom. Held for
    a few frames, while the window measures its content; after that it is yours
    to move.
    """
    if rect is None or imgui.get_frame_count() - opened_at > _SETTLE_FRAMES:
        return
    x0, y0, _, y1 = rect
    vp = imgui.get_main_viewport()
    up = y0 > vp.pos.y + vp.size.y / 2
    gap = imgui.get_style().item_spacing.x
    imgui.set_next_window_pos(
        imgui.ImVec2(x0 - gap, y1 if up else y0),
        imgui.Cond_.always,
        imgui.ImVec2(1.0, 1.0 if up else 0.0),
    )


def _popup_button(
    label: str, widget_id: str, popup_id: str, size: imgui.ImVec2 | None = None
) -> None:
    """Open a popup, retaining the selected cue while it is open."""
    selected = imgui.is_popup_open(popup_id)
    if selected:
        push_selected()
    if imgui.button(f"{label}##{widget_id}", size or imgui.ImVec2(0, 0)):
        imgui.open_popup(popup_id)
    if selected:
        pop_selected()


#: Widest caption under a rail button. The rail's width comes from this, never from a
#: live value, so an easing range or a growing count cannot move the plot's edge.
_RAIL_TEMPLATE = "±888µ"


def rail_width() -> float:
    """Width of the viewer's control rail, fixed by `_RAIL_TEMPLATE` and the font."""
    return _button_width(_RAIL_TEMPLATE)


def _caption(text: str, width: float, *, mono: bool = False) -> None:
    """A muted value centred under the rail button above it, tucked up against it.

    A live number takes the mono face, so it only re-centres when it gains or
    loses a character, not each time a digit changes.
    """
    font = mono_font() if mono else None
    if font is not None:
        imgui.push_font(font, imgui.get_style().font_size_base)
    imgui.set_cursor_pos_y(imgui.get_cursor_pos_y() - imgui.get_style().item_spacing.y + ui_px(2))
    text = fit_text(text, width)
    imgui.set_cursor_pos_x(imgui.get_cursor_pos_x() + (width - imgui.calc_text_size(text).x) / 2)
    imgui.text_colored(muted(), text)
    if font is not None:
        imgui.pop_font()


def render_controls(
    ctx: Context,
    stream_name: str,
    active_stream: str,
    stream: Stream | None,
    v: ViewerState,
    selectable: bool,
    enabled: set[int] | None = None,
    scope: list[int] | None = None,
    *,
    title: str | None = None,
    show_title: bool = True,
    exclude: frozenset[str] = frozenset(),
) -> float:
    """Draw the viewer's chrome; return the width the body must leave free on its right.

    Connected, the chrome is a rail of fixed width flush right: the title and the
    sample rate on top, then one icon button per control with its live value
    captioned underneath. The cursor goes back to where it was, so the plot starts
    at the top left and takes the full height. Otherwise there is no plot to make
    room for, and the title takes a plain row above the empty state.

    Popup ids and every control use ``stream_name``, the viewer's widget id, rather
    than the stream it currently happens to display.
    """
    connected = stream is not None and stream.status == "connected" and stream.info is not None
    enabled = v.channels if enabled is None else enabled
    scope = list(range(stream.info.n_channels)) if scope is None and connected else (scope or [])
    stream_names = [name for name in ctx.streams if name not in exclude]
    picker = selectable and len(stream_names) > 1 and v.show_controls
    name = title or active_stream
    # Keep the cost guard alive whatever is drawn, Display closed included.
    if connected and v.window * stream.info.fs * max(len(enabled), 1) > _ONE_TO_ONE_MAX_POINTS:
        v.one_to_one = False

    if not connected:
        if show_title:
            combo = ui_px(120) + imgui.get_style().item_spacing.x if picker else 0.0
            if picker:
                imgui.align_text_to_frame_padding()
            panel_header(name, fa.ICON_FA_CHART_LINE, reserve=combo)
            if picker:
                imgui.same_line()
                imgui.set_cursor_pos_x(
                    imgui.get_cursor_pos_x() + imgui.get_content_region_avail().x - ui_px(120)
                )
        if picker:
            _stream_combo(stream_name, active_stream, stream_names, v)
        return 0.0
    if not (show_title or v.show_controls):
        return 0.0

    fs = stream.info.fs
    column = rail_width()
    style = imgui.get_style()
    origin = imgui.get_cursor_pos()
    avail = imgui.get_content_region_avail()
    size = imgui.ImVec2(column, 0)

    def channels(captions: bool) -> None:
        ui = _grid_ui.setdefault(stream_name, _GridUIState())
        is_open = _window_button(
            fa.ICON_FA_TABLE_CELLS, f"{stream_name}_channels", ui.show_grid, size
        )
        if is_open != ui.show_grid:
            ui.drag = _DragSession()  # a drag belongs to the window that started it
            ui.opened_at = imgui.get_frame_count()
        ui.show_grid = is_open
        ui.anchor = _item_rect()
        imgui.set_item_tooltip(f"Channels: {len(enabled)} of {len(scope)} shown")
        if captions:
            count = f"{len(enabled)}/{len(scope)}"
            fits = imgui.calc_text_size(count).x <= column
            _caption(count if fits else str(len(enabled)), column, mono=True)

    def display(captions: bool) -> None:
        is_open = _window_button(fa.ICON_FA_SLIDERS, f"{stream_name}_display", v.display_open, size)
        if is_open and not v.display_open:
            v.display_opened_at = imgui.get_frame_count()
        v.display_open = is_open
        v.display_anchor = _item_rect()
        imgui.set_item_tooltip("Display settings and diagnostics")

    controls = []
    if v.show_controls:
        if picker:
            retarget = getattr(stream._source, "discover", None) is not None
            controls.append(
                lambda _: _render_source(
                    stream_name, active_stream, stream, v, stream_names, retarget, size
                )
            )
        controls += [
            lambda _: _render_transport(stream_name, v, size),
            lambda captions: _render_view(stream_name, v, size, captions),
            lambda captions: _render_lock(stream_name, v, size, captions),
            channels,
            display,
        ]
    # One column with captions when the tile is tall enough; else no captions, and a
    # tile too short for one column flows the buttons into more. Either way the rail's
    # width follows the tile's height, never what the controls show.
    head = 2 * imgui.get_text_line_height_with_spacing() + style.item_spacing.y if show_title else 0
    step = imgui.get_frame_height_with_spacing()
    room = avail.y - head + style.item_spacing.y
    captions = room >= len(controls) * step + 3 * (imgui.get_text_line_height() + ui_px(2))
    rows = len(controls) if captions else min(len(controls), max(1, int(room // step)))
    cols = max(1, -(-len(controls) // max(rows, 1)))
    width = cols * column + (cols - 1) * style.item_spacing.x

    imgui.set_cursor_pos(imgui.ImVec2(origin.x + avail.x - width, origin.y))
    imgui.begin_group()
    if show_title:
        # Flush right, so `panel_header` truncates against the rail's own width.
        panel_header(name)
        imgui.set_item_tooltip(
            name if name == active_stream else f"{name}\nStream: {active_stream}"
        )
        rate = f"{fs:g} Hz"
        if style.item_spacing.x + imgui.calc_text_size(rate).x > width:
            rate = f"{fs:g}"
        imgui.set_cursor_pos_x(imgui.get_cursor_pos_x() + style.item_spacing.x)
        imgui.text_colored(muted(), rate)
    left, top = imgui.get_cursor_pos_x(), imgui.get_cursor_pos_y()
    for k, draw in enumerate(controls):
        if not captions:
            col, row = divmod(k, rows)
            imgui.set_cursor_pos(
                imgui.ImVec2(left + col * (column + style.item_spacing.x), top + row * step)
            )
        draw(captions)
    imgui.end_group()
    imgui.set_cursor_pos(origin)
    return width + style.item_spacing.x


def _stream_combo(stream_name: str, active_stream: str, names: list[str], v: ViewerState) -> None:
    """Switch the viewer to another of the app's streams."""
    cur = names.index(active_stream) if active_stream in names else 0
    imgui.set_next_item_width(ui_px(120))
    changed, idx = imgui.combo(f"##{stream_name}_sel", cur, names)
    if changed:
        select_stream(v, names[idx])


def _render_source(
    stream_name: str,
    active_stream: str,
    stream: Stream,
    v: ViewerState,
    names: list[str],
    retarget: bool,
    size: imgui.ImVec2,
) -> None:
    """The rail's source button: another app stream, or rescan and reconnect this one."""
    popup = f"{stream_name}_source_popup"
    _popup_button(fa.ICON_FA_RIGHT_LEFT, f"{stream_name}_source", popup, size)
    imgui.set_item_tooltip("Show another stream")
    if begin_popover(popup):
        _stream_combo(stream_name, active_stream, names, v)
        if retarget:
            panel_header("Change source")
            _scan_panel(active_stream, stream)
        imgui.end_popup()


def render_display_window(
    stream_name: str,
    stream: Stream,
    v: ViewerState,
    frame: SignalFrame | None,
    enabled: set[int],
    show_diagnostics: bool,
) -> None:
    """Draw the Display window, while it is open: settings and detailed statistics.

    It floats beside the rail and stays up while you watch the plot. Called after
    plotting so the diagnostics describe the samples actually drawn. Display edits
    take effect on the next frame, like plot navigation itself.
    """
    if not v.display_open:
        return
    _open_beside(v.display_anchor, v.display_opened_at)
    # Width pinned every frame, height fit to the content: the sliders fill whatever
    # width the window has, so fitting the width to them would shrink it each frame.
    imgui.set_next_window_size(imgui.ImVec2(ui_px(420), 0), imgui.Cond_.always)
    flags = imgui.WindowFlags_.no_title_bar | imgui.WindowFlags_.no_saved_settings
    try:
        if begin_floating(f"##{stream_name}_display_window", flags):
            closed = close_control(f"{stream_name}_display_close", leading=True)
            imgui.text("Display")
            if close_control(f"{stream_name}_display_close", leading=False) or closed:
                v.display_open = False
            _render_display_body(stream_name, stream, v, frame, enabled, show_diagnostics)
    finally:
        imgui.end()


def _render_display_body(
    stream_name: str,
    stream: Stream,
    v: ViewerState,
    frame: SignalFrame | None,
    enabled: set[int],
    show_diagnostics: bool,
) -> None:
    """The four settings people reach for up front; the rest folds under More."""
    fs = stream.info.fs if stream.info else 0.0
    _slider_label("Window")
    changed, value = imgui.slider_float(
        f"##{stream_name}_win", v.window, 0.1, getattr(stream, "_buffer_seconds", 60.0), "%.1f s"
    )
    if changed:
        v.window = value
    imgui.set_item_tooltip("How much history the scope shows, in seconds.")

    _slider_label("Gain")
    imgui.begin_disabled(v.per_channel_scale and v.scale_mode == "auto")
    changed, value = imgui.slider_float(
        f"##{stream_name}_gain", v.gain, 0.01, 100.0, "%.2fx", flags=imgui.SliderFlags_.logarithmic
    )
    if changed:
        v.gain = value
    imgui.end_disabled()

    _slider_label("Lanes")
    v.per_channel_scale = bool(
        segmented(f"{stream_name}_lanes", ["Shared", "Per channel"], int(v.per_channel_scale))
    )
    imgui.set_item_tooltip(
        "Per channel scales each lane to fit. Heights are then not comparable across lanes."
    )

    _slider_label("Notch")
    notch = [0, 50, 60]
    idx = notch.index(v.mains_notch) if v.mains_notch in notch else 0
    v.mains_notch = notch[segmented(f"{stream_name}_notch", ["Off", "50 Hz", "60 Hz"], idx)]
    imgui.push_style_color(imgui.Col_.text, muted())
    imgui.text_wrapped(
        "Changes the plot only. Set the recording's notch where you connect the device."
    )
    imgui.pop_style_color()
    if v.display_filter == "rms_env":
        _render_rms_sliders(stream_name, v, fs)

    more = fa.ICON_FA_CHEVRON_UP if v.display_more else fa.ICON_FA_CHEVRON_DOWN
    if imgui.small_button(f"More  {more}##{stream_name}_more"):
        v.display_more = not v.display_more
    if v.display_more:
        _render_more(stream_name, stream, v, frame, enabled, show_diagnostics, fs)


def _render_more(
    stream_name: str,
    stream: Stream,
    v: ViewerState,
    frame: SignalFrame | None,
    enabled: set[int],
    show_diagnostics: bool,
    fs: float,
) -> None:
    """The Display settings folded under More: rarely touched, kept reachable."""
    _slider_label("Detail")
    imgui.set_next_item_width(-(_button_width("1:1") + imgui.get_style().item_spacing.x))
    changed, value = imgui.slider_float(
        f"##{stream_name}_detail",
        v.detail_factor / _DETAIL_FULL * 100,
        _DETAIL_MIN / _DETAIL_FULL * 100,
        100.0,
        "%.0f%%",
    )
    if changed:
        v.detail_factor = value / 100 * _DETAIL_FULL
    imgui.set_item_tooltip(
        "Display density only. Recording and analysis are unchanged.\n"
        "100% draws a few points per pixel; lower detail coarsens shape and timing."
    )
    imgui.same_line()
    _render_one_to_one(stream_name, v, fs, enabled, stream)

    _slider_label("Artifact")
    changed, value = imgui.slider_float(
        f"##{stream_name}_transient", v.transient_ms, 0, 40, "< %.0f ms"
    )
    if changed:
        v.transient_ms = value
    imgui.set_item_tooltip(
        "Ignore shorter transients when fitting the y-scale.\n"
        "0 = plain min/max; keep this below your shortest real contraction."
    )

    if v.scale_mode == "manual":
        _slider_label("Range")
        if v.per_channel_scale:
            imgui.text_disabled(f"{len(v.pc_ranges)} lanes locked")
        else:
            imgui.set_next_item_width(ui_px(100))
            _, v.y_min = imgui.input_float(f"min##{stream_name}_ymin", v.y_min, 0, 0, "%.2f")
            imgui.same_line()
            imgui.set_next_item_width(ui_px(100))
            _, v.y_max = imgui.input_float(f"max##{stream_name}_ymax", v.y_max, 0, 0, "%.2f")

    panel_header("Diagnostics")
    if frame is not None:
        font = mono_font()
        if font is not None:
            imgui.push_font(font, imgui.get_style().font_size_base)
        render_footer(
            stream_name,
            stream,
            v,
            frame,
            enabled,
            stream.info.channel_names if stream.info else None,
            show_diagnostics,
        )
        if font is not None:
            imgui.pop_font()
    else:
        imgui.text_disabled("Waiting for samples")


#: Points per frame that "1:1" is allowed to ask for, summed over drawn channels.
#: Detail's ceiling exists so a wide rig cannot stall the frame rate, and turning
#: decimation off removes that ceiling — so the budget replaces it. Sized to permit
#: the case the toggle is for (a handful of channels over a few seconds) and to refuse
#: the one it would ruin: 64 channels of 2 kHz over a 10 s window is 1.3M points, every
#: frame, for a trace no display can resolve.
_ONE_TO_ONE_MAX_POINTS = 250_000


def _render_one_to_one(
    stream_name: str,
    v: ViewerState,
    fs: float,
    enabled: set[int] | None,
    stream: Stream,
) -> None:
    """The "1:1" toggle beside Detail: draw every sample, or MinMax as usual.

    Its own control rather than the top of the Detail slider, because it is a different
    kind of decision. Detail trades crispness against cost along a continuum a user can
    feel; this either reads the raw waveform or does not, and its cost is set by the
    window and the channel count rather than by where the handle sits.

    Refused — and dropped, if it is already on — once the window would exceed
    `_ONE_TO_ONE_MAX_POINTS`. Dropped rather than merely greyed out because the window
    slider can grow past the budget while this is on, and a toggle that says it is
    showing every sample while quietly not doing so is worse than one that turns itself
    off in front of you.
    """
    n_channels = (
        len(enabled) if enabled is not None else (stream.info.n_channels if stream.info else 0)
    )
    points = int(v.window * fs * max(n_channels, 1))
    over = points > _ONE_TO_ONE_MAX_POINTS
    if over:
        v.one_to_one = False

    if over:
        imgui.begin_disabled()
    # Read once, before the button: clicking flips `v.one_to_one`, so a `pop` guarded on
    # it directly disagrees with the `push` on the very frame it is clicked — popping a
    # colour that was never pushed when turning on, and leaking three when turning off.
    # A push/pop pair must be guarded on the value as it was at push time.
    selected = v.one_to_one
    if selected:
        push_selected()
    if imgui.small_button(f"1:1##{stream_name}_one_to_one"):
        v.one_to_one = not v.one_to_one
    if selected:
        pop_selected()
    if over:
        imgui.end_disabled()

    if imgui.is_item_hovered(imgui.HoveredFlags_.allow_when_disabled):
        if over:
            imgui.set_tooltip(
                f"{points:,} points per frame across {n_channels} channels is too many.\n"
                f"Shorten the window or draw fewer channels to get under "
                f"{_ONE_TO_ONE_MAX_POINTS:,}."
            )
        else:
            imgui.set_tooltip(
                "Draw every sample, with no MinMax reduction.\n"
                f"About {points:,} points per frame at this window and channel count."
            )


def _render_transport(stream_name: str, v: ViewerState, size: imgui.ImVec2) -> None:
    """Freeze the display while acquisition continues. The glyph names the click."""
    selected = v.paused
    if selected:
        push_selected()
    label = fa.ICON_FA_PLAY if v.paused else fa.ICON_FA_PAUSE
    if imgui.button(f"{label}##{stream_name}_pause", size):
        v.paused = not v.paused
        if not v.paused:
            v.frozen_ts = None
            v.frozen_data = None
    if selected:
        pop_selected()
    imgui.set_item_tooltip(
        "Resume the display." if selected else "Freeze the display. Acquisition continues."
    )


def _render_rms_sliders(stream_name: str, v: ViewerState, fs: float) -> None:
    """The RMS-envelope window + hop sliders, shown only for the rms_env mode.

    Hop is capped at ``min(100 ms, window)`` so windows overlap or abut rather
    than leave gaps; the cap is re-applied every frame in case the window
    slider was dragged below the current hop.
    """
    imgui.push_item_width(ui_px(104))
    w_changed, w_new = imgui.slider_float(
        f"##{stream_name}_rmswin",
        float(v.rms_window_ms),
        10.0,
        500.0,
        "win %.0f ms",
        flags=imgui.SliderFlags_.logarithmic,
    )
    if w_changed:
        v.rms_window_ms = w_new
    if imgui.is_item_hovered() and fs > 0:
        imgui.set_tooltip(
            f"RMS averaging window: the signal each envelope point covers.\n"
            f"{round(v.rms_window_ms * fs / 1000)} samples at {fs:.0f} Hz."
        )
    imgui.same_line()

    hop_max = min(100.0, float(v.rms_window_ms))
    h_changed, h_new = imgui.slider_float(
        f"##{stream_name}_rmshop",
        min(float(v.rms_hop_ms), hop_max),
        1.0,
        hop_max,
        "hop %.0f ms",
    )
    if h_changed:
        v.rms_hop_ms = h_new
    if imgui.is_item_hovered() and fs > 0:
        imgui.set_tooltip(
            f"One envelope point every {round(v.rms_hop_ms * fs / 1000)} samples.\n"
            "Smaller makes a denser, smoother envelope."
        )
    imgui.pop_item_width()
    # Keep hop <= min(100 ms, window) even after the window slider shrinks.
    v.rms_hop_ms = min(float(v.rms_hop_ms), hop_max)


#: The views: mode, menu label, caption under the rail button.
_VIEWS = (
    ("none", "Raw", "Raw"),
    ("rectify", "Rectified", "Rect"),
    ("dc_removal", "DC removed", "DC"),
    ("rms_env", "RMS envelope", "RMS"),
)


def _render_view(stream_name: str, v: ViewerState, size: imgui.ImVec2, caption: bool) -> None:
    """Choose the visual transform from a menu; the caption names the current one."""
    popup = f"{stream_name}_view_popup"
    _popup_button(fa.ICON_FA_WAVE_SQUARE, f"{stream_name}_df", popup, size)
    imgui.set_item_tooltip("Changes the plot only, not the recording or the model input.")
    if caption:
        _caption(next((c for m, _, c in _VIEWS if m == v.display_filter), "Raw"), size.x)
    if begin_popover(popup):
        for mode, label, _ in _VIEWS:
            clicked, _ = imgui.menu_item(
                f"{label}##{stream_name}_df_{mode}", "", v.display_filter == mode
            )
            if clicked:
                v.display_filter = mode
        imgui.end_popup()


#: SI prefixes for the range caption, largest first.
_SI = ((1e9, "G"), (1e6, "M"), (1e3, "k"), (1e-3, "m"), (1e-6, "µ"), (1e-9, "n"))


def _range_text(v: ViewerState) -> str:
    """The y-range the lanes show, in the stream's own units (the axis is gained).

    Two significant digits, because an unlocked range eases every frame and a third
    digit would flicker without telling anyone anything. Outside 0.1–1000 it takes an
    SI prefix, so it always fits `_RAIL_TEMPLATE`.
    """
    if v.per_channel_scale:
        return "per ch"
    peak = float(f"{max(abs(v.y_min), abs(v.y_max)) / (v.gain or 1.0):.2g}")
    if peak == 0 or 0.1 <= peak < 1000:
        return f"±{peak:g}"
    for scale, prefix in _SI:
        if peak >= scale:
            return f"±{peak / scale:g}{prefix}"
    return f"±{peak:.0e}"


def _render_lock(stream_name: str, v: ViewerState, size: imgui.ImVec2, caption: bool) -> None:
    """Lock the y-range where it is, or let it follow the signal again.

    One toggle for the scale policy. Locking freezes exactly what is on screen;
    unlocking snaps back to the signal, so unlock-then-lock is a re-fit. The glyph
    names the click (as the transport does) and the selected tint says it is locked.
    """
    locked = v.scale_mode == "manual"
    if locked:
        push_selected()
    icon = fa.ICON_FA_LOCK_OPEN if locked else fa.ICON_FA_LOCK
    if imgui.button(f"{icon}##{stream_name}_scale", size):
        v.scale_mode = "auto" if locked else "manual"
    if locked:
        pop_selected()
    imgui.set_item_tooltip(
        f"Range {_range_text(v)}, locked.\nClick to follow the signal again."
        if locked
        else f"Range {_range_text(v)}, following the signal.\n"
        "Click to lock it here. Unlock and lock again to re-fit."
    )
    if caption:
        _caption(_range_text(v), size.x, mono=True)


@dataclass
class _DragSession:
    """In-flight click/drag session for one grid's toggle-grid.

    Armed on mouse-down over a cell, resolved on release. `dragged`
    distinguishes a below-threshold click (single toggle, resolved from
    `op`/`ch0`) from a rectangle drag (already applied live, frame by
    frame, from `snapshot`).
    """

    armed: bool = False
    grid_idx: int = -1
    r0: int = -1
    c0: int = -1
    ch0: int = -1
    op: str = "add"
    snapshot: set[int] = field(default_factory=set)
    dragged: bool = False


@dataclass
class _GridUIState:
    """Per-stream interaction state for the channel grid.

    Transient widget state that must survive across frames but doesn't belong
    on the shared `ViewerState`; same per-stream-name dict pattern as
    `_scan.py`'s `_ScanState`.
    """

    drag: _DragSession = field(default_factory=_DragSession)
    last_clicked: int = -1
    # `v.active_channels_key` as of the last frame this grid was rendered.
    # `render_channel_controls` compares it to drop the shift-click anchor on a
    # stream/channel-count change, so a range can't resolve against the new
    # stream's out-of-range channel indices.
    last_key: tuple[str, int] | None = None
    # Whether the Channels window is open: the rail's channel button toggles it,
    # its close button shuts it. `anchor` is that rail button's rect, which the
    # window opens beside.
    show_grid: bool = False
    anchor: tuple[float, float, float, float] | None = None
    opened_at: int = 0
    # The window's scrolling list: where each array starts (content y), the
    # scroll offset, and an array the minimap asked to scroll to (-1 = none).
    starts: list[float] = field(default_factory=list)
    scroll_y: float = 0.0
    jump: int = -1


_grid_ui: dict[str, _GridUIState] = {}


def render_channel_controls(
    stream_name: str,
    stream: Stream,
    v: ViewerState,
    n_channels: int,
    scope: list[int] | None = None,
) -> tuple[set[int], list[str] | None, int]:
    """Render the Channels window while it is open; mutate the selection.

    The window (`render_grid_window`, toggled by the rail's channel button) holds
    All / None / Invert and the spatial grid. `hovered_ch` is -1 unless a grid
    cell is under the mouse.

    `resolve_enabled` (in `_state.py`) owns initializing `v.channels` before
    this runs each frame; this function only reads/mutates the existing
    selection, never (re)seeds it.
    """
    enabled = v.channels
    ch_names = stream.info.channel_names if stream.info else None
    channel_grids = stream.info.channel_grids if stream.info else None
    if scope is None:
        scope = list(range(n_channels))
    layout = normalize_layout(channel_grids, n_channels, scope)
    ui = _grid_ui.setdefault(stream_name, _GridUIState())
    if ui.last_key != v.active_channels_key:
        ui.last_clicked = -1
        # Disarm any in-flight drag: its snapshot and origin cell belong to the
        # previous stream/scope and would apply a stale selection to the new one.
        ui.drag = _DragSession()
        ui.last_key = v.active_channels_key

    hovered_ch = -1
    if ui.show_grid:
        hovered_ch = render_grid_window(stream_name, layout, enabled, ch_names, ui, scope)

    # Resolve on mouse-up even if the window closed mid-drag, or `ui.drag`
    # stays armed forever.
    _finalize_drag(ui, enabled)

    return enabled, ch_names, hovered_ch


def render_channel_bar(
    stream_name: str,
    ui: _GridUIState,
    enabled: set[int],
    scope: list[int],
) -> None:
    """Render the action chips at the top of the Channels window.

    `Channels {enabled}/{total}`, the global All/None/Invert ops and a close button.

    Every op is bounded by `scope` — the columns this viewer may show — so the
    total, All and Invert describe the panel's own channels rather than the
    whole stream's. An unscoped viewer passes every channel.
    """
    closed = close_control(f"{stream_name}_bar_close", leading=True)
    imgui.text("Channels")
    imgui.same_line()
    font = mono_font()
    if font is not None:
        imgui.push_font(font, imgui.get_style().font_size_base)
    imgui.text_colored(muted(), f"{len(enabled)}/{len(scope)}")
    if font is not None:
        imgui.pop_font()
    imgui.same_line()
    if imgui.small_button(f"All##{stream_name}_bar_all"):
        enabled.clear()
        enabled.update(scope)
    imgui.same_line()
    if imgui.small_button(f"None##{stream_name}_bar_none"):
        enabled.clear()
    imgui.same_line()
    if imgui.small_button(f"Invert##{stream_name}_bar_invert"):
        # Complement *within the scope*, not `reduce_selection`'s XOR: XOR keeps
        # out-of-scope members of `enabled`, smuggling a foreign channel back in.
        new_enabled = set(scope) - enabled
        enabled.clear()
        enabled.update(new_enabled)
    if close_control(f"{stream_name}_bar_close", leading=False) or closed:
        ui.show_grid = False
        ui.drag = _DragSession()


_HINT = "Click, drag a box, or shift-click a range."


def _render_channel_list(
    stream_name: str,
    layout: list[ChannelGrid],
    enabled: set[int],
    ch_names: list[str] | None,
    ui: _GridUIState,
) -> int:
    """The arrays in the Channels window; returns `hovered_ch`.

    The arrays stack in one list that scrolls past half the screen's height. With
    several arrays, the header of the one at the top stays pinned above the list,
    and once it scrolls a minimap beside it jumps between them.
    """
    if not layout:
        return -1
    multi = len(layout) > 1
    if multi:
        _grid_header(stream_name, "pin", layout[_top_array(ui)], enabled)

    cell = _grid_cell_size()
    style = imgui.get_style()
    n_cols = max((len(row) for g in layout for row in g.cells), default=1)
    # Room for the scrollbar is always kept, so the window never changes width.
    width = n_cols * (cell + style.item_spacing.x) + style.scrollbar_size
    cap = max(ui_px(160), imgui.get_main_viewport().size.y * 0.5)
    imgui.set_next_window_size_constraints(imgui.ImVec2(0, 0), imgui.ImVec2(width, cap))
    hovered_ch = -1
    scrolls = False
    if imgui.begin_child(
        f"##{stream_name}_grids", imgui.ImVec2(width, 0), imgui.ChildFlags_.auto_resize_y
    ):
        if 0 <= ui.jump < len(ui.starts):
            imgui.set_scroll_y(ui.starts[ui.jump])
        ui.jump = -1
        allowed = {c for g in layout for c in g.columns}
        ui.starts = []
        for k, grid in enumerate(layout):
            if k:
                imgui.dummy(imgui.ImVec2(0, ui_px(6)))
            ui.starts.append(imgui.get_cursor_pos_y())
            if k:  # the first array's name is the pinned header's, right above it
                imgui.text_colored(muted(), _grid_count(grid, enabled))
            hovered_ch = render_grid(
                stream_name, k, grid, enabled, ui, cell, hovered_ch, allowed, header=False
            )
        ui.scroll_y = imgui.get_scroll_y()
        scrolls = imgui.get_scroll_max_y() > 0
    imgui.end_child()

    if multi and scrolls:
        imgui.same_line()
        imgui.begin_group()
        top = _top_array(ui)
        for k, grid in enumerate(layout):
            if _minimap_thumb(stream_name, k, grid, enabled, k == top):
                ui.jump = k
        imgui.end_group()

    _render_grid_footer(hovered_ch, ch_names, layout)
    return hovered_ch


def _top_array(ui: _GridUIState) -> int:
    """Index of the array at the top of the window's list, as of its last scroll."""
    edge = ui.scroll_y + imgui.get_text_line_height() / 2
    return max((k for k, y in enumerate(ui.starts) if y <= edge), default=0)


def _grid_count(grid: ChannelGrid, enabled: set[int]) -> str:
    """``"IN2  41/64"``: an array's name and how many of its channels are shown."""
    sel = sum(1 for c in grid.columns if c in enabled)
    return f"{grid.label}  {sel}/{len(grid.columns)}"


def _grid_header(stream_name: str, key: object, grid: ChannelGrid, enabled: set[int]) -> None:
    """An array's name and count, then All / None for just that array."""
    imgui.text(_grid_count(grid, enabled))
    imgui.same_line()
    if imgui.small_button(f"All##{stream_name}_g{key}_all"):
        enabled.update(grid.columns)
    imgui.same_line()
    if imgui.small_button(f"None##{stream_name}_g{key}_none"):
        enabled.difference_update(grid.columns)


def _trace_u32(ch: int, alpha: float) -> int:
    """Channel ``ch``'s trace colour, as the plot draws it, packed for a draw list."""
    r, g, b = (float(x) for x in PALETTE[ch % len(PALETTE)])
    return imgui.color_convert_float4_to_u32(imgui.ImVec4(r, g, b, alpha))


def _minimap_thumb(
    stream_name: str, k: int, grid: ChannelGrid, enabled: set[int], top: bool
) -> bool:
    """One array as a dot per channel, coloured while shown; True when clicked.

    ``top`` outlines the array the list is scrolled to.
    """
    dot, gap, pad = ui_px(2), ui_px(1), ui_px(3)
    rows = len(grid.cells)
    cols = max((len(row) for row in grid.cells), default=0)
    size = imgui.ImVec2(cols * (dot + gap) - gap + 2 * pad, rows * (dot + gap) - gap + 2 * pad)
    clicked = imgui.invisible_button(f"##{stream_name}_mini_{k}", size)
    p0, p1 = imgui.get_item_rect_min(), imgui.get_item_rect_max()
    dl = imgui.get_window_draw_list()
    off = imgui.color_convert_float4_to_u32(hairline(0.6))
    for r, row in enumerate(grid.cells):
        for c, ch in enumerate(row):
            if ch is None:
                continue
            x, y = p0.x + pad + c * (dot + gap), p0.y + pad + r * (dot + gap)
            color = _trace_u32(ch, 1.0) if ch in enabled else off
            dl.add_rect_filled(imgui.ImVec2(x, y), imgui.ImVec2(x + dot, y + dot), color)
    if top:
        dl.add_rect(p0, p1, imgui.color_convert_float4_to_u32(ACCENT), rounding=ui_px(3))
    imgui.set_item_tooltip(_grid_count(grid, enabled))
    return clicked


def _render_grid_footer(
    hovered_ch: int, ch_names: list[str] | None, layout: list[ChannelGrid]
) -> None:
    """The hovered channel's name and electrode, or how to select when none is hovered.

    Cut to the width the rest of the window already has, so it never resizes it.
    """
    text = describe_channel(hovered_ch, ch_names, layout) if hovered_ch >= 0 else _HINT
    imgui.text_colored(muted(), fit_text(text, imgui.get_content_region_avail().x))


def render_grid_window(
    stream_name: str,
    layout: list[ChannelGrid],
    enabled: set[int],
    ch_names: list[str] | None,
    ui: _GridUIState,
    scope: list[int],
) -> int:
    """Render the Channels window; returns `hovered_ch`.

    It floats over the app like a popover but stays open while you look at the
    plot, opening to the left of the rail button. When it would not fit inside
    the app window it becomes an OS window rather than being clipped.
    """
    _open_beside(ui.anchor, ui.opened_at)
    flags = (
        imgui.WindowFlags_.no_title_bar
        | imgui.WindowFlags_.always_auto_resize
        | imgui.WindowFlags_.no_saved_settings
    )
    hovered_ch = -1
    try:
        if begin_floating(f"##{stream_name}_channels_window", flags):
            render_channel_bar(stream_name, ui, enabled, scope)
            hovered_ch = _render_channel_list(stream_name, layout, enabled, ch_names, ui)
    finally:
        imgui.end()
    return hovered_ch


def _grid_cell_size() -> float:
    """Cell edge length in the Channels window.

    Large enough that a 3-digit channel index (``"255"``) fits centered
    without overflow.
    """
    # Whole pixels: a fractional cell rounds rows differently on and off screen,
    # so a scrolled list would drift from where it was measured.
    return float(round(imgui.get_frame_height() * 1.6))


def render_grid(
    stream_name: str,
    grid_idx: int,
    grid: ChannelGrid,
    enabled: set[int],
    ui: _GridUIState,
    cell: float,
    hovered_ch: int,
    allowed: set[int] | None = None,
    *,
    header: bool = True,
) -> int:
    """Render one grid's cells, after its header unless ``header`` is off.

    Returns the updated `hovered_ch`. `allowed` is forwarded to `render_cell` so
    a shift-click range cannot escape this viewer's scope (``None`` = unrestricted).
    """
    if header:
        _grid_header(stream_name, grid_idx, grid, enabled)

    if not grid.cells or not grid.cells[0]:
        return hovered_ch

    item_spacing = imgui.get_style().item_spacing
    spacing_x = item_spacing.x
    spacing_y = item_spacing.y
    origin = imgui.get_cursor_screen_pos()

    for row_idx, row in enumerate(grid.cells):
        for col_idx, ch in enumerate(row):
            if col_idx > 0:
                imgui.same_line()
            if ch is None:
                imgui.dummy(imgui.ImVec2(cell, cell))
                continue
            hovered_ch = render_cell(
                stream_name, grid_idx, row_idx, col_idx, ch, enabled, ui, cell, hovered_ch, allowed
            )

    # Live rectangle update: recompute from the mouse-down snapshot each frame,
    # hit-testing the cursor against this frame's grid geometry. Item hover is
    # unusable here — ImGui suppresses it while the origin cell is active.
    drag = ui.drag
    if drag.armed and drag.grid_idx == grid_idx and imgui.is_mouse_down(imgui.MouseButton_.left):
        io = imgui.get_io()
        if drag.dragged or imgui.is_mouse_dragging(
            imgui.MouseButton_.left, io.mouse_drag_threshold
        ):
            drag.dragged = True
            r1, c1 = _hit_test(origin, cell, spacing_x, spacing_y, imgui.get_mouse_pos())
            new_enabled = reduce_selection(
                drag.snapshot, drag.op, rect_to_channels(grid, drag.r0, drag.c0, r1, c1)
            )
            enabled.clear()
            enabled.update(new_enabled)

    return hovered_ch


def _hit_test(
    origin: imgui.ImVec2, cell: float, spacing_x: float, spacing_y: float, mouse: imgui.ImVec2
) -> tuple[int, int]:
    """Map a screen-space mouse position to a `(row, col)` cell address.

    Purely geometric, so it does not rely on per-item hover (which ImGui
    suppresses for non-active items during a drag). Out-of-range results are
    safe: `rect_to_channels` clamps them to the grid bounds.

    Column stride is `cell + spacing_x`, row stride `cell + spacing_y`. The two
    axes use ImGui's independent `item_spacing.x`/`.y` and must not be
    conflated: a single shared `spacing` drifts the vertical hit-test whenever
    `x != y`, as it does with this app's theme.
    """
    return _hit_test_xy(mouse.x, mouse.y, origin.x, origin.y, cell, spacing_x, spacing_y)


def _hit_test_xy(
    mouse_x: float,
    mouse_y: float,
    origin_x: float,
    origin_y: float,
    cell: float,
    spacing_x: float,
    spacing_y: float,
) -> tuple[int, int]:
    """Pure-float core of `_hit_test` (no imgui types) — see there for details."""
    step_x = cell + spacing_x
    step_y = cell + spacing_y
    if step_x <= 0 or step_y <= 0:
        return 0, 0
    row = int((mouse_y - origin_y) // step_y)
    col = int((mouse_x - origin_x) // step_x)
    return row, col


def _draw_cell_label(
    dl: imgui.ImDrawList, p_min: imgui.ImVec2, p_max: imgui.ImVec2, ch: int
) -> None:
    """Draw the global channel index `ch`, centered in the cell rect `p_min`-`p_max`.

    Uses the theme's plain text color, not the per-channel accent, so the number
    stays legible over both the enabled cell's tinted fill and the disabled
    cell's hollow background. The reduced font size (`push_font(None, ...)`, the
    imgui-bundle idiom for a one-off size) keeps a 3-digit index from crowding
    the cell.
    """
    label = str(ch)
    base_size = imgui.get_style().font_size_base
    imgui.push_font(None, base_size * 0.8)
    try:
        text_size = imgui.calc_text_size(label)
        color = imgui.color_convert_float4_to_u32(imgui.get_style_color_vec4(imgui.Col_.text))
        pos = imgui.ImVec2(
            (p_min.x + p_max.x) * 0.5 - text_size.x * 0.5,
            (p_min.y + p_max.y) * 0.5 - text_size.y * 0.5,
        )
        dl.add_text(pos, color, label)
    finally:
        imgui.pop_font()


def render_cell(
    stream_name: str,
    grid_idx: int,
    row_idx: int,
    col_idx: int,
    ch: int,
    enabled: set[int],
    ui: _GridUIState,
    cell: float,
    hovered_ch: int,
    allowed: set[int] | None = None,
) -> int:
    """Render one channel cell; returns the updated `hovered_ch`.

    `allowed` bounds a shift-click range selection to the columns this viewer
    may show (``None`` = unrestricted).
    """
    imgui.invisible_button(f"##{stream_name}_g{grid_idx}_cell_{ch}", imgui.ImVec2(cell, cell))

    is_on = ch in enabled
    p_min = imgui.get_item_rect_min()
    p_max = imgui.get_item_rect_max()
    dl = imgui.get_window_draw_list()
    rounding = cell * 0.15

    if is_on:
        # A tint of the channel's own trace colour: the cell and its lane in the
        # plot read as one channel. Still a tint, so it reads as selected.
        dl.add_rect_filled(p_min, p_max, _trace_u32(ch, 0.3), rounding=rounding)
        dl.add_rect(p_min, p_max, _trace_u32(ch, 0.9), rounding=rounding)
    else:
        # Hollow border: an on/off cue beyond color alone (filled dot vs. none).
        border = imgui.color_convert_float4_to_u32(hairline(0.6))
        dl.add_rect(p_min, p_max, border, rounding=rounding)

    _draw_cell_label(dl, p_min, p_max, ch)

    if imgui.is_item_hovered():
        hovered_ch = ch
        # Hover outline from the text slot, not literal white — white on white is
        # invisible on the light theme.
        hi = primary()
        highlight = imgui.color_convert_float4_to_u32(imgui.ImVec4(hi.x, hi.y, hi.z, 0.8))
        dl.add_rect(p_min, p_max, highlight, rounding=rounding, thickness=1.5)

    if imgui.is_item_focused() and imgui.is_key_pressed(imgui.Key.space, repeat=False):
        if is_on:
            enabled.discard(ch)
        else:
            enabled.add(ch)

    if imgui.is_item_activated():
        io = imgui.get_io()
        if io.key_shift and ui.last_clicked >= 0:
            lo, hi = sorted((ui.last_clicked, ch))
            # The span is numeric, but the selection must not be: a sparse scope
            # (or a grid with holes) would otherwise pick up channels between the
            # endpoints that this viewer may not show at all.
            span = (
                range(lo, hi + 1)
                if allowed is None
                else [c for c in range(lo, hi + 1) if c in allowed]
            )
            new_enabled = reduce_selection(enabled, "add", span)
            enabled.clear()
            enabled.update(new_enabled)
            ui.drag.armed = False
        else:
            ui.drag = _DragSession(
                armed=True,
                grid_idx=grid_idx,
                r0=row_idx,
                c0=col_idx,
                ch0=ch,
                op="remove" if is_on else "add",
                snapshot=set(enabled),
                dragged=False,
            )
            ui.last_clicked = ch

    return hovered_ch


def _finalize_drag(ui: _GridUIState, enabled: set[int]) -> None:
    """Resolve an armed click/drag session once the mouse button lets go.

    A rectangle drag has already been applied live (see `render_grid`), so
    only a below-threshold click needs resolving here: a plain toggle of
    the mouse-down cell via the `op` captured at mouse-down.
    """
    drag = ui.drag
    if not drag.armed or imgui.is_mouse_down(imgui.MouseButton_.left):
        return
    if not drag.dragged:
        if drag.op == "add":
            enabled.add(drag.ch0)
        else:
            enabled.discard(drag.ch0)
    drag.armed = False
