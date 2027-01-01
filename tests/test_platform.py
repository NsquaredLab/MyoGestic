"""Platform-specific branding uses the appropriate packaged icon."""

import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from myogestic import _platform, _theme


@pytest.mark.parametrize(
    "dark, shipped, expected_name",
    [
        (False, ["icon.png", "icon_macos.png", "icon_macos_dark.png"], "icon_macos.png"),
        (True, ["icon.png", "icon_macos.png", "icon_macos_dark.png"], "icon_macos_dark.png"),
        (True, ["icon.png", "icon_macos.png"], "icon_macos.png"),
        (False, ["icon.png"], "icon.png"),
    ],
)
def test_macos_dock_icon_selection(monkeypatch, tmp_path, dark, shipped, expected_name):
    app_settings = tmp_path / "app_settings"
    app_settings.mkdir()
    for name in shipped:
        (app_settings / name).touch()
    monkeypatch.setattr(_theme, "_is_mac_dark", lambda: dark)

    image = object()
    image_loader = Mock()
    image_loader.initWithContentsOfFile_.return_value = image
    app = Mock()
    appkit = SimpleNamespace(
        NSImage=SimpleNamespace(alloc=lambda: image_loader),
        NSApplication=SimpleNamespace(sharedApplication=lambda: app),
        NSApplicationActivationPolicyRegular=0,
    )
    monkeypatch.setitem(sys.modules, "AppKit", appkit)
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(_platform, "_assets_folder", lambda: str(tmp_path))

    _platform._try_set_macos_dock_icon()

    image_loader.initWithContentsOfFile_.assert_called_once_with(str(app_settings / expected_name))
    app.setActivationPolicy_.assert_called_once_with(appkit.NSApplicationActivationPolicyRegular)
    app.setApplicationIconImage_.assert_called_once_with(image)
    app.dockTile.return_value.display.assert_called_once_with()


def test_every_dock_icon_is_packaged():
    folder = Path(_platform._assets_folder()) / "app_settings"
    assert {"icon.png", "icon_macos.png", "icon_macos_dark.png"} <= {p.name for p in folder.iterdir()}
