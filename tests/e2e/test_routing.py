"""Native app routing (docs/TEST-PLAN.md): each shared link reaches its TV app once, and the phone
hears what really happened, through the real receiver process.

The apps are the fakes of the real wire formats: closed until the bridge opens them, silent when
their hook is missing, and able to refuse. Nothing here plays on a real screen or speaker.
"""

import asyncio
import os
import sys
from pathlib import Path

import pytest
from couchloom_adapters.testing import fixtures as fx
from couchloom_adapters.testing.fake_bridge import AppError

from harness.clients import ApiFailure

FILM = "https://www.imdb.com/title/tt9000002/?ref_=ext_shr_lnk"
SERIES = "https://m.imdb.com/title/tt9100001/"  # the catalog also has a film for this id, a wrong one
STUBBED = "https://www.imdb.com/title/tt9100002/"  # and for this one the series again, called a film
EPISODE = f"https://www.imdb.com/title/{fx.EPISODE_ID}/?ref_=ext_shr_lnk"
LOST_EPISODE = f"https://www.imdb.com/title/{fx.LOST_EPISODE_ID}/"
KITCHEN = fx.KITCHEN_PLAYER
COUCHSIDE_CONFIG = ".var/app/io.github.shreyasajj.Couchside/config/couchside"


async def paired(world):
    phone = world.android()
    await phone.pair(world.ui)
    [device] = await world.ui.call("devices.list")
    grant = {"device_id": device["device_id"], "key": "interrupt", "value": "play_now"}
    await world.ui.call("devices.set_permission", **grant)
    return phone


def opens(world, app):
    return [c for c in world.apps.calls if c.get("app") == app and c["command"] == "open"]


async def result(phone, sent):
    return await phone.get(f"/commands/{sent['command_id']}")


async def until_detail(world, phone, sent, check):
    async def look():
        found = await result(phone, sent)
        return found if check(found["detail"] or {}) else None

    return await world.until(look, within=20)


@pytest.mark.parametrize(
    ("link", "kind", "item", "title"),
    [
        (FILM, "movie", "tt9000002", "The Crossing"),
        (SERIES, "series", "tt9100001", "Harbour Lights"),
        (STUBBED, "series", "tt9100002", "Night Ferry"),
    ],
)
async def test_an_imdb_link_starts_stremio_tv_and_opens_its_details(world, link, kind, item, title):
    phone = await paired(world)
    [candidate] = (await phone.resolve(link))["candidates"]
    assert (candidate["media"]["type"], candidate["media"]["title"]) == (kind, title)
    [player] = candidate["players"]
    assert (player["id"], player["availability"], player["default"]) == ("stremio", "launchable", True)
    assert not world.apps.stremio.running
    sent = await phone.cast(world.tv_id, link, "play_now")
    assert sent["status"] == "opening" and sent["detail"]["phase"]  # accepted, not a success yet
    done = await phone.wait_status(sent["command_id"], "ready", within=20)
    assert done["detail"]["shown"] == "item" and world.apps.stremio.running
    [call] = opens(world, "stremio")
    assert (call["content_type"], call["content_id"]) == (kind, item)
    again = await phone.resolve(link)  # now it runs
    assert again["candidates"][0]["players"][0]["availability"] == "ready"
    await phone.cast(world.tv_id, link, "play_now")
    await world.until(lambda: len(opens(world, "stremio")) == 2)


async def test_an_imdb_episode_opens_as_that_episode_never_as_a_film(world):
    phone = await paired(world)
    preview = await phone.resolve(EPISODE)
    [candidate] = preview["candidates"]
    assert preview["problem"] is None and not preview["ambiguous"]  # the phone may send it by itself
    assert candidate["media"]["type"] == "episode"
    assert candidate["media"]["title"] == "Harbour Lights · S1 E2 · Low Tide"
    sent = await phone.cast(world.tv_id, EPISODE, "play_now")
    done = await phone.wait_status(sent["command_id"], "ready", within=20)
    assert done["detail"]["shown"] == "item"
    [call] = opens(world, "stremio")
    assert call["content_type"] == "episode"
    assert call["content_id"] == {"series_id": "tt9100001", "video_id": "tt9100001:1:2"}


async def test_an_imdb_episode_of_no_known_series_opens_nothing_and_says_why(world):
    phone = await paired(world)
    preview = await phone.resolve(LOST_EPISODE)
    assert preview["candidates"] == [] and preview["preview_id"] is None  # nothing to send
    assert preview["problem"]["code"] == "no_match"
    assert "“Pilot” may be a single episode" in preview["problem"]["message"]
    assert preview["problem"]["alternatives"] == ["manual_search"]
    assert not opens(world, "stremio")


async def test_a_spotify_track_plays_once_and_shows_in_couchside(world):
    phone = await paired(world)
    sent = await phone.cast(world.tv_id, fx.VIOLET_SPOTIFY_LINK, "play_now")
    done = await until_detail(world, phone, sent, lambda d: d.get("shown") == "now_playing")
    assert done["status"] == "playing" and "partial" not in done["detail"]
    [play] = world.ma.plays
    assert play["media"] == [fx.VIOLET_SPOTIFY["uri"]] and play["queue_id"] == fx.ROOM_PLAYER
    assert world.apps.couchside.views == ["now_playing"]


async def test_the_same_track_without_a_spotify_account_is_a_couchside_search(world):
    world.ma.provider("spotify", remove=True)
    phone = await paired(world)
    preview = await phone.resolve(fx.VIOLET_SPOTIFY_LINK)
    assert not preview["ambiguous"] and preview["problem"] is None
    first, *others = preview["candidates"]
    assert first["media"]["type"] == "music_search" and "no Spotify account" in first["notes"][0]
    assert others and all(c["media"]["type"] == "music_track" for c in others)  # offered, never played
    sent = await phone.cast(world.tv_id, fx.VIOLET_SPOTIFY_LINK, "play_now")
    done = await phone.wait_status(sent["command_id"], "ready", within=20)
    assert done["detail"]["shown"] == "search"
    [call] = opens(world, "couchside")
    assert (call["content_type"], call["content_id"]) == ("search", "June Vale Violet Hour")
    assert not world.ma.plays


async def test_youtube_music_goes_to_couchside_and_youtube_to_vacuumtube(world):
    phone = await paired(world)
    await phone.cast(world.tv_id, fx.VIOLET_YTMUSIC_LINK, "play_now")
    await world.until(lambda: world.ma.plays and world.apps.couchside.views)
    assert not opens(world, "vacuumtube")
    sent = await phone.cast(world.tv_id, fx.ALPINE_LINK, "play_now")
    await phone.wait_status(sent["command_id"], "playing", within=20)
    [call] = opens(world, "vacuumtube")
    assert call["content_id"] == fx.ALPINE_ID and len(world.ma.plays) == 1


async def test_missing_app_and_missing_hook_are_told_apart(world):
    phone = await paired(world)
    world.apps.stremio.hooked = False
    world.apps.changed()
    preview = await world.until(lambda: with_problem(phone, FILM))
    [player] = preview["candidates"][0]["players"]
    assert (player["availability"], player["default"]) == ("uncontrollable", False)
    assert "cannot be controlled" in preview["problem"]["message"]
    with pytest.raises(ApiFailure) as refused:
        await phone.cast(world.tv_id, FILM, "play_now")
    assert refused.value.code == "unavailable"
    world.apps.stremio.installed = False
    world.apps.changed()
    await asyncio.sleep(0.2)
    preview = await phone.resolve(FILM)
    assert preview["candidates"][0]["players"] == [] and preview["problem"]["code"] == "player_missing"
    assert not opens(world, "stremio")


async def with_problem(phone, link):
    preview = await phone.resolve(link)
    return preview if preview["problem"] else None


async def test_an_app_that_does_not_start_is_a_failure_on_the_phone(world):
    phone = await paired(world)
    world.apps.refuse_open["stremio"] = AppError("readiness_timeout", "The app did not become ready")
    sent = await phone.cast(world.tv_id, FILM, "play_now")
    done = await phone.wait_status(sent["command_id"], "failed", within=20)
    assert (
        done["detail"]["code"] == "player_unreachable" and "did not become ready" in done["detail"]["message"]
    )


async def test_music_assistant_away_falls_back_to_a_search_or_says_so(world):
    await world.ma.stop()
    phone = await paired(world)
    sent = await phone.cast(world.tv_id, fx.VIOLET_SPOTIFY_LINK, "play_now")
    assert (await phone.wait_status(sent["command_id"], "ready", within=30))["detail"]["shown"] == "search"
    world.apps.couchside.installed = False
    world.apps.changed()
    await asyncio.sleep(0.2)
    preview = await phone.resolve(fx.VIOLET_SPOTIFY_LINK)
    assert preview["problem"]["code"] == "provider_unavailable"
    assert preview["problem"]["message"].startswith("Music Assistant cannot be reached")


async def test_music_without_its_screen_is_partial_and_showing_again_never_plays(world):
    phone = await paired(world)
    world.apps.refuse_open["couchside"] = AppError("launch_failed", "Couchside did not start")
    sent = await phone.cast(world.tv_id, fx.VIOLET_SPOTIFY_LINK, "play_now")
    done = await until_detail(world, phone, sent, lambda d: "partial" in d)
    assert done["status"] == "playing"
    assert done["detail"]["message"] == "Music is playing, but Couchside could not be opened."
    assert done["detail"]["partial"]["retry"] == "show"
    del world.apps.refuse_open["couchside"]
    await phone.post(f"/commands/{sent['command_id']}/show")
    await until_detail(world, phone, sent, lambda d: d.get("shown") == "now_playing")
    assert len(world.ma.plays) == 1 and world.apps.couchside.views == ["now_playing"]


async def test_music_after_a_video_waits_for_the_speaker_to_come_back(world):
    """The bridge keeps this TV's speaker off while a video app is in front."""
    speaker = world.ma.players[fx.ROOM_PLAYER]
    speaker["available"] = False
    world.apps.couchside.on_open = lambda: speaker.update(available=True)
    phone = await paired(world)
    sent = await phone.cast(world.tv_id, fx.VIOLET_SPOTIFY_LINK, "play_now")
    done = await phone.wait_status(sent["command_id"], "playing", within=20)
    assert done["detail"]["shown"] == "now_playing" and len(world.ma.plays) == 1


async def test_the_same_command_twice_opens_and_plays_once(world):
    phone = await paired(world)
    preview = await phone.resolve(fx.VIOLET_SPOTIFY_LINK)
    body = {
        "command_id": "routing-duplicate-0001",
        "tv_id": world.tv_id,
        "preview_id": preview["preview_id"],
        "candidate": 0,
        "action": "play_now",
    }
    await asyncio.gather(*(phone.post("/commands", body) for _ in range(3)))
    await phone.wait_status(body["command_id"], "playing", within=20)
    await phone.post("/commands", body)
    await asyncio.sleep(0.3)
    assert len(world.ma.plays) == 1


async def test_the_log_tells_the_route_and_not_the_link(world):
    phone = await paired(world)
    sent = await phone.cast(world.tv_id, fx.VIOLET_SPOTIFY_LINK, "play_now")
    await until_detail(world, phone, sent, lambda d: d.get("shown") == "now_playing")
    log = world.log()
    for line in (
        "It was a Spotify track, read in",
        "for couchside (",
        "Bridge open couchside now_playing: done",
    ):
        assert line in log, line
    for private in ("6violetHourSp", "Violet Hour", "June Vale", fx.MA_TOKEN, world.apps.token):
        assert private not in log


async def test_connecting_music_assistant_from_the_tvs_terminal(world):
    """The one supported way to set it up: a client of the running receiver, reusing Couchside's
    address and token."""
    folder = Path(os.environ["HOME"]) / "couchside-config"
    folder.mkdir()
    (folder / "token").write_text(fx.MA_TOKEN)
    (folder / "settings.json").write_text(f'{{"server_url": "{world.ma.url}"}}')
    await world.ui.call("connections.disconnect", connection="music_assistant")
    phone = await paired(world)
    assert (await phone.resolve(fx.VIOLET_SPOTIFY_LINK))["candidates"][0]["media"]["type"] == "music_search"

    async def connect(*args):
        process = await asyncio.create_subprocess_exec(
            sys.executable,
            "-m",
            "couchloom_adapters.tools.connect",
            "--socket",
            str(world.ui.path),
            *args,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
        )
        out, _ = await asyncio.wait_for(process.communicate(), 30)
        assert fx.MA_TOKEN.encode() not in out
        return process.returncode, out.decode()

    args = ("--from-couchside", str(folder), "--speaker", "Living Room speaker")
    code, out = await connect("music_assistant", *args)
    assert code == 0 and "connected (Speaker: Living Room speaker)" in out, out
    assert (await phone.resolve(fx.VIOLET_SPOTIFY_LINK))["candidates"][0]["media"]["type"] == "music_track"
    code, out = await connect()
    assert code == 0 and "music_assistant: connected" in out
    assert fx.MA_TOKEN not in world.log()


async def test_connecting_music_assistant_from_the_tvs_settings(world):
    """The TV app's row: the receiver reads Couchside's sign-in itself, and tells no one the token."""
    ask = {"connection": "music_assistant", "source": "couchside"}
    await world.ui.call("connections.configure", connection="music_assistant", values={"player_id": KITCHEN})
    with pytest.raises(ApiFailure) as none:
        await world.ui.call("connections.import", **ask)
    assert "Couchside is not signed in to Music Assistant." in str(none.value)
    folder = Path(os.environ["HOME"]) / COUCHSIDE_CONFIG
    folder.mkdir(parents=True)
    (folder / "token_server.json").write_text(f'{{"base_url": "{world.ma.url}"}}')
    (folder / "token").write_text("wrong-token-0123456789")
    failed = await world.ui.call("connections.import", **ask)
    assert failed["state"] == "error" and "refused the token" in failed["detail"]
    phone = await paired(world)
    assert (await phone.resolve(fx.VIOLET_SPOTIFY_LINK))["candidates"][0]["media"]["type"] == "music_track"
    (folder / "token").write_text(fx.MA_TOKEN)
    done = await world.ui.call("connections.import", **ask)
    assert (done["state"], done["detail"]) == ("connected", "Speaker: Kitchen")
    assert fx.MA_TOKEN not in str(done) + str(await world.ui.call("connections.list"))
    for path in ("/connections/import", "/connections.import", "/connections"):
        with pytest.raises(ApiFailure) as refused:  # a phone cannot do this
            await phone.post(path, ask)
        assert refused.value.code == "not_found"
