"""The web app's file confinement, its route list and the Android download settings."""

from __future__ import annotations

import json

import pytest

from couchloom_receiver.config import ReceiverConfig, default_web_root
from couchloom_receiver.webapp import DEFAULT_APP_PATHS, WebApp, read_app_paths


def test_confinement_unit(site):
    app = WebApp(site)
    for bad in ("/../secret.html", "/./index.html", "/js/../index.html", "/a\\b", "/\x00", "escape", "//x"):
        assert app._file(bad) is None, bad
    assert app._file("/index.html") == (site / "index.html").resolve()
    assert WebApp(None)._file("/index.html") is None


def test_app_paths_come_from_routes_js(site, tmp_path):
    assert read_app_paths(site) == ("/", "/cast", "/sent/*", "/g")
    assert read_app_paths(tmp_path / "missing") == DEFAULT_APP_PATHS
    (site / "js" / "routes.js").write_text("export const OTHER = 1;")
    assert read_app_paths(site) == DEFAULT_APP_PATHS
    checkout = default_web_root()
    if checkout is not None and (checkout / "js" / "routes.js").exists():
        assert "/cast" in read_app_paths(checkout)


def test_apk_config_is_checked(tmp_path):
    path = tmp_path / "receiver.json"
    good = {
        "android_apk": {"path": "/srv/couchloom-cast-1.0.0.apk", "version": "1.0.0"},
        "web_root": "/srv/web",
    }
    path.write_text(json.dumps(good))
    assert ReceiverConfig.load(path).android_apk["version"] == "1.0.0"
    for bad in (
        {"android_apk": {"path": "/srv/app.zip", "version": "1"}},
        {"android_apk": {"path": "/srv/a.apk"}},
        {"android_apk": {"path": "/srv/a.apk", "version": "1", "other": 1}},
        {"android_apk": {"path": "/srv/a.apk", "version": "1", "signer_sha256": "zz"}},
        {"android_apk": "x"},
        {"web_root": 3},
    ):
        path.write_text(json.dumps(bad))
        with pytest.raises(ValueError):
            ReceiverConfig.load(path)
    rx_config = ReceiverConfig(
        android_apk={"path": str(tmp_path / "a.apk"), "version": "2", "package": "a.b"}
    )
    app = WebApp.from_config(rx_config)
    assert app.apk is not None and app.apk.info() is None  # configured but missing: no download
