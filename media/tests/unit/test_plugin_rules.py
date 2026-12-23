"""Plugin helpers: the room name AirPlay announces and where the player's sockets live."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from couchloom_media import plugin


def boom() -> str:
    raise RuntimeError("settings not loaded yet")


@pytest.mark.parametrize(
    ("tv_name", "expected"),
    [
        ("Living Room TV", "Living Room TV"),
        (lambda: "Den TV", "Den TV"),
        (lambda: None, "tv-box"),
        (None, "tv-box"),
        ("", "tv-box"),
        (boom, "tv-box"),
    ],
)
def test_room_name(monkeypatch, tv_name, expected):
    monkeypatch.setattr(plugin.socket, "gethostname", lambda: "tv-box")
    assert plugin._room_name(SimpleNamespace(tv_name=tv_name)) == expected


def test_room_name_without_the_attribute(monkeypatch):
    monkeypatch.setattr(plugin.socket, "gethostname", lambda: "tv-box")
    assert plugin._room_name(object()) == "tv-box"


def test_runtime_dir(monkeypatch):
    monkeypatch.setenv("XDG_RUNTIME_DIR", "/run/user/1000")
    assert plugin.runtime_dir() == Path("/run/user/1000/couchloom-cast")
    monkeypatch.delenv("XDG_RUNTIME_DIR")
    monkeypatch.setattr(plugin.os, "getuid", lambda: 1234)
    assert plugin.runtime_dir() == Path("/run/user/1234/couchloom-cast")


def test_runtime_dir_inside_the_flatpak(monkeypatch, tmp_path):
    """mpv's IPC socket sits next to ui.sock, in the folder the Flatpak's instances share."""
    from couchloom_protocol import sandbox

    info = tmp_path / ".flatpak-info"
    info.write_text("[Application]\nname=io.github.plasmabigscreensuite.CouchloomCast\n")
    monkeypatch.setattr(sandbox, "FLATPAK_INFO", info)
    monkeypatch.setenv("FLATPAK_ID", "io.github.plasmabigscreensuite.CouchloomCast")
    monkeypatch.setenv("XDG_RUNTIME_DIR", "/run/user/1000")
    assert plugin.runtime_dir() == Path(
        "/run/user/1000/app/io.github.plasmabigscreensuite.CouchloomCast/couchloom-cast"
    )
