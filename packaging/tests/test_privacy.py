"""packaging/checks/privacy.py: what it finds, and that the repository's fixtures pass."""

import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "checks"))

import privacy  # noqa: E402


def whats(findings):
    return [f.what for f in findings]


def test_the_repository_fixtures_carry_only_sample_data():
    findings = [
        f for f in privacy.check(privacy.ROOT / "protocol" / "fixtures", []) if "not checked" not in f.what
    ]
    assert findings == []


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


def test_fixtures_must_use_the_documented_samples(tmp_path):
    folder = tmp_path / "fixtures"
    folder.mkdir()
    (folder / "bad.json").write_text(
        json.dumps(
            {
                "tv": {"name": "Smith Family TV"},
                "offer": {"code": "ABCD-EFGH"},
                "settings": {"browser.origin": "https://tv.smith.example"},
                "art": "fixture:holiday.jpg",
                "device": {"token": "d0c1f4e8a9b74c2e8f0a1b2c3d4e5f60aa"},
                "ok": {"token": "fixture-token-dev-1"},
            }
        )
    )
    found = " | ".join(whats(privacy.check(folder, [])))
    assert "TV name is not sample data" in found
    assert "pairing code is not the sample code" in found
    assert "browser address is not the sample one" in found
    assert "picture not in design/Artwork: holiday.jpg" in found
    assert found.count("secret-named field") == 1  # the fixture- token is documented


def test_the_command_line_exit_status(tmp_path, capsys):
    assert privacy.main([]) == 0
    log = tmp_path / "castd.log"
    log.write_text("INFO /run/user/1000/couchloom-cast/ui.sock\n")
    assert privacy.main(["--log", str(log)]) == 1
    assert "private path" in capsys.readouterr().out
