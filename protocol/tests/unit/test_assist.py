"""The assistant from a phone (CONTRACT section 17): constants, schemas and the ``voice/`` fixtures."""

from __future__ import annotations

import json

import pytest

from couchloom_protocol import constants as C
from couchloom_protocol import fixtures, schemas

VOICE = fixtures.fixture_dir() / "voice"
MESSAGES = sorted(p.stem for p in VOICE.glob("*.json"))
FLOWS = sorted(p.stem for p in (VOICE / "flows").glob("*.json"))
INVALID = sorted(p.stem for p in (VOICE / "invalid").glob("*.json"))


def document(name):
    return json.loads((fixtures.fixture_dir() / f"{name}.json").read_text(encoding="utf-8"))


def value(name):
    return document(name)["value"]


def test_nobody_has_the_assistant_by_default():
    assert C.ASSIST_PERMISSIONS == ("assist_use", "assist_remote_audio", "assist_text")
    for name in C.ASSIST_PERMISSIONS:
        assert name in C.PERMISSIONS and C.DEFAULT_PERMISSIONS[name] is False
        schemas.PERMISSIONS.validate({name: True})
        with pytest.raises(schemas.SchemaError):
            schemas.PERMISSIONS.validate({name: "yes"})
    assert set(C.DEFAULT_PERMISSIONS) == set(C.PERMISSIONS)


def test_the_error_table_uses_the_contracts_codes():
    assert set(C.ASSIST_ERRORS) <= set(C.ERROR_CODES)
    reasons = [r for group in C.ASSIST_ERRORS.values() for r in group]
    assert len(reasons) == len(set(reasons)) and set(C.ASSIST_UNAVAILABLE) <= set(reasons)


@pytest.mark.parametrize("name", MESSAGES)
def test_every_message_fixture_is_valid(name):
    fixture = document(f"voice/{name}")
    schemas.validate(fixture["_schema"], fixture["value"])


def test_every_message_has_a_fixture():
    used = {document(f"voice/{name}")["_schema"] for name in MESSAGES}
    known = {n for n in schemas.SCHEMAS if n.startswith("assist_")} - {"assist_status", "assist_flow"}
    assert used == known


@pytest.mark.parametrize("name", INVALID)
def test_every_invalid_start_is_refused(name):
    fixture = document(f"voice/invalid/{name}")
    with pytest.raises(schemas.SchemaError):
        schemas.validate(fixture["_schema"], fixture["value"])
    answer = fixture["_error"]
    assert answer["reason"] in C.ASSIST_ERRORS[answer["code"]]


def test_the_refused_text_is_one_character_too_long():
    long = value("voice/invalid/text-too-long")
    assert len(long["text"]) == C.ASSIST_LIMITS["text_chars"] + 1
    schemas.validate("assist_start", {**long, "text": "  " + long["text"][:-1] + "  "})


@pytest.mark.parametrize("text", ["a\x85b", "a\tb", "a\u2028b", "a\ud800b"])
def test_a_text_is_one_line_that_utf8_can_carry(text):
    with pytest.raises(schemas.SchemaError):
        schemas.validate("assist_start", {**value("voice/start-text"), "text": text})


def test_a_text_is_counted_in_code_points_after_trimming():
    lamp = "\U0001f4a1"  # two UTF-16 units and four bytes, one code point
    schemas.validate("assist_start", {**value("voice/start-text"), "text": f"  {lamp * 500}  "})
    with pytest.raises(schemas.SchemaError):
        schemas.validate("assist_start", {**value("voice/start-text"), "text": lamp * 501})


def test_a_removed_phone_and_a_withdrawn_permission_are_told_apart():
    assert value("voice/cancelled-revoked")["reason"] == "revoked"
    assert value("voice/cancelled-permission")["reason"] == "permission"


@pytest.mark.parametrize("name", FLOWS)
def test_every_flow_ends_each_socket_with_one_terminal_message(name):
    steps = value(f"voice/flows/{name}")
    schemas.validate("assist_flow", steps)
    before, listening = None, False
    for step in steps:
        message = step.get("message", {})
        kind = message.get("type")
        if kind == "start":
            assert before is None  # the first message of its socket
        elif kind == "ready":
            listening = message["state"] == "listening"
        elif kind in ("state", "audio_end"):
            listening = False
        elif "binary_bytes" in step:
            assert listening and C.ASSIST_LIMITS["frame_min"] <= step["binary_bytes"]
        elif "close" in step:
            assert (
                before in ("result", "cancelled", "error") and step["close"] in C.ASSIST_CLOSE_CODES.values()
            )
            kind = None
        else:
            assert before not in ("result", "cancelled", "error")
        before = kind or (None if "close" in step else before)
    assert "close" in steps[-1]


def test_the_flows_of_the_contract_are_there():
    assert set(FLOWS) == {"tap", "hold", "text", "follow-up", "cancel", "busy", "revoke"}


@pytest.mark.parametrize(
    "step",
    [
        {"from": "phone"},
        {"from": "phone", "close": 1000, "binary_bytes": 640},
        {"from": "tv", "message": {"type": "start"}},
        {"from": "phone", "message": {"type": "ready"}},
        {"from": "tv", "message": {"type": "state", "state": "idle"}},
    ],
)
def test_a_flow_step_is_checked(step):
    with pytest.raises(schemas.SchemaError):
        schemas.validate("assist_flow", [step, {"from": "tv", "close": 1000}])


def test_an_error_reason_belongs_to_its_code():
    busy = value("voice/error-busy")
    with pytest.raises(schemas.SchemaError, match="does not belong to conflict"):
        schemas.validate("assist_error", {**busy, "reason": "no_speech"})


def test_messages_from_the_tv_may_gain_keys_and_those_to_it_may_not():
    schemas.validate("assist_ready", {**value("voice/ready-listening"), "later": 1})
    for name in ("start-tap", "start-text", "audio-end", "cancel"):
        fixture = document(f"voice/{name}")
        with pytest.raises(schemas.SchemaError):
            schemas.validate(fixture["_schema"], {**fixture["value"], "later": 1})


def test_info_and_snapshot_of_older_and_newer_receivers():
    new, old = value("responses/info-assist"), value("responses/info")
    assert new["capabilities"]["assist"] == {"protocol": C.ASSIST_PROTOCOL}
    assert "assist" not in old["capabilities"]
    snapshot = value("responses/snapshot-device-assist")
    assert all(snapshot["you"]["permissions"][name] for name in C.ASSIST_PERMISSIONS)
    assert snapshot["assist"] == {"available": True, "reason": None}
    with pytest.raises(schemas.SchemaError):
        schemas.validate("snapshot", {**snapshot, "assist": {"available": False, "reason": "tired"}})
    assert "assist" in C.EVENTS and "assist" in schemas.EVENT_DATA


def test_the_tone_is_one_second_of_the_contracts_audio():
    tone = (VOICE / "tone-1s.pcm").read_bytes()
    assert len(tone) == C.ASSIST_LIMITS["bytes_per_second"] == C.ASSIST_AUDIO["sample_rate"] * 2
