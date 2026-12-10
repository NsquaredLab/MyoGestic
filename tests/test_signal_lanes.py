"""Lane labels, lane hover and the scale lock's readout in the signal viewer."""

import pytest

from myogestic.stream import ChannelGrid
from myogestic.widgets.signals._channel_grid import auto_shape, describe_channel
from myogestic.widgets.signals._controls import _range_text
from myogestic.widgets.signals._plot import lane_at, lane_label_stride
from myogestic.widgets.signals._state import ViewerState


@pytest.mark.parametrize(
    "n,height,label,expected",
    [(8, 400.0, 16.0, 1), (64, 346.0, 16.0, 4), (256, 346.0, 16.0, 16), (64, float("inf"), 16, 1)],
)
def test_lane_labels_thin_by_powers_of_two_until_they_fit(n, height, label, expected):
    k = lane_label_stride(n, height, label)
    assert k == expected
    if height != float("inf"):
        assert k * height / n >= label  # labelled lanes are at least one label apart


def test_lane_at_maps_plot_y_to_the_stacked_lane_and_clamps():
    # Shared lanes: y_max = 1, lane height 2, so lane k spans [-1 - 2k, 1 - 2k].
    assert lane_at(0.9, 1.0, 2.0, 4) == 0
    assert lane_at(-1.1, 1.0, 2.0, 4) == 1
    assert lane_at(-6.9, 1.0, 2.0, 4) == 3
    assert lane_at(5.0, 1.0, 2.0, 4) == 0  # above the first lane
    assert lane_at(-50.0, 1.0, 2.0, 4) == 3  # below the last


def test_describe_channel_names_its_electrode_position():
    grids = [ChannelGrid("IN1", auto_shape(list(range(64))))]
    assert describe_channel(27, None, grids) == "ch27 · IN1 row 4, col 4"
    assert describe_channel(3, ["a", "b", "c", "EDC"], None) == "EDC"


def test_lock_readout_is_in_stream_units():
    v = ViewerState(y_min=-0.5, y_max=0.4, gain=2.0)
    assert _range_text(v) == "±0.25"  # the axis is gained; the readout is not
    # An easing range must not flicker: nearby values read the same.
    assert {_range_text(ViewerState(y_min=-p, y_max=p)) for p in (3.68, 3.69, 3.71, 3.74)} == {
        "±3.7"
    }
    v.per_channel_scale = True
    assert _range_text(v) == "per ch"


@pytest.mark.parametrize(
    "peak,text",
    [(1200.0, "±1.2k"), (999.0, "±1k"), (250.0, "±250"), (0.012, "±12m"), (2.5e-4, "±250µ")],
)
def test_lock_readout_takes_an_si_prefix_so_it_fits_the_rail(peak, text):
    assert _range_text(ViewerState(y_min=-peak, y_max=peak)) == text


def test_lane_names_and_the_time_span_stay_inside_the_plot(implot_frame, monkeypatch):
    """64 lanes: the first lane's baseline sits nearer the top than half a label."""
    from imgui_bundle import imgui, implot

    from myogestic import Stream
    from myogestic.core import Context
    from myogestic.sources import SyntheticSource
    from myogestic.widgets import SignalViewer

    ctx = Context()
    stream = Stream("emg", source=SyntheticSource(n_channels=64, fs=500.0), window_ms=500)
    assert stream.reconnect()
    stream._acquire_step()
    ctx.streams["emg"] = stream
    viewer = SignalViewer("emg", widget_id="lane_overlay", initial_channels=range(64))
    texts, plot = [], {}
    real_list = implot.get_plot_draw_list

    class Recorder:
        def __init__(self, draw):
            self._draw = draw

        def add_rect_filled(self, *args, **kwargs):
            self._draw.add_rect_filled(*args, **kwargs)

        def add_text(self, pos, col, text):
            texts.append((text, pos.x, pos.y))
            self._draw.add_text(pos, col, text)

    def draw_list():
        plot["pos"], plot["size"] = implot.get_plot_pos(), implot.get_plot_size()
        return Recorder(real_list())

    monkeypatch.setattr(implot, "get_plot_draw_list", draw_list)

    def draw():
        imgui.begin_child("cell", imgui.ImVec2(600, 400))
        viewer.ui(ctx)
        imgui.end_child()

    try:
        implot_frame(draw)
    finally:
        stream.disconnect()
    pos, size, line = plot["pos"], plot["size"], imgui.get_text_line_height()
    assert {"ch0", "now"} <= {text for text, *_ in texts}
    for text, x, y in texts:
        assert pos.x <= x and x + imgui.calc_text_size(text).x <= pos.x + size.x, text
        assert pos.y <= y and y + line <= pos.y + size.y, text


def test_hovering_a_lane_highlights_and_names_that_trace(implot_frame, monkeypatch):
    """The live path: lane 2 thickens in its own colour, the rest dim, and it is named."""
    from imgui_bundle import imgui, implot

    from myogestic import Stream
    from myogestic.core import Context
    from myogestic.sources import SyntheticSource
    from myogestic.widgets import SignalViewer
    from myogestic.widgets.common import PALETTE

    ctx = Context()
    stream = Stream("emg", source=SyntheticSource(n_channels=8, fs=500.0), window_ms=500)
    assert stream.reconnect()
    stream._acquire_step()
    ctx.streams["emg"] = stream
    viewer = SignalViewer("emg", widget_id="lane_hover")

    lines, tips, plot = {}, [], {}
    real_line, real_end, real_tip = implot.plot_line, implot.end_plot, imgui.set_tooltip

    def line(label, xs, ys, spec, *args, **kwargs):
        lines[label.split("##")[0]] = (spec.line_weight, spec.line_color.x, spec.line_color.w)
        return real_line(label, xs, ys, spec, *args, **kwargs)

    def end():
        plot["pos"], plot["size"] = implot.get_plot_pos(), implot.get_plot_size()
        real_end()

    def tip(text, *args):
        tips.append(text)
        real_tip(text, *args)

    monkeypatch.setattr(implot, "plot_line", line)
    monkeypatch.setattr(implot, "end_plot", end)
    monkeypatch.setattr(imgui, "set_tooltip", tip)

    def draw():
        imgui.begin_child("cell", imgui.ImVec2(600, 400))
        viewer.ui(ctx)
        imgui.end_child()

    io = imgui.get_io()
    try:
        io.mouse_pos = imgui.ImVec2(-1000, -1000)
        implot_frame(draw)
        assert plot, "the viewer drew no plot"
        pos, size = plot["pos"], plot["size"]
        io.mouse_pos = imgui.ImVec2(pos.x + size.x / 2, pos.y + size.y * 2.5 / 8)  # lane 2
        for _ in range(3):
            lines.clear()
            tips.clear()
            implot_frame(draw)
    finally:
        stream.disconnect()

    hovered = [name for name, (weight, *_) in lines.items() if weight == 2.5]
    assert hovered == ["ch2"]
    assert lines["ch2"][1:] == pytest.approx((PALETTE[2][0], 1.0))
    assert lines["ch3"][1:] == pytest.approx((PALETTE[3][0], 0.25))
    assert "ch2" in tips
