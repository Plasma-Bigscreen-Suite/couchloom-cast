"""Configuration, settings, small helpers and the log filter."""

from __future__ import annotations

import json
import logging

import pytest

from couchloom_receiver import daemon as daemon_module
from couchloom_receiver.config import Paths, ReceiverConfig, Settings, check_origin
from couchloom_receiver.util import ApiError, first_name, iso, parse_iso


def test_paths_and_config(tmp_path, monkeypatch):
    paths = Paths.from_env({"HOME": str(tmp_path), "XDG_RUNTIME_DIR": str(tmp_path / "run")})
    assert paths.config_dir == tmp_path / ".config" / "couchloom-cast"
    assert paths.runtime_dir == tmp_path / "run" / "couchloom-cast"
    fallback = Paths.from_env({"HOME": str(tmp_path)})
    assert fallback.runtime_dir.name == "couchloom-cast"
    # Inside the Flatpak the runtime folder is the app's shared one, so the TV app (another
    # instance of the same Flatpak) finds ui.sock; config and data are the sandbox's own.
    info = tmp_path / "flatpak-info"
    info.write_text("[Application]\nname=io.github.plasmabigscreensuite.CouchloomCast\n")
    var = tmp_path / ".var/app/io.github.plasmabigscreensuite.CouchloomCast"
    sandboxed = Paths.from_env(
        {
            "HOME": str(tmp_path),
            "XDG_RUNTIME_DIR": str(tmp_path / "run"),
            "XDG_CONFIG_HOME": str(var / "config"),
            "FLATPAK_ID": "io.github.plasmabigscreensuite.CouchloomCast",
        },
        info=info,
    )
    assert (
        sandboxed.runtime_dir
        == tmp_path / "run/app/io.github.plasmabigscreensuite.CouchloomCast/couchloom-cast"
    )
    assert sandboxed.config_dir == var / "config/couchloom-cast"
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


def test_redacting_log_filter():
    record = logging.LogRecord("x", logging.INFO, "f", 1, "Authorization: Bearer %s", ("abc",), None)
    daemon_module._Redact().filter(record)
    assert record.getMessage() == "[redacted log line]"
    clean = logging.LogRecord("x", logging.INFO, "f", 1, "Command %s queued", ("c-1",), None)
    daemon_module._Redact().filter(clean)
    assert clean.getMessage() == "Command c-1 queued"
