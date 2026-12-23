"""Twitch and Vimeo streams with yt-dlp as a real process: a stub program in its place, through the
real guarded fetcher against the fake public sites on loopback, and the pinned yt-dlp itself
against the real filtering proxy, which refuses every site. Nothing here contacts Twitch or Vimeo.
"""

from __future__ import annotations

import asyncio
import importlib.util
import json
import os
import sys
import time
from pathlib import Path

import pytest
from couchloom_media.plugin import services
from couchloom_media.proxy import FilteringProxy

from couchloom_adapters.plugin import register
from couchloom_adapters.resolvers import site_streams as ss
from couchloom_adapters.resolvers import video_sites
from couchloom_adapters.resolvers.video_sites import VideoSiteResolver
from couchloom_adapters.resolvers.web import WebResolver
from couchloom_adapters.testing.network import policy_for

SAMPLES = Path(__file__).resolve().parents[1] / "ytdlp"
PROXY = "http://cast:proxy-credential@127.0.0.1:9"


def stub(folder: Path, body: str) -> list[str]:
    """A stand-in yt-dlp: records its arguments, stdin and environment, then runs ``body``."""
    folder.mkdir(parents=True, exist_ok=True)
    record = folder / "calls.jsonl"
    program = folder / "yt-dlp"
    program.write_text(
        "import json, os, sys, time\n"
        f"with open({str(record)!r}, 'a') as f:\n"
        "    call = {'argv': sys.argv[1:], 'stdin': sys.stdin.read(), 'env': dict(os.environ)}\n"
        "    f.write(json.dumps(call) + '\\n')\n" + body
    )
    return [sys.executable, str(program)]


def calls(folder: Path) -> list[dict]:
    return [json.loads(line) for line in (folder / "calls.jsonl").read_text().splitlines()]


def answering(sample: str, base: str) -> str:
    return f"sys.stdout.write(open({str(SAMPLES / sample)!r}).read().replace('{{base}}', {base!r}))\n"


async def proxy() -> str:
    return PROXY


def resolver(fetcher, command, tmp_path, **kw) -> VideoSiteResolver:
    web = WebResolver(fetcher)
    streams = ss.SiteStreams(web.media_at, cache_dir=tmp_path / "cache", proxy=proxy, command=command, **kw)
    return VideoSiteResolver(fetcher, web, streams)


async def test_a_twitch_vod_plays_its_checked_stream(fetcher, sites, tmp_path):
    base = sites.url("")
    command = stub(tmp_path / "stub", answering("twitch-vod.json", base))
    found = await resolver(fetcher, command, tmp_path).resolve(
        "https://m.twitch.tv/videos/1234567890?t=1h2m3s", room=None
    )
    [candidate] = found.candidates
    assert candidate.media.type == "stream" and candidate.player_ids == ("direct", "browser")
    assert candidate.media.ref == {"url": "https://www.twitch.tv/videos/1234567890"}
    assert (candidate.media.title, candidate.media.duration) == ("Alpine Light, the full ascent", 2707.0)
    # The stream was checked like any shared media: the master, its variant and its segments' host.
    assert [p for p in sites.media.paths() if p.endswith(".m3u8")] == ["/show/master.m3u8", "/show/v1.m3u8"]
    [call] = calls(tmp_path / "stub")
    assert call["argv"][-2:] == ["--", "https://www.twitch.tv/videos/1234567890"]
    assert call["stdin"] == f"--proxy {PROXY}\n" and PROXY not in " ".join(call["argv"])
    assert call["env"]["HOME"] == str(tmp_path / "cache") and "XDG_RUNTIME_DIR" not in call["env"]


async def test_a_live_channel_is_found_again_when_it_opens(fetcher, sites, tmp_path):
    command = stub(tmp_path / "stub", answering("twitch-live.json", sites.url("")))
    sites_resolver = resolver(fetcher, command, tmp_path)
    [candidate] = (await sites_resolver.resolve("https://www.twitch.tv/AlpineLight", room=None)).candidates
    assert candidate.media.live and candidate.notes == ("live",) and candidate.media.duration is None
    page = candidate.media.ref["url"]
    assert await sites_resolver.open_stream(page) == sites.url("/live/index.m3u8")  # kept from resolving
    assert await sites_resolver.open_stream(page) == sites.url("/live/index.m3u8")  # found again
    assert len(calls(tmp_path / "stub")) == 2


async def test_a_hung_extractor_is_killed_at_the_timeout(fetcher, sites, tmp_path):
    pid = tmp_path / "pid"
    command = stub(tmp_path / "stub", f"open({str(pid)!r}, 'w').write(str(os.getpid()))\ntime.sleep(60)\n")
    started = time.monotonic()
    found = await resolver(fetcher, command, tmp_path, timeout=1.0).resolve(
        "https://www.twitch.tv/alpinelight", room=None
    )
    assert time.monotonic() - started < 10
    [candidate] = found.candidates  # the page in the browser, as without yt-dlp
    assert candidate.media.type == "webpage" and candidate.media.title == "alpinelight - Twitch"
    assert candidate.notes == ("Twitch took too long to answer", video_sites.NOTE)
    with pytest.raises(ProcessLookupError):
        os.kill(int(pid.read_text()), 0)


async def test_an_oversized_answer_is_refused(fetcher, sites, tmp_path):
    command = stub(
        tmp_path / "stub", "sys.stdout.write('x' * 3_000_000)\nsys.stdout.flush()\ntime.sleep(60)\n"
    )
    found = await resolver(fetcher, command, tmp_path, max_output=1_000_000).resolve(
        "https://www.twitch.tv/alpinelight", room=None
    )
    assert found.candidates[0].notes[0] == "Twitch answered with far too much data"


async def test_a_crashing_extractor_leaves_the_page_in_the_browser(fetcher, sites, tmp_path):
    command = stub(
        tmp_path / "stub",
        "sys.stderr.write('Traceback (most recent call last):\\nKeyError: \"data\"\\n')\nsys.exit(1)\n",
    )
    [candidate] = (
        await resolver(fetcher, command, tmp_path).resolve("https://www.twitch.tv/alpinelight", room=None)
    ).candidates
    assert candidate.player_ids == ("browser",) and candidate.notes[0].startswith("Twitch could not be read")


async def test_a_stream_on_a_private_address_is_never_offered(fetcher, sites, tmp_path):
    command = stub(tmp_path / "stub", answering("vimeo-blocked-host.json", sites.url("")))
    sites_resolver = resolver(fetcher, command, tmp_path)
    result = await sites_resolver.streams.find(video_sites.parse("https://vimeo.com/76979872"))
    assert (result.reason, result.code) == ("unchecked", "blocked_address")
    assert "/show/master.m3u8" not in sites.media.paths()


async def test_the_stub_is_found_on_path_by_name(fetcher, sites, tmp_path, monkeypatch):
    folder = tmp_path / "bin"
    command = stub(folder, answering("twitch-clip.json", sites.url("")))
    launcher = folder / "yt-dlp-on-path"
    launcher.write_text(f'#!/bin/sh\nexec {command[0]} {command[1]} "$@"\n')
    launcher.chmod(0o755)
    monkeypatch.setenv("PATH", f"{folder}{os.pathsep}{os.environ['PATH']}")
    [candidate] = (
        await resolver(fetcher, ["yt-dlp-on-path"], tmp_path).resolve(
            "https://clips.twitch.tv/AlpineLightClipSlug-AbCd", room=None
        )
    ).candidates
    assert candidate.media.subtitle == "AlpineLight" and candidate.media.duration == 28.5
    assert "/alpine.mp4" in sites.media.paths()


async def test_a_program_that_does_not_exist_is_reported(fetcher, tmp_path):
    streams = ss.SiteStreams(
        WebResolver(fetcher).media_at, cache_dir=tmp_path, proxy=proxy, command=[str(tmp_path / "none")]
    )
    found = await streams.find(video_sites.parse("https://www.twitch.tv/alpinelight"))
    assert (found.reason, found.code) == ("missing", "player_missing")


async def test_the_plugins_proxy_is_the_direct_players_filtering_proxy(registry):
    register(registry)
    sites = next(r for _p, r in registry.resolvers if r.id == "video_sites")
    filtering = services(registry).proxy
    try:
        assert await sites.streams.proxy() == filtering.url and filtering.port > 0
    finally:
        await filtering.close()


# -- the pinned yt-dlp itself, against a proxy that refuses every host -------------------------------
def ytdlp_installed() -> None:
    if importlib.util.find_spec("yt_dlp") is None:
        if os.environ.get("CI"):
            pytest.fail("yt-dlp is required in CI (packaging/yt-dlp/requirements.txt)")
        pytest.skip("needs yt-dlp")


async def real(tmp_path, network, url: str) -> tuple[ss.Stream | ss.Failure, list]:
    """The real yt-dlp through the real FilteringProxy; the test network makes every site's
    address private, so the proxy refuses each request and nothing leaves this machine."""
    for host in ("www.twitch.tv", "gql.twitch.tv", "usher.ttvnw.net", "clips.twitch.tv"):
        network.answer(host, ["10.0.0.5"])
    for host in ("vimeo.com", "player.vimeo.com", "api.vimeo.com", "vod-adaptive-ak.vimeocdn.com"):
        network.answer(host, ["192.168.1.20"])
    filtering = FilteringProxy(policy_for(network))
    await filtering.start()

    async def guarded(argv, stdin, env, timeout, limit):
        # A second guard: should yt-dlp ever ignore --proxy, the environment points at it too.
        env = {**env, "http_proxy": filtering.url, "https_proxy": filtering.url, "no_proxy": ""}
        return await ss.run_process(argv, stdin, env, timeout, limit)

    async def media_at(_url):
        raise AssertionError("no stream may be found")

    async def address() -> str:
        return filtering.url

    try:
        streams = ss.SiteStreams(
            media_at, cache_dir=tmp_path / "cache", proxy=address, runner=guarded, timeout=60
        )
        found = await streams.find(video_sites.parse(url))
    finally:
        await filtering.close()
    return found, filtering.decisions


@pytest.mark.parametrize(
    ("url", "domains"),
    [
        ("https://www.twitch.tv/videos/1234567890", ("twitch.tv", "ttvnw.net")),
        ("https://vimeo.com/76979871", ("vimeo.com", "vimeocdn.com")),
    ],
)
async def test_the_real_yt_dlp_only_asks_the_site_and_only_through_the_proxy(tmp_path, network, url, domains):
    ytdlp_installed()
    found, decisions = await real(tmp_path, network, url)
    assert isinstance(found, ss.Failure) and found.reason == "blocked", found
    asked = {d.host for d in decisions if d.reason != "credential"}
    assert asked and all(host.endswith(domains) for host in asked), asked
    assert not any(d.allowed for d in decisions)


async def test_the_real_yt_dlp_takes_no_other_site(tmp_path, network):
    ytdlp_installed()
    filtering = FilteringProxy(policy_for(network))
    await filtering.start()
    try:
        for url in ("https://www.youtube.com/watch?v=ALPINELIGHT", "https://cast.home.example/page"):
            argv = ss.arguments([sys.executable, "-m", "yt_dlp"], url, tmp_path / "cache")
            env = {**ss.environment(tmp_path / "cache"), "https_proxy": filtering.url}
            run = await ss.run_process(argv, f"--proxy {filtering.url}\n".encode(), env, 60, ss.MAX_OUTPUT)
            assert run.code not in (0, None) and b"no suitable extractor" in run.err.lower(), run.err
        assert filtering.decisions == []  # no extractor took them, so nothing was asked for
    finally:
        await filtering.close()


async def test_a_process_that_ignores_its_input_still_answers(tmp_path):
    folder = tmp_path / "quiet"
    folder.mkdir()
    program = folder / "quiet.py"
    program.write_text("import sys\nsys.stdout.write('{}')\n")
    run = await ss.run_process([sys.executable, str(program)], b"x" * 1_000_000, {}, 10, 1000)
    assert run.code == 0 and run.out == b"{}"
    await asyncio.sleep(0)


async def test_a_run_has_its_own_time_limit_too():
    started = time.monotonic()
    run = await ss.run_process([sys.executable, "-c", "import time; time.sleep(60)"], b"", {}, 0.5, 1000)
    assert run == ss.Run(None) and time.monotonic() - started < 10
