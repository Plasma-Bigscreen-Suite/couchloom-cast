"""packaging/checks/privacy.py over folders and files: the repository's fixtures pass, others fail."""

import json

import privacy


def whats(findings):
    return [f.what for f in findings]


def test_the_repository_fixtures_carry_only_sample_data():
    findings = [
        f for f in privacy.check(privacy.ROOT / "protocol" / "fixtures", []) if "not checked" not in f.what
    ]
    assert findings == []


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


def test_a_partial_checkout_says_the_pictures_cannot_be_checked(tmp_path, monkeypatch):
    monkeypatch.setattr(privacy, "ROOT", tmp_path)
    assert [str(f) for f in privacy.check(tmp_path / "fixtures", [])] == [
        "design/Artwork: missing: the sample pictures cannot be checked"
    ]


def test_an_unreadable_fixture_is_a_finding(tmp_path):
    folder = tmp_path / "fixtures"
    (folder / "responses").mkdir(parents=True)
    (folder / "responses" / "broken.json").write_text("{not json")
    (folder / "fresh.json").write_text(json.dumps({"tv": {"name": "Living Room TV"}}))
    [finding] = privacy.check(folder, [])
    assert finding.where == "fixtures/responses/broken.json" and finding.what.startswith("unreadable: ")
