"""The parts of the contract package that touch the file system: the fixture folders and the
``couchloom-protocol-schemas`` export, against private directories."""

from __future__ import annotations

import json
from pathlib import Path

from couchloom_protocol import fixtures, schemas


def test_fixture_dir_overrides(monkeypatch, tmp_path):
    monkeypatch.setenv("COUCHLOOM_CAST_FIXTURES", str(tmp_path))
    monkeypatch.setenv("COUCHLOOM_CAST_ARTWORK", str(tmp_path / "art"))
    assert fixtures.fixture_dir() == tmp_path and fixtures.artwork_dir() == tmp_path / "art"
    assert fixtures.fixture_names() == []
    (tmp_path / "living-room.json").write_text('{"tv": "Living Room TV"}', encoding="utf-8")
    assert fixtures.fixture_names() == ["living-room"]
    assert fixtures.load_fixture("living-room") == {"tv": "Living Room TV"}


def test_default_dirs_are_in_the_source_tree(monkeypatch):
    monkeypatch.delenv("COUCHLOOM_CAST_FIXTURES", raising=False)
    monkeypatch.delenv("COUCHLOOM_CAST_ARTWORK", raising=False)
    repo = Path(__file__).resolve().parents[3]
    assert fixtures.fixture_dir() == repo / "protocol" / "fixtures"
    assert fixtures.artwork_dir() == repo / "design" / "Artwork"
    assert "household" in fixtures.fixture_names()


def test_schema_export(tmp_path, capsys):
    out = tmp_path / "schemas"
    assert schemas.main([str(out)]) == 0
    files = sorted(p.name for p in out.iterdir())
    assert len(files) == len(schemas.SCHEMAS)
    assert "snapshot.schema.json" in files and "command.schema.json" in files
    command = json.loads((out / "command.schema.json").read_text())
    assert command["$schema"] == "https://json-schema.org/draft/2020-12/schema"
    assert command["title"] == "command"
    assert command["additionalProperties"] is False and "command_id" in command["required"]
    assert f"wrote {len(files)} schemas" in capsys.readouterr().out


def test_schema_export_usage(capsys, monkeypatch, tmp_path):
    assert schemas.main([]) == 2
    assert schemas.main([str(tmp_path / "a"), str(tmp_path / "b")]) == 2
    assert "usage: couchloom-protocol-schemas" in capsys.readouterr().err
    monkeypatch.setattr("sys.argv", ["couchloom-protocol-schemas"])
    assert schemas.main() == 2
    assert not (tmp_path / "a").exists()
