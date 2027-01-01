"""The TV's own players with in-memory photos, player and fetcher: Immich viewer, mpv, browser."""

from __future__ import annotations

import pytest
from adapters_stubs import StubFetcher, StubPhotos, until
from couchloom_media.immich import ImmichError
from couchloom_media.mpv import MpvError
from couchloom_protocol.ports import ControlResult, Media, OpenRequest, OwnSound, PlaybackState, Problem

from couchloom_adapters.players.local import BrowserAdapter, DirectAdapter, ImmichViewerAdapter, _key

ALBUM = "4a3c1f0e-1111-4000-8000-000000000001"
PHOTOS = [f"4a3c1f0e-2222-4000-8000-00000000000{n}" for n in range(1, 6)]


def photos(**kw) -> StubPhotos:
    source = StubPhotos(ALBUM, "Italian summer", PHOTOS, **kw)
    source.videos[PHOTOS[2]] = 24.0
    return source


def assets(command_id, ids, **ref):
    return OpenRequest(command_id, Media("immich_assets", {"asset_ids": ids, **ref}))


def album(command_id, **ref):
    return OpenRequest(command_id, Media("immich_album", {"album_id": ALBUM, **ref}))


async def test_viewer_info_follows_the_immich_connection():
    assert not (await ImmichViewerAdapter(photos(http=False)).info()).installed
    source = photos()
    assert (await ImmichViewerAdapter(source).info()).reachable
    source.status_result = ControlResult(False, Problem("sign_in_required", "Immich refused the key"))
    info = await ImmichViewerAdapter(source).info()
    assert info.installed and not info.reachable and info.note == "Immich refused the key"
    source.status_result = ControlResult(False)
    assert (await ImmichViewerAdapter(source).info()).note is None


@pytest.mark.parametrize(
    ("request_", "code"),
    [
        (assets("c1", PHOTOS[:1], start_index="2"), "unsupported"),
        (assets("c2", []), "no_match"),
        (assets("c3", "not a list"), "no_match"),
        (assets("c4", [PHOTOS[0], "4a3c1f0e-9999-4000-8000-000000000000"]), "no_match"),
        (assets("c5", PHOTOS[:2], start_index=5), "unsupported"),
        (album("c6", asset_ids=[PHOTOS[0], "4a3c1f0e-9999-4000-8000-000000000000"]), "no_match"),
        (album("c7", asset_ids="all"), "no_match"),
        (album("c8", asset_ids=PHOTOS[:2], live=True), "unsupported"),
        (OpenRequest("c9", Media("webpage", {"url": "https://cast.home.example"})), "unsupported"),
    ],
)
async def test_viewer_refuses_selections_it_cannot_show_exactly(request_, code):
    viewer = ImmichViewerAdapter(photos())
    result = await viewer.open(request_)
    assert not result.ok and result.problem.code == code and viewer.session is None


async def test_viewer_reports_immich_errors():
    source = photos()
    source.error = ImmichError("provider_unavailable", "Immich cannot be reached")
    result = await ImmichViewerAdapter(source).open(assets("c1", PHOTOS[:1]))
    assert result.problem.code == "provider_unavailable" and "cannot be reached" in result.problem.message
    source.error = ImmichError("no_match", "Not an Immich album")
    assert (await ImmichViewerAdapter(source).open(album("c2"))).problem.code == "no_match"


async def test_a_partial_album_keeps_album_order_and_shows_its_count():
    viewer = ImmichViewerAdapter(photos(), tick=60)
    seen = []
    viewer.on_session.append(seen.append)
    result = await viewer.open(album("c1", asset_ids=[PHOTOS[3], PHOTOS[1]], start_index=1))
    assert result.ok and result.item_key == "immich:c1"
    assert [i.asset_id for i in viewer.session.items] == [PHOTOS[1], PHOTOS[3]]
    state = await viewer.state()
    assert state.title == "Italian summer" and state.subtitle == "2 of 2" and state.duration is None
    assert seen == [viewer.session]
    await viewer.close()


async def test_viewer_controls_and_options():
    viewer = ImmichViewerAdapter(photos(), tick=60)
    assert (await viewer.control("next", None, None)).problem.code == "not_ready"
    assert viewer.set_options(duration=5).problem.code == "not_ready"
    await viewer.open(assets("c1", PHOTOS[:3]))
    assert (await viewer.control("next", None, "immich:other")).problem.code == "wrong_item"
    assert (await viewer.control("goto", 2, viewer.key)).ok
    state = await viewer.state()
    assert state.duration == 24.0 and state.subtitle == "3 of 3"  # a video shows its own length
    assert (await viewer.control("goto", "x", None)).problem.code == "unsupported"
    assert (await viewer.control("goto", None, None)).problem.code == "unsupported"
    assert (await viewer.control("seek", 3, None)).problem.code == "unsupported"
    assert viewer.set_options(duration=1).problem.code == "unsupported"
    assert (await viewer.focus()).ok
    assert (await viewer.control("stop", None, None)).ok and await viewer.state() is None


async def test_a_live_album_reads_new_photos_and_survives_a_failed_read():
    source = photos()
    viewer = ImmichViewerAdapter(source, tick=0.005, live_every=0.01)
    await viewer.open(album("c-live", live=True))
    session = viewer.session
    reads = source.album_reads
    source.album_error = ImmichError("provider_unavailable", "Immich cannot be reached")
    await until(lambda: source.album_reads >= reads + 2)
    assert viewer.session is session and len(session.items) == 5  # unchanged, still running
    source.album_error = None
    source.order.append("4a3c1f0e-2222-4000-8000-000000000009")
    source.known.add("4a3c1f0e-2222-4000-8000-000000000009")
    await until(lambda: len(session.items) == 6)
    await viewer.control("stop", None, None)
    await until(lambda: not viewer._tasks)  # the clock stops with its session


class Process:
    def __init__(self, binary="/usr/bin/mpv"):
        self.binary = binary
        self.stopped = False

    async def stop(self):
        self.stopped = True


class Player:
    """``DirectPlayer``: records loads and controls, with a scripted state."""

    def __init__(self, binary="/usr/bin/mpv"):
        self.process = Process(binary)
        self.listeners = []
        self.loads = []
        self.controls = []
        self.current: PlaybackState | None = None
        self.error: Exception | None = None

    async def load(self, location, **kw):
        if self.error:
            raise self.error
        self.loads.append((location, kw))
        self.current = PlaybackState("opening", kw["item_key"], capabilities=("pause", "seek"))

    def state(self):
        return self.current

    async def control(self, action, value):
        if self.error:
            raise self.error
        self.controls.append((action, value))


def direct(tmp_path, player=None, fetcher=None):
    root = tmp_path / "transfers"
    root.mkdir(exist_ok=True)
    proxies = []

    async def proxy_start():
        proxies.append(1)

    adapter = DirectAdapter(
        player or Player(), fetcher or StubFetcher(), proxy_start=proxy_start, transfer_root=root
    )
    return adapter, root, proxies


async def test_direct_plays_a_checked_stream_through_the_proxy(tmp_path):
    adapter, _root, proxies = direct(tmp_path)
    seen = []
    adapter.subscribe(lambda _pid, state: seen.append(state))
    url = "https://media.home.example/alpine.mp4"
    media = Media("stream", {"url": url}, title="Alpine Light", live=False)
    result = await adapter.open(OpenRequest("c1", media, start_time=734.0))
    assert result.ok and result.status == "opening" and result.item_key == _key(f"c1:{url}")
    [(location, kw)] = adapter.player.loads
    assert location == url and kw["start"] == 734.0 and kw["network"] is True and proxies == [1]
    assert (await adapter.info()).installed and (await adapter.focus()).ok
    state = await adapter.state()
    assert state.item_key == result.item_key
    adapter.player.listeners[0](state)
    assert seen == [state]


@pytest.mark.parametrize(
    ("name", "image"),
    [("a.jpg", True), ("a.png", True), ("a.gif", True), ("a.webp", True), ("a.heic", True), ("a.avif", True),
     ("a.mp4", False), ("a.mp3", False), ("a.bin", False)],
)  # fmt: skip
async def test_direct_shows_a_photo_as_a_picture(tmp_path, name, image):
    adapter, root, _proxies = direct(tmp_path)
    (root / name).write_bytes(b"\x00")
    file = Media("file", {"transfer_id": "t1"})
    assert (await adapter.open(OpenRequest("c1", file, local_path=root / name))).ok
    assert adapter.player.loads[0][1]["image"] is image


async def test_direct_plays_a_managed_transfer_only(tmp_path):
    adapter, root, proxies = direct(tmp_path)
    copy = root / "into-the-blue.mp4"
    copy.write_bytes(b"\x00")
    file = Media("file", {"transfer_id": "t1"})
    result = await adapter.open(OpenRequest("c1", file, local_path=copy))
    assert (
        result.ok
        and adapter.player.loads[0][0] == str(copy)
        and adapter.player.loads[0][1]["network"] is False
    )
    assert proxies == []
    outside = tmp_path / "elsewhere.mp4"
    outside.write_bytes(b"\x00")
    assert (await adapter.open(OpenRequest("c2", file, local_path=outside))).problem.code == "expired"
    assert (await adapter.open(OpenRequest("c3", file))).problem.code == "expired"
    assert (
        await adapter.open(OpenRequest("c4", file, local_path=root / "gone.mp4"))
    ).problem.code == "expired"


async def test_direct_refuses_what_it_cannot_play(tmp_path):
    blocked = Problem("blocked_address", "That address is on a private network")
    fetcher = StubFetcher(blocked={"http://192.168.1.20/a.mp4": blocked})
    adapter, _root, proxies = direct(tmp_path, fetcher=fetcher)
    assert (await adapter.open(OpenRequest("c1", Media("stream", {})))).problem.code == "invalid_url"
    refused = await adapter.open(OpenRequest("c2", Media("stream", {"url": "http://192.168.1.20/a.mp4"})))
    assert refused.problem == blocked and proxies == []
    other = await adapter.open(OpenRequest("c3", Media("webpage", {"url": "https://cast.home.example"})))
    assert other.problem.code == "unsupported"
    adapter.player.error = MpvError("mpv did not start")
    failed = await adapter.open(OpenRequest("c4", Media("stream", {"url": "https://media.home.example/a"})))
    assert failed.problem.code == "player_unreachable" and "MpvError" in failed.problem.message
    adapter.player.process.binary = None
    assert not (await adapter.info()).installed
    assert (
        await adapter.open(OpenRequest("c5", Media("stream", {"url": "https://x.example"})))
    ).problem.code == ("player_missing")


async def test_direct_controls_follow_the_players_state(tmp_path):
    adapter, _root, _proxies = direct(tmp_path)
    assert (await adapter.control("pause", None, None)).problem.code == "not_ready"
    await adapter.open(OpenRequest("c1", Media("stream", {"url": "https://media.home.example/a"})))
    key = adapter.player.current.item_key
    assert (await adapter.control("pause", None, "direct:other")).problem.code == "wrong_item"
    assert (await adapter.control("next", None, key)).problem.code == "unsupported"
    assert (await adapter.control("seek", 30.0, key)).ok and (await adapter.control("mute", None, None)).ok
    assert adapter.player.controls == [("seek", 30.0), ("mute", None)]
    adapter.player.error = MpvError("mpv went away")
    assert (await adapter.control("pause", None, None)).problem.code == "player_unreachable"
    adapter.player.current = PlaybackState("ended", key)
    assert (await adapter.control("pause", None, None)).problem.code == "not_ready"
    await adapter.close()
    assert adapter.player.process.stopped


async def test_direct_stops_what_it_is_still_opening(tmp_path):
    adapter, _root, _proxies = direct(tmp_path)
    await adapter.open(OpenRequest("c1", Media("stream", {"url": "https://media.home.example/a"})))
    state = adapter.player.current
    assert state.status == "opening" and "stop" not in state.capabilities
    assert (await adapter.control("stop", None, state.item_key)).ok
    assert adapter.player.controls == [("stop", None)]


async def test_browser_finds_an_opener_and_reports_failures():
    fetcher = StubFetcher()
    launched = []

    async def launcher(argv):
        launched.append(list(argv))
        return 3

    only_gio = BrowserAdapter(
        fetcher, launcher=launcher, which=lambda name: "/usr/bin/gio" if name == "gio" else None
    )
    assert only_gio._opener() == ["/usr/bin/gio", "open"]
    url = "https://cast.home.example/recipes"
    failed = await only_gio.open(OpenRequest("c1", Media("webpage", {"url": url})))
    assert failed.problem.code == "player_unreachable" and launched == [["/usr/bin/gio", "open", url]]
    assert await only_gio.state() is None
    none = BrowserAdapter(fetcher, launcher=launcher, which=lambda name: None)
    missing = await none.open(OpenRequest("c2", Media("webpage", {"url": url})))
    assert missing.problem.code == "player_missing" and "No web browser" in (await none.info()).note
    wrong = await none.open(OpenRequest("c3", Media("file", {"url": url})))
    assert wrong.problem.code == "unsupported"
    assert (await none.open(OpenRequest("c4", Media("webpage", {})))).problem.code == "unsupported"
    assert (await none.focus()).ok and len(launched) == 1


async def test_inside_the_flatpak_the_browser_opens_through_the_portal(monkeypatch, tmp_path):
    """Only xdg-open (the runtime's one asks the OpenURI portal); gio or kde-open in the sandbox
    would never reach the TV's browser, so they are not candidates there."""
    from couchloom_protocol import sandbox

    info = tmp_path / ".flatpak-info"
    info.write_text("[Application]\nname=io.github.plasmabigscreensuite.CouchloomCast\n")
    monkeypatch.setattr(sandbox, "FLATPAK_INFO", info)
    monkeypatch.setenv("FLATPAK_ID", "io.github.plasmabigscreensuite.CouchloomCast")
    launched = []

    async def launcher(argv):
        launched.append(list(argv))
        return 0

    everything = BrowserAdapter(StubFetcher(), launcher=launcher, which=lambda name: f"/usr/bin/{name}")
    assert everything._opener() == ["/usr/bin/xdg-open"]
    url = "https://cast.home.example/recipes"
    opened = await everything.open(OpenRequest("c1", Media("webpage", {"url": url})))
    assert opened.ok and launched == [["/usr/bin/xdg-open", url]]
    no_xdg = BrowserAdapter(
        StubFetcher(), launcher=launcher, which=lambda name: None if name == "xdg-open" else "/x"
    )
    assert no_xdg._opener() is None


def test_only_the_receivers_own_player_needs_the_sound_freed_for_it():
    """The browser takes the screen from the app before it, which gives up its sound with it."""
    assert DirectAdapter.makes_sound is True
    assert not isinstance(BrowserAdapter(StubFetcher()), OwnSound)


async def test_direct_passes_on_the_window_and_the_background(tmp_path):
    adapter, _root, _proxies = direct(tmp_path)
    asked, seen = [], []

    async def background(on):
        asked.append(on)
        if adapter.player.error:
            raise adapter.player.error

    adapter.player.background, adapter.player.focus_listeners = background, []
    adapter.on_focus(seen.append)
    adapter.player.focus_listeners[0](False)
    await adapter.background(True)
    adapter.player.error = MpvError("mpv is not running")
    await adapter.background(False)  # its state tells it
    assert asked == [True, False] and seen == [False]
