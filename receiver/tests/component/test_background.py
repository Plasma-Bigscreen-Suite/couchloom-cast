"""The TV shows something else: a mirror waits, our own players pause, and both come back by themselves."""

from __future__ import annotations

import asyncio
import json
import uuid

import pytest
from couchloom_protocol import schemas

from couchloom_receiver.ui import UiServer
from couchloom_receiver.util import ApiError

from ..conftest import YT, cast, fakes_of, pair, settle, trust
from .test_local_extras import FakeCoordinator

FILM = "https://media.example/clips/harbour.mp4"


@pytest.fixture
def coordinator(rx):
    fake = FakeCoordinator()
    rx.registry.set_surface_coordinator(fake)
    rx.background.settle = rx.background.again = 0.01
    return fake


async def mirroring(rx, *, live: bool = True, by=None, **body):
    alex = by or (await pair(rx))[0]
    started = await rx.mirror_start(alex, {"command_id": uuid.uuid4().hex, "background": True} | body)
    if live:
        fakes_of(rx).mirror.publish(started["mirror_id"], "live", 1080, 2400)
    await settle(rx)
    return alex, started["mirror_id"]


def events(sub, name: str) -> list:
    found = [sub.queue.get_nowait() for _ in range(sub.queue.qsize())]
    return [m["data"] for m in found if m.get("event") == name]


class Tv:
    """The TV app on the UI socket."""

    def __init__(self, rx, tmp_path):
        self.rx = rx
        self.server = UiServer(rx, tmp_path / "ui.sock")
        self.sub, _ = rx.subscribe(rx.owner(), "ui")
        self.sub.tv_app = True

    async def __call__(self, command: str, **args):
        line = json.dumps({"id": "1", "command": command, **args}).encode()
        return await self.server.handle(self.sub, line)

    async def window(self, front: bool, shown: bool = True) -> None:
        assert (await self("tv.window", front=front, shown=shown))["ok"]


@pytest.fixture
def tv(rx, tmp_path):
    return Tv(rx, tmp_path)


async def until(check) -> None:
    for _ in range(600):
        if check():
            return
        await asyncio.sleep(0.005)
    raise AssertionError("it did not come to that")


# -- a mirror ---------------------------------------------------------------------------------------------


async def test_a_mirror_waits_and_comes_back(rx, coordinator, tv):
    alex, mirror_id = await mirroring(rx, audio=True)
    phone, snapshot = rx.subscribe(alex, "ws")
    assert snapshot["mirror"]["background"] is False and "sounds" not in snapshot["mirror"]
    held = rx.sound._holds.get("mirror")
    assert held is not None and rx._top_surface()["kind"] == "mirror"
    assert (await tv("mirror.show", mirror_id=mirror_id, shown=False))["ok"]
    [told] = events(phone, "mirror")
    assert told["background"] is True and told["state"] == "live"
    schemas.validate("snapshot", rx.snapshot(alex))
    await settle(rx)
    mirror = fakes_of(rx).mirror
    assert mirror.turns == [(mirror_id, True)] and mirror.stopped == []
    assert rx._top_surface() is None and "mirror" not in rx.sound._holds
    assert coordinator.calls[-1][:2] == ("closed", "mirror") and coordinator.calls[-1][3] is False
    mirror.publish(mirror_id, "live", 1080, 2400, "off")  # news of the media does not bring it back
    await settle(rx)
    assert rx.mirror["background"] is True
    assert (await tv("mirror.show", mirror_id=mirror_id, shown=False))["ok"] and len(mirror.turns) == 1

    assert (await tv("mirror.show", mirror_id=mirror_id, shown=True))["ok"]
    await settle(rx)
    assert events(phone, "mirror")[-1]["background"] is False
    assert mirror.turns[1:] == [(mirror_id, False)] and "mirror" in rx.sound._holds
    assert rx._top_surface() == {"kind": "mirror", "id": mirror_id}
    await rx.mirror_stop(alex)


async def test_only_a_phone_that_knows_it_is_put_away(rx, coordinator, tv):
    alex, mirror_id = await mirroring(rx, background=False)
    assert "background" not in rx.snapshot(alex)["mirror"]
    refused = await tv("mirror.show", mirror_id=mirror_id, shown=False)
    assert refused["error"]["code"] == "conflict" and rx._top_surface()["kind"] == "mirror"
    assert (await tv("mirror.show", mirror_id="m-other", shown=False))["error"]["code"] == "not_found"
    assert (await tv("mirror.show", mirror_id=mirror_id))["error"]["code"] == "invalid_request"
    with pytest.raises(ApiError):
        await rx.mirror_show(alex, mirror_id, False)  # the TV's to say
    await rx.mirror_stop(alex)
    _, mirror_id = await mirroring(rx, live=False)
    assert (await tv("mirror.show", mirror_id=mirror_id, shown=False))["error"]["code"] == "conflict"


@pytest.mark.parametrize("can", [False, None])
async def test_a_mirror_that_cannot_change_ends(rx, coordinator, tv, can):
    _, mirror_id = await mirroring(rx)
    fakes_of(rx).mirror.can_turn = can
    assert (await tv("mirror.show", mirror_id=mirror_id, shown=False))["error"]["code"] == "unavailable"
    assert rx.mirror is None and fakes_of(rx).mirror.stopped == [mirror_id]


async def test_a_mirror_that_ends_while_it_changes(rx, coordinator, tv):
    alex, mirror_id = await mirroring(rx)
    mirror = fakes_of(rx).mirror

    async def slow(_mirror_id, _on):
        await rx.mirror_stop(alex)
        return False

    mirror.background = slow
    assert (await tv("mirror.show", mirror_id=mirror_id, shown=False))["error"]["code"] == "not_found"
    assert rx.mirror is None and mirror.stopped == [mirror_id]


async def test_another_mirror_takes_the_place_of_one_nobody_sees(rx, coordinator, tv):
    _, first = await mirroring(rx)
    maya, _ = await pair(rx, "Maya")
    with pytest.raises(ApiError) as busy:
        await rx.mirror_start(maya, {"command_id": uuid.uuid4().hex})
    assert busy.value.code == "conflict"
    assert (await tv("mirror.show", mirror_id=first, shown=False))["ok"]
    second = await rx.mirror_start(maya, {"command_id": uuid.uuid4().hex, "audio": True})
    await settle(rx)
    assert fakes_of(rx).mirror.stopped == [first] and rx.mirror["mirror_id"] == second["mirror_id"]
    assert rx._top_surface() == {"kind": "mirror", "id": second["mirror_id"]}  # in front, as always


# -- the TV app, without which nobody notices Home ------------------------------------------------


@pytest.fixture
async def phone(rx):
    return (await pair(rx))[0]


@pytest.fixture
def launched(rx, phone):
    kinds = []

    async def launch(kind):
        kinds.append(kind)

    rx.launch_tv_app = launch
    return kinds


async def leaves(rx, tv, *, after: float = 60) -> None:
    rx._tv_since = rx.clock.monotonic() - after
    rx.unsubscribe(tv.sub)
    await settle(rx)


async def test_a_mirror_that_replaces_a_waiting_one_gets_a_tv_app(rx, phone, launched, tmp_path):
    """The app that was started for the first mirror quits with it, just when the second one starts."""
    _, first = await mirroring(rx, by=phone)
    assert launched == ["mirror"]
    app = Tv(rx, tmp_path)
    assert (await app("hello", client="tv"))["ok"]
    assert (await app("mirror.show", mirror_id=first, shown=False))["ok"]
    _, second = await mirroring(rx, by=phone)
    assert second != first and launched == ["mirror"]  # one is there
    await leaves(rx, app)
    assert launched == ["mirror", "mirror"] and rx._top_surface()["id"] == second


async def test_a_second_mirror_soon_after_the_first_gets_a_tv_app(rx, phone, launched, tmp_path):
    await mirroring(rx, by=phone)
    app = Tv(rx, tmp_path)
    assert (await app("hello", client="tv"))["ok"]
    await rx.mirror_stop(phone)
    await leaves(rx, app)
    assert launched == ["mirror"]  # nothing is left to show
    await mirroring(rx, by=phone)
    assert launched == ["mirror", "mirror"]


async def test_a_tv_app_that_does_not_come_is_started_again_later(rx, phone, launched, tmp_path):
    await mirroring(rx, by=phone)
    await rx.mirror_stop(phone)
    await mirroring(rx, by=phone)
    rx.sweep()
    await settle(rx)
    assert launched == ["mirror"]  # the first may still come
    rx._last_launch -= 15
    rx.sweep()
    await settle(rx)
    assert launched == ["mirror", "mirror"]
    app = Tv(rx, tmp_path)
    assert (await app("hello", client="tv"))["ok"]
    await leaves(rx, app, after=0.5)  # it breaks at once: not one after the other
    rx.sweep()
    await settle(rx)
    assert launched == ["mirror", "mirror"]
    await rx.mirror_stop(phone)
    rx._last_launch -= 15
    rx.sweep()
    await settle(rx)
    assert launched == ["mirror", "mirror"] and rx._launch_due is None  # and nobody needs it any more


async def test_no_tv_app_is_started_for_a_receiver_that_stops(rx, phone, launched, tmp_path):
    await mirroring(rx, by=phone)
    app = Tv(rx, tmp_path)
    assert (await app("hello", client="tv"))["ok"]
    rx.hang_up()
    await leaves(rx, app)
    assert launched == ["mirror"]


async def test_another_local_program_is_no_tv_app(rx, phone, launched, tmp_path):
    other = Tv(rx, tmp_path)
    other.sub.tv_app = False
    assert (await other("hello", client="glance"))["ok"]
    await mirroring(rx, by=phone)
    assert launched == ["mirror"]


# -- the player's window --------------------------------------------------------------------------


async def test_the_tv_app_has_the_players_window_opened_anew(rx, coordinator, tv):
    alex, mirror_id = await mirroring(rx)
    mirror = fakes_of(rx).mirror
    assert (await tv("mirror.raise", mirror_id=mirror_id))["ok"]
    assert (await tv("mirror.raise", mirror_id=mirror_id, covered=0.4))["ok"]
    assert mirror.raised == [(mirror_id, None), (mirror_id, 0.4)]
    for wrong in ("0.4", True):
        refused = await tv("mirror.raise", mirror_id=mirror_id, covered=wrong)
        assert refused["error"]["code"] == "invalid_request"
    assert (await tv("mirror.raise", mirror_id="m-other"))["error"]["code"] == "not_found"
    with pytest.raises(ApiError):
        await rx.mirror_raise(alex, mirror_id)  # the TV's to say
    mirror.can_raise = False
    assert (await tv("mirror.raise", mirror_id=mirror_id))["error"]["code"] == "conflict"
    rx.mirror["kind"] = "airplay"  # its window is another program's
    assert (await tv("mirror.raise", mirror_id=mirror_id))["error"]["code"] == "conflict"
    assert len(mirror.raised) == 3
    rx.mirror["kind"] = "webrtc"


# -- a mirror and what plays ------------------------------------------------------------------------


async def test_a_film_rests_under_a_mirror_and_goes_on_after_it(rx, coordinator):
    alex, direct = await film(rx)
    started = await rx.mirror_start(alex, {"command_id": uuid.uuid4().hex, "background": True, "audio": True})
    await settle(rx)
    assert turns(direct) == []  # the mirror shows nothing yet
    fakes_of(rx).mirror.publish(started["mirror_id"], "live", 1080, 2400)
    direct.focus(False)
    await until(lambda: rx.now.get("background"))
    await asyncio.sleep(0.05)
    assert coordinator.looks == 0  # nobody has to ask the bridge what covers it
    direct.focus(True)  # windows change places
    await asyncio.sleep(0.05)
    assert turns(direct) == [True] and rx.now["status"] == "paused"
    await rx.mirror_stop(alex)
    await until(lambda: rx.now["status"] == "playing")
    assert turns(direct) == [True, False]


@pytest.mark.parametrize("ends", [True, False])
async def test_a_film_under_a_mirror_stays_paused_on_the_home_screen(rx, coordinator, tv, ends):
    alex, direct = await film(rx)
    _, mirror_id = await mirroring(rx, background=not ends)
    direct.focus(False)
    await until(lambda: rx.now.get("background"))
    if ends:
        assert (await tv("mirror.stop", mirror_id=mirror_id, restore_focus=False))["ok"]
    else:
        assert (await tv("mirror.show", mirror_id=mirror_id, shown=False))["ok"]
    await settle(rx)
    await asyncio.sleep(0.05)
    assert turns(direct) == [True] and rx.now["status"] == "paused"
    direct.focus(True)  # the person opens the film
    await until(lambda: rx.now["status"] == "playing")
    if not ends:  # and then the mirror, over it
        assert (await tv("mirror.show", mirror_id=mirror_id, shown=True))["ok"]
        await until(lambda: rx.now["status"] == "paused")
        assert turns(direct) == [True, False, True]
    assert alex


async def test_the_tv_app_brings_the_mirror_back_and_not_the_film_under_it(rx, coordinator, tv):
    _, direct = await film(rx)
    _, mirror_id = await mirroring(rx)
    direct.focus(False)
    await until(lambda: rx.now.get("background"))
    assert (await tv("mirror.show", mirror_id=mirror_id, shown=False))["ok"]
    await tv.window(True)
    await asyncio.sleep(0.05)
    assert turns(direct) == [True]


async def test_a_film_that_is_in_front_when_the_mirror_goes_plays_on(rx, coordinator, tv):
    """It was opened from the task list: the film has the keyboard before the mirror is said to be away."""
    _, direct = await film(rx)
    _, mirror_id = await mirroring(rx)
    direct.focus(False)
    await until(lambda: rx.now.get("background"))
    direct.focus(True)
    assert (await tv("mirror.show", mirror_id=mirror_id, shown=False))["ok"]
    await until(lambda: rx.now["status"] == "playing")


@pytest.mark.parametrize("waits", [True, False])
async def test_a_cast_that_opens_over_a_mirror_puts_it_away(rx, coordinator, tv, waits):
    alex, mirror_id = await mirroring(rx, background=waits)
    trust(rx, alex, interrupt="play_now")
    await cast(rx, alex, FILM)
    await settle(rx)
    assert rx.now["player"]["id"] == "direct" and "background" not in rx.snapshot(alex)["now_playing"]
    if waits:
        assert rx.mirror["background"] is True and fakes_of(rx).mirror.turns == [(mirror_id, True)]
    else:
        assert rx.mirror is None and fakes_of(rx).mirror.stopped == [mirror_id]
    assert rx._top_surface() is None


async def test_music_and_a_mirror_that_shows_nothing_yet_change_nothing(rx, coordinator, tv):
    _, mirror_id = await mirroring(rx, live=False)
    await rx._over_mirror({"media": {"type": "stream"}})
    fakes_of(rx).mirror.publish(mirror_id, "live", 1080, 2400)
    await settle(rx)
    await rx._over_mirror({"media": {"type": "music_track"}})
    assert rx.mirror["background"] is False
    assert (await tv("mirror.show", mirror_id=mirror_id, shown=False))["ok"]
    await rx._over_mirror({"media": {"type": "stream"}})
    assert fakes_of(rx).mirror.turns == [(mirror_id, True)]


# -- what plays in our own windows --------------------------------------------------------------------------


async def film(rx):
    alex, _ = await pair(rx)
    trust(rx, alex, interrupt="play_now")
    await cast(rx, alex, FILM)
    await settle(rx)
    direct = rx.registry.players["direct"]
    assert rx.now["player"]["id"] == "direct"
    direct.focus(True)
    await settle(rx)
    direct.controls.clear()
    return alex, direct


def turns(player) -> list[bool]:
    return [value for action, value, _ in player.controls if action == "background"]


@pytest.mark.parametrize("front", ["home", "app"])
async def test_a_film_pauses_out_of_sight_and_plays_on(rx, coordinator, front):
    alex, direct = await film(rx)
    assert "background" not in rx.snapshot(alex)["now_playing"]
    coordinator.front = front
    direct.focus(False)
    await until(lambda: rx.now.get("background"))
    now = rx.snapshot(alex)["now_playing"]
    assert now["status"] == "paused" and now["background"] is True
    schemas.validate("snapshot", rx.snapshot(alex))
    await asyncio.sleep(0.05)
    assert coordinator.looks == 1  # nobody goes on asking
    direct.focus(True)
    await until(lambda: rx.now["status"] == "playing")
    assert turns(direct) == [True, False] and "background" not in rx.snapshot(alex)["now_playing"]


async def test_a_film_under_a_panel_goes_on(rx, coordinator):
    _, direct = await film(rx)
    coordinator.front = "panel"
    direct.focus(False)
    direct.focus(False)
    await until(lambda: coordinator.looks > 2)
    direct.focus(True)
    await settle(rx)
    looks = coordinator.looks
    await asyncio.sleep(0.05)
    assert turns(direct) == [] and coordinator.looks == looks
    # from the panel to the home screen
    direct.focus(False)
    await until(lambda: coordinator.looks > looks)
    coordinator.front = "home"
    await until(lambda: turns(direct) == [True])


async def test_a_film_behind_a_question_or_the_app_goes_on(rx, coordinator, tv):
    alex, direct = await film(rx)
    coordinator.front = "home"  # what the bridge says of windows it does not know
    rx.pairing_offer()
    rx._open_surface("pairing_request", "p-1")
    direct.focus(False)
    await asyncio.sleep(0.06)
    assert turns(direct) == [] and coordinator.looks == 0
    await tv.window(True)  # the person looks at the player page
    rx._close_surface("pairing_request", "p-1")
    await asyncio.sleep(0.06)
    assert turns(direct) == [] and coordinator.looks == 0
    await tv.window(False, False)
    await until(lambda: turns(direct) == [True])
    await tv.window(True)  # opening Couchloom Cast brings the film back
    await until(lambda: turns(direct) == [True, False])
    assert alex


@pytest.mark.parametrize("answer", [None, RuntimeError("bus")])
async def test_when_nobody_can_say_nothing_changes(rx, coordinator, answer):
    _, direct = await film(rx)
    coordinator.front = answer
    direct.focus(False)
    await until(lambda: coordinator.looks == 1)
    await asyncio.sleep(0.05)
    assert turns(direct) == [] and coordinator.looks == 1
    rx.registry.surface_coordinator = None  # not even a bridge
    direct.focus(True)
    direct.focus(False)
    await asyncio.sleep(0.05)
    assert turns(direct) == []


async def test_only_our_own_players_are_looked_after(rx, coordinator):
    alex, _ = await pair(rx)
    trust(rx, alex, interrupt="play_now")
    direct = rx.registry.players["direct"]
    coordinator.front = "home"
    direct.focus(False)  # nothing plays
    await cast(rx, alex, YT)
    await settle(rx)
    direct.focus(False)
    direct.focus(True)
    await asyncio.sleep(0.05)
    assert direct.controls == [] and coordinator.looks == 0


async def test_photos_wait_while_the_app_is_off_the_screen(rx, coordinator, tv):
    rx.now = {"player": {"id": "immich_viewer"}, "item_id": "i-1", "status": "playing"}
    photos = rx.registry.players["immich_viewer"]

    async def background(on: bool) -> None:
        photos.controls.append(("background", on, None))
        rx.now["background"] = on

    photos.background = background
    await tv.window(False, True)  # it was never in front: opening still
    await asyncio.sleep(0.05)
    assert turns(photos) == []
    await tv.window(True, True)
    coordinator.front = "panel"
    await tv.window(False, True)
    await until(lambda: coordinator.looks > 1)
    assert turns(photos) == []
    await tv.window(False, False)  # the home screen; no bridge is needed to know that
    await until(lambda: turns(photos) == [True])
    await tv.window(True, True)
    await until(lambda: turns(photos) == [True, False])
    rx.unsubscribe(tv.sub)  # the app was closed: nobody shows them
    await until(lambda: turns(photos) == [True, False, True])
    rx.now = None
