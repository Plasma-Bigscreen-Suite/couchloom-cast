"""What a resource really is, from its first bytes."""

from __future__ import annotations

import pytest

from couchloom_media import sniff

MP4 = b"\x00\x00\x00\x20ftypisom" + b"\x00" * 200
JPEG = b"\xff\xd8\xff\xe0" + b"\x00" * 200


@pytest.mark.parametrize(
    ("body", "ctype", "kind"),
    [
        (MP4, "video/mp4", "mp4"),
        (b"\x00\x00\x00\x20ftypM4A " + b"\x00" * 64, None, "audio"),
        (b"\x00\x00\x00\x20ftypisom" + b"\x00" * 64, "audio/mp4", "audio"),
        (b"\x00\x00\x00\x18ftypheic" + b"\x00" * 64, None, "image:heic"),
        (b"\x00\x00\x00\x18ftypavif" + b"\x00" * 64, None, "image:avif"),
        (b"\x1a\x45\xdf\xa3\x01\x00webm" + b"\x00" * 64, None, "webm"),
        (b"\x1a\x45\xdf\xa3\x01\x00webm" + b"\x00" * 64, "audio/webm", "audio"),
        (b"\x1a\x45\xdf\xa3\x01\x00matroska" + b"\x00" * 64, None, "matroska"),
        (b"ID3\x04" + b"\x00" * 64, None, "audio"),
        (b"\xff\xfb\x90\x00" + b"\x00" * 64, None, "audio"),
        (b"fLaC" + b"\x00" * 64, None, "audio"),
        (b"OggS" + b"\x00" * 64, None, "audio"),
        (b"RIFF\x00\x00\x00\x00WAVE", None, "audio"),
        (b"RIFF\x00\x00\x00\x00WEBP", None, "image:webp"),
        (b"\xff\xf1\x50\x80" + b"\x00" * 64, None, "audio"),
        (JPEG, None, "image:jpeg"),
        (b"\x89PNG\r\n\x1a\n" + b"\x00" * 64, None, "image:png"),
        (b"GIF89a" + b"\x00" * 64, None, "image:gif"),
        (b"G" + b"\x00" * 187 + b"G" + b"\x00" * 10, None, "mpegts"),
        (b"<!DOCTYPE html><html></html>", "text/html", "html"),
        (b"  <p>hello</p>", "text/html; charset=utf-8", "html"),
        (b"\xef\xbb\xbf#EXTM3U\n#EXTINF:1,\na.ts\n#EXT-X-ENDLIST\n", "text/plain", "hls"),
        (
            b'<?xml version="1.0"?><MPD type="static"><BaseURL>http://cdn.example/</BaseURL></MPD>',
            None,
            "dash",
        ),
        (b'<?xml version="1.0"?><rss></rss>', "application/xml", "unknown"),
        (b"%PDF-1.7", "application/pdf", "unknown"),
        (b"", None, "unknown"),
    ],
)
def test_detect(body, ctype, kind):
    assert sniff.detect(body, ctype, "http://media.example/x").kind == kind


def test_unknown_keeps_the_declared_type_only_as_a_hint():
    assert sniff.detect(b"%PDF-1.7", "application/pdf").mime == "application/pdf"
    assert sniff.detect(b"%PDF-1.7").mime is None


def test_hls_keys_maps_and_segments_are_nested_absolute_urls():
    hls = (
        b"#EXTM3U\n\n"
        b'#EXT-X-KEY:METHOD=AES-128,URI="key.bin"\n'
        b'#EXT-X-MAP:URI="init.mp4"\n'
        b"#EXT-X-MEDIA:TYPE=CLOSED-CAPTIONS,GROUP-ID=cc,NAME=English,INSTREAM-ID=CC1\n"
        b"#EXTINF:4,\nseg.ts\n"
    )
    found = sniff.detect(hls, None, "http://cdn.example/a/index.m3u8")
    assert found.live and not found.drm and found.playable
    # The closed-caption rendition has no URI: it names nothing to fetch.
    assert found.nested == (
        "http://cdn.example/a/key.bin",
        "http://cdn.example/a/init.mp4",
        "http://cdn.example/a/seg.ts",
    )
    relative = sniff.detect(b"#EXTM3U\n#EXTINF:4,\nseg.ts\n", None, None)
    assert relative.nested == ("seg.ts",)


def test_hls_drm_vod_and_master():
    drm = sniff.detect(b'#EXTM3U\n#EXT-X-KEY:METHOD=AES-128,URI="k",KEYFORMAT="urn:uuid:edef"\n', None, None)
    assert drm.drm and not drm.playable
    fairplay = sniff.detect(b'#EXTM3U\n#EXT-X-SESSION-KEY:METHOD=SAMPLE-AES,URI="skd://x"\n')
    assert fairplay.drm and fairplay.nested == ()
    vod = sniff.detect(b"#EXTM3U\n#EXT-X-PLAYLIST-TYPE:VOD\n#EXTINF:4,\na.ts\n")
    assert not vod.live
    master = sniff.detect(
        b'#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=1\nv.m3u8\n#EXT-X-MEDIA:TYPE=AUDIO,URI="a.m3u8"\n',
        None,
        "http://c.example/",
    )
    assert not master.live and set(master.nested) == {"http://c.example/v.m3u8", "http://c.example/a.m3u8"}


def test_dash_protection_live_and_templates():
    dash = sniff.detect(
        b'<MPD type="dynamic"><ContentProtection schemeIdUri="urn:uuid:x"/>'
        b'<SegmentTemplate media="https://cdn.example/$Number$.m4s"'
        b' initialization="init-$RepresentationID$.mp4"/>'
        b"<BaseURL>video/</BaseURL></MPD>",
        None,
        "https://cdn.example/show/manifest.mpd",
    )
    # Relative templates resolve against the BaseURL at play time; only absolute ones name a host.
    assert dash.drm and dash.live
    assert dash.nested == ("https://cdn.example/show/video/", "https://cdn.example/")
    static = sniff.detect(b'<MPD type="static"></MPD>')
    assert not static.drm and not static.live and static.playable


def test_protected_mp4_is_not_playable():
    found = sniff.detect(b"\x00\x00\x00\x20ftypisom" + b"pssh" + b"\x00" * 64)
    assert found.drm and not found.playable
    assert sniff.FILE_EXTENSIONS["matroska"] == ".mkv"


def test_a_gzipped_manifest_is_read_and_anything_else_gzipped_is_not_media():
    import gzip

    master = b"#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=800000\nv1/playlist.m3u8\n"
    found = sniff.detect(
        gzip.compress(master), "application/x-mpegURL", "https://cdn.example/a/playlist.m3u8"
    )
    assert found.kind == "hls" and found.nested == ("https://cdn.example/a/v1/playlist.m3u8",)
    cut = gzip.compress(master + b"#EXT-X-STREAM-INF:BANDWIDTH=1\nv2.m3u8\n" * 50)[
        :60
    ]  # a Range cut it short
    assert sniff.detect(cut, None, "https://cdn.example/p.m3u8").kind == "hls"
    mpd = b'<?xml version="1.0"?><MPD type="static"></MPD>'
    assert sniff.detect(gzip.compress(mpd), None, "https://cdn.example/m.mpd").kind == "dash"
    assert sniff.detect(gzip.compress(b"<html>not a manifest</html>")).kind != "hls"
    assert not sniff.detect(b"\x1f\x8b\x08 broken").playable
    bomb = gzip.compress(b"#EXTM3U\n" + b"#" * 50_000_000)
    assert len(bomb) < 100_000 and sniff.detect(bomb).kind == "hls"  # read up to GZIP_LIMIT only
