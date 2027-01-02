"""Photo and slideshow session: exact items, original order, the index on screen."""

from __future__ import annotations

import pytest
from couchloom_adapters.testing import fixtures as fx
from couchloom_protocol.ports import PhotoItem

from couchloom_media.slideshow import Options, PhotoSession, SessionError


def items(n: int = 9) -> list[PhotoItem]:
    return [
        PhotoItem(fx.ITALIAN[i], "video" if i == 5 else "photo", 24.0 if i == 5 else None) for i in range(n)
    ]


def test_order_index_and_clock():
    now = [0.0]
    session = PhotoSession(
        items(),
        start_index=3,
        album=(fx.ITALIAN_ALBUM, "Italian summer"),
        whole_album=True,
        clock=lambda: now[0],
    )
    changes = []
    session.listeners.append(lambda s: changes.append(s.index))
    assert session.current.asset_id == fx.RED_BICYCLE and session.playing
    now[0] = 7.9
    assert not session.tick()
    now[0] = 8.0
    assert session.tick() and session.index == 4
    now[0] = 16
    session.tick()
    assert session.current.kind == "video" and session.dwell() == 24.0
    now[0] = 30
    assert not session.tick()
    assert session.video_ended(fx.ITALIAN[5]) and session.index == 6
    assert not session.video_ended(fx.ITALIAN[5])
    session.goto(8)
    assert session.next() and session.index == 0  # loop
    assert session.previous() and session.index == 8  # loop backwards
    session.set_options(loop=False)
    assert not session.next() and not session.playing
    session.goto(0)
    assert not session.previous()
    session.play()
    session.pause()
    assert not session.tick()  # paused: the clock does not move it
    session.goto(3)
    assert session.previous() and session.index == 2
    assert changes == [4, 5, 6, 8, 0, 8, 8, 8, 0, 0, 0, 3, 2]


def test_a_single_photo_does_not_play_or_loop():
    single = PhotoSession(items(1))
    assert not single.playing
    assert not single.previous() and single.index == 0
    single.play()
    assert not single.next() and not single.playing


def test_live_follows_only_a_whole_album():
    whole = PhotoSession(items(), start_index=3, album=(fx.ITALIAN_ALBUM, "Italian summer"), whole_album=True)
    assert whole.apply_album(items()) == 0  # not live
    whole.set_options(live=True)
    extra = PhotoItem("5e4b0c3a-0000-4000-8000-00000000abcd", "photo")
    album = [extra, *items()[:2], *items()[4:]]  # item 4 (on screen) removed, item 3 removed, one new
    assert whole.apply_album(album) == 1
    ids = [i.asset_id for i in whole.items]
    assert ids[-1] == extra.asset_id and fx.RED_BICYCLE in ids and fx.ITALIAN[2] not in ids
    assert whole.current.asset_id == fx.RED_BICYCLE
    revision = whole.revision
    assert whole.apply_album(album) == 0 and ids.count(extra.asset_id) == 1
    assert whole.revision == revision  # nothing changed, nothing announced
    snapshot = whole.snapshot()
    assert snapshot["album"]["count"] == len(whole.items) and snapshot["options"]["live"]
    assert PhotoSession(items(2)).snapshot()["album"] is None
    partial = PhotoSession(items()[:3], album=(fx.ITALIAN_ALBUM, "Italian summer"), whole_album=False)
    with pytest.raises(SessionError):
        partial.set_options(live=True)
    with pytest.raises(SessionError):
        PhotoSession(items()[:2], options=Options(live=True))


@pytest.mark.parametrize(
    "bad",
    [
        {"duration": 1},
        {"duration": "8"},
        {"duration": 2.5},
        {"duration": float("nan")},
        {"transition": "spin"},
        {"fit": "zoom"},
        {"loop": "yes"},
    ],
)
def test_option_validation(bad):
    session = PhotoSession(items(3))
    with pytest.raises(SessionError) as info:
        session.set_options(**bad)
    assert info.value.code == "unsupported"


def test_construction_refusals():
    session = PhotoSession(items(3))
    with pytest.raises(SessionError):
        session.set_options(colour=1)
    assert session.set_options(duration=5).duration == 5.0
    assert session.set_options(duration=7.0).duration == 7
    assert type(session.snapshot()["options"]["duration"]) is int  # 7.0 would be another JSON text
    with pytest.raises(SessionError) as info:
        PhotoSession([])
    assert info.value.code == "no_match"
    with pytest.raises(SessionError):
        PhotoSession(items(), start_index=9)
    with pytest.raises(SessionError):
        session.goto(-1)
    with pytest.raises(SessionError):
        session.goto(True)
    dupes = PhotoSession([*items()[:2], items()[0]])
    assert len(dupes.items) == 2
