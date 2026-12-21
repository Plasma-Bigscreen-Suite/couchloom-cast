"""The browser app and the Android download, served by the browser listener (webapp.py)."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest
from couchloom_protocol import schemas

from couchloom_receiver.config import ReceiverConfig, default_web_root
from couchloom_receiver.http import Gateway
from couchloom_receiver.webapp import CSP, DEFAULT_APP_PATHS, Apk, WebApp, read_app_paths

from .conftest import ORIGIN

HOST = "cast.home.example"
GOOD = {"Host": HOST}


@pytest.fixture
def site(tmp_path: Path) -> Path:
    root = tmp_path / "web"
    (root / "js").mkdir(parents=True)
    (root / "icons").mkdir()
    (root / "index.html").write_text("<!doctype html><title>app</title>")
    (root / "sw.js").write_text("// sw")
    (root / "manifest.webmanifest").write_text("{}")
    (root / "icons" / "mark.svg").write_text("<svg/>")
    (root / "js" / "routes.js").write_text("export const APP_PATHS = ['/', '/cast', '/sent/*', '/g'];\n")
    (root / ".env").write_text("hidden")
    (root / "notes.txt").write_text("not an allowed type")
    (tmp_path / "secret.html").write_text("outside")
    (root / "escape.html").symlink_to(tmp_path / "secret.html")
    return root


@pytest.fixture
def apk(tmp_path: Path) -> Path:
    path = tmp_path / "couchloom-cast-1.0.0.apk"
    path.write_bytes(b"PK\x03\x04 fake apk bytes")
    return path


async def browser_for(rx, aiohttp_client, root, apk=None):
    rx.settings.set("browser.origin", ORIGIN)
    rx.webapp = WebApp(root, apk)
    return await aiohttp_client(Gateway(rx, "browser").app())


async def test_shell_and_spa_fallback_with_exact_headers(rx, aiohttp_client, site):
    client = await browser_for(rx, aiohttp_client, site)
    for path in ("/", "/cast", "/sent/c-123", "/g", "/index.html"):
        response = await client.get(path, headers=GOOD)
        assert response.status == 200, path
        assert "<title>app</title>" in await response.text()
        assert response.headers["Content-Type"].startswith("text/html")
        assert response.headers["Content-Security-Policy"] == CSP
        assert response.headers["Referrer-Policy"] == "no-referrer"
        assert response.headers["X-Content-Type-Options"] == "nosniff"
        assert response.headers["Permissions-Policy"] == "camera=(), microphone=(), geolocation=()"
        assert response.headers["Cross-Origin-Opener-Policy"] == "same-origin"
        assert response.headers["Cache-Control"] == "no-cache"
    sw = await client.get("/sw.js", headers=GOOD)
    assert sw.headers["Cache-Control"] == "no-cache" and sw.headers["Service-Worker-Allowed"] == "/"
    assert sw.headers["Content-Type"].startswith("text/javascript")
    manifest = await client.get("/manifest.webmanifest", headers=GOOD)
    assert manifest.headers["Content-Type"] == "application/manifest+json"
    icon = await client.get("/icons/mark.svg", headers=GOOD)
    assert icon.headers["Content-Type"] == "image/svg+xml"
    again = await client.get("/", headers={**GOOD, "If-Modified-Since": sw.headers["Last-Modified"]})
    assert again.status in (200, 304)
    head = await client.head("/cast", headers=GOOD)
    assert head.status == 200


@pytest.mark.parametrize(
    "path",
    [
        "/sent",  # "/sent/*" needs a segment
        "/sent/a/b",
        "/unknown",
        "/setup",  # not in this site's APP_PATHS
        "/.env",
        "/notes.txt",
        "/escape.html",  # a symlink out of the directory
        "/../secret.html",
        "/%2e%2e/secret.html",
        "/js/..%2fsecret.html",
        "/icons/..%2f..%2fsecret.html",
        "/icons/%5c..%5csecret.html",
        "/js/",
        "/api/v1/nothing",
        "/downloads/couchloom-cast-1.0.0.apk",  # none configured
    ],
)
async def test_nothing_outside_the_app_is_served(rx, aiohttp_client, site, path):
    client = await browser_for(rx, aiohttp_client, site)
    response = await client.get(path, headers=GOOD)
    assert response.status == 404, path
    schemas.validate("error", await response.json())
    assert "outside" not in await response.text()


def test_confinement_unit(site):
    app = WebApp(site)
    for bad in ("/../secret.html", "/./index.html", "/js/../index.html", "/a\\b", "/\x00", "escape", "//x"):
        assert app._file(bad) is None, bad
    assert app._file("/index.html") == (site / "index.html").resolve()
    assert WebApp(None)._file("/index.html") is None


async def test_unconfigured_origin_still_shows_the_setup_page(rx, aiohttp_client, site):
    rx.webapp = WebApp(site)
    client = await aiohttp_client(Gateway(rx, "browser").app())
    response = await client.get("/", headers=GOOD)
    assert response.status == 503 and "Browser pairing is not set up" in await response.text()


async def test_native_listener_serves_no_pages(rx, aiohttp_client, site):
    rx.webapp = WebApp(site)
    client = await aiohttp_client(Gateway(rx, "native").app())
    for path in ("/", "/cast", "/sw.js", "/downloads/x.apk"):
        assert (await client.get(path)).status == 404


async def test_no_web_app_installed(rx, aiohttp_client, tmp_path):
    client = await browser_for(rx, aiohttp_client, tmp_path / "empty")
    response = await client.get("/", headers=GOOD)
    assert response.status == 404 and "not installed" in (await response.json())["error"]["message"]


async def test_apk_download_and_info(rx, aiohttp_client, site, apk, native_info=None):
    meta = Apk(apk, "1.0.0", {"package": "io.example.couchloom", "min_android": 26})
    client = await browser_for(rx, aiohttp_client, site, meta)
    info = await (await client.get("/api/v1/info", headers=GOOD)).json()
    expected = {
        "version": "1.0.0",
        "sha256": hashlib.sha256(apk.read_bytes()).hexdigest(),
        "size": apk.stat().st_size,
        "url": "/downloads/couchloom-cast-1.0.0.apk",
        "package": "io.example.couchloom",
        "min_android": 26,
    }
    assert info["android_apk"] == expected
    schemas.validate("info", {k: v for k, v in info.items() if k != "ok"})
    response = await client.get(expected["url"], headers=GOOD)
    assert response.status == 200 and await response.read() == apk.read_bytes()
    assert response.headers["Content-Type"] == "application/vnd.android.package-archive"
    assert "attachment" in response.headers["Content-Disposition"]
    assert (await client.get("/downloads/other.apk", headers=GOOD)).status == 404
    apk.unlink()
    assert (await (await client.get("/api/v1/info", headers=GOOD)).json())["android_apk"] is None
    assert (await client.get(expected["url"], headers=GOOD)).status == 404


async def test_info_additions(rx, aiohttp_client, site):
    client = await browser_for(rx, aiohttp_client, site)
    info = await (await client.get("/api/v1/info", headers=GOOD)).json()
    assert info["shortcut_url"] is None and info["artwork"] is None and info["android_apk"] is None
    assert info["airplay"] == {"enabled": False, "reachable": False, "name": None}
    link = "https://www.icloud.com/shortcuts/" + "0123456789abcdef" * 2
    await rx.settings_set("shortcut.url", link)
    await rx.settings_set("airplay.enabled", True)
    info = await (await client.get("/api/v1/info", headers=GOOD)).json()
    assert info["shortcut_url"] == link
    assert info["airplay"]["enabled"] is True and info["airplay"]["name"] == rx.settings["tv.name"]
    schemas.validate("info", {k: v for k, v in info.items() if k != "ok"})
    from couchloom_receiver.util import ApiError

    for bad in ("https://example.org/shortcuts/x", "http://www.icloud.com/shortcuts/" + "0" * 32, 5):
        with pytest.raises(ApiError):
            await rx.settings_set("shortcut.url", bad)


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
