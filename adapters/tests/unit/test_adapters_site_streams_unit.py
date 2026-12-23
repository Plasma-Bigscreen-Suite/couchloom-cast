"""Twitch and Vimeo streams through yt-dlp, with recorded answers and an injected runner.

``tests/ytdlp/`` holds the shapes of ``yt-dlp --dump-single-json`` answers and of its errors,
trimmed to the fields read here, with sample data only; ``{base}`` stands for the media host. No
process is started and nothing is fetched: the runner and the media checks are stand-ins.
"""

from __future__ import annotations

import asyncio
import json
import logging
from dataclasses import dataclass
from pathlib import Path

import pytest
from adapters_stubs import StubFetcher, page
from couchloom_protocol.ports import Candidate, Media, OpenRequest, Problem, Resolution

from couchloom_adapters.players.local import DirectAdapter
from couchloom_adapters.resolvers import site_streams as ss
from couchloom_adapters.resolvers import video_sites
from couchloom_adapters.resolvers.video_sites import VideoSiteResolver
from couchloom_adapters.resolvers.web import WebResolver

SAMPLES = Path(__file__).resolve().parents[1] / "ytdlp"
BASE = "https://media.example"


def answer(name: str, base: str = BASE) -> bytes:
    return (SAMPLES / name).read_text().replace("{base}", base).encode()


def error(name: str) -> ss.Run:
    return ss.Run(1, b"null\n", (SAMPLES / name).read_bytes())


def link(url: str):
    return video_sites.parse(url)


@dataclass
class Call:
    argv: list[str]
    stdin: bytes
    env: dict
    timeout: float
    limit: int


class Runner:
    """Answers each run with the next scripted ``Run`` (or raises it) and records the call."""

    def __init__(self, *runs):
        self.runs = list(runs)
        self.calls: list[Call] = []

    async def __call__(self, argv, stdin, env, timeout, limit):
        self.calls.append(Call(list(argv), stdin, dict(env), timeout, limit))
        run = self.runs.pop(0)
        if isinstance(run, BaseException):
            raise run
        return run


def checked(live: bool = False):
    """``media_at``: every address passes, ``live`` as the sniffed playlist says; records them."""
    seen: list[str] = []

    async def media_at(url: str) -> Resolution:
        seen.append(url)
        return Resolution(candidates=(Candidate(Media("stream", {"url": url}, live=live)),))

    media_at.seen = seen  # type: ignore[attr-defined]
    return media_at


def refusing(problem: Problem):
    async def media_at(url: str) -> Resolution:
        return Resolution(problem=problem)

    return media_at


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


async def proxy() -> str:
    return "http://cast:s3cret-proxy@127.0.0.1:41000"


def streams(tmp_path, runner, media_at=None, **kw) -> ss.SiteStreams:
    return ss.SiteStreams(
        media_at or checked(),
        cache_dir=tmp_path / "cache" / "yt-dlp",
        proxy=proxy,
        command=["yt-dlp-stub"],
        runner=runner,
        **kw,
    )


# -- what yt-dlp is given ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    ("shared", "given"),
    [
        ("https://m.twitch.tv/AlpineLight?referrer=raid", "https://www.twitch.tv/alpinelight"),
        ("https://www.twitch.tv/videos/1234567890?t=1h2m", "https://www.twitch.tv/videos/1234567890"),
        (
            "https://www.twitch.tv/alpinelight/clip/AlpineClip-AbCd?x=1",
            "https://clips.twitch.tv/AlpineClip-AbCd",
        ),
        (
            "https://vimeo.com/76979871/0a1b2c3d4e?share=copy",
            "https://player.vimeo.com/video/76979871?h=0a1b2c3d4e",
        ),
        ("https://vimeo.com/channels/staffpicks/76979871", "https://player.vimeo.com/video/76979871"),
    ],
)
def test_yt_dlp_gets_an_address_rebuilt_from_the_id_never_the_shared_text(shared, given):
    assert ss.source_url(link(shared)) == given


@pytest.mark.parametrize(
    "made",
    [
        video_sites.SiteLink("twitch", "channel", "élan_tv", "https://www.twitch.tv/élan_tv"),
        video_sites.SiteLink("twitch", "video", "١٢٣", "https://www.twitch.tv/videos/١٢٣"),
        video_sites.SiteLink("twitch", "clip", "a/b@c", "https://clips.twitch.tv/x"),
        video_sites.SiteLink("twitch", "collection", "x", "https://www.twitch.tv/x"),
        video_sites.SiteLink("vimeo", "video", "76979871", "https://player.vimeo.com/video/1", "../x"),
        video_sites.SiteLink("vimeo", "video", "7697a", "https://player.vimeo.com/video/1"),
        video_sites.SiteLink("youtube", "video", "ALPINELIGHT", "https://www.youtube.com/watch?v=x"),
    ],
)
def test_anything_but_a_plain_id_never_reaches_yt_dlp(made):
    assert ss.source_url(made) is None


def test_the_command_line_restricts_yt_dlp(tmp_path):
    argv = ss.arguments(["python", "-m", "yt_dlp"], "https://www.twitch.tv/videos/1", tmp_path)
    assert argv[:3] == ["python", "-m", "yt_dlp"] and argv[-2:] == ["--", "https://www.twitch.tv/videos/1"]
    pairs = {argv[i]: argv[i + 1] for i in range(3, len(argv) - 1) if argv[i].startswith("--")}
    assert pairs["--use-extractors"] == "twitch:stream,twitch:vod,twitch:clips,vimeo"
    assert pairs["--config-locations"] == "-" and pairs["--xff"] == "never"
    assert pairs["--cache-dir"] == str(tmp_path)
    for flag in (
        "--ignore-config",
        "--no-plugin-dirs",
        "--no-js-runtimes",
        "--no-remote-components",
        "--no-cookies",
        "--no-cookies-from-browser",
        "--no-playlist",
        "--dump-single-json",
    ):
        assert flag in argv
    assert not any("proxy" in a or "cookies-from-browser=" in a or a == "--netrc" for a in argv)


def test_the_environment_is_minimal_and_private(tmp_path):
    base = {
        "PATH": "/usr/bin",
        "HOME": "/home/someone",
        "https_proxy": "http://elsewhere.example",
        "XDG_CONFIG_HOME": "/home/someone/.config",
        "COVERAGE_PROCESS_START": "x",
        "DBUS_SESSION_BUS_ADDRESS": "unix:path=/run/user/1000/bus",
    }
    env = ss.environment(tmp_path, base)
    assert env["PATH"] == "/usr/bin" and env["HOME"] == str(tmp_path)
    assert env["XDG_CONFIG_HOME"] == str(tmp_path / "config") and env["XDG_CACHE_HOME"] == str(tmp_path)
    assert "https_proxy" not in env and "DBUS_SESSION_BUS_ADDRESS" not in env
    assert env["COVERAGE_PROCESS_START"] == "x"
    assert ss.environment(tmp_path)["HOME"] == str(tmp_path)


# -- reading the answers ----------------------------------------------------------------------------
def test_a_twitch_vod_is_its_hls_master_with_its_facts():
    found = ss.read(ss.Run(0, answer("twitch-vod.json")), "twitch")
    assert found == ss.Stream(
        url=f"{BASE}/show/master.m3u8",
        kind="hls",
        title="Alpine Light, the full ascent",
        uploader="AlpineLight",
        thumbnail="https://media.example/art/alpine-light.jpg",
        duration=2707.0,
        live=False,
    )


def test_a_live_channel_is_hls_live_without_a_duration():
    found = ss.read(ss.Run(0, answer("twitch-live.json")), "twitch")
    assert found.kind == "hls" and found.live and found.duration is None
    assert found.url == f"{BASE}/live/index.m3u8"
    assert found.title == "Alpine Light live from the summit"  # the streamer's title


@pytest.mark.parametrize(
    ("info", "live", "title"),
    [
        ({"title": "AlpineLight (live) 2026-12-23 09:41", "description": " "}, True, "AlpineLight"),
        ({"title": "Summit webcam 2026-12-23 09:41", "description": "Long text"}, True, "Summit webcam"),
        ({"title": "Recorded 2026-12-23 09:41"}, False, "Recorded 2026-12-23 09:41"),
        ({}, True, None),
    ],
)
def test_the_title_has_no_time_stamp_added_by_yt_dlp(info, live, title):
    assert ss._title(info, live) == title


def test_a_clip_is_the_best_single_mp4_up_to_1080_lines():
    found = ss.read(ss.Run(0, answer("twitch-clip.json")), "twitch")
    assert (found.url, found.kind, found.duration) == (f"{BASE}/alpine.mp4", "mp4", 28.5)


def test_a_vimeo_video_prefers_hls_over_dash_and_single_files():
    found = ss.read(ss.Run(0, answer("vimeo-video.json")), "vimeo")
    assert (found.url, found.kind, found.uploader) == (
        f"{BASE}/show/master.m3u8",
        "hls",
        "Nature documentary",
    )


def test_format_choice_skips_protected_unknown_and_unplayable_formats():
    info = {
        "formats": [
            "not a format",
            {"protocol": "m3u8_native", "manifest_url": "https://a.example/drm.m3u8", "has_drm": True},
            {"protocol": "m3u8_native", "manifest_url": "rtmp://a.example/x"},
            {"url": "https://a.example/v.webm", "ext": "webm", "height": 720},
            {"url": "https://a.example/silent.mp4", "ext": "mp4", "height": 720, "acodec": "none"},
            {"url": "https://a.example/dash.mp4", "ext": "mp4", "protocol": "http_dash_segments"},
            {"url": "https://a.example/low.mp4", "ext": "mp4", "height": 360, "tbr": 600},
            {"url": "https://a.example/low-hq.mp4", "ext": "mp4", "height": 360, "tbr": 900},
            {"url": "https://a.example/odd.mp4", "ext": "mp4", "height": True},
            {"url": "https://a.example/4k.mp4", "ext": "mp4", "height": 2160},
        ]
    }
    assert ss.choose(info) == ("https://a.example/low-hq.mp4", "mp4")
    assert ss.choose({"formats": info["formats"][:6]}) is None
    assert ss.choose({}) is None


def test_odd_answers_are_read_safely():
    weird = {
        "_type": "video",
        "title": "  ",
        "channel": "Alpine Light",
        "thumbnail": "http://media.example/plain.jpg",
        "duration": True,
        "live_status": "is_live",
        "formats": [{"url": "https://media.example/a.mp4", "ext": "mp4"}],
    }
    found = ss.read(ss.Run(0, json.dumps(weird).encode()), "vimeo")
    assert found.title is None and found.uploader == "Alpine Light" and found.thumbnail is None
    assert found.duration is None and found.live
    assert ss.read(ss.Run(0, json.dumps({**weird, "duration": 1e9}).encode()), "vimeo").duration is None


@pytest.mark.parametrize(
    ("run", "site", "reason", "code", "message"),
    [
        (error("twitch-offline.txt"), "twitch", "offline", "no_match", "This Twitch channel is offline"),
        (
            error("twitch-subscribers.txt"),
            "twitch",
            "subscribers",
            "sign_in_required",
            "Twitch keeps this video for subscribers",
        ),
        (
            error("vimeo-sign-in.txt"),
            "vimeo",
            "sign_in",
            "sign_in_required",
            "Vimeo needs sign-in for this video",
        ),
        (
            error("vimeo-embed-only.txt"),
            "vimeo",
            "embed_only",
            "sign_in_required",
            "Vimeo plays this video only on the page that embeds it",
        ),
        (
            error("site-changed.txt"),
            "twitch",
            "broken",
            "provider_unavailable",
            "Twitch could not be read; the site may have changed, and an update of Couchloom Cast may fix it",
        ),
        (ss.Run(None), "vimeo", "timeout", "provider_unavailable", "Vimeo took too long to answer"),
        (
            ss.Run(None, too_large=True),
            "twitch",
            "too_large",
            "provider_unavailable",
            "Twitch answered with far too much data",
        ),
        (ss.Run(0, b"{not json"), "twitch", "broken", "provider_unavailable", None),
        (ss.Run(0, b"[]"), "twitch", "broken", "provider_unavailable", None),
        (
            ss.Run(0, b'{"_type": "playlist", "entries": []}'),
            "twitch",
            "unsupported",
            "unsupported_media",
            "This Twitch link is not a single video",
        ),
        (
            ss.Run(0, b'{"formats": [{"has_drm": true, "url": "https://a.example/x.mpd"}]}'),
            "vimeo",
            "drm",
            "drm",
            "This Vimeo video is copy-protected; the TV cannot play it",
        ),
        (
            ss.Run(0, b'{"formats": []}'),
            "vimeo",
            "no_format",
            "unsupported_media",
            "Vimeo offers no format the TV can play",
        ),
    ],
)
def test_every_failure_has_an_accurate_reason(run, site, reason, code, message):
    found = ss.read(run, site)
    assert isinstance(found, ss.Failure) and (found.reason, found.code) == (reason, code)
    if message:
        assert found.message == message and found.problem() == Problem(code, message)


@pytest.mark.parametrize(
    ("text", "reason"),
    [
        ("ERROR: [vimeo] 1: This video is not available from your location due to geo restriction", "geo"),
        ("ERROR: [twitch:vod] 1: This video is age-restricted", "age"),
        ("ERROR: [twitch:vod] 1: Video 1 does not exist", "gone"),
        ("ERROR: [twitch:clips] x: This clip is no longer available", "gone"),
        ("ERROR: [vimeo] 1: Unable to download webpage: HTTP Error 404: Not Found", "gone"),
        ("ERROR: [vimeo] 1: Got HTTP Error 403. If you are using a data center IP", "refused"),
        (
            "ERROR: [vimeo] 1: Unable to download JSON metadata: HTTP Error 503: Service Unavailable",
            "refused",
        ),
        ("ERROR: [twitch:vod] 1: <urlopen error Tunnel connection failed: 403 Forbidden>", "blocked"),
        ("ERROR: [vimeo] 1: Wrong video password", "sign_in"),
        ("ERROR: [twitch:stream] private_login: Unable to extract data", "broken"),  # a channel's name
        ("ERROR: [vimeo] 1: Connection closed prematurely", "broken"),
        ("", "broken"),
    ],
)
def test_yt_dlp_errors_are_classified(text, reason):
    assert ss.classify(text.encode(), "vimeo").reason == reason


# -- the service ------------------------------------------------------------------------------------
async def test_a_found_stream_is_checked_like_any_media_address_and_kept_briefly(tmp_path, caplog):
    caplog.set_level(logging.INFO, "couchloom_adapters")
    runner = Runner(*[ss.Run(0, answer("twitch-vod.json"))] * 3)
    media_at = checked()
    clock = Clock()
    service = streams(tmp_path, runner, media_at, clock=clock)
    vod = link("https://www.twitch.tv/videos/1234567890")
    found = await service.find(vod)
    assert isinstance(found, ss.Stream) and media_at.seen == [f"{BASE}/show/master.m3u8"]
    [call] = runner.calls
    assert call.argv[0] == "yt-dlp-stub" and call.argv[-1] == "https://www.twitch.tv/videos/1234567890"
    assert call.stdin == b"--proxy http://cast:s3cret-proxy@127.0.0.1:41000\n"
    assert not any("s3cret" in a for a in call.argv)
    assert (call.timeout, call.limit) == (ss.TIMEOUT, ss.MAX_OUTPUT)
    assert (tmp_path / "cache" / "yt-dlp").is_dir()
    # At open time within KEEP seconds: the same stream, once; later a fresh one.
    assert await service.stream_for(vod) == found and len(runner.calls) == 1
    clock.now += ss.KEEP + 1
    await service.find(vod)
    clock.now += ss.KEEP + 1
    assert await service.stream_for(vod) == found and len(runner.calls) == 3
    log = caplog.text
    assert "yt-dlp: twitch video → hls stream (live False)" in log
    assert "media.example" not in log and "Alpine" not in log and "s3cret" not in log


async def test_a_stream_whose_host_fails_the_checks_is_refused(tmp_path):
    blocked = Problem("blocked_address", "That address is on a private network")
    runner = Runner(ss.Run(0, answer("vimeo-blocked-host.json")), ss.Run(0, answer("vimeo-video.json")))
    service = streams(tmp_path, runner, refusing(blocked))
    found = await service.find(link("https://vimeo.com/76979872"))
    assert (found.reason, found.code) == ("unchecked", "blocked_address")
    assert found.message == "The stream Vimeo gave points into a private network"
    drm = Problem("drm", "This stream is copy-protected")
    service.media_at = refusing(drm)
    other = await service.find(link("https://vimeo.com/76979871"))
    assert other.code == "drm" and other.message.endswith(": This stream is copy-protected")
    assert service._found == {}


async def test_a_sniffed_live_playlist_makes_the_stream_live(tmp_path):
    service = streams(tmp_path, Runner(ss.Run(0, answer("twitch-vod.json"))), checked(live=True))
    found = await service.find(link("https://www.twitch.tv/videos/1234567890"))
    assert found.live and found.duration is None


async def test_the_time_limit_covers_the_wait_for_a_place_and_the_checks(tmp_path):
    async def never(url: str) -> Resolution:
        await asyncio.sleep(60)
        raise AssertionError("cut off before")

    vod = link("https://www.twitch.tv/videos/1234567890")
    slow_checks = streams(tmp_path, Runner(ss.Run(0, answer("twitch-vod.json"))), never, timeout=0.05)
    assert (await slow_checks.find(vod)).reason == "timeout" and slow_checks._found == {}
    runner = Runner()
    busy = streams(tmp_path, runner, timeout=0.05)
    for _ in range(ss.PARALLEL):
        await busy._slots.acquire()
    assert (await busy.find(vod)).message == "Twitch took too long to answer" and runner.calls == []


async def test_failures_and_missing_yt_dlp(tmp_path, caplog):
    caplog.set_level(logging.INFO, "couchloom_adapters")
    runner = Runner(error("twitch-offline.txt"), OSError("no such file"))
    service = streams(tmp_path, runner)
    offline = await service.find(link("https://www.twitch.tv/alpinelight"))
    assert offline.message == "This Twitch channel is offline"
    assert "yt-dlp: twitch channel → offline" in caplog.text
    cannot = await service.find(link("https://www.twitch.tv/alpinelight"))
    assert (cannot.reason, cannot.code) == ("missing", "player_missing")
    odd = video_sites.SiteLink("twitch", "channel", "élan_tv", "https://www.twitch.tv/élan_tv")
    assert (await service.find(odd)).code == "invalid_url" and len(runner.calls) == 2
    service._installed = lambda: False
    assert not service.available()
    gone = await service.stream_for(link("https://vimeo.com/76979871"))
    assert gone.code == "player_missing" and gone.message.startswith("Vimeo links need yt-dlp")


def test_the_default_command_is_this_pythons_yt_dlp_module(tmp_path):
    service = ss.SiteStreams(checked(), cache_dir=tmp_path, proxy=proxy)
    assert service.command[1:] == ["-m", "yt_dlp"] and service.runner is ss.run_process
    assert service.available() == (__import__("importlib").util.find_spec("yt_dlp") is not None)
    assert streams(tmp_path, Runner()).available()


# -- the resolver and the video player --------------------------------------------------------------
async def test_a_twitch_vod_resolves_to_one_stream_for_the_video_player(tmp_path):
    fetcher = StubFetcher()
    service = streams(tmp_path, Runner(ss.Run(0, answer("twitch-vod.json"))))
    sites = VideoSiteResolver(fetcher, WebResolver(fetcher), service)
    found = await sites.resolve("https://www.twitch.tv/videos/1234567890?t=10m", room=None)
    [candidate] = found.candidates
    assert not found.ambiguous and found.problem is None
    assert candidate.media == Media(
        "stream",
        {"url": "https://www.twitch.tv/videos/1234567890"},  # the page, never the signed stream
        title="Alpine Light, the full ascent",
        subtitle="AlpineLight",
        source="Twitch",
        artwork_url="https://media.example/art/alpine-light.jpg",
        duration=2707.0,
        live=False,
    )
    assert candidate.player_ids == ("direct", "browser") and candidate.notes == ()
    assert fetcher.fetched == []  # the page itself is not read


@pytest.mark.parametrize(
    ("sample", "url", "subtitle", "notes"),
    [
        ("twitch-live.json", "https://www.twitch.tv/alpinelight", "AlpineLight", ("live",)),
        ("twitch-clip.json", "https://clips.twitch.tv/AlpineLightClipSlug-AbCd", "AlpineLight", ()),
    ],
)
async def test_live_channels_and_clips(tmp_path, sample, url, subtitle, notes):
    fetcher = StubFetcher()
    sites = VideoSiteResolver(
        fetcher, WebResolver(fetcher), streams(tmp_path, Runner(ss.Run(0, answer(sample))))
    )
    [candidate] = (await sites.resolve(url, room=None)).candidates
    assert candidate.media.subtitle == subtitle and candidate.notes == notes
    assert candidate.media.live == ("live" in notes)


async def test_without_an_uploader_the_kind_of_link_is_the_subtitle(tmp_path):
    bare = {"formats": [{"url": "https://media.example/alpine.mp4", "ext": "mp4"}]}
    for url, subtitle in (
        ("https://clips.twitch.tv/AlpineClip-AbCd", "Clip"),
        ("https://www.twitch.tv/videos/1", None),
    ):
        runner = Runner(ss.Run(0, json.dumps(bare).encode()))
        sites = VideoSiteResolver(StubFetcher(), WebResolver(StubFetcher()), streams(tmp_path, runner))
        [candidate] = (await sites.resolve(url, room=None)).candidates
        assert (candidate.media.title, candidate.media.subtitle) == ("Twitch", subtitle)
    live = {**bare, "is_live": True}
    sites = VideoSiteResolver(
        StubFetcher(),
        WebResolver(StubFetcher()),
        streams(tmp_path, Runner(ss.Run(0, json.dumps(live).encode()))),
    )
    [candidate] = (await sites.resolve("https://www.twitch.tv/alpinelight", room=None)).candidates
    assert candidate.media.subtitle == "Live channel"


async def test_a_failure_falls_back_to_the_page_in_the_browser_with_the_reason(tmp_path):
    fetcher = StubFetcher(
        {"https://www.twitch.tv/alpinelight": page(body='<html><head><meta property="og:title" content="x">')}
    )
    sites = VideoSiteResolver(
        fetcher, WebResolver(fetcher), streams(tmp_path, Runner(error("twitch-offline.txt")))
    )
    [candidate] = (await sites.resolve("https://www.twitch.tv/alpinelight", room=None)).candidates
    assert candidate.media.type == "webpage" and candidate.player_ids == ("browser",)
    assert candidate.notes == ("This Twitch channel is offline", video_sites.NOTE)


async def test_a_failure_keeps_a_declared_stream_or_the_pages_problem(tmp_path):
    mp4 = b"\x00\x00\x00\x20ftypisom\x00\x00\x02\x00isomiso2avc1mp41" + b"\x00" * 400
    fetcher = StubFetcher(
        {
            "https://www.twitch.tv/videos/1234567890": page(
                body='<html><head><meta property="og:video" content="https://media.example/vod.mp4">'
            ),
            "https://media.example/vod.mp4": page(content_type="video/mp4", body=mp4),
        }
    )
    runner = Runner(error("site-changed.txt"), error("vimeo-sign-in.txt"))
    sites = VideoSiteResolver(fetcher, WebResolver(fetcher), streams(tmp_path, runner))
    declared = await sites.resolve("https://www.twitch.tv/videos/1234567890", room=None)
    assert declared.candidates[0].media.ref == {"url": "https://media.example/vod.mp4"}
    assert declared.candidates[0].notes == ()
    missing = await sites.resolve("https://vimeo.com/76979871", room=None)
    assert missing.problem.code == "invalid_url" and not missing.candidates


async def test_without_yt_dlp_links_resolve_as_before(tmp_path):
    fetcher = StubFetcher({"https://www.twitch.tv/alpinelight": page(body="<html><head></head></html>")})
    runner = Runner()
    service = streams(tmp_path, runner, installed=lambda: False)
    sites = VideoSiteResolver(fetcher, WebResolver(fetcher), service)
    [candidate] = (await sites.resolve("https://www.twitch.tv/alpinelight", room=None)).candidates
    assert candidate.notes == (video_sites.NOTE,) and runner.calls == []


async def test_the_video_player_finds_the_stream_when_it_opens(tmp_path):
    from test_adapters_local_unit import Player

    runner = Runner(ss.Run(0, answer("twitch-live.json")), error("twitch-offline.txt"))
    sites = VideoSiteResolver(StubFetcher(), WebResolver(StubFetcher()), streams(tmp_path, runner))
    root = tmp_path / "transfers"
    root.mkdir()

    async def proxy_start():
        pass

    fetcher = StubFetcher()
    adapter = DirectAdapter(
        Player(), fetcher, proxy_start=proxy_start, transfer_root=root, site_stream=sites.open_stream
    )
    channel = Media("stream", {"url": "https://www.twitch.tv/alpinelight"}, title="Alpine Light", live=True)
    opened = await adapter.open(OpenRequest("c1", channel))
    assert opened.ok and adapter.player.loads[0][0] == f"{BASE}/live/index.m3u8"
    assert fetcher.checked == [f"{BASE}/live/index.m3u8"]  # checked again at the time of use
    offline = await adapter.open(OpenRequest("c2", channel))
    assert not offline.ok and offline.problem == Problem("no_match", "This Twitch channel is offline")
    other = Media("stream", {"url": "https://media.example/alpine.mp4"})
    assert (await adapter.open(OpenRequest("c3", other))).ok and len(runner.calls) == 2


async def test_open_stream_only_takes_the_pages_it_made(tmp_path):
    sites = VideoSiteResolver(StubFetcher(), WebResolver(StubFetcher()))
    assert await sites.open_stream("https://media.example/alpine.mp4") is None
    assert await sites.open_stream("https://www.twitch.tv/directory") is None
    assert await sites.open_stream("https://www.twitch.tv/AlpineLight") is None  # not the page form
    without = await sites.open_stream("https://player.vimeo.com/video/76979871")
    assert without.code == "player_missing"
