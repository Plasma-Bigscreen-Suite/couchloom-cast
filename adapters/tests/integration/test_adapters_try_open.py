"""``python -m couchloom_adapters.tools.try_open`` as its own process, with the real media and
adapters plugins, against the fake Bigscreen Bridge. No lookups leave the machine: the catalog
is switched off in the adapters settings, so a Stremio link opens by its explicit id."""

from __future__ import annotations

import asyncio
import json
import os
import sys

import pytest

LINK = "stremio:///detail/movie/tt9000002"


async def try_open(*args: str, env: dict, timeout: float = 60) -> tuple[int, str]:
    process = await asyncio.create_subprocess_exec(
        sys.executable,
        "-m",
        "couchloom_adapters.tools.try_open",
        *args,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
        env=env,
    )
    async with asyncio.timeout(timeout):
        out, _ = await process.communicate()
    return process.returncode, out.decode()


@pytest.fixture
def config(tmp_path, bridge):
    """The receiver's config folder: the bridge's private config and the adapters settings."""
    private = tmp_path / "bridge-config"
    private.mkdir(mode=0o700)
    bridge_config = private / "config.json"
    bridge_config.write_text(json.dumps({"token": bridge.token, "port": bridge.port}))
    os.chmod(bridge_config, 0o600)
    folder = tmp_path / "config"
    folder.mkdir(mode=0o700)
    (folder / "adapters.json").write_text(json.dumps({"bridge_config": str(bridge_config), "catalog": None}))
    return folder


@pytest.fixture
def env(tmp_path):
    scratch = tmp_path / "tmp"
    scratch.mkdir()
    return {**os.environ, "TMPDIR": str(scratch)}


async def test_opens_the_title_once_and_prints_what_the_tv_shows(bridge, config, env):
    code, out = await try_open("--config", str(config), "--seconds", "1", "stremio", LINK, env=env)
    assert code == 0, out
    assert "player info: PlayerInfo(id='stremio'" in out and "installed=True, reachable=True" in out
    assert "resolver: film problem: None ambiguous: False" in out
    assert "candidate: movie {'imdb_id': 'tt9000002'} start: None" in out
    assert "open: OpenResult(ok=True, status='ready'" in out
    assert "ready    pos=None" in out  # the observed state, once a second
    assert bridge.token not in out
    [call] = bridge.calls
    assert call["command"] == "open" and call["content_id"] == "tt9000002" and call["id"].startswith("cast-")


async def test_a_player_without_a_candidate_for_the_link(bridge, config, env):
    code, out = await try_open("--config", str(config), "--seconds", "0", "vacuumtube", LINK, env=env)
    assert code == 1 and "no candidate for this player: [('stremio',)]" in out
    assert not bridge.calls


async def test_an_unknown_player_lists_the_choices(env):
    code, out = await try_open("--seconds", "0", "television", LINK, env=env)
    assert code == 2
    choices = "browser, couchside, direct, immich_viewer, stremio, vacuumtube"
    assert f"unknown player television; choose from {choices}" in out


async def test_usage_errors(env):
    code, out = await try_open(env=env)
    assert code == 2 and "usage: try_open" in out
