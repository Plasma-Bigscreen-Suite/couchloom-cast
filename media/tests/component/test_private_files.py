"""User-private files: 0700 folders, 0600 files, atomic writes, never through links."""

from __future__ import annotations

import os

import pytest

from couchloom_media.private import private_dir, read_private_json, remove, write_private_json


def test_round_trip_and_modes(tmp_path):
    path = tmp_path / "d" / "x.json"
    write_private_json(path, {"a": 1})
    assert read_private_json(path) == {"a": 1} and read_private_json(tmp_path / "none.json") is None
    assert path.stat().st_mode & 0o777 == 0o600 and path.parent.stat().st_mode & 0o777 == 0o700
    write_private_json(path, {"a": 2})  # replaced atomically
    assert read_private_json(path) == {"a": 2} and os.listdir(path.parent) == ["x.json"]
    path.write_text("[1, 2]")
    assert read_private_json(path) is None  # not an object


def test_files_others_could_read_or_links_are_refused(tmp_path):
    path = tmp_path / "x.json"
    write_private_json(path, {"a": 1})
    os.chmod(path, 0o640)
    with pytest.raises(PermissionError):
        read_private_json(path)
    os.chmod(path, 0o600)
    link = tmp_path / "link.json"
    link.symlink_to(path)
    with pytest.raises(PermissionError):
        read_private_json(link)


def test_private_dir_tightens_and_refuses(tmp_path):
    loose = tmp_path / "loose"
    loose.mkdir(mode=0o755)
    os.chmod(loose, 0o755)
    assert private_dir(loose) == loose and loose.stat().st_mode & 0o777 == 0o700
    real = tmp_path / "real"
    real.mkdir()
    link = tmp_path / "link"
    link.symlink_to(real, target_is_directory=True)
    with pytest.raises(PermissionError):
        private_dir(link)


def test_a_failed_write_leaves_nothing_behind(tmp_path):
    path = tmp_path / "d" / "x.json"
    write_private_json(path, {"a": 1})
    with pytest.raises(TypeError):
        write_private_json(path, {"a": object()})
    assert os.listdir(path.parent) == ["x.json"] and read_private_json(path) == {"a": 1}


def test_remove(tmp_path):
    path = tmp_path / "x.json"
    path.write_text("{}")
    assert remove(path) and not remove(path)
