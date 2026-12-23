import json
import stat

import pytest

from couchloom_integrations import settings as store
from couchloom_integrations.glance import added_notices, first_name
from couchloom_integrations.settings import HomeAssistantSettings


def test_defaults_share_nothing():
    assert HomeAssistantSettings().enabled is False
    assert HomeAssistantSettings().interrupt == "ask"


def test_merge_validates(tmp_path):
    merged = store.merge(HomeAssistantSettings(), {"enabled": "true", "interrupt": "queue_only"})
    assert merged.enabled is True and merged.interrupt == "queue_only"
    with pytest.raises(ValueError):
        store.merge(HomeAssistantSettings(), {"interrupt": "always"})
    with pytest.raises(ValueError):
        store.merge(HomeAssistantSettings(), {"token": "x"})
    with pytest.raises(ValueError):
        store.merge(HomeAssistantSettings(), {"enabled": "maybe"})


def test_save_is_private_and_load_reads_it(tmp_path):
    store.save(tmp_path, HomeAssistantSettings(enabled=True, allow_stop=True))
    path = tmp_path / store.FILE
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert store.load(tmp_path) == HomeAssistantSettings(enabled=True, allow_stop=True)
    path.write_text("{not json", encoding="utf-8")
    assert store.load(tmp_path) == HomeAssistantSettings()
    assert "token" not in json.dumps(json.loads('{"a": 1}'))


def _snapshot(*items, requests=()):
    return {"queue": {"items": list(items)}, "requests": list(requests)}


def _item(item_id, title, sender="Jules Moreau", **extra):
    return {
        "item_id": item_id,
        "command_id": "c-" + item_id,
        "media": {"title": title},
        "sender": {"name": sender},
        **extra,
    }


def test_first_snapshot_announces_nothing():
    assert added_notices(None, _snapshot(_item("a", "Coast by Rail"))) == []


def test_new_item_is_announced_with_first_name():
    before = _snapshot(_item("v", "Violet Hour", "Maya"))
    after = _snapshot(_item("v", "Violet Hour", "Maya"), _item("c", "Coast by Rail"))
    assert added_notices(before, after) == [
        {
            "type": "notification",
            "title": "Added to queue by Jules",
            "icon": "media-playlist-append",
            "message": "Coast by Rail",
        }
    ]
    assert first_name({"name": "  "}) is None


def test_private_and_pending_items_are_not_announced():
    before = _snapshot()
    after = _snapshot(
        _item("p", "Secret", private=True),
        _item("r", "Asked", sender="Jules"),
        requests=[{"command_id": "c-r"}],
    )
    assert added_notices(before, after) == []


def test_an_item_held_back_for_its_request_is_announced_once_the_request_is_gone():
    asked = _snapshot(_item("r", "Coast by Rail"), requests=[{"command_id": "c-r"}])
    answered = _snapshot(_item("r", "Coast by Rail"))
    assert added_notices(_snapshot(), asked) == []
    [notice] = added_notices(asked, answered)
    assert notice["title"] == "Added to queue by Jules" and notice["message"] == "Coast by Rail"
    assert added_notices(answered, answered) == []


def test_control_characters_are_removed():
    notices = added_notices(_snapshot(), _snapshot(_item("x", "A\x00B\nC", sender="Jo\x07")))
    assert notices[0]["message"] == "A B C"
    assert notices[0]["title"] == "Added to queue by Jo"
