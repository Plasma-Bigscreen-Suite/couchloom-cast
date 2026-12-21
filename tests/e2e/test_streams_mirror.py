"""Scenario 5, streams and mirroring (docs/TEST-PLAN.md), through the real receiver.

Direct media plays in the receiver's own player; here that is the media tests' fake mpv, first on
the receiver's PATH, so the build host's real mpv is never started.
"""

import pytest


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
