"""Where the integrations look for the receiver's ui.sock, on the host and inside the Flatpak."""

from pathlib import Path

from couchloom_protocol import sandbox

from couchloom_integrations.receiver_client import socket_path

APP_ID = "io.github.plasmabigscreensuite.CouchloomCast"


def test_on_the_host(monkeypatch, tmp_path):
    monkeypatch.setattr(sandbox, "FLATPAK_INFO", tmp_path / "absent")
    monkeypatch.setenv("XDG_RUNTIME_DIR", "/run/user/1000")
    assert socket_path() == Path("/run/user/1000/couchloom-cast/ui.sock")


def test_inside_the_flatpak(monkeypatch, tmp_path):
    info = tmp_path / ".flatpak-info"
    info.write_text(f"[Application]\nname={APP_ID}\n")
    monkeypatch.setattr(sandbox, "FLATPAK_INFO", info)
    monkeypatch.setenv("FLATPAK_ID", APP_ID)
    monkeypatch.setenv("XDG_RUNTIME_DIR", "/run/user/1000")
    assert socket_path() == Path(f"/run/user/1000/app/{APP_ID}/couchloom-cast/ui.sock")
