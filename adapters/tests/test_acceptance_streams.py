"""Acceptance 5 (streams and mirroring) at adapter level, plus the address-rule (SSRF) table."""

from __future__ import annotations

import asyncio

import pytest
from couchloom_media.mpv import DirectPlayer, MpvProcess
from couchloom_protocol.ports import Media, OpenRequest

from couchloom_adapters.players.local import BrowserAdapter, DirectAdapter
from couchloom_adapters.resolvers.web import WebResolver


@pytest.fixture
def web(fetcher, sites):
    return WebResolver(fetcher)


async def test_direct_mp4_and_vod_playlist(web, sites):
    mp4 = await web.resolve(sites.url("/alpine.mp4"), room=None)
    [c] = mp4.candidates
    assert c.media.type == "stream" and c.player_ids == ("direct", "browser") and not c.media.live
    hls = await web.resolve(sites.url("/show/master.m3u8"), room=None)
    [c] = hls.candidates
    assert c.media.type == "stream" and not c.media.live
    assert "/show/v1.m3u8" in sites.media.paths()  # the variant was read and its segment host checked
    live = await web.resolve(sites.url("/live/index.m3u8"), room=None)
    assert live.candidates[0].media.live


async def test_playable_website_uses_its_public_metadata(web, sites):
    page = await web.resolve(sites.url("/page"), room=None)
    [c] = page.candidates
    assert c.media.type == "stream" and c.media.title == "Harbour at dawn"
    assert c.media.ref == {"url": sites.url("/alpine.mp4")}
    assert c.media.artwork_url == "https://images.example/dawn.jpg"


async def test_plain_page_is_only_a_page_opener(web, sites):
    page = await web.resolve(sites.url("/plain"), room=None)
    [c] = page.candidates
    assert c.media.type == "webpage" and c.player_ids == ("browser",)
    assert "not verified" in c.notes[0]


@pytest.mark.parametrize(
    ("path", "code"),
    [
        ("/signin", "sign_in_required"),
        ("/films/the-crossing", "sign_in_required"),
        ("/private.mp4", "sign_in_required"),
        ("/expired.mp4?Expires=1700000000&Signature=abc", "expired"),
        ("/gone.mp4", "expired"),
        ("/fake.mp4", "unsupported_media"),
        ("/doc.pdf", "unsupported_media"),
        ("/drm/master.m3u8", "drm"),
        ("/evil/index.m3u8", "blocked_address"),
        ("/evil/master.m3u8", "blocked_address"),
        ("/to-local", "blocked_address"),
        ("/to-rebind", "blocked_address"),
        ("/missing", "invalid_url"),
    ],
)
async def test_honest_problems(web, sites, path, code):
    resolution = await web.resolve(sites.url(path), room=None)
    assert not resolution.candidates and resolution.problem.code == code, resolution
    if code in ("sign_in_required", "expired", "drm"):
        assert (
            "find_in_stremio" in resolution.problem.alternatives
            and "mirror" in resolution.problem.alternatives
        )


@pytest.mark.parametrize(
    ("url", "code"),
    [
        ("ftp://media.example/a.mp4", None),  # not claimed at all
        ("http://user:pw@media.example/alpine.mp4", "invalid_url"),
        ("http://127.0.0.1/alpine.mp4", "blocked_address"),
        ("http://localhost.:80/", "invalid_url"),
        ("http://[::1]/x", "blocked_address"),
        ("http://[::ffff:10.0.0.1]/x", "blocked_address"),
        ("http://169.254.169.254/latest/meta-data", "blocked_address"),
        ("http://2130706433/", "blocked_address"),
        ("http://0x7f.1/", "blocked_address"),
        ("http://100.64.0.1/", "blocked_address"),
        ("http://private.example/a.mp4", "blocked_address"),
        ("http://mixed.example/a.mp4", "blocked_address"),
        ("http://unknown.example/a.mp4", "invalid_url"),
    ],
)
async def test_address_rules(web, sites, url, code):
    if code is None:
        assert not web.claims(url)
        return
    resolution = await web.resolve(url, room=None)
    assert resolution.problem.code == code, resolution
    assert not sites.local.requests  # nothing ever reached the "private" server


async def test_current_show_survives_failed_requests(bridge, link, web, sites):
    """A failed resolve never touches the player that is on screen."""
    before = list(bridge.calls)
    for path in ("/signin", "/to-local", "/gone.mp4"):
        assert (await web.resolve(sites.url(path), room=None)).problem
    assert bridge.calls == before


async def test_direct_adapter_rechecks_and_refuses_without_mpv(fetcher, sites, tmp_path):
    process = MpvProcess(tmp_path / "run", binary=None)
    process.binary = None
    direct = DirectAdapter(DirectPlayer(process), fetcher, proxy_start=_noop, transfer_root=tmp_path / "t")
    info = await direct.info()
    assert not info.installed and "mpv" in info.note
    result = await direct.open(OpenRequest("cmd-d", Media("stream", {"url": sites.url("/alpine.mp4")})))
    assert result.problem.code == "player_missing"
    process.binary = "/bin/false"
    blocked = await direct.open(OpenRequest("cmd-b", Media("stream", {"url": "http://10.1.2.3/a.mp4"})))
    assert blocked.problem.code == "blocked_address"
    outside = await direct.open(
        OpenRequest("cmd-f", Media("file", {"transfer_id": "x"}), local_path=tmp_path / "x.mp4")
    )
    assert outside.problem.code == "expired"
    assert (await direct.control("pause", None, None)).problem.code == "not_ready"


async def _noop() -> None:
    return None


async def test_browser_is_a_page_opener(fetcher, sites):
    launched = []

    async def launcher(argv):
        launched.append(list(argv))
        return 0

    browser = BrowserAdapter(fetcher, launcher=launcher, which=lambda name: f"/usr/bin/{name}")
    info = await browser.info()
    assert info.installed and info.verified_playback is False
    url = sites.url("/plain")
    result = await browser.open(OpenRequest("cmd-web", Media("webpage", {"url": url})))
    assert result.ok and result.status == "ready"
    assert launched == [["/usr/bin/xdg-open", url]]
    assert (await browser.state()).status == "ready"
    assert (await browser.control("pause", None, None)).problem.code == "unsupported"
    refused = await browser.open(
        OpenRequest("cmd-lan", Media("webpage", {"url": "http://192.168.1.1/admin"}))
    )
    assert refused.problem.code == "blocked_address" and len(launched) == 1
    none = BrowserAdapter(fetcher, launcher=launcher, which=lambda name: None)
    assert not (await none.info()).installed


async def test_mirror_without_transport_is_honest(monkeypatch):
    from couchloom_media import mirror

    monkeypatch.setattr(mirror, "aiortc_available", lambda: False)
    receiver = mirror.WebRTCMirrorReceiver()
    sent = []

    async def send(message):
        sent.append(message)

    result = await receiver.start("m1", send)
    assert not result.ok and result.problem.code == "unsupported" and not sent


async def test_airplay_availability_is_honest(tmp_path):
    from couchloom_media.airplay import UxPlayConnection

    class Never:
        async def announced(self, name):
            return False

    conn = UxPlayConnection(tmp_path / "c", tmp_path / "s", advertisement=Never(), which=lambda _n: None)
    assert (await conn.status()).state == "off"  # off by default
    status = await conn.configure({"enabled": "true"})
    assert status.state == "unsupported" and "not installed" in status.detail
    await asyncio.sleep(0)


async def test_try_open_tool_refuses_unknown_players(capsys):
    from couchloom_adapters.tools.try_open import run

    assert await run("nope", "https://youtu.be/aLpInE1ight", None, 0) == 2
    assert "choose from" in capsys.readouterr().out
