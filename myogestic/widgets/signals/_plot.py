from __future__ import annotations

import math
import time as _time
from typing import TYPE_CHECKING

import numpy as np
from imgui_bundle import icons_fontawesome_6 as fa
from imgui_bundle import imgui, implot

from myogestic.widgets.common import PALETTE, ensure_implot_style, muted, ui_px
from myogestic.widgets.signals._channel_grid import describe_channel
from myogestic.widgets.signals._state import minmax_grid_all_shared_x, resolve_decimation_target

if TYPE_CHECKING:
    from myogestic.core import Context
    from myogestic.stream import Stream
    from myogestic.widgets.signals._state import SignalFrame, ViewerState


#: Floor for an auto-sized plot: below this a trace is unreadable, so a cell too
#: short to hold one overflows rather than collapsing to a sliver.
_MIN_PLOT_H = 50.0


def resolve_plot_height(requested: float) -> float:
    """Height for the plot, in pixels: ``requested`` when positive, else all that is left.

    Nothing sits under the plot: the controls are in the rail beside it and the
    sample rate and frame rate are in the rail and Display › More › Diagnostics.
    """
    if requested > 0:
        return requested
    return max(imgui.get_content_region_avail().y, ui_px(_MIN_PLOT_H))


def render_plot(
    ctx: Context,
    stream_name: str,
    stream: Stream,
    v: ViewerState,
    frame: SignalFrame,
    channel_ranges: dict[int, tuple[float, float]] | None,
    enabled: set[int],
    ch_names: list[str] | None,
    hovered_ch: int,
    size: tuple[float, float],
    channel_height: float,
) -> None:
    # Ease the auto y-range toward `frame.data` (the drawn trace, not the raw window) BEFORE
    # deriving lane height / axis limits from it. `frame.frame_start` is this frame's perf_counter.
    update_auto_scale(v, frame.data, frame.channel_map, stream_name, frame.frame_start)
    channel_height = resolve_channel_height(frame.data, channel_height, v)
    if v.per_channel_scale:
        # Ease each lane's normalisation range (grow-fast/shrink-slow) so amplitudes don't breathe.
        channel_ranges = update_per_channel_ranges(
            v, frame.data, frame.channel_map, stream_name, frame.frame_start
        )
    else:
        v.pc_ease_t = 0.0  # snap per-channel ranges when it's next re-enabled
    ensure_specs(v, frame.n_channels)

    plot_h = resolve_plot_height(size[1])

    ensure_implot_style()
    # Labels ride on the trace (`draw_overlay`), so the frame needs only a hairline of padding.
    implot.push_style_var(implot.StyleVar_.plot_padding, imgui.ImVec2(ui_px(2), ui_px(2)))
    if implot.begin_plot(
        f"{stream_name}##{stream_name}_viewer",
        imgui.ImVec2(size[0], plot_h),
        # no_mouse_text: the default readout's y is a lane offset + gain, not physical
        # amplitude — misleading, so suppress it.
        flags=implot.Flags_.no_legend | implot.Flags_.no_title | implot.Flags_.no_mouse_text,
    ):
        lanes = setup_axes(v, enabled, channel_height, frame.channel_map, plot_height=plot_h)
        if hovered_ch < 0:
            hovered_ch = _hovered_lane_channel(v, frame.channel_map, channel_height)
            if hovered_ch >= 0:
                grids = stream.info.channel_grids if stream.info else None
                imgui.set_tooltip(describe_channel(hovered_ch, ch_names, grids))
        # Plot pixel width is only known once the plot is live — size the decimation
        # target off it (a few points per pixel) so draw cost tracks what's on screen.
        n_out = resolve_decimation_target(implot.get_plot_size().x, v)
        v.last_decim_n_out = n_out
        # Decimate every enabled column at once: `xs_shared` is the shared
        # (relative-to-window-start) x-axis traces and label markers align to;
        # `ys_all[i]` is channel `frame.channel_map[i]`'s min/max envelope over it.
        xs_shared, ys_all = minmax_grid_all_shared_x(
            frame.trace_ts, frame.data, n_out, v.window, x_origin=frame.x_origin
        )
        # Iterate `frame.channel_map`, not `sorted(enabled)` — it records which real
        # channel landed in which column of `data` (and therefore which row of `ys_all`).
        for col_idx, ch in enumerate(frame.channel_map):
            plot_channel(
                stream_name,
                v,
                channel_ranges,
                ch_names,
                hovered_ch,
                channel_height,
                xs_shared,
                ys_all,
                col_idx,
                ch,
            )
        render_markers(ctx, stream_name, v, frame.ts_win)
        draw_overlay(v, frame.channel_map, ch_names, lanes, channel_height)
        implot.end_plot()
    implot.pop_style_var()


def resolve_channel_height(
    plotted: np.ndarray,
    channel_height: float,
    v: ViewerState | None = None,
) -> float:
    """Lane height for the shared-axis layout, derived from the drawn trace.

    `plotted` is the enabled-only trace in `frame.data`, using the raw visible
    window or the RMS envelope in `rms_env` mode. Non-finite warm-up/dropout values are ignored.
    """
    if channel_height > 0:
        return channel_height
    if v is not None and v.per_channel_scale:
        # In per-channel mode every channel renormalises into a unit-height
        # lane, so the absolute amplitude no longer drives the layout.
        return 1.0
    if v is not None:
        # Manual and (eased) auto both pin the lane height to `y_min/y_max` so spacing
        # stays stable, rather than recomputing from the visible data each frame. In
        # auto, `update_auto_scale` has already eased those toward the data range.
        span = float(v.y_max - v.y_min)
        return span if span > 0 else 1.0
    # No ViewerState (bare preview): derive from the visible trace.
    if plotted.size == 0:
        return 1.0
    finite = plotted[np.isfinite(plotted)]
    if finite.size == 0:
        return 1.0
    data_range = float(finite.max()) - float(finite.min())
    return data_range * 1.2 if data_range > 0 else 1.0


def resolve_channel_ranges(
    plotted: np.ndarray,
    channel_map: list[int],
) -> dict[int, tuple[float, float]]:
    """Per-channel `(min, max)` of the drawn trace, keyed by real channel index.

    `plotted[:, col]` is channel `channel_map[col]` (the enabled-only compaction); non-finite
    values are dropped, and an all-non-finite column is omitted. Vectorized (axis-0
    reductions) because it runs every frame in per-channel mode.
    """
    ranges: dict[int, tuple[float, float]] = {}
    if plotted.size == 0:
        return ranges
    finite = np.isfinite(plotted)
    if finite.all():  # common live case: no copy, plain axis-0 min/max
        lo = plotted.min(axis=0)
        hi = plotted.max(axis=0)
    else:  # drop non-finite per element, then nan-aware reduce (all-nan column ⇒ nan ⇒ skipped)
        masked = np.where(finite, plotted, np.nan)
        with np.errstate(invalid="ignore"):
            lo = np.nanmin(masked, axis=0)
            hi = np.nanmax(masked, axis=0)
    ok = np.isfinite(lo)
    for col, ch in enumerate(channel_map):
        if ok[col]:
            ranges[ch] = (float(lo[col]), float(hi[col]))
    return ranges


#: Time-bin width (ms) for the duration-based robust range. Each bin contributes one min and
#: one max; a transient filling fewer bins than the transient budget is dropped as an artifact.
_ROBUST_BIN_MS = 5.0


def robust_channel_ranges(
    data: np.ndarray,
    channel_map: list[int],
    transient_ms: float,
    window_s: float,
    display_filter: str,
    rms_window_ms: float,
    rms_hop_ms: float,
) -> dict[int, tuple[float, float]]:
    """Per-channel range that ignores transients shorter than ``transient_ms`` (movement artefacts).

    Split the visible window into equal-time bins, each contributing a min and max.
    Drop the ``k`` most extreme bin maxima/minima, with ``k`` covering the transient
    budget, and use the next extrema as the range. Duration distinguishes
    artefacts from contractions. Amplitude is not the criterion. A 10 ms artefact
    fills ~2 dropped bins, while a 50 ms contraction fills ~11 bins and is kept. ``rectify`` / ``rms_env`` are one-sided (lower bound pinned to 0, only the top
    trimmed), and ``rms_env``'s envelope is already time-binned, so its own points are the bins
    with the RMS smear folded into ``k``. ``transient_ms == 0`` degrades to plain min/max, as
    does too few bins.

    Uses reshape, axis-1 min/max and one axis-0 partition per frame.
    """
    n = len(data)
    if n == 0 or not channel_map:
        return {}
    one_sided = display_filter in ("rectify", "rms_env")
    if display_filter == "rms_env":
        highs = np.asarray(data)  # each envelope point ≈ one time bin (keep native dtype)
        lows = highs
        k = int(np.ceil((transient_ms + rms_window_ms) / max(rms_hop_ms, 1e-6)))
    else:
        bin_n = max(1, round(n * _ROBUST_BIN_MS / (window_s * 1000.0))) if window_s > 0 else 1
        n_bins = max(1, n // bin_n)
        head = np.asarray(data[: n_bins * bin_n]).reshape(n_bins, bin_n, -1)  # view, no copy/cast
        if np.isfinite(head).all():  # common live case: plain (fast) min/max, no nan bookkeeping
            highs = head.max(axis=1)  # (n_bins, n_ch)
            lows = head.min(axis=1)
        else:
            with np.errstate(invalid="ignore"):
                highs = np.nanmax(head, axis=1)
                lows = np.nanmin(head, axis=1)
        bin_ms = window_s * 1000.0 / n_bins if window_s > 0 else _ROBUST_BIN_MS
        k = int(np.ceil(transient_ms / max(bin_ms, 1e-6))) + (1 if transient_ms > 0 else 0)
    # A NaN bin must not corrupt the order statistic: park it at the non-selected end.
    highs = np.where(np.isfinite(highs), highs, -np.inf)
    lows = np.where(np.isfinite(lows), lows, np.inf)
    n_bins = highs.shape[0]
    k = max(0, min(k, (n_bins - 1) // 2))  # always keep ≥1 bin per side (→ min/max when few bins)
    hi_idx, lo_idx = n_bins - 1 - k, k
    hi = np.partition(highs, hi_idx, axis=0)[hi_idx]  # (k+1)-th largest bin-max per channel
    lo = np.zeros_like(hi) if one_sided else np.partition(lows, lo_idx, axis=0)[lo_idx]
    ranges: dict[int, tuple[float, float]] = {}
    for col, ch in enumerate(channel_map):
        if np.isfinite(hi[col]) and np.isfinite(lo[col]):
            ranges[ch] = (float(lo[col]), float(hi[col]))
    return ranges


#: Auto-scale CONTRACTION settle time (s) — how long to shrink the range when the signal
#: quietens (~95% at 3·tau), slow so it never jitters downward. Expansion is INSTANT: the
#: bound snaps out to contain a new peak, so nothing is ever clipped.
_SCALE_EASE_S = 5.0


def update_auto_scale(
    v: ViewerState,
    data: np.ndarray,
    channel_map: list[int],
    stream_name: str,
    now: float,
) -> None:
    """Ease `v.y_min`/`v.y_max` toward the drawn data's padded range (auto mode only).

    Uses a grow-fast / shrink-slow ease toward the drawn window's gain-scaled
    global min/max, replacing ImPlot's per-frame `auto_fit`. Expands instantly
    to avoid clipping peaks and contracts over ``_SCALE_EASE_S`` to limit
    downward jitter. Snaps on the first frame, after a large ``dt`` such as a
    pause, or when ``(active stream, channels, display filter, notch, gain)``
    changes so unrelated scales are never eased together. Runs only in auto
    mode with per-channel scaling off.
    """
    if v.scale_mode != "auto" or v.per_channel_scale:
        # Force a snap when auto resumes, so re-entering auto doesn't ease from stale/manual bounds.
        v.scale_ease_t = 0.0
        return
    # Artifact-robust range per channel, then take the UNION for the shared axis — never a global
    # scan (a contraction on one of many channels would be statistically drowned out). Gain-correct
    # (`plot_channel` draws `data * v.gain`).
    g = v.gain
    robust = robust_channel_ranges(
        data, channel_map, v.transient_ms, v.window, v.display_filter, v.rms_window_ms, v.rms_hop_ms
    )
    if not robust:
        return  # empty / all-NaN window: hold the current range
    lo = min(r[0] for r in robust.values()) * g
    hi = max(r[1] for r in robust.values()) * g
    if lo > hi:
        lo, hi = hi, lo
    span = hi - lo
    pad = span * 0.1 if span > 0 else 1.0
    target_lo, target_hi = lo - pad, hi + pad

    # `selected_stream`, not the stable widget id: a selectable viewer switching streams must
    # snap, not ease across an unrelated scale.
    key = (
        v.selected_stream or stream_name,
        tuple(channel_map),
        v.display_filter,
        v.mains_notch,
        g,
        v.rms_window_ms,
        v.rms_hop_ms,
        v.transient_ms,
    )
    if key != v.scale_ease_key or v.scale_ease_t <= 0.0:
        v.y_min, v.y_max = target_lo, target_hi  # snap: first frame / context change
    else:
        dt = max(0.0, now - v.scale_ease_t)  # backward clock ⇒ dt 0 ⇒ no move
        a = 1.0 - math.exp(-dt / (_SCALE_EASE_S / 3.0))  # contraction ease
        # Grow INSTANTLY (snap the bound out so a new peak never clips), shrink slowly (no jitter).
        v.y_max = target_hi if target_hi > v.y_max else v.y_max + a * (target_hi - v.y_max)
        v.y_min = target_lo if target_lo < v.y_min else v.y_min + a * (target_lo - v.y_min)
    v.scale_ease_key = key
    v.scale_ease_t = now


def update_per_channel_ranges(
    v: ViewerState,
    data: np.ndarray,
    channel_map: list[int],
    stream_name: str,
    now: float,
) -> dict[int, tuple[float, float]]:
    """Per-channel normalization ranges (GAINED) for per-channel mode, keyed by real channel.

    `per_channel_scale` is the *basis*; `scale_mode` decides whether it adapts:

    - Auto: ease each channel's range grow-fast (snap out so a louder channel never overflows
      its lane) / shrink-slow, snapping on the first frame / a newly-enabled channel / a context
      change (stream / channels / filter / notch / gain / rms).
    - Manual: hold the frozen ranges untouched, so a channel weakening or drifting stays
      visible against its captured reference. Only a *newly-enabled* channel is initialized
      from its current data; existing ones never move.

    Ranges include `v.gain`. In Auto it cancels in `plot_channel`; in Manual
    it magnifies traces against frozen references. `v.pc_ranges` stores ranges
    for drawn channels only.
    """
    g = v.gain
    args = (v.transient_ms, v.window, v.display_filter, v.rms_window_ms, v.rms_hop_ms)
    if v.scale_mode != "auto":  # MANUAL: hold frozen ranges; init only a newly-enabled channel
        need_init = any(ch not in v.pc_ranges for ch in channel_map)
        raw = robust_channel_ranges(data, channel_map, *args) if need_init else {}
        held: dict[int, tuple[float, float]] = {}
        for ch in channel_map:
            if ch in v.pc_ranges:
                held[ch] = v.pc_ranges[ch]
            elif ch in raw:
                lo, hi = raw[ch]
                held[ch] = (lo * g, hi * g)
        v.pc_ranges = held
        v.pc_ease_t = 0.0  # snap once when Auto resumes
        return held

    targets = robust_channel_ranges(data, channel_map, *args)
    key = (
        v.selected_stream or stream_name,
        tuple(channel_map),
        v.display_filter,
        v.mains_notch,
        g,
        v.rms_window_ms,
        v.rms_hop_ms,
        v.transient_ms,
    )
    snap = key != v.pc_ease_key or v.pc_ease_t <= 0.0
    dt = max(0.0, now - v.pc_ease_t)
    a = 1.0 - math.exp(-dt / (_SCALE_EASE_S / 3.0))  # contraction ease; expansion snaps instantly
    eased: dict[int, tuple[float, float]] = {}
    for ch, (r_lo, r_hi) in targets.items():
        t_lo, t_hi = r_lo * g, r_hi * g  # gained target
        prev = v.pc_ranges.get(ch)
        if snap or prev is None:  # first frame / context change / newly-enabled channel
            eased[ch] = (t_lo, t_hi)
        else:
            lo, hi = prev
            hi = t_hi if t_hi > hi else hi + a * (t_hi - hi)  # grow instantly, shrink slow
            lo = t_lo if t_lo < lo else lo + a * (t_lo - lo)
            eased[ch] = (lo, hi)
    v.pc_ranges = eased
    v.pc_ease_key = key
    v.pc_ease_t = now
    return eased


def ensure_specs(v: ViewerState, n_channels: int) -> None:
    """One reusable line spec per channel; `plot_channel` sets its look each frame."""
    if len(v.specs) >= n_channels:
        return
    v.specs = [implot.Spec() for _ in range(n_channels)]


def trace_color(ch: int, hovered_ch: int) -> imgui.ImVec4:
    """Channel ``ch``'s trace colour: its `PALETTE` entry, dimmed while another is hovered.

    Keyed on the channel rather than its drawn position, so a channel keeps its
    colour when others are switched off. The hovered trace keeps its own colour
    at full strength; an accent blue would collide with the palette's own blue.
    """
    c = PALETTE[ch % len(PALETTE)]
    alpha = 0.9 if hovered_ch < 0 else 1.0 if ch == hovered_ch else 0.25
    return imgui.ImVec4(c[0], c[1], c[2], alpha)


def lane_at(y: float, top: float, lane_height: float, n_lanes: int) -> int:
    """Index of the stacked lane holding plot coordinate ``y``, clamped to the lanes.

    Lane ``k`` spans ``[top - (k + 1) * lane_height, top - k * lane_height]``.
    """
    if n_lanes <= 0 or lane_height <= 0:
        return 0
    return min(max(int(math.floor((top - y) / lane_height)), 0), n_lanes - 1)


def lane_label_stride(n_lanes: int, height_px: float, label_px: float) -> int:
    """Label every k-th lane, k a power of two, so lane labels never overlap.

    ``height_px`` is the plot area's height; ``label_px`` one label's height with
    its breathing room. An unknown height (``inf``) labels every lane.
    """
    if n_lanes <= 1 or not math.isfinite(height_px):
        return 1
    lane = max(height_px, 1.0) / n_lanes
    k = 1
    while k * lane < label_px and k < n_lanes:
        k *= 2
    return k


def _hovered_lane_channel(v: ViewerState, channel_map: list[int], channel_height: float) -> int:
    """The channel whose lane is under the mouse, or -1 when the plot is not hovered."""
    if not channel_map or not implot.is_plot_hovered():
        return -1
    # Per-channel lanes are centred on their baseline; shared lanes span y_min..y_max.
    top = 0.5 * channel_height if v.per_channel_scale else v.y_max
    lane = lane_at(implot.get_plot_mouse_pos().y, top, channel_height, len(channel_map))
    return channel_map[lane]


def setup_axes(
    v: ViewerState,
    enabled: set[int],
    channel_height: float,
    channel_map: list[int],
    *,
    plot_height: float = math.inf,
) -> range:
    """Pin both axes and return the lanes (indices into ``channel_map``) that get a name.

    Neither axis draws tick labels. `draw_overlay` names the lanes and the time span
    over the trace, so the plot spends no width on a gutter and no height on a tick row.
    """
    no_labels = implot.AxisFlags_.no_tick_labels
    implot.setup_axis(implot.ImAxis_.x1, flags=no_labels)
    implot.setup_axis_limits(
        implot.ImAxis_.x1,
        0,
        v.window,
        implot.Cond_.always,  # type: ignore[attr-defined]
    )
    implot.setup_axis(implot.ImAxis_.y1, flags=no_labels)
    n_enabled = max(1, len(enabled))
    if v.per_channel_scale:
        # Pin to the fixed unit-lane geometry (each lane fills ±0.4 around baselines stacked by
        # `channel_height` == 1.0). NOT `auto_fit`: while a channel's eased range contracts its
        # trace occupies less than its lane, and auto_fit would zoom to that and cancel the ease.
        axis_min, axis_max = -0.5 - (n_enabled - 1) * channel_height, 0.5
    else:
        # Auto and manual apply the same fixed limits every frame; only the values differ
        # (auto's are eased by `update_auto_scale`). Pinning avoids `auto_fit`'s zoom jitter.
        axis_min = v.y_min - (n_enabled - 1) * channel_height
        axis_max = max(v.y_max, axis_min + 1e-6)
    implot.setup_axis_limits(
        implot.ImAxis_.y1,
        axis_min,
        axis_max,
        implot.Cond_.always,  # type: ignore[attr-defined]
    )
    if not channel_map:
        return range(0)
    # Every k-th lane only, once one name per lane would overlap; hovering a lane names
    # the rest. Grid lines sit on those lanes' baselines, where `plot_channel` draws them.
    inner = plot_height - 2 * implot.get_style().plot_padding.y
    k = lane_label_stride(len(channel_map), inner, imgui.get_text_line_height() * 1.15)
    lanes = range(0, len(channel_map), k)
    implot.setup_axis_ticks(implot.ImAxis_.y1, [-i * channel_height for i in lanes])
    return lanes


def draw_overlay(
    v: ViewerState,
    channel_map: list[int],
    ch_names: list[str] | None,
    lanes: range,
    channel_height: float,
) -> None:
    """Name ``lanes`` at the plot's left edge and the time span in its bottom corners.

    Each label sits on a translucent chip of the card's colour, over the trace, in
    place of a tick-label gutter and an x tick row. The left edge holds the oldest
    samples, the least needed ones, and the height the labels give back goes to
    the lanes. The swatch is the trace's own `PALETTE` colour.
    """
    draw = implot.get_plot_draw_list()
    pos, size = implot.get_plot_pos(), implot.get_plot_size()
    chip = imgui.get_color_u32(imgui.Col_.child_bg, 0.85)
    ink = imgui.get_color_u32(muted())
    pad, swatch, line = ui_px(3), ui_px(3), imgui.get_text_line_height()

    def label(x: float, y: float, text: str, color: int | None = None) -> float:
        inner = imgui.calc_text_size(text).x + (swatch + pad if color is not None else 0.0)
        # The first lane's baseline can sit closer to the edge than half a label.
        top = min(max(y - line / 2, pos.y + 1), pos.y + size.y - line - 1)
        draw.add_rect_filled(
            imgui.ImVec2(x, top - 1), imgui.ImVec2(x + inner + 2 * pad, top + line + 1), chip, pad
        )
        x += pad
        if color is not None:
            draw.add_rect_filled(
                imgui.ImVec2(x, top + 2), imgui.ImVec2(x + swatch, top + line - 2), color
            )
            x += swatch + pad
        draw.add_text(imgui.ImVec2(x, top), ink, text)
        return inner + 2 * pad

    implot.push_plot_clip_rect()
    column = 0.0
    for i in lanes:
        ch = channel_map[i]
        name = ch_names[ch] if ch_names and 0 <= ch < len(ch_names) else f"ch{ch}"
        c = PALETTE[ch % len(PALETTE)]
        y = implot.plot_to_pixels(0.0, -i * channel_height).y
        color = imgui.get_color_u32(imgui.ImVec4(c[0], c[1], c[2], 1.0))
        column = max(column, label(pos.x + pad, y, name, color))
    # The right edge is the newest sample: now, or the moment the display was frozen.
    bottom = pos.y + size.y - line / 2 - pad
    label(pos.x + column + 2 * pad, bottom, f"−{v.window:g} s")
    edge = "paused" if v.paused else "now"
    label(pos.x + size.x - imgui.calc_text_size(edge).x - 3 * pad, bottom, edge)
    implot.pop_plot_clip_rect()


def plot_channel(
    stream_name: str,
    v: ViewerState,
    channel_ranges: dict[int, tuple[float, float]] | None,
    ch_names: list[str] | None,
    hovered_ch: int,
    channel_height: float,
    xs_shared: np.ndarray,
    ys_all: np.ndarray,
    col_idx: int,
    ch: int,
) -> None:
    """Plot one trace, reading its already-decimated row out of `ys_all`.

    `xs_shared` / `ys_all` come from one `minmax_grid_all_shared_x` call in `render_plot`,
    covering every enabled column at once. `col_idx` selects both the row of `ys_all`
    (`frame.channel_map[col_idx] == ch`) and the vertical lane offset; colour/label/spec/range
    lookups key off `ch`, the real channel index, against full-width tables (`ch_names`,
    `v.specs`, `PALETTE`, `channel_ranges`).
    """
    col_ch = ys_all[col_idx]
    xs = xs_shared

    offset = -col_idx * channel_height
    if v.per_channel_scale:
        # `ch_data` and the ranges are both GAINED. In Auto gain cancels here (range is eased in the
        # same gained units); in Manual the range is frozen, so gain magnifies against it.
        ch_data = np.asarray(col_ch, dtype=np.float64) * v.gain
        if channel_ranges is not None and ch in channel_ranges:
            ch_min, ch_max = channel_ranges[ch]
        elif ch_data.size:
            ch_min = float(ch_data.min())
            ch_max = float(ch_data.max())
        else:
            ch_min = ch_max = 0.0
        ch_range = ch_max - ch_min
        if ch_range > 1e-12:
            ys = (ch_data - 0.5 * (ch_min + ch_max)) / ch_range * (channel_height * 0.8) + offset
        else:
            ys = np.full_like(ch_data, offset)
        ys = np.ascontiguousarray(ys, dtype=np.float64)
    else:
        ys = np.ascontiguousarray(col_ch * v.gain + offset, dtype=np.float64)
    label = ch_names[ch] if ch_names and ch < len(ch_names) else f"ch{ch}"
    spec = v.specs[ch]
    spec.line_color = trace_color(ch, hovered_ch)
    spec.line_weight = 2.5 if ch == hovered_ch else 1.0
    implot.plot_line(f"{label}##{stream_name}", xs, ys, spec)


def render_markers(
    ctx: Context,
    stream_name: str,
    v: ViewerState,
    ts: np.ndarray,
) -> None:
    if not v.show_markers or ctx.session is None or len(ts) == 0:
        return

    t0 = float(ts[0])
    t_last = float(ts[-1])
    by_class: dict[int, list[float]] = {}
    for ev in ctx.session.label_track:
        if t0 <= ev.timestamp <= t_last:
            by_class.setdefault(ev.class_index, []).append(float(ev.timestamp - t0))
    for ci, xs_list in by_class.items():
        if ci < 0:
            m = muted()  # unlabeled markers ride the theme's secondary tone
            color = imgui.ImVec4(m.x, m.y, m.z, 0.6)
        else:
            c = PALETTE[ci % len(PALETTE)]
            color = imgui.ImVec4(c[0], c[1], c[2], 0.7)
        spec = implot.Spec()
        spec.line_color = color
        spec.line_weight = 1.5
        implot.plot_inf_lines(
            f"label_{ci}##{stream_name}_mark",
            np.array(xs_list, dtype=np.float64),
            spec,
        )


#: How often `render_footer` recomputes the per-channel diagnostics readout. ~10 Hz keeps a
#: wide/high-rate window from paying the O(window_samples * n_channels) scan every frame.
_STATS_REFRESH_S = 0.1


def stats_need_recompute(
    cache: tuple[list[int], np.ndarray, np.ndarray, np.ndarray] | None,
    valid_channels: list[int],
    now: float,
    last_t: float,
) -> bool:
    """Whether the throttled footer stats must be recomputed this frame.

    Recompute when there is no cache, when the enabled-channel set changed (so a toggle
    updates immediately), or when `_STATS_REFRESH_S` has elapsed.
    """
    return cache is None or cache[0] != valid_channels or (now - last_t) >= _STATS_REFRESH_S


def channel_diagnostics(
    data_win: np.ndarray,
    valid_channels: list[int],
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Per-channel `(rms, pp, mean)` over the raw window, one vectorized pass.

    `valid_channels` are real channel indices into `data_win`'s columns (ascending). The
    three arrays are aligned to `valid_channels` order and NaN-propagating.

    Memory traffic dominates arithmetic. At 256 ch / 5 s / 10 kHz, a naive
    ``data_win[:, valid]`` fancy-index gather alone costs ~43 ms.
    Skip it when all channels are enabled and use one ``einsum`` pass for
    sum-of-squares without a temporary array, reducing ~57 ms to ~7 ms.
    """
    n = data_win.shape[0]
    if n == 0 or not valid_channels:
        z = np.zeros(len(valid_channels))
        return z, z, z
    # `valid_channels` is sorted, unique and column-bounded, so a length match means it is
    # exactly every column — use `data_win` directly and pay no gather.
    cols = data_win if len(valid_channels) == data_win.shape[1] else data_win[:, valid_channels]
    # Sum of squares in one fused pass, accumulated in float64 — no `cols*cols`
    # temporary, and more accurate than a float32 running sum over a long window.
    ssq = np.einsum("ij,ij->j", cols, cols, dtype=np.float64)
    total = cols.sum(axis=0, dtype=np.float64)
    rms_all = np.sqrt(ssq / n)
    mean_all = total / n
    pp_all = cols.max(axis=0) - cols.min(axis=0)
    return rms_all, pp_all, mean_all


def render_footer(
    stream_name: str,
    stream: Stream,
    v: ViewerState,
    frame: SignalFrame,
    enabled: set[int],
    ch_names: list[str] | None,
    show_diagnostics: bool,
) -> None:
    # Caller only renders the footer for a connected stream (viewer.py guards
    # `stream.info is None` and returns early), so info is non-None here.
    assert stream.info is not None
    frame_dt = _time.perf_counter() - frame.frame_start
    v.fps.append(frame_dt)
    if len(v.fps) > 60:
        v.fps.pop(0)
    avg_ms = np.mean(v.fps) * 1000
    # Real loop rate from ImGui (smoothed); `avg_ms` is viewer work, not the frame interval.
    ui_fps = imgui.get_io().framerate

    n_buf = stream._data.shape[0] if stream._data is not None else 0
    capacity = stream._data.maxlen if stream._data is not None else 0
    fill_pct = 100.0 * n_buf / capacity if capacity > 0 else 0.0
    paused_tag = f"  {fa.ICON_FA_PAUSE} PAUSED" if v.paused else ""

    # Points-per-channel actually drawn. In rms_env mode the trace is the *sparse* RMS
    # envelope (`frame.trace_ts`), already ~window/hop points and never decimated. Otherwise
    # `v.last_decim_n_out` is the plot loop's plot-width-derived target (stashed on `v` since
    # this runs after `end_plot()`); every channel shares the same raw window length.
    if v.display_filter == "rms_env":
        pts_str = f"{len(frame.trace_ts):,} pts/ch (RMS env)"
    else:
        raw_len = len(frame.data_win)
        n_out = v.last_decim_n_out or raw_len
        if raw_len > n_out:
            pts_str = f"MinMax {raw_len:,}→{n_out:,} pts/ch"
        else:
            pts_str = f"{raw_len:,} pts/ch (raw)"

    # Wrapped: the popup holding this has a fixed width.
    imgui.push_style_color(imgui.Col_.text, muted())
    imgui.text_wrapped(
        f"{ui_fps:.0f} fps ({avg_ms:.1f} ms viewer) | "
        f"fs={stream.info.fs:.0f} Hz | "
        f"{frame.n_channels} ch | "
        f"buf {fill_pct:.0f}% | "
        f"{pts_str}" + paused_tag,
    )
    imgui.pop_style_color()

    diag_on = v.show_diagnostics if v.show_diagnostics is not None else show_diagnostics
    if imgui.small_button(f"{'Hide' if diag_on else 'Show'} stats##{stream_name}_diag"):
        v.show_diagnostics = not diag_on
        diag_on = v.show_diagnostics
    if not diag_on or len(enabled) == 0:
        return

    valid_channels = [ch for ch in sorted(enabled) if ch < frame.data_win.shape[1]]
    if not valid_channels:
        return
    # The stats scan the *raw* (undecimated) window — tens of ms at a high sample rate /
    # wide window / many channels. Hence the `_STATS_REFRESH_S` throttle.
    cache = v.stats_cache
    if stats_need_recompute(cache, valid_channels, frame.frame_start, v.stats_last_t):
        rms_all, pp_all, mean_all = channel_diagnostics(frame.data_win, valid_channels)
        v.stats_cache = (valid_channels, rms_all, pp_all, mean_all)
        v.stats_last_t = frame.frame_start
    else:
        _, rms_all, pp_all, mean_all = cache

    for i, ch in enumerate(valid_channels):
        name = ch_names[ch] if ch_names and ch < len(ch_names) else f"ch{ch}"
        imgui.text_colored(
            muted(),
            f"  {name}: rms {rms_all[i]:.3f}  pp {pp_all[i]:.3f}  mean {mean_all[i]:+.3f}",
        )
