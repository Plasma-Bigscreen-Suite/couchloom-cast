"""What of UxPlay's output may be read by people: known lines, with everything private masked."""

import pytest

from couchloom_media.airplay_log import BURST, KEEP, LONGEST, AirPlayLog, public


@pytest.mark.parametrize(
    ("line", "shown"),
    [
        ("UxPlay 1.73.7: An Open-Source AirPlay server.", "UxPlay 1.73.7: An Open-Source AirPlay server."),
        ("\x1b[31m*** ERROR: Error initialising socket 98\x1b[0m", "*** ERROR: Error initialising socket 98"),
        (
            "rejecting new connection request from 192.168.1.20",
            "rejecting new connection request from <address>",
        ),
        (
            "rejecting new connection request from fe80::1c2:3ff%eth0",
            "rejecting new connection request from <address>",
        ),
        (
            'GStreamer error (video): no "My Phone" at http://a.example/x?token=1',
            "GStreamer error (video): no <text> at <link>",
        ),
        (
            "GStreamer error: 02:00:00:00:00:01 in /home/somebody/x: y",
            "GStreamer error: <device> in <path>: y",
        ),
        ("httpd error in parsing: 0123456789abcdef0123", "httpd error in parsing: <id>"),
        ("Required gstreamer plugin 'libav' not found", "Required gstreamer plugin 'libav' not found"),
        ("(uxplay:123): GStreamer-CRITICAL **: failed", "(uxplay:123): GStreamer-CRITICAL **: failed"),
        (
            "/app/bin/uxplay: error while loading shared libraries: libplist.so.4: cannot open",
            "<path>: error while loading shared libraries: libplist.so.4: cannot open",
        ),
    ],
)
def test_known_lines_are_shown_without_what_is_private(line, shown):
    assert public(line) == shown


@pytest.mark.parametrize(
    "line",
    [
        "",
        '*** CLIENT MUST NOW ENTER PIN = "0420" AS AIRPLAY PASSWORD',
        "connection request from Sample iPhone (iPhone99,9) with deviceID = 02:00:00:00:00:01",
        "registered new client: Sample iPhone DeviceID = 02:00:00:00:00:01 PK = ",
        "Accepted IPv4 client on socket 27, port 7101",
        "using user-set MAC address 02:00:00:00:00:01",
        "username: [AirPlay]  realm: [airplay]",
        "result: should be 0f, was:  0f, authenticated is true",
        "on_video_play: location = http://localhost/master.m3u8",
        "Remote: 192.168.1.20",
        "Title: North Light",
    ],
)
def test_other_lines_are_not(line):
    assert public(line) is None


def test_a_name_is_masked_and_a_line_is_not_endless():
    assert public("GStreamer error: Sample iPhone left", ("Sample iPhone",)) == "GStreamer error: <name> left"
    assert len(public("GStreamer error: " + "far too long " * 100)) == LONGEST


def test_the_log_is_bounded_and_says_what_it_left_out():
    now, sent = [1000.0], []
    log = AirPlayLog(journal=lambda text, warning: sent.append((text, warning)) or True, clock=lambda: now[0])
    for n in range(BURST + 5):
        log.uxplay(f"GStreamer error: {n}")
    log.uxplay("Remote: 192.168.1.20")
    log.uxplay("")
    assert len(log.view()["lines"]) == len(sent) == BURST and log.view()["left_out"] == 6
    log.note("UxPlay ended", warning=True)  # the receiver's own words are never held back
    assert sent[-1] == ("UxPlay ended", True)
    now[0] += 60
    log.uxplay("GStreamer error: later")
    assert log.view()["lines"][-1] == (1060.0, "uxplay: GStreamer error: later")
    for n in range(2 * KEEP):
        log.note(str(n))
    assert len(log.view()["lines"]) == KEEP
