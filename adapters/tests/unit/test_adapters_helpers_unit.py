"""Page metadata, the fetch helper, plugin settings and the shipped test helpers' own rules."""

from __future__ import annotations

import pytest
from adapters_stubs import StubFetcher
from couchloom_protocol.ports import FetchResult, Problem

from couchloom_adapters.plugin import settings
from couchloom_adapters.resolvers.fetching import fetch_head, supports_truncate
from couchloom_adapters.resolvers.page import parse_page
from couchloom_adapters.testing import FakeRegistry, PlainFetcher
from couchloom_adapters.testing.network import TestNetwork, policy_for


def test_page_metadata():
    body = (
        b"<html><head>"
        b'<meta property="og:audio" content="/song.mp3">'
        b'<meta property="og:audio:secure_url" content="https://cdn.home.example/song.mp3">'
        b'<meta name="description" content="Recipes &amp; more">'
        b'<meta property="og:image" content="">'
        b'<meta content="no key">'
        b'<meta name="twitter:image" content="https://images.example/t.jpg">'
        b'<meta property="music:release_date" content="2023-05-01">'
        b'<link rel="Alternate" type="application/json+oembed" href="/oembed?x=1">'
        b'<link rel="stylesheet" href="/s.css">'
        b"<title>Members only</title></head><body><input type=text></body></html>"
    )
    meta = parse_page(body, "https://cast.home.example/page")
    assert meta.audios == ["https://cast.home.example/song.mp3", "https://cdn.home.example/song.mp3"]
    assert meta.description == "Recipes & more" and meta.image == "https://images.example/t.jpg"
    assert meta.oembed == "https://cast.home.example/oembed?x=1" and meta.year == 2023
    assert meta.title == "Members only" and meta.sign_in_words and not meta.password_field
    assert "og:image" not in meta.props


def test_a_page_without_metadata_and_a_very_long_title():
    meta = parse_page(b"<html><body>soup</body></html>", "https://cast.home.example/")
    assert meta.title is None and meta.year is None and not meta.sign_in_words
    long = parse_page(f"<title>{'a' * 500}</title>".encode(), "https://cast.home.example/")
    assert len(long.title) == 300


class OldFetcher:
    """A fetcher without the ``truncate`` addition."""

    def __init__(self):
        self.calls = []

    async def fetch(self, url, *, max_bytes=1_048_576, headers=None):
        self.calls.append((url, max_bytes, dict(headers)))
        return FetchResult(True, 206, "video/mp4", url, b"\x00")


async def test_fetch_head_asks_for_a_range_and_truncates_when_it_can():
    new = StubFetcher()
    await fetch_head(new, "https://media.home.example/a", max_bytes=100, headers={"Accept": "*/*"})
    assert new.fetched == [("https://media.home.example/a", {"Range": "bytes=0-99", "Accept": "*/*"}, True)]
    old = OldFetcher()
    result = await fetch_head(old, "https://media.home.example/a", max_bytes=10)
    assert result.status == 206 and old.calls == [
        ("https://media.home.example/a", 10, {"Range": "bytes=0-9"})
    ]


def test_supports_truncate_needs_a_readable_signature():
    assert supports_truncate(StubFetcher()) and not supports_truncate(OldFetcher())

    class Opaque:
        fetch = 42  # not callable: no signature

    assert not supports_truncate(Opaque())


def test_plugin_settings_tolerate_missing_and_odd_files(tmp_path):
    assert settings(tmp_path) == {}
    (tmp_path / "adapters.json").write_text("[1, 2]")
    assert settings(tmp_path) == {}
    (tmp_path / "adapters.json").write_text("{broken")
    assert settings(tmp_path) == {}
    (tmp_path / "adapters.json").write_text('{"catalog": null}')
    assert settings(tmp_path) == {"catalog": None}


async def test_the_test_network_answers_from_its_table_and_never_dials_out():
    network = TestNetwork()
    address = network.serve("media.home.example", 8080)
    assert await network.lookup("media.home.example", 443) == [address]
    assert network.target(address, 443) == ("127.0.0.1", 8080)
    assert network.target("93.184.216.250", 443) == ("127.0.0.1", 9)  # not ours: the discard port
    network.answer("rebind.example", [address], ["127.0.0.1"])
    assert [await network.lookup("rebind.example", 80) for _ in range(3)] == [
        [address],
        ["127.0.0.1"],
        ["127.0.0.1"],
    ]
    with pytest.raises(OSError):
        await network.lookup("unknown.example", 80)
    assert policy_for(network).network is network


class Inner:
    def __init__(self):
        self.calls = []

    async def check(self, url):
        self.calls.append(("check", url))
        return Problem("blocked_address", "No")

    async def fetch(self, url, **kw):
        self.calls.append(("fetch", url, kw))
        return FetchResult(True, 200)


async def test_plain_fetcher_only_rewrites_https_to_http():
    inner = Inner()
    plain = PlainFetcher(inner)
    assert (await plain.check("https://media.home.example/a")).code == "blocked_address"
    await plain.fetch("http://media.home.example/b", max_bytes=5, truncate=True)
    assert inner.calls == [
        ("check", "http://media.home.example/a"),
        (
            "fetch",
            "http://media.home.example/b",
            {"method": "GET", "max_bytes": 5, "headers": None, "truncate": True},
        ),
    ]


def test_fake_registry_records_what_plugins_register(tmp_path):
    registry = FakeRegistry(tmp_path / "r")
    assert registry.config_dir.is_dir() and registry.tv_name == "Living Room TV"
    for setter, attribute in (
        ("set_photo_source", "photo_source"),
        ("set_transfer_store", "transfer_store"),
        ("set_room_control", "room_control"),
        ("set_mirror_receiver", "mirror_receiver"),
        ("set_fetcher", "fetcher"),
    ):
        value = object()
        getattr(registry, setter)(value)
        assert getattr(registry, attribute) is value
    publisher = object()
    registry.add_publisher(publisher)
    connection = type("Connection", (), {"id": "music_assistant"})()
    registry.add_connection(connection)
    assert registry.publishers == [publisher] and registry.connections == {"music_assistant": connection}

    class Resolver:
        def __init__(self, id_, prefix):
            self.id, self.prefix = id_, prefix

        def claims(self, url):
            return url.startswith(self.prefix)

    registry.add_resolver(Resolver("web", "http"), priority=-100)
    registry.add_resolver(Resolver("youtube", "https://youtu.be"), priority=50)
    assert registry.resolver_for("https://youtu.be/aLpInE1ight").id == "youtube"
    assert registry.resolver_for("https://cast.home.example").id == "web"
    assert registry.resolver_for("ftp://x") is None
