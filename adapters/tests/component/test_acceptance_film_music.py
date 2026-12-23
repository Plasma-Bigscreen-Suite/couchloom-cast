"""Acceptance 3 (film and music) at adapter level."""

from __future__ import annotations

import asyncio

import pytest
from couchloom_protocol.ports import Media, OpenRequest

from couchloom_adapters.players.bridged import StremioAdapter
from couchloom_adapters.players.couchside import CouchsideAdapter
from couchloom_adapters.resolvers.film import Catalog, FilmQuery, FilmResolver, parse
from couchloom_adapters.resolvers.music import MusicResolver
from couchloom_adapters.resolvers.music import parse as music_parse
from couchloom_adapters.testing import fixtures as fx


@pytest.fixture
def films(fetcher, sites):
    return FilmResolver(Catalog(fetcher))


# -- films --------------------------------------------------------------------------------------
async def test_the_crossing_is_ambiguous_then_2023_opens_details_without_autoplay(films, bridge, link, sites):
    resolution = await films.resolve("https://letterboxd.com/film/the-crossing/", room=None)
    assert resolution.ambiguous and resolution.problem is None
    years = [c.media.subtitle for c in resolution.candidates]
    assert years == ["1961 · Mystery", "2023 · Drama"]
    chosen = resolution.candidates[1]
    assert chosen.media.ref == {"imdb_id": "tt9000002"} and chosen.player_ids == ("stremio",)
    stremio = StremioAdapter(link)
    result = await stremio.open(OpenRequest("cmd-crossing", chosen.media))
    assert result.ok and result.status == "ready" and result.item_key == "tt9000002"  # "Ready in Stremio TV"
    [call] = bridge.calls
    assert call == {
        "id": call["id"],
        "command": "open",
        "app": "stremio",
        "content_type": "movie",
        "content_id": "tt9000002",
    }  # no resume, no source, no stream URL
    await asyncio.sleep(0.05)
    state = await stremio.state()
    assert state.status == "ready" and state.item_key == "tt9000002" and not state.capabilities
    assert not [c for c in bridge.calls if c["command"] in ("play", "seek")]
    await stremio.close()


async def test_year_in_the_link_makes_it_exact(films):
    resolution = await films.resolve("https://trakt.tv/movies/the-crossing-2023", room=None)
    assert not resolution.ambiguous and [c.media.ref for c in resolution.candidates] == [
        {"imdb_id": "tt9000002"}
    ]


async def test_known_imdb_id_skips_title_search(films, sites):
    resolution = await films.resolve("https://www.imdb.com/title/tt9000001/", room=None)
    [candidate] = resolution.candidates
    assert candidate.media.title == "The Crossing" and candidate.media.duration == 94 * 60
    assert not any("/catalog/" in p for p in sites.sites.paths())


async def test_precise_episode(films, bridge, link):
    resolution = await films.resolve(
        "https://www.themoviedb.org/tv/4242-harbour-lights/season/2/episode/3", room=None
    )
    [candidate] = resolution.candidates
    assert candidate.media.type == "episode"
    assert (
        candidate.media.ref["series_id"] == "tt9100001" and candidate.media.ref["video_id"] == "tt9100001:2:3"
    )
    stremio = StremioAdapter(link)
    result = await stremio.open(OpenRequest("cmd-ep", candidate.media))
    assert result.status == "ready" and result.item_key == "tt9100001:2:3"
    assert bridge.calls[0]["content_id"] == {"series_id": "tt9100001", "video_id": "tt9100001:2:3"}
    via_stremio = await films.resolve("stremio:///detail/series/tt9100001/tt9100001:1:2", room=None)
    assert via_stremio.candidates[0].media.ref["video_id"] == "tt9100001:1:2"
    missing = await films.resolve(
        "https://www.themoviedb.org/tv/4242-harbour-lights/season/2/episode/9", room=None
    )
    assert missing.problem.code == "no_match" and "manual_search" in missing.problem.alternatives
    wrong = await films.resolve("stremio:///detail/series/tt9100001/tt9100001:7:7", room=None)
    assert wrong.problem.code == "no_match"


async def test_unknown_title_offers_manual_search(films):
    resolution = await films.resolve("https://letterboxd.com/film/no-such-film-1999/", room=None)
    assert resolution.problem.code == "no_match" and resolution.problem.alternatives == ("manual_search",)
    unknown_id = await films.resolve("https://www.imdb.com/title/tt0000042/", room=None)
    assert unknown_id.problem.code == "no_match"


async def test_catalog_down_is_provider_unavailable(fetcher):
    films = FilmResolver(Catalog(fetcher))  # no sites: the catalog host does not resolve
    resolution = await films.resolve("https://letterboxd.com/film/the-crossing/", room=None)
    assert resolution.problem.code == "provider_unavailable"


async def test_lookups_disabled_still_open_explicit_ids(fetcher):
    films = FilmResolver(Catalog(fetcher, None))
    resolution = await films.lookup(FilmQuery("movie", known_id="tt9000002"))
    assert resolution.candidates[0].media.ref == {"imdb_id": "tt9000002"}


def test_film_link_forms():
    assert parse("https://m.imdb.com/title/tt9000002/?ref_=x").known_id == "tt9000002"
    assert parse("https://web.stremio.com/#/detail/movie/tt9000002/tt9000002").known_id == "tt9000002"
    q = parse("stremio:///search?search=The%20Crossing")
    assert q.title == "The Crossing"
    q = parse("https://www.themoviedb.org/movie/12345-the-crossing-2023")
    assert q.title == "the crossing" and q.year == 2023 and q.kind == "movie"
    assert parse("https://example.org/film") is None
    for bad in (
        "https://www.imdb.com/name/nm1/",
        "https://www.themoviedb.org/movie/12345",
        "stremio:///board",
    ):
        with pytest.raises(ValueError):
            parse(bad)


async def test_stremio_missing_and_unknown_title(bridge, link):
    stremio = StremioAdapter(link)
    bridge.stremio.known = {"tt9000002"}
    result = await stremio.open(OpenRequest("cmd-x", Media("movie", {"imdb_id": "tt0000042"})))
    assert result.problem.code == "no_match"
    bridge.stremio.installed = False
    result = await stremio.open(OpenRequest("cmd-y", Media("movie", {"imdb_id": "tt9000002"})))
    assert result.problem.code == "player_missing"
    assert (
        await stremio.open(OpenRequest("c", Media("movie", {"imdb_id": "bad id"})))
    ).problem.code == "invalid_url"
    assert (await stremio.control("pause", None, None)).problem.code == "unsupported"


# -- music --------------------------------------------------------------------------------------
@pytest.mark.parametrize("url", [fx.VIOLET_APPLE_LINK, fx.VIOLET_YTMUSIC_LINK])
async def test_music_through_music_assistant_one_command_right_room(
    url, music, ma, bridge, link, fetcher, sites
):
    resolver = MusicResolver(music, fetcher)
    resolution = await resolver.resolve(url, room=None)
    [candidate] = resolution.candidates
    assert candidate.media.title == "Violet Hour" and candidate.media.subtitle == "June Vale · Afterglow"
    assert candidate.player_ids == ("couchside",)
    assert not ma.plays  # resolving never plays
    couchside = CouchsideAdapter(music, link, confirm_timeout=3)
    request = OpenRequest("cmd-music-" + url[-6:], candidate.media)
    first, second = await asyncio.gather(couchside.open(request), couchside.open(request))
    assert first == second and first.ok and first.status == "playing"
    assert len(ma.plays) == 1
    assert ma.plays[0] == {
        "queue_id": fx.ROOM_PLAYER,
        "media": [candidate.media.ref["uri"]],
        "option": "play",
    }
    assert first.show_next and (await couchside.show()).ok
    assert bridge.couchside.views == ["now_playing"]  # Couchside shows it; MA plays it
    assert len(ma.plays) == 1  # showing never plays
    state = await couchside.state()
    assert (
        state.status == "playing"
        and state.title == "Violet Hour"
        and state.volume.target == "Living Room speaker"
    )
    await couchside.close()


async def test_music_other_room(music, ma, link, fetcher, sites):
    resolution = await MusicResolver(music, fetcher).resolve(fx.VIOLET_APPLE_LINK, room="Kitchen")
    couchside = CouchsideAdapter(music, link, confirm_timeout=3)
    result = await couchside.open(OpenRequest("cmd-kitchen", resolution.candidates[0].media, room="Kitchen"))
    assert result.status == "playing" and ma.plays[0]["queue_id"] == fx.KITCHEN_PLAYER
    nowhere = await couchside.open(OpenRequest("cmd-attic", resolution.candidates[0].media, room="Attic"))
    assert nowhere.problem.code == "player_missing" and "Attic" in nowhere.problem.message
    assert len(ma.plays) == 1
    await couchside.close()


async def test_provider_unavailable_is_explained_and_never_substituted(music, ma, link, fetcher, sites):
    ma.provider("apple_music", remove=True)
    resolution = await MusicResolver(music, fetcher).resolve(fx.VIOLET_APPLE_LINK, room=None)
    search, *others = resolution.candidates
    assert search.media.type == "music_search" and "no Apple Music account" in search.notes[0]
    assert search.media.ref == {"query": "June Vale Violet Hour"} and resolution.problem is None
    # The same recording on working providers is offered only as an explicit choice after it.
    assert {c.media.source for c in others} == {"YouTube Music", "Spotify"}
    assert all("substitute" in c.notes for c in others)
    assert not ma.plays


async def test_provider_down_without_match_and_ma_down(music, ma, fetcher, sites):
    ma.provider("ytmusic", available=False)
    ma.items.clear()
    resolution = await MusicResolver(music, fetcher).resolve(fx.VIOLET_YTMUSIC_LINK, room=None)
    [search] = resolution.candidates
    assert "not working" in search.notes[0] and not resolution.ambiguous
    await ma.stop()
    await music.client.close()
    again = await MusicResolver(music, fetcher).resolve(fx.VIOLET_APPLE_LINK, room=None)
    assert "cannot be reached" in again.candidates[0].notes[0]
    nothing = await MusicResolver(music).resolve(fx.VIOLET_APPLE_LINK, room=None)  # no public page either
    assert nothing.problem.code == "provider_unavailable" and not nothing.candidates


async def test_music_open_with_ma_down_is_not_a_false_success(music, ma, link):
    couchside = CouchsideAdapter(music, link, confirm_timeout=1)
    await ma.stop()
    media = Media("music_track", {"uri": fx.VIOLET["uri"]})
    result = await couchside.open(OpenRequest("cmd-down", media))
    assert not result.ok and result.problem.code == "provider_unavailable"


async def test_dropped_play_command_is_uncertain_and_not_repeated(music, ma, link):
    ma.drop_play = True
    couchside = CouchsideAdapter(music, link, confirm_timeout=1)
    request = OpenRequest("cmd-drop", Media("music_track", {"uri": fx.VIOLET["uri"]}))
    result = await couchside.open(request)
    assert result.uncertain and not result.ok
    assert (await couchside.open(request)).uncertain
    assert len(ma.plays) == 1


async def test_offline_speaker(music, ma, link):
    ma.players[fx.ROOM_PLAYER]["available"] = False
    couchside = CouchsideAdapter(music, link, speaker_timeout=0.05, poll=0.01)
    result = await couchside.open(OpenRequest("cmd-off", Media("music_track", {"uri": fx.VIOLET["uri"]})))
    assert result.problem.code == "player_unreachable" and "offline" in result.problem.message
    assert not ma.plays


async def test_music_controls_and_info(music, ma, link, bridge):
    couchside = CouchsideAdapter(music, link, confirm_timeout=3)
    assert (await couchside.control("pause", None, None)).problem.code == "not_ready"
    info = await couchside.info()
    assert info.installed and info.reachable
    await couchside.open(OpenRequest("cmd-c", Media("music_track", {"uri": fx.VIOLET["uri"]})))
    for action, value in (
        ("pause", None),
        ("play", None),
        ("volume_set", 0.5),
        ("seek", 30),
        ("next", None),
        ("mute", None),
        ("volume_up", None),
    ):
        assert (await couchside.control(action, value, fx.VIOLET["uri"])).ok, action
    assert (await couchside.control("pause", None, "apple_music://track/other")).problem.code == "wrong_item"
    assert (await couchside.control("captions", None, None)).problem.code == "unsupported"
    names = [name for name, _ in ma.commands]
    assert "players/cmd/pause" in names and "players/cmd/volume_set" in names
    assert names.count("player_queues/play_media") == 1
    assert (await couchside.focus()).ok
    await couchside.close()


async def test_music_not_configured(tmp_path, link):
    from couchloom_media.music_assistant import MusicAssistantConnection

    conn = MusicAssistantConnection(tmp_path / "nothing")
    info = await CouchsideAdapter(conn, link).info()
    assert not info.available("music_track").usable and "not connected" in info.note
    resolution = await MusicResolver(conn).resolve(fx.VIOLET_APPLE_LINK, room=None)
    assert resolution.problem.code == "provider_unavailable" and "not connected" in resolution.problem.message


def test_music_links_are_checked_before_youtube():
    assert music_parse("https://music.youtube.com/watch?v=v1oletH0urX").uri == "ytmusic://track/v1oletH0urX"
    assert music_parse("https://music.youtube.com/playlist?list=PLchill0001").kind == "playlist"
    assert music_parse("https://music.youtube.com/browse/MPREb_abc123").kind == "album"
    assert (
        music_parse("https://music.apple.com/us/song/violet-hour/1440000001").uri
        == "apple_music://track/1440000001"
    )
    assert (
        music_parse("https://music.apple.com/gb/album/afterglow/1440000000").uri
        == "apple_music://album/1440000000"
    )
    assert music_parse("https://music.apple.com/us/playlist/x/pl.u-abc").kind == "playlist"
    assert (
        music_parse("https://open.spotify.com/intl-de/track/6violetHourSp").uri
        == "spotify://track/6violetHourSp"
    )
    assert music_parse("https://tidal.com/browse/album/123").uri == "tidal://album/123"
    assert music_parse("https://www.deezer.com/en/track/99").uri == "deezer://track/99"
    assert music_parse("https://www.youtube.com/watch?v=aLpInE1ight") is None
    for bad in (
        "https://music.youtube.com/explore",
        "https://music.apple.com/us/browse",
        "https://open.spotify.com/user/1",
        "https://tidal.com/x",
        "https://www.deezer.com/en/podcast/1",
        "https://music.youtube.com/watch?v=bad id!",
    ):
        with pytest.raises(ValueError):
            music_parse(bad)
