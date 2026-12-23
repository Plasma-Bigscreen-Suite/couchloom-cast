"""Shared links at adapter level: the payload table of protocol/fixtures/share/payloads.json is
claimed by the resolver it names, and links from streaming services, podcast apps and short-link
services resolve through the real guarded fetcher against the fake public sites on loopback."""

from __future__ import annotations

import json

from couchloom_protocol.fixtures import fixture_dir

from couchloom_adapters.plugin import register


def cases() -> list[dict]:
    return json.loads((fixture_dir() / "share" / "payloads.json").read_text())["cases"]


def test_every_shared_payload_is_claimed_by_the_resolver_the_table_names(registry):
    register(registry)
    claimed = {c["id"]: registry.resolver_for(c["url"]).id for c in cases() if c.get("resolver")}
    expected = {c["id"]: c["resolver"] for c in cases() if c.get("resolver")}
    assert claimed == expected
    assert len(claimed) >= 45 and {c["id"] for c in cases() if c["url"] is None} == {"no-link"}


async def test_a_netflix_link_opens_the_same_title_in_stremio_tv(registry, sites):
    register(registry)
    url = "https://www.netflix.com/title/80000001"
    found = await registry.resolver_for(url).resolve(url, room=None)
    [candidate] = found.candidates
    assert not found.ambiguous and candidate.media.ref == {"imdb_id": "tt9000002"}
    assert candidate.media.source == "Stremio TV · matched from a Netflix link"
    assert any(path.startswith("/catalog/movie/top/search=The%20Crossing") for path in sites.sites.paths())


async def test_an_apple_podcasts_episode_plays_its_public_audio(registry, sites):
    register(registry)
    url = "https://podcasts.apple.com/us/podcast/alpine-light-radio/id1500000000?i=1000600000001"
    found = await registry.resolver_for(url).resolve(url, room=None)
    [candidate] = found.candidates
    assert candidate.media.type == "stream" and candidate.player_ids == ("direct",)
    assert candidate.media.ref == {"url": "https://media.example/podcast/ep1.mp3"}
    assert candidate.media.subtitle == "Alpine Light Radio"
    assert "/podcast/ep1.mp3" in sites.media.paths()


async def test_an_imdb_short_link_opens_the_title(registry, sites):
    register(registry)
    found = await registry.resolver_for("https://imdb.to/3Cr0ss").resolve("https://imdb.to/3Cr0ss", room=None)
    assert found.candidates[0].media.ref == {"imdb_id": "tt9000002"}


async def test_a_spotify_short_link_without_music_assistant_is_a_couchside_search(registry, sites):
    register(registry)
    url = "https://spotify.link/s0ngLink"
    found = await registry.resolver_for(url).resolve(url, room=None)
    assert found.candidates[0].media.ref == {"query": "June Vale Violet Hour"}
    assert found.candidates[0].notes[0] == "Music Assistant is not connected on this TV"


async def test_a_short_link_is_followed_through_the_guarded_fetcher(registry, sites):
    register(registry)
    found = await registry.resolver_for("https://boxd.it/2a1m").resolve("https://boxd.it/2a1m", room=None)
    assert found.candidates[0].media.ref == {"imdb_id": "tt9000002"}
    assert "/2a1m" in sites.sites.paths() and "/title/tt9000002/" in sites.sites.paths()
