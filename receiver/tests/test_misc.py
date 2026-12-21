"""mDNS advertisement, configuration, identity, the store, plugins and the daemon entry point."""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import shutil
import tempfile
from pathlib import Path

import pytest

from couchloom_receiver import daemon as daemon_module
from couchloom_receiver.config import Paths, ReceiverConfig, Settings, check_origin
from couchloom_receiver.db import Store
from couchloom_receiver.identity import Identity
from couchloom_receiver.mdns import SERVICE, Advertiser, instance_name, local_addresses, txt_record
from couchloom_receiver.registry import Registry
from couchloom_receiver.util import ApiError, first_name, iso, parse_iso


class FakeZeroconf:
    def __init__(self):
        self.registered, self.unregistered, self.closed = [], [], False

    async def async_register_service(self, info):
        self.registered.append(info)

    async def async_unregister_service(self, info):
        self.unregistered.append(info)

    async def async_close(self):
        self.closed = True


async def test_mdns_txt_has_no_secret():
    zc = FakeZeroconf()
    advertiser = Advertiser(8771, zeroconf_factory=lambda: zc)
    pin = "q3Vt8bW1fixtureZp0Lk7Hn2xYcR5sDmA9eJ4uGvT6o"
    await advertiser.update("5a1e7c1e-0000-4000-8000-00000000c457", "Living Room TV", pin)
    info = zc.registered[0]
    assert info.type == SERVICE and info.port == 8771
    props = {k.decode(): v.decode() for k, v in info.properties.items()}
    assert props == {
        "tv_id": "5a1e7c1e-0000-4000-8000-00000000c457",
        "name": "Living Room TV",
        "protocol": "1",
        "fp": pin[:16],
    }
    await advertiser.update("5a1e7c1e-0000-4000-8000-00000000c457", "Den", pin)
    assert len(zc.unregistered) == 1
    await advertiser.close()
    assert zc.closed
    assert txt_record("t", "x" * 80, pin)["name"] == "x" * 63
    assert instance_name("<>", "abcd1234").startswith("Couchloom Cast (abcd)")
    assert isinstance(local_addresses(), list)


def test_paths_and_config(tmp_path, monkeypatch):
    paths = Paths.from_env({"HOME": str(tmp_path), "XDG_RUNTIME_DIR": str(tmp_path / "run")})
    assert paths.config_dir == tmp_path / ".config" / "couchloom-cast"
    assert paths.runtime_dir == tmp_path / "run" / "couchloom-cast"
    fallback = Paths.from_env({"HOME": str(tmp_path)})
    assert fallback.runtime_dir.name == "couchloom-cast"
    config_file = tmp_path / "receiver.json"
    assert ReceiverConfig.load(config_file).native_port == 8771
    config_file.write_text(json.dumps({"native_port": 9000, "ask_timeout": 30}))
    loaded = ReceiverConfig.load(config_file)
    assert loaded.native_port == 9000 and loaded.ask_timeout == 30.0
    for bad in ({"native_port": "x"}, {"nope": 1}, [1]):
        config_file.write_text(json.dumps(bad))
        with pytest.raises(ValueError):
            ReceiverConfig.load(config_file)
    assert check_origin(None) is None
    for bad in ("http://x", "https://x/p", 3, "https://u:p@x", "https://x?q", "https://"):
        with pytest.raises(ApiError):
            check_origin(bad)
    settings = Settings(tmp_path / "settings.json", {"tv.name": "Den"})
    assert settings["tv.name"] == "Den" and settings.get("missing", 1) == 1
    with pytest.raises(ApiError):
        settings.set("players.default.movie", 3)


def test_util_helpers():
    assert iso(None) is None and parse_iso(None) is None
    assert parse_iso("2026-12-21T20:42:00Z") == parse_iso("2026-12-21T20:42:00")
    assert first_name("Alex Example") == "Alex" and first_name(None) is None
    with pytest.raises(AssertionError):
        ApiError("teapot", "no")


def test_identity_persists(tmp_path):
    first = Identity(tmp_path)
    second = Identity(tmp_path)
    assert first.tv_id == second.tv_id and first.pin == second.pin and len(first.pin) == 43
    assert second.ssl_context() is not None and second.not_after.year > 2030


def test_store_bounds(tmp_path, monkeypatch):
    import couchloom_receiver.db as db

    monkeypatch.setattr(db, "MAX_COMMANDS", 3)
    store = Store(tmp_path / "x.db")
    for n in range(5):
        assert store.insert_command(f"c{n}", "f", "s", {"status": "queued"}, float(n))
    assert store.insert_command("c4", "f", "s", {}, 9.0) is False
    assert store.command("c0") is None and store.command("c4") is not None
    store.put("k", {"a": 1})
    store.put("k", None)
    assert store.get("k", "default") == "default"
    store.add_history("h1", 1.0, "device:a", {"x": 1})
    assert store.delete_history(sender="device:a") == 1
    store.close()


def test_registry_loads_plugins(tmp_path, monkeypatch, caplog):
    class Entry:
        def __init__(self, name, fn):
            self.name, self.fn = name, fn

        def load(self):
            return self.fn

    def good(registry):
        registry.add_connection(type("C", (), {"id": "x"})())

    def bad(registry):
        raise RuntimeError("broken plugin")

    import couchloom_receiver.registry as reg

    monkeypatch.setattr(
        reg, "entry_points", lambda group: [Entry("good", good), Entry("bad", bad), Entry("off", good)]
    )
    registry = Registry(None, tmp_path, tmp_path, tmp_path)
    with caplog.at_level(logging.ERROR):
        registry.load_entry_points(["off"])
    assert registry.loaded == ["good"] and registry.failed == ["bad"] and "x" in registry.connections
    registry.set_fetcher("f")
    assert registry.fetcher == "f"


def test_redacting_log_filter():
    record = logging.LogRecord("x", logging.INFO, "f", 1, "Authorization: Bearer %s", ("abc",), None)
    daemon_module._Redact().filter(record)
    assert record.getMessage() == "[redacted log line]"
    clean = logging.LogRecord("x", logging.INFO, "f", 1, "Command %s queued", ("c-1",), None)
    daemon_module._Redact().filter(clean)
    assert clean.getMessage() == "Command c-1 queued"


async def test_daemon_runs_in_process(monkeypatch):
    root = Path(tempfile.mkdtemp(prefix="cl-"))
    try:
        for name, sub in (
            ("XDG_CONFIG_HOME", "c"),
            ("XDG_DATA_HOME", "d"),
            ("XDG_CACHE_HOME", "k"),
            ("XDG_RUNTIME_DIR", "r"),
        ):
            monkeypatch.setenv(name, str(root / sub))
        args = daemon_module.parse_args(
            [
                "--fakes",
                "--native-port",
                "0",
                "--browser-port",
                "0",
                "--native-host",
                "127.0.0.1",
                "--no-mdns",
                "--ready-file",
                str(root / "ready.json"),
            ]
        )
        stop = asyncio.Event()
        task = asyncio.ensure_future(daemon_module.run(args, stop))
        for _ in range(100):
            if (root / "ready.json").exists():
                break
            await asyncio.sleep(0.05)
        ready = json.loads((root / "ready.json").read_text())
        assert ready["native_port"] > 0 and Path(ready["ui_socket"]).exists()  # noqa: ASYNC240
        stop.set()
        assert await asyncio.wait_for(task, 10) == 0
        monkeypatch.setenv("COUCHLOOM_CAST_TEST", "0")
        assert await daemon_module.run(argparse.Namespace(fixture="household", fakes=False)) == 2
    finally:
        shutil.rmtree(root, ignore_errors=True)


async def test_daemon_with_mdns_and_launcher(monkeypatch):
    root = Path(tempfile.mkdtemp(prefix="cl-"))
    try:
        for name, sub in (
            ("XDG_CONFIG_HOME", "c"),
            ("XDG_DATA_HOME", "d"),
            ("XDG_CACHE_HOME", "k"),
            ("XDG_RUNTIME_DIR", "r"),
        ):
            monkeypatch.setenv(name, str(root / sub))
        monkeypatch.setenv("COUCHLOOM_CAST_TEST", "0")
        updates = []

        class Adv:
            def __init__(self, port):
                pass

            async def update(self, *a):
                updates.append(a)
                if len(updates) == 1:
                    return
                raise OSError("no multicast")

            async def close(self):
                updates.append("closed")

        import couchloom_receiver.mdns as mdns

        monkeypatch.setattr(mdns, "Advertiser", Adv)
        (root / "c" / "couchloom-cast").mkdir(parents=True)
        (root / "c" / "couchloom-cast" / "receiver.json").write_text(
            json.dumps({"tv_app_command": [str(root / "missing-binary")], "plugins_disabled": ["x"]})
        )
        args = daemon_module.parse_args(
            [
                "--native-port",
                "0",
                "--browser-port",
                "0",
                "--native-host",
                "127.0.0.1",
                "--log-level",
                "WARNING",
            ]
        )
        stop = asyncio.Event()
        task = asyncio.ensure_future(daemon_module.run(args, stop))
        for _ in range(100):
            if (root / "r" / "couchloom-cast" / "ready.json").exists():
                break
            await asyncio.sleep(0.05)
        assert updates and updates[0][0]
        launcher = daemon_module._launcher(ReceiverConfig(tv_app_command=[str(root / "missing-binary")]))
        await launcher()  # a missing app is logged, not raised
        await daemon_module._launcher(ReceiverConfig(tv_app_launch=False))()
        ok = daemon_module._launcher(ReceiverConfig(tv_app_command=["true"]))
        await ok()
        stop.set()
        assert await asyncio.wait_for(task, 10) == 0
        assert "closed" in updates
    finally:
        shutil.rmtree(root, ignore_errors=True)


def test_main_reports_config_errors(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    (tmp_path / "couchloom-cast").mkdir()
    (tmp_path / "couchloom-cast" / "receiver.json").write_text('{"bogus": true}')
    assert daemon_module.main(["--no-mdns"]) == 1
    assert "unknown keys" in capsys.readouterr().err


async def test_rename_readvertises(rx):
    calls = []
    rx.on_identity_changed = lambda: calls.append(rx.settings["tv.name"])
    await rx.settings_set("tv.name", "Den TV")
    await rx.settings_set("history.enabled", True)
    assert calls == ["Den TV"]


async def test_optional_port_calls_never_raise(rx):
    calls = []

    class Port:
        def plain(self, value):
            calls.append(value)

        def broken(self, value):
            raise KeyError(value)

        async def later(self, value):
            calls.append(("later", value))

    rx._optional(Port(), "plain", 1)
    rx._optional(Port(), "broken", 2)
    rx._optional(Port(), "missing", 3)
    rx._optional(None, "plain", 4)
    rx._optional(Port(), "later", 5)
    await rx.idle()
    assert calls == [1, ("later", 5)]
