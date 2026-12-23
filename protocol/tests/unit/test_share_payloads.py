"""The shared-link table both apps test against (fixtures/share/payloads.json) is well formed."""

from __future__ import annotations

import json
from urllib.parse import urlsplit

from couchloom_protocol import fixtures, schemas


def test_share_payload_table():
    table = json.loads((fixtures.fixture_dir() / "share" / "payloads.json").read_text())
    cases = table["cases"]
    assert len({c["id"] for c in cases}) == len(cases)
    for case in cases:
        assert case["text"] or case.get("title") or case.get("subject"), case["id"]
        if case["url"] is None:
            assert case["links"] == 0 and "resolver" not in case
            continue
        assert urlsplit(case["url"]).scheme == "https" and case["links"] >= 1, case["id"]
        assert case["outcome"] in table["outcomes"], case["id"]
        for name in table["tracking_parameters"]:
            query = [k for k, _, _v in (p.partition("=") for p in urlsplit(case["url"]).query.split("&"))]
            assert not any(k == name or (name.endswith("*") and k.startswith(name[:-1])) for k in query)


def test_resolve_fixtures_for_quick_share():
    folder = fixtures.fixture_dir() / "responses"
    matched = json.loads((folder / "resolve-matched.json").read_text())["value"]
    unconfirmed = json.loads((folder / "resolve-unconfirmed.json").read_text())["value"]
    choices = json.loads((folder / "resolve-choices.json").read_text())["value"]
    for value in (matched, unconfirmed, choices):
        schemas.validate("resolved", value)
    assert not matched["ambiguous"] and len(matched["candidates"]) == 1 and matched["problem"] is None
    assert unconfirmed["ambiguous"] and len(unconfirmed["candidates"]) == 1
    assert "confirm" not in unconfirmed["candidates"][0]["notes"]  # the marker never leaves the TV
    assert choices["problem"]["code"] == "no_match" and len(choices["candidates"]) == 2


def test_routing_fixtures():
    folder = fixtures.fixture_dir() / "responses"

    def load(name):
        document = json.loads((folder / f"{name}.json").read_text())
        schemas.validate(document["_schema"], document["value"])
        return document["value"]

    search = load("resolve-music-search")
    assert search["candidates"][0]["media"]["type"] == "music_search" and not search["ambiguous"]
    blocked = load("resolve-uncontrollable")
    assert not any(p["default"] for c in blocked["candidates"] for p in c["players"])
    assert load("command-opening")["detail"]["phase"] == "opening_app"
    assert load("command-shown")["detail"]["shown"] == "search"
    assert load("command-partial")["detail"]["partial"]["retry"] == "show"
