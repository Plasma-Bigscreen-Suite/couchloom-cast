"""Artwork ids, the mDNS record, event subscribers, the UI socket's peer check and other small parts."""

from __future__ import annotations

import asyncio
import ipaddress
import json
from pathlib import Path

import pytest

from couchloom_receiver import art as art_module
from couchloom_receiver import config as config_module
from couchloom_receiver import mdns
from couchloom_receiver.art import PREFIX, ArtRegistry
from couchloom_receiver.config import Settings, default_web_root
from couchloom_receiver.core import Subscriber
from couchloom_receiver.fetcher import address_blocked
from couchloom_receiver.principal import owner
from couchloom_receiver.ui import _peer_uid
from couchloom_receiver.webapp import Apk

SECRET = b"s" * 32


def test_art_ids_are_opaque_and_bounded(monkeypatch, tmp_path):
    registry = ArtRegistry(SECRET)
    assert registry.register("url", None) is None
    assert registry.register("url", "fixture:alpine-light.jpg") is None  # no sample pictures here
    path = registry.register("url", "https://images.example/a.jpg")
    assert path is not None and path.startswith(PREFIX) and "images.example" not in path
    assert registry.register("url", "https://images.example/a.jpg") == path  # stable
    monkeypatch.setattr(art_module, "MAX_ENTRIES", 2)
    registry.register("immich", "a-1", "photos")
    registry.register("immich", "a-2", "photos")
    assert registry.get(path.removeprefix(PREFIX)) is None  # the oldest went first
    assert [e.value for e in registry.entries.values()] == ["a-1", "a-2"]


def test_art_cache_keeps_the_most_recent(monkeypatch):
    monkeypatch.setattr(art_module, "MAX_CACHE", 2)
    registry = ArtRegistry(SECRET)
    registry.remember("a", b"1", "image/png")
    registry.remember("b", b"2", "image/png")
    assert registry.cached("a") == (b"1", "image/png")  # now the most recent
    registry.remember("c", b"3", "image/png")
    assert registry.cached("b") is None and registry.cached("a") is not None
    assert registry.cached("missing") is None


def test_art_survives_a_restart_without_sample_pictures(tmp_path):
    (tmp_path / "alpine-light.jpg").write_bytes(b"jpeg")
    registry = ArtRegistry(SECRET, tmp_path)
    sample = registry.register("url", "fixture:alpine-light.jpg")
    kept = registry.register("immich", "a-1", "photos")
    assert sample is not None and kept is not None
    assert registry.fixture_path("alpine-light.jpg") == tmp_path / "alpine-light.jpg"
    for bad in ("../alpine-light.jpg", "a\\b", ".hidden", "missing.jpg"):
        assert registry.fixture_path(bad) is None
    restored = ArtRegistry(SECRET)
    restored.restore([*registry.export(), ["short"], "not a row"])
    restored.restore(None)
    assert list(restored.entries) == [kept.removeprefix(PREFIX)]
    assert ArtRegistry(SECRET).fixture_path("alpine-light.jpg") is None


class FakeZeroconf:
    def __init__(self, fail: bool = False):
        self.fail, self.registered, self.unregistered, self.closed = fail, [], [], False

    async def async_register_service(self, info):
        if self.fail:
            raise OSError("no multicast here")
        self.registered.append(info)

    async def async_unregister_service(self, info):
        self.unregistered.append(info)

    async def async_close(self):
        self.closed = True


class NoNetworkSocket:
    def __init__(self, *args):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def connect(self, address):
        raise OSError("Network is unreachable")


def test_no_lan_address_means_none_is_advertised(monkeypatch):
    monkeypatch.setattr(mdns.socket, "socket", NoNetworkSocket)
    assert mdns.local_addresses() == []


async def test_advertiser_close_without_a_registration(monkeypatch):
    monkeypatch.setattr(mdns, "local_addresses", lambda: [])
    await mdns.Advertiser(8771).close()  # never advertised: nothing to undo
    zc = FakeZeroconf(fail=True)
    advertiser = mdns.Advertiser(8771, zeroconf_factory=lambda: zc)
    with pytest.raises(OSError):
        await advertiser.update("5a1e7c1e-0000-4000-8000-00000000c457", "Living Room TV", "p" * 43)
    await advertiser.close()
    assert zc.closed and zc.unregistered == []


def test_subscriber_overflow_closes_it():
    sub = Subscriber(owner(), "ws")
    sub.queue = asyncio.Queue(maxsize=2)
    sub.push({"n": 1})
    sub.push({"n": 2})
    sub.push({"n": 3})  # a client that stops reading is closed, not buffered forever
    assert sub.closed and sub.close_reason == "overflow"
    sub.push({"n": 4})
    sub.close("closed")
    assert sub.close_reason == "overflow" and sub.queue.qsize() == 2


class Writer:
    def __init__(self, sock):
        self.sock = sock

    def get_extra_info(self, name):
        return self.sock if name == "socket" else None


class BrokenSocket:
    def getsockopt(self, *args):
        raise OSError("Bad file descriptor")


def test_peer_uid_unknown_without_a_socket():
    assert _peer_uid(Writer(None)) is None  # type: ignore[arg-type]


@pytest.mark.skipif(not hasattr(__import__("socket"), "SO_PEERCRED"), reason="Linux peer credentials")
def test_peer_uid_unknown_when_the_socket_is_gone():
    assert _peer_uid(Writer(BrokenSocket())) is None  # type: ignore[arg-type]


def test_scoped_ipv6_addresses_are_blocked():
    assert address_blocked(ipaddress.ip_address("2606:4700:4700::1111%eth0"))
    assert not address_blocked(ipaddress.ip_address("2606:4700:4700::1111"))


def test_no_installed_web_app(monkeypatch):
    monkeypatch.setattr(config_module.Path, "is_file", lambda self: False)
    assert default_web_root() is None


def test_the_flatpaks_web_app_is_found(monkeypatch):
    # In the Flatpak sys.prefix is the runtime's /usr; the app's files are under /app.
    wanted = Path("/app/share/couchloom-cast/web/index.html")
    monkeypatch.setattr(config_module.Path, "is_file", lambda self: self == wanted)
    assert default_web_root() == wanted.parent


def test_settings_file_that_is_not_an_object_is_ignored(tmp_path):
    path = tmp_path / "settings.json"
    path.write_text(json.dumps(["tv.name", "Den"]))
    assert Settings(path)["tv.name"] == Settings(tmp_path / "missing.json")["tv.name"]
    path.write_text(json.dumps({"tv.name": "Den", "history.enabled": "yes", "unknown": 1}))
    loaded = Settings(path)
    assert loaded["tv.name"] == "Den" and loaded["history.enabled"] is False


def test_an_empty_or_odd_apk_is_not_offered(tmp_path: Path):
    empty = tmp_path / "couchloom-cast-1.0.0.apk"
    empty.write_bytes(b"")
    assert Apk(empty, "1.0.0", {}).info() is None
    folder = tmp_path / "couchloom-cast-2.0.0.apk"
    folder.mkdir()
    assert Apk(folder, "2.0.0", {}).info() is None
