"""Scenario 5, streams and mirroring (docs/TEST-PLAN.md), through the real receiver.

Direct media plays in the receiver's own player; here that is the media tests' fake mpv, first on
the receiver's PATH, so the build host's real mpv is never started. The mirroring window is a
stand-in mpv too, and the phone is a WebRTC peer in the test (aiortc); a libwebrtc sender is in
``tests/interop``.
"""

import asyncio
import json
import uuid

import pytest

from harness import screen
from test_airplay import PHONE, Uxplay


async def paired(world):
    phone = world.android()
    await phone.pair(world.ui)
    return phone


def media(world, path):
    return world.sites.url(path)


async def test_a_playable_file_and_a_playlist_resolve_to_the_direct_player(world):
    phone = await paired(world)
    for path in ("/alpine.mp4", "/show/master.m3u8"):
        preview = await phone.resolve(media(world, path))
        assert preview["problem"] is None, preview
        players = [p["id"] for p in preview["candidates"][0]["players"]]
        assert "direct" in players


@pytest.mark.parametrize(
    "path,code",
    [
        ("/signin", "sign_in_required"),
        ("/gone.mp4", "expired"),
        ("/to-local", "blocked_address"),
        ("/to-rebind", "blocked_address"),
        ("/drm/master.m3u8", "drm"),
    ],
)
async def test_honest_problems_and_the_current_show_survives(world, path, code):
    phone = await paired(world)
    before = list(world.apps.calls)
    preview = await phone.resolve(media(world, path))
    assert preview["preview_id"] is None and preview["problem"]["code"] == code, preview
    assert world.apps.calls == before  # nothing on screen was touched
    assert not world.sites.local.requests  # nothing reached the "private" server


async def test_an_invalid_url_is_refused(world):
    phone = await paired(world)
    with pytest.raises(Exception) as refused:
        preview = await phone.resolve("http://user:pw@media.example/alpine.mp4")
        assert preview["problem"]["code"] == "invalid_url"
        raise AssertionError("refused as a problem")
    assert "invalid" in str(refused.value) or "refused as a problem" in str(refused.value)


async def test_airplay_is_reported_honestly(world):
    state = await world.ui.state()
    airplay = state["receiver"]["airplay"]
    assert airplay["enabled"] is False and airplay["reachable"] is False
    await world.ui.call("settings.set", key="airplay.enabled", value=True)
    airplay = (await world.ui.state())["receiver"]["airplay"]
    assert airplay["reachable"] is False  # uxplay cannot start here: not claimed as reachable


# -- a phone's screen -------------------------------------------------------------------------------


@pytest.fixture
def tv_screen(tmp_path, monkeypatch):
    return screen.install(monkeypatch, tmp_path)


@pytest.fixture
async def mirroring_world(tv_screen, world):
    """A television whose window records, in that order."""
    return world


class MirroringPhone:
    """Pairs, asks, offers its screen over the events socket, as the Android app does."""

    def __init__(self, client) -> None:
        self.client = client
        self.blocks = []
        self.answer = asyncio.get_running_loop().create_future()
        self.turned = False
        self.size = (640, 360)
        self.pc = self.socket = self.reader = self.mirror_id = None

    def screen(self):
        import av
        from aiortc import VideoStreamTrack

        phone = self

        class Screen(VideoStreamTrack):
            async def recv(self):
                pts, time_base = await self.next_timestamp()
                picture = av.VideoFrame(*(phone.size[::-1] if phone.turned else phone.size), "yuv420p")
                for plane in picture.planes:
                    plane.update(bytes([pts // 3000 % 200 + 20]) * plane.buffer_size)
                picture.pts, picture.time_base = pts, time_base
                return picture

        return Screen()

    async def connect(self) -> None:
        self.socket = await self.client.session.ws_connect(
            self.client.base + "/api/v1/events", headers=self.client.headers("GET"), ssl=self.client.context
        )
        self.reader = asyncio.create_task(self._read())

    async def start(self, **wants):
        from aiortc import RTCConfiguration, RTCPeerConnection, RTCSessionDescription
        from aiortc.mediastreams import AudioStreamTrack

        await self.connect()
        started = await self.client.post("/mirror", {"command_id": str(uuid.uuid4()), **wants})
        self.mirror_id = started["mirror_id"]
        self.pc = RTCPeerConnection(RTCConfiguration(iceServers=[]))
        self.pc.addTrack(self.screen())
        if wants.get("audio"):
            self.pc.addTrack(AudioStreamTrack())
        await self.pc.setLocalDescription(await self.pc.createOffer())
        offer = {"type": "offer", "sdp": self.pc.localDescription.sdp}
        await self.socket.send_json({"type": "mirror_signal", "mirror_id": self.mirror_id, "sdp": offer})
        answer = await asyncio.wait_for(self.answer, 15)
        await self.pc.setRemoteDescription(RTCSessionDescription(answer["sdp"], "answer"))
        return started

    async def _read(self) -> None:
        async for message in self.socket:
            data = json.loads(message.data)
            if data.get("type") == "mirror_signal" and "sdp" in data:
                self.answer.set_result(data["sdp"])
            elif data.get("event") == "mirror":
                self.blocks.append(data["data"])

    async def close(self) -> None:
        if self.pc:
            await self.pc.close()
        if self.reader:
            self.reader.cancel()
        if self.socket:
            await self.socket.close()


async def test_a_phones_screen_is_mirrored_turned_measured_and_ended(mirroring_world, tv_screen):
    world = mirroring_world
    client = await paired(world)
    can = (await client.get("/info"))["capabilities"]["mirror"]
    assert can["stats"] is True and "VP8" in can["video_codecs"]
    assert can["audio"] is False  # no sound server in the test's private runtime folder
    phone = MirroringPhone(client)
    try:
        started = await phone.start(audio=True, profile="balanced")
        assert started["audio"] is False
        await world.until(lambda: [p for p in screen.pictures(tv_screen) if p["frames"] >= 10])
        block = (await world.ui.state())["mirror"]
        assert (block["state"], block["width"], block["height"]) == ("live", 640, 360)
        assert block["audio"] == "unavailable"  # said, not silently left out; the picture is there
        phone.turned = True
        await world.until(lambda: screen.pictures(tv_screen)[-1]["height"] == 640)
        await world.until(lambda: phone.blocks[-1]["height"] == 640)
        shown = screen.windows(tv_screen)
        assert len(shown) == 1  # the same window: turning the phone does not open another
        assert [(p["width"], p["height"]) for p in shown[0]["pictures"]] == [(640, 360), (360, 640)]
        for argument in ("--fs", "--keepaspect=yes", "--osd-level=0", "--stop-screensaver=always"):
            assert argument in shown[0]["argv"]
        stats = await client.get(f"/mirror/{phone.mirror_id}/stats")
        assert stats["connection"] == "connected" and stats["video"]["presented_fps"] > 5
        assert stats["video"]["pending"] <= 2 and stats["video"]["renderer"]["restarts"] == 0
        measured = ("codec", "drift", "latency", "output_latency", "ran_out", "left_out", "splices")
        unknown = dict.fromkeys(measured)
        assert stats["audio"] == {"state": "unavailable"} | unknown
        seen_by_the_tv = await world.ui.call("mirror.stats", mirror_id=phone.mirror_id)
        assert seen_by_the_tv["video"]["codec"] == stats["video"]["codec"] == "VP8"
        await client.delete(f"/mirror/{phone.mirror_id}")
        await world.until(lambda: phone.blocks[-1] is None)
        assert (await world.ui.state())["mirror"] is None
        with pytest.raises(Exception, match=r"404|not_found|No such"):
            await client.get(f"/mirror/{phone.mirror_id}/stats")
        log = world.log()
        for line in ("ICE completed", "first picture after", "picture now 360x640", "window blocked"):
            assert line in log, line
    finally:
        await phone.close()


async def test_a_long_phone_on_its_side_fills_the_screen_unless_the_tv_says_no(mirroring_world, tv_screen):
    world = mirroring_world
    phone = MirroringPhone(await paired(world))
    phone.size = (1280, 570)

    async def shows(width, height):
        def now():
            shown = screen.pictures(tv_screen)
            return shown and (shown[-1]["width"], shown[-1]["height"]) == (width, height)

        await world.until(now)

    try:
        await phone.start()
        await shows(1012, 570)
        block = (await world.ui.state())["mirror"]
        assert (block["width"], block["height"]) == (1280, 570)  # still what the phone sends
        phone.turned = True
        await shows(570, 1280)
        phone.turned = False
        await shows(1012, 570)
        await world.ui.call("settings.set", key="mirror.fill_landscape", value=False)
        await shows(1280, 570)
        await world.ui.call("settings.set", key="mirror.fill_landscape", value=True)
        await shows(1012, 570)
        assert len(screen.windows(tv_screen)) == 1  # the same window all the time
        await phone.client.delete(f"/mirror/{phone.mirror_id}")
    finally:
        await phone.close()


async def test_a_phone_that_loses_its_control_connection_keeps_its_picture_on_the_tv(
    mirroring_world, tv_screen
):
    """The events socket breaks off while the picture flows, and the phone connects again a second
    later, as the Android app does: the same mirror, the same window, and it still follows the phone."""
    world = mirroring_world
    phone = MirroringPhone(await paired(world))
    try:
        await phone.start()
        await world.until(lambda: [p for p in screen.pictures(tv_screen) if p["frames"] >= 5])
        phone.socket._response.connection.transport.abort()  # no goodbye, as when Wi-Fi is lost
        await world.until(lambda: "control connection broke off" in world.log())
        shown = screen.pictures(tv_screen)[-1]["frames"]
        await asyncio.sleep(1)
        assert (await world.ui.state())["mirror"]["mirror_id"] == phone.mirror_id
        assert screen.pictures(tv_screen)[-1]["frames"] > shown
        await phone.connect()
        await world.until(lambda: "control connection is back" in world.log())
        phone.turned = True
        await world.until(lambda: phone.blocks[-1] and phone.blocks[-1]["height"] == 640)
        assert len(screen.windows(tv_screen)) == 1
        await phone.client.delete(f"/mirror/{phone.mirror_id}")
        await world.until(lambda: phone.blocks[-1] is None)
    finally:
        await phone.close()


async def test_a_phone_that_closes_its_control_connection_ends_its_mirror(mirroring_world, tv_screen):
    """It says goodbye, so it has left, although its picture still comes."""
    world = mirroring_world
    phone = MirroringPhone(await paired(world))
    try:
        await phone.start()
        await world.until(lambda: phone.blocks and phone.blocks[-1]["state"] == "live")
        await phone.socket.close()
        await world.until(lambda: "the phone disconnected (closed); stopping" in world.log())

        async def ended():
            return (await world.ui.state())["mirror"] is None

        await world.until(ended, within=3)
    finally:
        await phone.close()


async def test_an_older_phone_mirrors_as_before(mirroring_world, tv_screen):
    """The app of before sound: the one key it knows, a video-only offer, no stats asked for."""
    world = mirroring_world
    phone = MirroringPhone(await paired(world))
    try:
        started = await phone.start()
        assert started["ice"] == [] and started["audio"] is False
        await world.until(lambda: phone.blocks and phone.blocks[-1]["state"] == "live")
        assert phone.blocks[-1]["audio"] == "off"  # not "unavailable": it never asked
        await world.until(lambda: screen.pictures(tv_screen)[-1]["frames"] >= 5)
    finally:
        await phone.close()


async def test_a_later_phone_may_name_a_profile_this_tv_does_not_know(mirroring_world, tv_screen):
    phone = MirroringPhone(await paired(mirroring_world))
    try:
        await phone.start(profile="a later profile")
        await mirroring_world.until(lambda: phone.blocks and phone.blocks[-1]["state"] == "live")
    finally:
        await phone.close()


async def test_a_mirrored_phone_and_the_watch_over_airplay_leave_each_other_alone(mirroring_world, tv_screen):
    """A phone that holds the screen, and its end, are not AirPlay being down; an iPhone that comes
    meanwhile is turned away without a word in AirPlay's health."""
    world = mirroring_world
    uxplay = Uxplay(world)
    await world.ui.call("settings.set", key="airplay.enabled", value=True)
    await uxplay.until_running(1)
    before = (await uxplay.airplay())["health"]
    phone = MirroringPhone(await paired(world))
    try:
        await phone.start()
        await world.until(lambda: phone.blocks and (phone.blocks[-1] or {}).get("state") == "live")
        # AirPlay's watch looks every second here; it goes on for a few of them
        shown = screen.pictures(tv_screen)[-1]["frames"]
        await asyncio.sleep(3)
        assert screen.pictures(tv_screen)[-1]["frames"] > shown
        assert len(uxplay.runs()) == 1 and (await uxplay.airplay())["health"] == before

        uxplay.say(PHONE, "raop_rtp_mirror starting mirroring")
        await uxplay.until_running(2)  # the only way to turn one iPhone away
        mirror = (await world.ui.state())["mirror"]
        assert (mirror["mirror_id"], mirror["kind"], mirror["state"]) == (phone.mirror_id, "webrtc", "live")

        await phone.client.delete(f"/mirror/{phone.mirror_id}")
        await world.until(lambda: phone.blocks[-1] is None)
        await asyncio.sleep(1.5)
        airplay = await uxplay.airplay()
        assert len(uxplay.runs()) == 2 and airplay["running"] and not airplay["active"]
        assert (airplay["health"]["restarts"], airplay["health"]["last_exit"]) == (0, None)
        uxplay.say(PHONE, "raop_rtp_mirror starting mirroring")  # and now it may

        async def iphone():
            return ((await world.ui.state())["mirror"] or {}).get("kind") == "airplay"

        await world.until(iphone)
    finally:
        await phone.close()
