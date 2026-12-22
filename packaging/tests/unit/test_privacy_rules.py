"""The rules of packaging/checks/privacy.py on text and decoded JSON, without files."""

import sys

import privacy
import pytest


def whats(findings):
    return [f.what for f in findings]


def test_logs_with_secrets_and_private_places_are_found():
    log = "\n".join(
        [
            "INFO opened https://cdn.example/v.mp4?Expires=1&Signature=abc",
            "INFO fetching https://media.nas.lan/film.mkv",
            "INFO wrote /home/alex/.cache/x and /tmp/upload-1",
            "INFO Authorization: Bearer abcdefghijklmnopqrstuvwxyz012345",
            "INFO peer 192.168.1.44 connected",
            "INFO https://user:pw@cast.home.example/",
        ]
    )
    found = " | ".join(whats(privacy.scan_text(log, "log")))
    for expected in (
        "signed URL",
        "real host name in a URL: media.nas.lan",
        "private path: /home/alex",
        "private path: /tmp/upload-1",
        "bearer token",
        "LAN address: 192.168.1.44",
        "URL with credentials",
    ):
        assert expected in found, expected


def test_sample_and_public_names_and_loopback_pass():
    clean = (
        "GET https://www.youtube.com/watch?v=aLpInE1ight&t=734 for https://cast.home.example via 127.0.0.1"
    )
    assert privacy.scan_text(clean, "log") == []


@pytest.mark.parametrize(
    ("host", "allowed"),
    [
        ("0.0.0.0", True),
        ("::1", True),
        ("127.0.0.2", True),
        ("93.184.216.34", True),  # example.com's documented address
        ("8.8.8.8", False),
        ("10.0.0.5", False),
        ("cast.home.example.", True),
        ("couchloom-cast.local", True),
        ("printer.local", False),
        ("notyoutube.com", False),
    ],
)
def test_host_allowed(host, allowed):
    assert privacy.host_allowed(host) is allowed


def test_addresses_in_text():
    text = (
        "listening on http://[::1]:8772/ and 999.1.1.1, peer 10.1.2.3, own placeholder couchloom-cast.local"
    )
    assert whats(privacy.scan_text(text, "log")) == ["LAN address: 10.1.2.3"]
    assert privacy.scan_text(text, "fixture", lan_addresses=False) == []
    assert whats(privacy.scan_text("ssh nas.home now", "log")) == ["LAN host name: nas.home"]
    assert whats(privacy.scan_text("see https://cast.home.example/api/camera_proxy/x", "log")) == [
        "signed URL (parameters camera proxy)"
    ]


def test_json_values():
    data = {
        "device": {"token": "fixture-token-dev-1", "cookie": "", "secret": 7},
        "items": [{"blob": "A" * 40}, {"item_id": "B" * 40}, {"note": "fixture-" + "c" * 40}],
    }
    found = privacy.scan_json(data, "x.json")
    assert [(f.where, f.what) for f in found] == [
        ("x.json $.items[0].blob", "long random-looking string (a token?)")
    ]
    leaked = privacy.scan_json({"api_key": "Living Room"}, "y.json")
    assert whats(leaked) == ["secret-named field with a value that is not a documented fixture token"]


def test_walk_visits_every_key_with_its_path():
    assert list(privacy.walk({"a": [{"b": 1}], "c": 2})) == [
        ("$", "a", [{"b": 1}]),
        ("$.a[0]", "b", 1),
        ("$", "c", 2),
    ]


def test_samples():
    artwork = {"alpine-light.jpg"}
    good = {
        "tv": {"name": "Living Room TV"},
        "settings": {"tv.name": "Living Room TV", "browser.origin": "https://cast.home.example"},
        "offer": {"code": "7KQ4-MXD2"},
        "art": "fixture:alpine-light.jpg",
    }
    assert privacy.check_samples(good, "good.json", artwork) == []
    bad = {"settings": {"tv.name": "Smith Family TV"}, "tv_name": "Den", "origin": "https://tv.smith.example"}
    assert whats(privacy.check_samples(bad, "bad.json", artwork)) == [
        "TV name is not sample data: 'Smith Family TV'",
        "TV name is not sample data: 'Den'",
        "browser address is not the sample one: 'https://tv.smith.example'",
    ]


def test_history_rows_carry_nothing_private():
    assert privacy.check_history_schema() == []


def test_without_the_protocol_package_the_schema_is_not_checked(monkeypatch):
    monkeypatch.setitem(sys.modules, "couchloom_protocol", None)  # import fails
    assert whats(privacy.check_history_schema()) == ["couchloom_protocol not importable; not checked"]


def test_finding_text():
    assert str(privacy.Finding("castd.log", "bearer token")) == "castd.log: bearer token"
