"""Bounded, private temporary copies of phone files, in a private cache folder."""

from __future__ import annotations

import pytest

from couchloom_media.transfers import FileTransferStore, TransferError

MP4 = b"\x00\x00\x00\x20ftypisom" + b"\x00" * 200
JPEG = b"\xff\xd8\xff\xe0" + b"\x00" * 200
M4A = b"\x00\x00\x00\x20ftypM4A " + b"\x00" * 200
MKV = b"\x1a\x45\xdf\xa3\x01\x00matroska" + b"\x00" * 200


class Disk:
    def __init__(self, free: int):
        self.free = free

    def __call__(self, _path):
        return self


async def test_lifecycle(tmp_path):
    now = [0.0]
    store = FileTransferStore(
        tmp_path, max_size=10_000, reserve=0, idle_timeout=10, ready_lifetime=100, clock=lambda: now[0]
    )
    assert (await store.create("a", "x", 20_000, None)).problem.code == "too_large"
    assert (await store.create("a", "x", 0, None)).problem.code == "unsupported"
    assert (await store.create("a", "x", 10.0, None)).problem.code == "unsupported"
    info = await store.create("a", "../../etc/passwd\x00.mp4", len(MP4), "video/mp4")
    assert "/" not in info.name and info.name.endswith(".mp4")
    assert (tmp_path / "transfers").stat().st_mode & 0o777 == 0o700
    assert (await store.write(info.transfer_id, 5, b"x")).problem.code == "unsupported"
    assert (await store.write(info.transfer_id, -1, b"x")).problem.code == "unsupported"
    info = await store.write(info.transfer_id, 0, MP4[:100])
    assert (await store.write(info.transfer_id, 0, MP4[:100])).received == 100  # retransmission ignored
    assert (await store.write(info.transfer_id, 100, MP4[100:] + b"extra")).problem.code == "unsupported"
    assert (await store.finish(info.transfer_id)).problem.code == "not_ready"
    await store.write(info.transfer_id, 100, MP4[100:])
    ready = await store.finish(info.transfer_id)
    assert ready.state == "ready" and ready.path.suffix == ".mp4" and ready.mime == "video/mp4"
    assert ready.path.stat().st_mode & 0o777 == 0o600 and ready.path.read_bytes() == MP4
    assert (await store.finish(info.transfer_id)).state == "ready"
    assert (await store.write(info.transfer_id, 0, b"x")).problem is not None
    store.extend(info.transfer_id, 500)
    now[0] = 200  # past the default lifetime, but a queued item asked for longer
    assert await store.cleanup() == 0 and ready.path.exists()
    now[0] = 600
    assert await store.cleanup() == 1 and not ready.path.exists()
    assert (await store.get(info.transfer_id)).problem.code == "expired"


async def test_unknown_transfers():
    store = FileTransferStore("/nonexistent-cache")
    assert (await store.write("nope", 0, b"x")).problem.code == "canceled"
    assert (await store.finish("nope")).problem.code == "canceled"
    with pytest.raises(TransferError):
        store.extend("nope", 60)
    await store.cancel("nope")
    await store.release("nope")
    assert await store.get("nope") is None and store.files() == []
    assert await store.cleanup() == 0  # no folder yet: nothing to sweep


async def test_validation_and_owner_end(tmp_path):
    store = FileTransferStore(tmp_path, reserve=0)
    page = await store.create("guest", "clip.mp4", 30, "video/mp4")
    await store.write(page.transfer_id, 0, b"<html><body>hello</body></html>"[:30])
    failed = await store.finish(page.transfer_id)
    assert failed.state == "failed" and failed.problem.code == "unsupported_media" and not store.files()
    assert (await store.finish(page.transfer_id)).problem.code == "unsupported"  # no longer receiving
    playlist = await store.create("guest", "show.m3u8", 30, None)
    await store.write(playlist.transfer_id, 0, b"#EXTM3U\n#EXTINF:4,\nseg.ts\n".ljust(30, b"\n"))
    assert (await store.finish(playlist.transfer_id)).problem.code == "unsupported_media"
    mismatch = await store.create("guest", "song.mp3", len(JPEG), "audio/mpeg")
    await store.write(mismatch.transfer_id, 0, JPEG)
    assert (await store.finish(mismatch.transfer_id)).problem.code == "unsupported_media"
    photo = await store.create("guest", "pic.jpg", len(JPEG), "image/jpeg")
    await store.write(photo.transfer_id, 0, JPEG)
    assert (await store.finish(photo.transfer_id)).state == "ready"
    song = await store.create("guest", "song.m4a", len(M4A), "application/octet-stream")
    await store.write(song.transfer_id, 0, M4A)
    done = await store.finish(song.transfer_id)
    assert done.state == "ready" and done.path.suffix == ".audio" and done.mime == "audio/mp4"
    # A Matroska file sent as audio is still played (by the video player, which also plays audio).
    video_as_audio = await store.create("guest", "voice.mka", len(MKV), "audio/x-matroska")
    await store.write(video_as_audio.transfer_id, 0, MKV)
    assert (await store.finish(video_as_audio.transfer_id)).path.suffix == ".mkv"
    drm = await store.create("guest", "x.mp4", 300, "video/mp4")
    await store.write(drm.transfer_id, 0, (b"\x00\x00\x00\x20ftypisom" + b"pssh").ljust(300, b"\x00"))
    assert (await store.finish(drm.transfer_id)).problem.code == "drm"
    pending = await store.create("guest", "big.mp4", 100, "video/mp4")
    other = await store.create("host", "keep.mp4", 100, "video/mp4")
    assert len(store.files()) == 5
    assert await store.end_owner("guest") == 8
    assert [p.name for p in store.files()] == [f"{other.transfer_id}.part"]
    assert (await store.get(pending.transfer_id)) is None


async def test_cancel_and_extend_only_what_applies(tmp_path):
    now = [0.0]
    store = FileTransferStore(tmp_path, reserve=0, ready_lifetime=100, clock=lambda: now[0])
    receiving = await store.create("a", "x.mp4", len(MP4), "video/mp4")
    store.extend(receiving.transfer_id, 5000)  # not ready: no lifetime to extend
    await store.cancel(receiving.transfer_id)
    canceled = await store.get(receiving.transfer_id)
    assert canceled.state == "canceled" and store.files() == []
    await store.cancel(receiving.transfer_id)  # twice is harmless
    assert (await store.get(receiving.transfer_id)) == canceled
    assert (await store.finish(receiving.transfer_id)).problem.code == "unsupported"
    ready = await store.create("a", "y.mp4", len(MP4), "video/mp4")
    await store.write(ready.transfer_id, 0, MP4)
    await store.finish(ready.transfer_id)
    store.extend(ready.transfer_id, 10)  # shorter than its lifetime: the longer one stays
    now[0] = 50
    assert await store.cleanup() == 0
    await store.release(ready.transfer_id)
    assert store.files() == [] and await store.get(ready.transfer_id) is None


async def test_space_and_crash_cleanup(tmp_path):
    store = FileTransferStore(tmp_path, reserve=1000, disk_usage=Disk(1500))
    assert (await store.create("a", "x", 600, None)).problem.code == "no_space"
    ok = await store.create("a", "x", 400, None)
    # 1500 free, 400 promised to the first transfer: a second one of 200 would cut into the reserve.
    assert (await store.create("a", "y", 200, None)).problem.code == "no_space"
    store.disk_usage = Disk(100)
    refused = await store.write(ok.transfer_id, 0, b"x" * 10)
    assert refused.problem.code == "no_space" and refused.state == "failed"
    assert store.files() == []
    # A crash leaves files behind; the next start removes them all, and only files.
    stale = FileTransferStore(tmp_path, reserve=0)
    await stale.create("a", "x", 10, None)
    (tmp_path / "transfers" / "orphan.part").write_bytes(b"x")
    (tmp_path / "transfers" / "linked").symlink_to(tmp_path / "elsewhere")
    (tmp_path / "transfers" / "folder").mkdir()
    fresh = FileTransferStore(tmp_path, reserve=0)
    assert await fresh.cleanup(startup=True) == 3
    assert [p.name for p in fresh.files()] == ["folder"]
    unknown = FileTransferStore(tmp_path, reserve=0)
    await unknown.create("a", "x", 10, None)
    (tmp_path / "transfers" / "stray.bin").write_bytes(b"x")
    assert await unknown.cleanup() == 1 and len(unknown.files()) == 2


async def test_idle_expiry(tmp_path):
    now = [0.0]
    store = FileTransferStore(tmp_path, reserve=0, idle_timeout=5, clock=lambda: now[0])
    info = await store.create("a", "x", 10, None)
    now[0] = 6
    assert await store.cleanup() == 1 and store.files() == []
    assert (await store.get(info.transfer_id)).problem.code == "expired"
    now[0] = 20
    assert await store.cleanup() == 0
    assert await store.get(info.transfer_id) is None
    assert await FileTransferStore(tmp_path / "fresh").cleanup(startup=True) == 0
