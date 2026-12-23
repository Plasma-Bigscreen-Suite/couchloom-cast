"""The bridge link's rules that need no socket: its config, request ids, Control replies, state."""

from __future__ import annotations

import json
import os

import pytest

from couchloom_adapters.bridge import (
    BridgeError,
    BridgeLink,
    default_config_path,
    load_bridge_config,
    request_id,
)

TOKEN = "fixture-bridge-token-0123456789abcdef0123"


def write_config(folder, data, *, mode=0o600, folder_mode=0o700):
    folder.mkdir(mode=folder_mode, exist_ok=True)
    os.chmod(folder, folder_mode)
    path = folder / "config.json"
    path.write_text(json.dumps(data) if not isinstance(data, str) else data)
    os.chmod(path, mode)
    return path


def test_the_default_config_is_the_bridges_own_under_xdg_config_home(monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "conf"))
    assert default_config_path() == tmp_path / "conf" / "bigscreen-bridge" / "config.json"
    monkeypatch.delenv("XDG_CONFIG_HOME")
    assert default_config_path().parts[-3:] == (".config", "bigscreen-bridge", "config.json")


def test_inside_the_flatpak_the_config_is_the_hosts_one(monkeypatch, tmp_path):
    """The sandbox's XDG_CONFIG_HOME is its private folder; the manifest exposes the host's
    ~/.config/bigscreen-bridge read-only at its own path, so that is where it is read."""
    from couchloom_protocol import sandbox

    app_id = "io.github.plasmabigscreensuite.CouchloomCast"
    info = tmp_path / ".flatpak-info"
    info.write_text(f"[Application]\nname={app_id}\n")
    monkeypatch.setattr(sandbox, "FLATPAK_INFO", info)
    monkeypatch.setenv("FLATPAK_ID", app_id)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / f"home/.var/app/{app_id}/config"))
    assert default_config_path() == tmp_path / "home/.config/bigscreen-bridge/config.json"


def test_config_must_be_private_and_hold_a_usable_token(tmp_path):
    good = write_config(tmp_path / "bridge", {"token": TOKEN, "port": 8765})
    assert load_bridge_config(good)["token"] == TOKEN
    shared = write_config(tmp_path / "shared", {"token": TOKEN}, mode=0o644)
    with pytest.raises(PermissionError):
        load_bridge_config(shared)
    open_folder = write_config(tmp_path / "open", {"token": TOKEN}, folder_mode=0o755)
    with pytest.raises(PermissionError):
        load_bridge_config(open_folder)
    for bad in ({"token": "short"}, {"token": 12345}, ["not", "an", "object"]):
        with pytest.raises(ValueError):
            load_bridge_config(write_config(tmp_path / "bad", bad))
    folder = tmp_path / "dir"
    folder.mkdir(mode=0o700)
    (folder / "config.json").mkdir(mode=0o700)
    with pytest.raises(PermissionError):
        load_bridge_config(folder / "config.json")  # not a regular file


def test_request_ids_are_stable_per_command_and_step():
    assert request_id("cmd-1", "open") == request_id("cmd-1", "open")
    assert request_id("cmd-1", "open") != request_id("cmd-1", "seek")
    assert request_id("x" * 500, "y" * 200).startswith("cast-") and len(request_id("x", "y" * 200)) == 128


@pytest.mark.parametrize(
    ("host", "url"),
    [
        ("0.0.0.0", "http://127.0.0.1:9001/ws"),
        ("::", "http://[::1]:9001/ws"),
        ("127.0.0.1", "http://127.0.0.1:9001/ws"),
        ("::1", "http://[::1]:9001/ws"),
    ],
)
def test_the_endpoint_is_always_reached_on_loopback(tmp_path, host, url):
    path = write_config(tmp_path / "bridge", {"token": TOKEN, "host": host, "port": 9001})
    assert BridgeLink(path)._endpoint() == (url, TOKEN)


def test_defaults_and_invalid_ports(tmp_path):
    path = write_config(tmp_path / "bridge", {"token": TOKEN})
    assert BridgeLink(path)._endpoint() == ("http://127.0.0.1:8765/ws", TOKEN)
    for port in (0, 70000, "8765", True):
        path = write_config(tmp_path / "bridge", {"token": TOKEN, "port": port})
        with pytest.raises(ValueError):
            BridgeLink(path)._endpoint()
    assert BridgeLink(url="http://127.0.0.1:1/ws", token=TOKEN)._endpoint() == (
        "http://127.0.0.1:1/ws",
        TOKEN,
    )


async def test_no_config_means_the_bridge_is_not_set_up(tmp_path):
    link = BridgeLink(tmp_path / "missing.json")
    with pytest.raises(BridgeError) as caught:
        await link.connect()
    assert caught.value.code == "player_unreachable" and not caught.value.sent
    assert link.last_error == "The Bigscreen Bridge is not set up for this user"
    assert await link.fresh_app("vacuumtube") is None
    await link.close()


def control_replying(*replies):
    calls = []

    async def control(payload: str):
        calls.append(json.loads(payload))
        return replies[len(calls) - 1]

    return control, calls


async def test_transport_commands_use_control_and_its_replies():
    control, calls = control_replying(
        json.dumps({"id": "r1", "ok": True, "result": {"app": "stremio"}}),
        json.dumps(
            {"id": "r2", "ok": False, "error": {"code": "not_ready", "message": "Stremio TV is busy"}}
        ),
        json.dumps({"id": "r3", "ok": False, "error": {"code": "timeout"}}),
        json.dumps({"id": "r4", "ok": False}),
        "not json",
    )
    link = BridgeLink(url="http://127.0.0.1:1/ws", token=TOKEN, control=control)
    assert await link.control("focus", rid="r1", app="stremio") == {"app": "stremio"}
    assert calls[0] == {"id": "r1", "command": "focus", "app": "stremio"}
    with pytest.raises(BridgeError) as not_ready:
        await link.control("pause", app="stremio")
    assert not_ready.value.code == "not_ready" and not not_ready.value.sent  # never reached the app
    assert str(not_ready.value) == "Stremio TV is busy"
    with pytest.raises(BridgeError) as timeout:
        await link.control("seek", app="vacuumtube", position=12.0)
    assert timeout.value.code == "timeout" and timeout.value.sent  # it may have acted
    with pytest.raises(BridgeError) as bare:
        await link.control("stop", app="vacuumtube")
    assert bare.value.code == "internal" and str(bare.value) == "Bridge error"
    with pytest.raises(BridgeError) as unreadable:
        await link.control("play", app="vacuumtube")
    assert unreadable.value.code == "internal" and unreadable.value.sent
    assert len(calls) == 5 and len({c["id"] for c in calls}) == 5


async def test_without_a_session_bus_transport_falls_back_to_the_websocket(tmp_path, monkeypatch):
    monkeypatch.delenv("DBUS_SESSION_BUS_ADDRESS", raising=False)
    link = BridgeLink(tmp_path / "missing.json")
    assert await link._control_call("{}") is None
    with pytest.raises(BridgeError) as caught:  # the WebSocket then needs the bridge's config
        await link.control("pause", app="vacuumtube")
    assert caught.value.code == "player_unreachable"


def test_state_frames_replace_the_snapshot_and_reach_listeners():
    link = BridgeLink(url="http://127.0.0.1:1/ws", token=TOKEN)
    seen = []
    unsubscribe = link.subscribe(seen.append)
    link._state({"type": "result", "id": "x"})
    link._state(["not", "a", "frame"])
    assert link.snapshot is None and not seen
    frame = {"type": "state", "apps": ["junk", {"id": "stremio", "installed": True}]}
    link._state(frame)
    assert link.snapshot is frame and seen == [frame] and link._snapshot_event.is_set()
    assert link.app("stremio") == {"id": "stremio", "installed": True} and link.app("vacuumtube") is None
    unsubscribe()
    unsubscribe()
    link._state({"type": "state", "apps": []})
    assert seen == [frame] and link.app("stremio") is None
    assert not link.connected


async def test_close_disconnects_the_bus_even_when_that_fails():
    class Bus:
        disconnected = False

        def disconnect(self):
            Bus.disconnected = True
            raise OSError("already gone")

    link = BridgeLink(url="http://127.0.0.1:1/ws", token=TOKEN)
    link._bus = Bus()
    await link.close()
    assert Bus.disconnected and link._bus is None
