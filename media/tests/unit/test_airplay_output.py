"""UxPlay's log lines, as 1.73.7 prints them, turned into the state of a session."""

from __future__ import annotations

import pytest

from couchloom_media.airplay import PASSWORD
from couchloom_media.airplay_output import UxPlayOutput, clean

CONNECT = (
    "Accepted IPv4 client on socket 27, port 7101",
    "Remote: 192.0.2.7",
    "connection request from Sample (old) iPhone (iPhone99,9) with deviceID = 02:00:00:00:00:01",
)


def fed(*lines: str) -> UxPlayOutput:
    out = UxPlayOutput()
    for line in lines:
        out.feed(line)
    return out


def test_mirroring_with_sound_starts_and_ends():
    out = fed("Initialized server socket(s)", *CONNECT)
    assert out.ready and out.kind is None and out.device == "Sample (old) iPhone"
    out.feed("raop_rtp_mirror starting mirroring")
    out.feed("start audio connection, format AAC-ELD 44100/2")
    assert out.kind == "screen" and not out.audio  # the sound of the screen, not music
    out.feed("raop_rtp_mirror->running is no longer true")
    assert out.kind is None and out.clients == {"27"}
    out.feed("Connection closed on socket 27")
    assert out.device is None and not out.clients


def test_music_with_its_details():
    out = fed(
        *CONNECT,
        "start audio connection, format ALAC 44100/16/2",
        "====================Audio Metadata==================",
        "Title: North\x07 Light",
        "Artist: Sample: Band",
        "Genre: Ambient",
        "Album: ",
        "",
        "Title: not a track",
        "coverart size 766 written to /x/cover",
        "audio progress (min:sec):   1:10; remaining:   3:10; track length 4:20",
    )
    assert out.kind == "audio" and out.covers == 1
    assert (out.title, out.artist, out.album) == ("North  Light", "Sample: Band", None)
    assert (out.position, out.duration) == (70.0, 260.0)
    out.feed("changed audio connection, format AAC-ELD 44100/2")
    assert out.kind is None


def test_a_broken_metadata_block_hides_nothing():
    out = fed(*CONNECT, "=Audio Metadata=", "*** ERROR: received invalid metadata, length 3 < 8")
    out.feed("Connection closed on socket 27")
    assert not out.clients


@pytest.mark.parametrize(
    "end",
    [
        "**************************on_video_stop",
        "hls video has sent EOS",
        " video has finished, 61.0",
        "*** ERROR Unsupported HLS streaming source: (exit attempt to stream)",
    ],
)
def test_a_video_handed_over_by_an_app(end):
    out = fed(
        *CONNECT,
        "raop_rtp_mirror starting mirroring",
        "****on_video_play: location = http://localhost/master.m3u8*** start position 0.0 ****",
    )
    assert out.kind == "video" and not out.paused
    out.feed("on_video_rate = 0.00000")
    assert out.paused
    out.feed("on_video_rate = 1.00000")
    assert not out.paused
    out.feed(end)
    assert out.kind == "screen"


def test_the_pin_is_shown_until_the_phone_is_in():
    line = '*** CLIENT MUST NOW ENTER PIN = "0042" AS AIRPLAY PASSWORD'
    out = fed(CONNECT[0], line)
    assert out.pin == "0042"
    out.feed(CONNECT[2])
    assert out.pin is None
    assert fed(CONNECT[0], line, "Connection closed on socket 27").pin is None


def test_failures_and_lost_phones():
    out = fed(*CONNECT, "raop_rtp_mirror starting mirroring")
    out.feed("***ERROR lost connection with client (network problem?)")
    assert out.kind is None and not out.clients and out.failure is None
    for line, reason in (
        ("\x1b[31m*** ERROR: Error initialising socket 98\x1b[0m", "port_in_use"),
        ("*** ERROR: No DNS-SD Server found (DNSServiceRegister call returned)", "no_mdns"),
        ("*** ERROR: DNSServiceRegister call returned kDNSServiceErr_NameConflict", "no_mdns"),
        ("Required gstreamer plugin 'libav' not found", "codecs"),
    ):
        assert fed(line).failure == reason
    assert fed("anything else").failure is None


def test_names_and_passwords():
    assert clean(" \n ", 5) is None and clean("abcdef", 3) == "abc"
    for good in ("secret", "A-b_c!#%&()[]", "x" * 64):
        assert PASSWORD.fullmatch(good)
    for bad in ("short", "x" * 65, "-leading", "two words", "quo'te1", 'quo"te1', "back\\slash", "pässword"):
        assert not PASSWORD.fullmatch(bad)
