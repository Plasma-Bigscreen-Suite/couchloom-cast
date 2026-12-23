"""Scenario 3, films and music (docs/TEST-PLAN.md), through the real receiver and resolvers.

The Crossing has two films (1961, 2023): the TV asks which one (T08) and the choice opens its
details in Stremio TV without playing. Music links play on this room's Music Assistant player.
"""

import pytest
from couchloom_adapters.testing import fixtures as fx


async def paired(world):
    phone = world.android()
    await phone.pair(world.ui)
    return phone


async def test_an_ambiguous_title_asks_on_the_tv_and_opens_details_without_autoplay(world):
    phone = await paired(world)
    preview = await phone.resolve("https://letterboxd.com/film/the-crossing/")
    assert preview["ambiguous"] and len(preview["candidates"]) >= 2
    years = ["2023" in repr(c["media"]) for c in preview["candidates"]]
    assert any(years)
    # The phone leaves the choice to the TV (no candidate): T08 asks there.
    sent = await phone.cast(
        world.tv_id, "https://letterboxd.com/film/the-crossing/", "play_now", candidate=None
    )
    assert sent["status"] == "awaiting_approval"
    owner = await world.ui.state()
    assert owner["match"] and owner["surface"]["kind"] == "match"
    await world.ui.call("match.choose", command_id=sent["command_id"], candidate=years.index(True))
    await world.until(lambda: [c for c in world.apps.calls if c.get("app") == "stremio"], within=15)
    stremio = [c for c in world.apps.calls if c.get("app") == "stremio"]
    assert stremio[0]["command"] == "open" and stremio[0]["content_id"] == "tt9000002"
    assert not [c for c in stremio if c["command"] in ("play", "seek")]  # details, no autoplay


async def test_an_exact_episode_and_an_unknown_title(world):
    phone = await paired(world)
    episode = await phone.resolve("https://www.themoviedb.org/tv/4242-harbour-lights/season/2/episode/3")
    assert not episode["ambiguous"] and episode["candidates"][0]["media"]["type"] == "episode"
    unknown = await phone.resolve("https://letterboxd.com/film/no-such-film-1999/")
    assert unknown["preview_id"] is None and unknown["problem"]["code"] in ("no_match", "not_found")
    assert unknown["problem"]["alternatives"]  # an honest way on, never a guess


# The receiver opens music with room None, which the Couchside adapter maps to this TV's own
# speaker (ports.OpenRequest.room; protocol/CHANGES.md 2026-12-21).
@pytest.mark.parametrize("link", [fx.VIOLET_APPLE_LINK, fx.VIOLET_YTMUSIC_LINK])
async def test_music_links_play_once_in_this_room(world, link):
    phone = await paired(world)
    sent = await phone.cast(world.tv_id, link, "play_now")
    await phone.wait_status(sent["command_id"], "playing", "ready", "opening", within=20)
    await world.until(lambda: world.ma.plays, within=15)
    assert len(world.ma.plays) == 1
    assert repr(world.ma.plays[0]).count(fx.ROOM_PLAYER) >= 1 and fx.KITCHEN_PLAYER not in repr(
        world.ma.plays
    )


async def test_a_shared_netflix_link_opens_the_same_title_in_stremio_tv_in_one_step(world):
    phone = await paired(world)
    url = "https://www.netflix.com/title/80000001"
    preview = await phone.resolve(url)
    # What quick share on the phone checks: one candidate, nothing to choose, no problem.
    [candidate] = preview["candidates"]
    assert not preview["ambiguous"] and preview["problem"] is None
    assert candidate["media"]["source"] == "Stremio TV · matched from a Netflix link"
    assert [p["id"] for p in candidate["players"] if p["default"]] == ["stremio"]
    sent = await phone.cast(world.tv_id, url, "play_now")
    await world.until(lambda: [c for c in world.apps.calls if c.get("app") == "stremio"], within=15)
    stremio = [c for c in world.apps.calls if c.get("app") == "stremio"]
    assert stremio[0]["content_id"] == "tt9000002" and sent["status"] in (
        "opening",
        "ready",
        "awaiting_approval",
    )


async def test_a_short_link_is_followed_to_its_title(world):
    phone = await paired(world)
    preview = await phone.resolve("https://boxd.it/2a1m")
    assert preview["candidates"][0]["media"]["ref"] == {"imdb_id": "tt9000002"}
