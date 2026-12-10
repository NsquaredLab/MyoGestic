"""The signal viewer's control rail: layout and reachability through its real ImGui popups."""

from types import SimpleNamespace

import pytest
from imgui_bundle import imgui

from myogestic.core import Context
from myogestic.sources import SyntheticSource
from myogestic.stream import Stream
from myogestic.widgets import SignalViewer, common
from myogestic.widgets.signals import _controls, _state
from myogestic.widgets.signals import viewer as viewer_module


@pytest.fixture
def toolbar(imgui_frame, monkeypatch):
    """Track submitted items, keeping real layout, popup and style-stack behavior."""
    monkeypatch.setattr(_state, "_viewers", {})
    ctx = Context()
    stream = Stream(
        "emg", source=SyntheticSource(n_channels=8, fs=2048), window_ms=500, buffer_ms=60000
    )
    assert stream.reconnect()
    stream._acquire_step()
    ctx.streams["emg"] = stream
    viewer = SignalViewer("emg", widget_id="toolbar", selectable=True)
    ui = SimpleNamespace(
        ctx=ctx,
        viewer=viewer,
        items={},
        click="",
        changes={},
        popups=set(),
        title_y=0.0,
        plot=(0.0, 0.0, 0.0),
        texts=[],
        width=900,
        height=450,
        bounds={},
    )

    def track(name):
        real = getattr(imgui, name)

        def submit(label, *args, **kwargs):
            result = real(label, *args, **kwargs)
            lo, hi = imgui.get_item_rect_min(), imgui.get_item_rect_max()
            ui.items[label] = (lo.x, lo.y, hi.x, hi.y, imgui.get_id(label))
            ui.bounds[label] = imgui.get_window_pos().x + imgui.get_window_size().x
            if label in ui.changes:
                return True, ui.changes.pop(label)
            if ui.click and label.endswith(ui.click):
                ui.click = ""
                return (True, result[1]) if isinstance(result, tuple) else True
            return result

        monkeypatch.setattr(imgui, name, submit)

    for name in (
        "button",
        "small_button",
        "combo",
        "slider_float",
        "input_float",
        "checkbox",
        "menu_item",
    ):
        track(name)

    real_colored = imgui.text_colored

    def colored(color, text):
        real_colored(color, text)
        ui.texts.append(text)

    monkeypatch.setattr(imgui, "text_colored", colored)

    real_popup = imgui.begin_popup

    def popup(label, *args, **kwargs):
        opened = real_popup(label, *args, **kwargs)
        if opened:
            ui.popups.add(label)
        return opened

    monkeypatch.setattr(imgui, "begin_popup", popup)
    real_header = common.panel_header

    def header(*args, **kwargs):
        real_header(*args, **kwargs)
        if args[0] == "emg":
            ui.title_y = imgui.get_item_rect_min().y

    for module in (common, viewer_module, _controls):
        monkeypatch.setattr(module, "panel_header", header, raising=False)

    def plot(**kwargs):
        top_left = imgui.get_cursor_screen_pos()
        width = kwargs["size"][0]
        width = width if width > 0 else imgui.get_content_region_avail().x + width
        ui.plot = (top_left.x, top_left.y, top_left.x + width)
        imgui.dummy(imgui.ImVec2(width, 80))

    monkeypatch.setattr(viewer_module, "render_plot", plot)
    real_frame = viewer_module.build_signal_frame

    def signal_frame(stream, state, enabled):
        ui.state = state
        return real_frame(stream, state, enabled)

    monkeypatch.setattr(viewer_module, "build_signal_frame", signal_frame)

    def draw():
        ui.items.clear()
        ui.popups.clear()
        ui.texts.clear()
        ui.title_y = 0.0
        imgui.begin_child("toolbar_cell", imgui.ImVec2(ui.width, ui.height))
        ui.cell_bottom = imgui.get_window_pos().y + imgui.get_window_size().y
        viewer.ui(ctx)
        imgui.end_child()

    def frame(click="", changes=None):
        ui.click = click
        ui.changes.update(changes or {})
        imgui_frame(draw)

    ui.frame = frame
    try:
        yield ui
    finally:
        stream.disconnect()
        _controls._grid_ui.pop("toolbar", None)


def _cell_right(toolbar):
    return next(right for label, right in toolbar.bounds.items() if label.endswith("_pause"))


def _rail(toolbar):
    """Rects of the rail's own controls (popups excluded), keyed by id suffix."""
    ids = ("source", "pause", "df", "scale", "channels", "display")
    return {
        label.split("##toolbar_")[-1]: rect[:4]
        for label, rect in toolbar.items.items()
        if label.split("##toolbar_")[-1] in ids
    }


@pytest.mark.parametrize("width", [400, 600, 900])
def test_the_plot_takes_the_full_height_and_the_rail_its_own_column(toolbar, width):
    """No header row over the plot: it starts at the top, and the rail sits to its right."""
    toolbar.width = width
    toolbar.frame()
    rail = _rail(toolbar)
    assert set(rail) == {"pause", "df", "scale", "channels", "display"}
    plot_left, plot_top, plot_right = toolbar.plot
    lefts = {round(rect[0], 3) for rect in rail.values()}
    assert len(lefts) == 1, "the rail's buttons share one column"
    assert plot_top <= toolbar.title_y, "the title must not take a row above the plot"
    assert plot_right < min(lefts)
    assert max(rect[2] for rect in rail.values()) <= _cell_right(toolbar)


def test_a_short_tile_flows_the_rail_into_columns_rather_than_overflowing(toolbar):
    toolbar.height = 120
    toolbar.frame()
    rail = _rail(toolbar)
    assert len({round(rect[0], 3) for rect in rail.values()}) == 2
    assert max(rect[3] for rect in rail.values()) <= toolbar.cell_bottom
    assert toolbar.plot[2] < min(rect[0] for rect in rail.values())
    assert "8/8" not in toolbar.texts, "a short tile drops the captions first"


def test_the_rail_width_ignores_the_live_values(toolbar):
    """An easing range or a new channel count must not move the plot's edge (no shaking)."""
    toolbar.frame()
    first = (toolbar.plot, _rail(toolbar))
    toolbar.state.scale_mode = "manual"
    toolbar.state.y_min, toolbar.state.y_max = -123456.0, 123456.0
    toolbar.frame()
    assert "±120k" in toolbar.texts
    assert (toolbar.plot, _rail(toolbar)) == first


def test_a_long_title_truncates_inside_the_rail(toolbar, monkeypatch):
    shown = []
    text = imgui.text

    def track(label):
        text(label)
        if label.startswith("A") and label.endswith("…"):
            shown.append((label, imgui.get_item_rect_max().x))

    monkeypatch.setattr(imgui, "text", track)
    toolbar.viewer._title = "A very long panel name"
    toolbar.frame()
    (label, right), *_ = shown
    assert label.endswith("…")
    assert right <= _cell_right(toolbar)


def test_display_window_controls_share_label_column(toolbar, monkeypatch):
    headers = []
    header = _controls.panel_header

    def track(title, *args, **kwargs):
        headers.append(title)
        header(title, *args, **kwargs)

    monkeypatch.setattr(_controls, "panel_header", track)
    toolbar.frame("toolbar_display")
    toolbar.frame("toolbar_more")
    controls = ["win", "detail", "gain", "transient", "lanes_seg0", "notch_seg0"]
    lefts = [
        next(
            rect[0] for label, rect in toolbar.items.items() if label.endswith(f"toolbar_{control}")
        )
        for control in controls
    ]
    assert lefts == [lefts[0]] * len(controls)
    assert "Diagnostics" in headers
    assert "Footer" not in headers


def test_display_window_opens(imgui_frame, toolbar, monkeypatch):
    """Display opens its window and is selected on the following frame."""
    selected = []
    real_push = _controls.push_selected

    def push():
        selected.append(True)
        real_push()

    monkeypatch.setattr(_controls, "push_selected", push)
    toolbar.frame("toolbar_display")
    toolbar.frame()
    assert toolbar.state.display_open
    assert selected, "the open Display button needs a persistent selected cue"
    assert any(label.endswith("toolbar_win") for label in toolbar.items)


def test_every_control_reachable(imgui_frame, toolbar, monkeypatch):
    """Both windows retain all controls, including conditional range and RMS inputs."""
    monkeypatch.setattr(common, "CLOSE_LEADS", False)  # the ✕ button, on any platform
    toolbar.frame("toolbar_df")
    toolbar.frame("toolbar_df_rms_env")
    assert toolbar.state.display_filter == "rms_env"
    toolbar.frame("toolbar_display")
    toolbar.frame("toolbar_scale")
    toolbar.frame("toolbar_more")
    expected = {
        "toolbar_pause",
        "toolbar_df",
        "toolbar_scale",
        "toolbar_more",
        "toolbar_win",
        "toolbar_detail",
        "toolbar_one_to_one",
        "toolbar_gain",
        "toolbar_transient",
        "toolbar_lanes_seg0",
        "toolbar_lanes_seg1",
        "toolbar_notch_seg0",
        "toolbar_notch_seg1",
        "toolbar_notch_seg2",
        "toolbar_diag",
        "toolbar_ymin",
        "toolbar_ymax",
        "toolbar_rmswin",
        "toolbar_rmshop",
    }
    submitted = {label.split("##")[-1] for label in toolbar.items}
    assert expected <= submitted
    toolbar.frame("toolbar_channels")
    toolbar.frame()
    assert _controls._grid_ui["toolbar"].show_grid  # the channel button opens a window
    submitted = {label.split("##")[-1] for label in toolbar.items}
    assert {f"toolbar_bar_{op}" for op in ("all", "none", "invert", "close")} <= submitted
    toolbar.frame("toolbar_bar_none")
    toolbar.frame()
    assert "0/8" in toolbar.texts
    toolbar.frame("toolbar_bar_invert")
    toolbar.frame()
    assert "8/8" in toolbar.texts
    toolbar.frame("toolbar_bar_close")
    assert not _controls._grid_ui["toolbar"].show_grid


@pytest.mark.parametrize(
    "selectable,count,expected", [(True, 1, False), (True, 2, True), (False, 2, False)]
)
def test_stream_picker_only_with_two_streams(toolbar, selectable, count, expected):
    """The source button earns its rail slot only for selectable multi-stream viewers."""
    toolbar.viewer._selectable = selectable
    toolbar.ctx.streams["emg"]._source.discover = lambda: []
    if count == 2:
        toolbar.ctx.streams["aux"] = toolbar.ctx.streams["emg"]
    toolbar.frame("toolbar_source")
    toolbar.frame()
    assert any(label.endswith("toolbar_source") for label in toolbar.items) is expected
    assert any(label.endswith("toolbar_sel") for label in toolbar.items) is expected
    assert ("toolbar_source_popup" in toolbar.popups) is expected


@pytest.mark.parametrize("show_title", [True, False])
def test_show_controls_false_keeps_only_the_title(toolbar, show_title):
    """A watch-only tile: the rail keeps the title, or goes entirely and frees its column."""
    toolbar.frame()
    with_rail = toolbar.plot
    toolbar.state.show_controls = False
    toolbar.viewer._show_title = show_title
    toolbar.frame()
    assert not _rail(toolbar)
    assert bool(toolbar.title_y) is show_title
    assert (toolbar.plot[2] > with_rail[2]) is not show_title


def test_display_window_controls_fit(toolbar):
    """Detailed statistics must not push their Show stats action out of the window."""
    toolbar.frame("toolbar_display")
    toolbar.frame("toolbar_more")
    toolbar.frame()
    assert any(label.endswith("toolbar_diag") for label in toolbar.items)
    for label, rect in toolbar.items.items():
        if label.endswith(("toolbar_diag", "toolbar_one_to_one", "toolbar_transient")):
            assert rect[2] <= toolbar.bounds[label], label


@pytest.mark.parametrize(
    "control,value,attribute,expected",
    [
        ("##toolbar_win", 2.5, "window", 2.5),
        ("##toolbar_detail", 50.0, "detail_factor", 1.5),
        ("##toolbar_gain", 2.0, "gain", 2.0),
        ("##toolbar_transient", 20.0, "transient_ms", 20.0),
        ("toolbar_notch_seg1", None, "mains_notch", 50),
        ("toolbar_lanes_seg1", None, "per_channel_scale", True),
        ("toolbar_one_to_one", None, "one_to_one", True),
        ("toolbar_scale", None, "scale_mode", "manual"),
        ("toolbar_diag", None, "show_diagnostics", True),
    ],
)
def test_display_control_changes_state(toolbar, control, value, attribute, expected):
    """Moved controls still update the state consumed by the plot."""
    toolbar.frame("toolbar_display")
    toolbar.frame("toolbar_more")
    toolbar.frame(control if value is None else "", {control: value} if value is not None else {})
    assert getattr(toolbar.state, attribute) == expected


def test_the_display_window_opens_at_its_final_width(toolbar, monkeypatch):
    """Auto-fit against fill-width sliders would lose its padding every frame and shrink."""
    widths = []
    real = _controls._render_display_body

    def body(*args):
        real(*args)
        widths.append(imgui.get_window_size().x)

    monkeypatch.setattr(_controls, "_render_display_body", body)
    toolbar.frame("toolbar_display")
    for _ in range(4):
        toolbar.frame()
    toolbar.frame("toolbar_more")
    for _ in range(4):
        toolbar.frame()
    assert len(set(widths)) == 1, widths
