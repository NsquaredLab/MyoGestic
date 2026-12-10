"""`begin_popover` keeps a popup inside the app window only while it fits there."""

import pytest
from imgui_bundle import imgui

from myogestic.widgets.common import begin_popover


@pytest.fixture
def ctx():
    imgui.create_context()
    io = imgui.get_io()
    io.display_size = imgui.ImVec2(800, 600)
    io.delta_time = 1.0 / 60.0
    io.backend_flags = io.backend_flags | imgui.BackendFlags_.renderer_has_textures
    yield
    imgui.destroy_context()


@pytest.mark.parametrize("width,locked", [(300, True), (1200, False)])
def test_a_popup_is_locked_inside_the_app_only_while_it_fits(ctx, monkeypatch, width, locked):
    calls = []
    real = imgui.set_next_window_viewport
    monkeypatch.setattr(
        imgui, "set_next_window_viewport", lambda vid: (calls.append(vid), real(vid))
    )
    for frame in range(4):
        calls.clear()
        imgui.new_frame()
        imgui.begin("host")
        if frame == 0:
            imgui.open_popup("pop")
        if begin_popover("pop"):
            imgui.dummy(imgui.ImVec2(width, 100))
            imgui.end_popup()
        imgui.end()
        imgui.render()
    assert bool(calls) is locked


def test_a_floating_window_grows_past_the_app_rather_than_clipping(ctx):
    from myogestic.widgets.common import begin_floating

    for _ in range(4):
        imgui.new_frame()
        if begin_floating("##wide", imgui.WindowFlags_.always_auto_resize):
            imgui.dummy(imgui.ImVec2(1200, 100))
        imgui.end()
        imgui.render()
    window = imgui.internal.find_window_by_name("##wide")
    assert window.size.x >= 1200


@pytest.mark.parametrize("mac", [True, False])
def test_the_close_control_sits_where_the_platform_puts_it(ctx, monkeypatch, mac):
    """macOS: a red dot before the title. Elsewhere: an ✕ at the row's right end."""
    from myogestic.widgets import common

    monkeypatch.setattr(common, "CLOSE_LEADS", mac)
    clicked = []
    for _ in range(2):
        imgui.new_frame()
        imgui.set_next_window_size(imgui.ImVec2(400, 200))
        imgui.set_next_window_pos(imgui.ImVec2(0, 0))
        imgui.begin("row")
        closed = common.close_control("x", leading=True)
        left = imgui.get_item_rect_min().x
        imgui.text("Title")
        title = imgui.get_item_rect_min().x
        closed |= common.close_control("x", leading=False)
        right = imgui.get_item_rect_max().x
        pad = imgui.get_style().window_padding.x
        edge = imgui.get_window_pos().x + imgui.get_window_size().x - pad
        imgui.end()
        imgui.render()
        clicked.append(closed)
    if mac:
        assert left < title  # the dot comes first, the title after it
    else:
        assert right == pytest.approx(edge, abs=1)  # the ✕ ends at the row's right edge
    assert not any(clicked)


@pytest.mark.parametrize("y,pivot_y", [(100.0, 0.0), (500.0, 1.0)])
def test_a_rail_window_opens_upward_from_a_low_button(ctx, monkeypatch, y, pivot_y):
    """From the lower half of the app it grows up from the button, so it stays inside."""
    from myogestic.widgets.signals import _controls

    calls = []
    monkeypatch.setattr(imgui, "set_next_window_pos", lambda pos, cond, pivot: calls.append(pivot))
    imgui.new_frame()
    _controls._open_beside((700.0, y, 740.0, y + 30.0), imgui.get_frame_count())
    imgui.end_frame()
    assert calls[0].y == pivot_y
