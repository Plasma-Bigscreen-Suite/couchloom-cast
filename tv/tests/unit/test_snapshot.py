"""Applying receiver events to the owner snapshot (the receiver's real shapes)."""

from __future__ import annotations

import copy

import pytest
from conftest import owner_snapshot

from couchloom_cast_tv.snapshot import NeedsSnapshot, apply_event


def event(snap: dict, name: str, data, step: int = 1) -> dict:
    return {"type": "event", "revision": snap["revision"] + step, "event": name, "data": data}


def test_a_gap_in_revisions_needs_a_snapshot_and_a_repeat_is_ignored():
    snap = owner_snapshot()
    with pytest.raises(NeedsSnapshot):
        apply_event(snap, event(snap, "queue", snap["queue"], step=2))
    assert apply_event(snap, event(snap, "queue", {}, step=0)) is snap


def test_an_event_without_a_revision_keeps_the_snapshot_revision():
    snap = owner_snapshot()
    after = apply_event(snap, {"type": "event", "event": "queue", "data": {"items": []}})
    assert after["revision"] == snap["revision"]
    assert after["queue"] == {"items": []}
    assert snap["queue"] != after["queue"]  # the old snapshot is left as it was


def test_revision_only_events_move_the_revision():
    snap = owner_snapshot()
    after = apply_event(snap, event(snap, "revision", {}))
    assert after["revision"] == snap["revision"] + 1
    assert after["queue"] == snap["queue"]


@pytest.mark.parametrize(
    "name", ["now_playing", "queue", "photos", "mirror", "text_input", "update", "browser", "sound"]
)
def test_replace_events_take_null_or_an_object(name):
    snap = owner_snapshot()
    assert apply_event(snap, event(snap, name, None))[name] is None
    with pytest.raises(NeedsSnapshot, match="unexpected data"):
        apply_event(snap, event(snap, name, ["not", "an", "object"]))


def test_request_events_add_update_and_remove_requests():
    snap = owner_snapshot()
    snap["requests"] = []
    request = {"request_id": "r-1", "title": "Alpine Light", "sender": {"name": "Jules", "role": "guest"}}
    after = apply_event(
        snap, event(snap, "request", {"request_id": "r-1", "state": "pending", "request": request})
    )
    assert after["requests"] == [request]
    # the same request again (pending) is updated in place, not added twice
    again = apply_event(
        after,
        event(after, "request", {"request_id": "r-1", "state": "pending", "request": {"title": "Coast"}}),
    )
    assert again["requests"] == [{**request, "title": "Coast"}]
    done = apply_event(
        again, event(again, "request", {"request_id": "r-1", "state": "opening", "request": None})
    )
    assert done["requests"] == [] and done["request_answer"] == {"request_id": "r-1", "state": "opening"}


def test_a_pending_request_without_a_body_is_taken_from_the_event():
    snap = owner_snapshot()
    snap["requests"] = []
    after = apply_event(snap, event(snap, "request", {"request_id": "r-2", "state": "pending", "title": "X"}))
    assert after["requests"] == [{"request_id": "r-2", "state": "pending", "title": "X"}]


@pytest.mark.parametrize("data", [None, {"state": "pending"}])
def test_a_request_event_without_its_id_needs_a_snapshot(data):
    snap = owner_snapshot()
    with pytest.raises(NeedsSnapshot, match="request: unexpected data"):
        apply_event(snap, event(snap, "request", data))


def test_pairing_request_events_keep_the_offer():
    snap = owner_snapshot()
    snap["pairing"] = {"offer": {"code": "X"}, "requests": []}
    request = {"pairing_id": "p-1", "device_name": "Alex’s Pixel", "confirm_code": "AAAA-BBBB"}
    after = apply_event(
        snap, event(snap, "pairing_request", {"pairing_id": "p-1", "state": "pending", "request": request})
    )
    assert after["pairing"] == {"offer": {"code": "X"}, "requests": [request]}
    after = apply_event(after, event(after, "pairing_offer", {"offer": None}))
    assert after["pairing"]["offer"] is None and after["pairing"]["requests"] == [request]
    after = apply_event(
        after, event(after, "pairing_request", {"pairing_id": "p-1", "state": "approved", "request": None})
    )
    assert after["pairing"]["requests"] == []


def test_a_pairing_request_without_pairing_state_starts_one():
    snap = owner_snapshot()
    snap.pop("pairing")
    after = apply_event(snap, event(snap, "pairing_request", {"pairing_id": "p-2", "device_name": "Pixel"}))
    assert after["pairing"] == {"offer": None, "requests": [{"pairing_id": "p-2", "device_name": "Pixel"}]}
    with pytest.raises(NeedsSnapshot, match="pairing_request: unexpected data"):
        apply_event(after, event(after, "pairing_request", {"device_name": "Pixel"}))


def test_a_pairing_offer_without_pairing_state_starts_one():
    snap = owner_snapshot()
    snap.pop("pairing")
    after = apply_event(snap, event(snap, "pairing_offer", {"offer": {"code": "Y"}}))
    assert after["pairing"] == {"requests": [], "offer": {"code": "Y"}}


def test_surface_events_carry_the_top_surface():
    snap = owner_snapshot()
    top = {"kind": "incoming_cast", "id": "r-1"}
    after = apply_event(snap, event(snap, "surface", {"surface": top, "opened": top}))
    assert after["surface"] == top
    after = apply_event(after, event(after, "surface", {"surface": None, "closed": top}))
    assert after["surface"] is None


@pytest.mark.parametrize("name", ["match", "recovery", "devices", "surface", "airplay_pin"])
def test_wrapped_events_replace_their_key_and_need_it(name):
    snap = owner_snapshot()
    value = [] if name == "devices" else None
    after = apply_event(snap, event(snap, name, {name: value}))
    assert after[name] == value
    with pytest.raises(NeedsSnapshot, match=f"{name}: unexpected data"):
        apply_event(snap, event(snap, name, {"other": 1}))
    with pytest.raises(NeedsSnapshot):
        apply_event(snap, event(snap, name, None))


def test_settings_and_receiver_merge_and_rename_the_tv():
    snap = owner_snapshot()
    after = apply_event(snap, event(snap, "settings", {"tv.name": "Den TV", "history.enabled": True}))
    assert after["settings"]["tv.name"] == "Den TV" and after["tv"]["name"] == "Den TV"
    assert after["settings"]["history.enabled"] is True
    before = copy.deepcopy(snap["receiver"])
    after = apply_event(snap, event(snap, "receiver", {"room": None}))
    assert after["receiver"] == {**before, "room": None}


def test_settings_without_a_name_leave_the_tv_alone():
    snap = owner_snapshot()
    after = apply_event(snap, event(snap, "settings", {"guest.decision": "queue"}))
    assert after["settings"]["guest.decision"] == "queue"
    assert after["tv"] == snap["tv"]
    snap.pop("tv")
    after = apply_event(snap, event(snap, "settings", {"tv.name": "Den TV"}))
    assert "tv" not in after and after["settings"]["tv.name"] == "Den TV"


def test_guest_invites_merge_into_the_guest_state():
    snap = owner_snapshot()
    invite = {"url": "https://cast.home.example/g#i=sample", "expires_at": "2026-12-21T23:00:00Z"}
    after = apply_event(snap, event(snap, "guest_invite", {"invite": invite}))
    assert after["guest"]["invite"] == invite
    assert after["guest"]["sessions"] == snap["guest"]["sessions"]
    snap.pop("guest")
    assert apply_event(snap, event(snap, "guest_invite", {"invite": None}))["guest"] == {"invite": None}


def test_transfers_are_added_then_updated():
    snap = owner_snapshot()
    other = {"transfer_id": "t-0", "name": "alpine-light.jpg", "state": "done", "done": 1}
    snap["transfers"] = [other]
    start = {"transfer_id": "t-1", "name": "italian-summer-03.jpg", "state": "receiving", "done": 0}
    after = apply_event(snap, event(snap, "transfer", start))
    assert after["transfers"] == [other, start]
    after = apply_event(after, event(after, "transfer", {"transfer_id": "t-1", "done": 1, "state": "done"}))
    assert after["transfers"] == [other, {**start, "done": 1, "state": "done"}]
    with pytest.raises(NeedsSnapshot):
        apply_event(after, event(after, "transfer", {"name": "no id"}))


def test_text_input_and_history_events_need_no_snapshot():
    snap = owner_snapshot()
    after = apply_event(snap, event(snap, "text_input", {"focused": True, "authorized": True, "label": None}))
    assert after["text_input"]["focused"] is True
    after = apply_event(after, event(after, "history", {"changed": True}))
    assert after["history"] == snap.get("history")


@pytest.mark.parametrize(
    "name, data",
    [("something_new", {"x": 1}), ("receiver", None), ("settings", []), ("pairing_offer", {"code": "Z"})],
)
def test_an_unknown_event_or_shape_needs_a_snapshot(name, data):
    snap = owner_snapshot()
    with pytest.raises(NeedsSnapshot, match="cannot apply event"):
        apply_event(snap, event(snap, name, data))
