"""Which files of Couchside's are used as its Music Assistant sign-in, and what is said without one."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from couchloom_media import couchside
from couchloom_media.couchside import HIDDEN, NOT_SIGNED_IN, UNREADABLE, SignInError, sign_in

TOKEN = "fixture-couchside-token-0123456789"


def folder(path: Path, token=TOKEN, settings=None, server=None) -> Path:
    path.mkdir(parents=True)
    for name, data in (("token", token), ("settings.json", settings), ("token_server.json", server)):
        if data is not None:
            (path / name).write_text(data if isinstance(data, str) else json.dumps(data))
    return path


@pytest.mark.parametrize(
    ("settings", "server", "url"),
    [
        ({"server_url": "http://typed"}, {"base_url": "http://used"}, "http://typed"),
        ({"server_url": None}, {"base_url": "http://used"}, "http://used"),
        ({"server_url": ""}, {"base_url": "http://used"}, "http://used"),
        (None, {"base_url": "http://used"}, "http://used"),
        ("{", {"base_url": "http://used"}, "http://used"),
    ],
)
def test_the_typed_address_wins_over_the_one_the_token_was_used_with(tmp_path, settings, server, url):
    place = folder(tmp_path / "couchside", TOKEN + "\n", settings, server)
    assert sign_in([tmp_path / "missing", place]) == {"url": url, "token": TOKEN}


@pytest.mark.parametrize(
    ("files", "message"),
    [
        ({"token": None}, NOT_SIGNED_IN),
        ({"token": " \n", "server": {"base_url": "http://used"}}, NOT_SIGNED_IN),
        ({"server": {"base_url": None}}, NOT_SIGNED_IN),  # a token typed in and never used
        ({"settings": ["not", "an", "object"], "server": {"base_url": 7}}, NOT_SIGNED_IN),
        ({"settings": "{"}, UNREADABLE),
        ({"token": "x" * (couchside.MAX_FILE + 1)}, UNREADABLE),
    ],
)
def test_without_a_usable_sign_in_the_reason_has_no_path_and_no_secret(tmp_path, files, message):
    place = folder(tmp_path / "couchside", **files)
    with pytest.raises(SignInError) as told:
        sign_in([place])
    assert str(told.value) == message
    assert str(tmp_path) not in message and TOKEN not in message


def test_a_file_that_cannot_be_read_or_leads_elsewhere(tmp_path):
    good = {"base_url": "http://used"}
    secret = tmp_path / "another-secret"
    secret.write_text("another-secret-0123456789")
    linked = folder(tmp_path / "linked", None, None, good)
    (linked / "token").symlink_to(secret)
    binary = folder(tmp_path / "binary", None, None, good)
    (binary / "token").write_bytes(b"\xff\xfe\x00")
    odd = folder(tmp_path / "odd", None, None, good)
    (odd / "token").mkdir()
    for place in (linked, binary, odd):
        with pytest.raises(SignInError, match="cannot be read"):
            sign_in([place])
    fine = folder(tmp_path / "fine", TOKEN, None, good)
    assert sign_in([linked, fine])["token"] == TOKEN  # the next place still counts


def test_where_couchside_keeps_it(monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "own"))
    flatpak = tmp_path / ".var/app/io.github.shreyasajj.Couchside/config/couchside"
    assert couchside.folders() == [flatpak, tmp_path / "own/couchside", tmp_path / ".config/couchside"]


def test_in_a_flatpak_a_folder_that_is_not_there_may_be_one_that_may_not_be_seen(monkeypatch, tmp_path):
    monkeypatch.setattr(couchside, "flatpak_id", lambda: "io.github.plasmabigscreensuite.CouchloomCast")
    with pytest.raises(SignInError) as told:
        sign_in([tmp_path / "missing"])
    assert str(told.value) == HIDDEN
    with pytest.raises(SignInError) as told:
        sign_in([folder(tmp_path / "seen", None)])
    assert str(told.value) == NOT_SIGNED_IN
