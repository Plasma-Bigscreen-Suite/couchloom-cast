"""The slideshow with a receiver that comes and goes: a fake one, as a fixture has none."""

from __future__ import annotations

from conftest import pump
from fake_receiver import FakeReceiver
from test_mirror import Live, snapshot
from test_ui import within


def test_a_receiver_that_starts_again_has_no_photos(qapp, tmp_path):
    photos = snapshot("photos")
    receiver = FakeReceiver(tmp_path / "ui.sock", photos)
    app = Live(receiver)
    assert pump(3, lambda: app.focus_name() == "playPausePhotos")
    receiver.close()
    assert pump(3, lambda: app.model.connection != "online")
    after = {**photos, "photos": None, "now_playing": None, "session_id": "another", "revision": 1}
    receiver = FakeReceiver(tmp_path / "ui.sock", after)
    assert pump(15, lambda: app.model.connection == "online")
    assert pump(3, lambda: within(app, "slideshowEmpty"))
    for key in ("right", "left", "down", "up"):
        app.press(key)
        assert within(app, "slideshowEmpty")
    app.press("ok", settle=1)
    assert within(app, "homePage")
    # cast again: the page is there before its photos are
    receiver.event("now_playing", {**photos["now_playing"], "item_id": "another"})
    assert pump(3, lambda: within(app, "slideshowEmpty"))
    receiver.event("photos", photos["photos"])
    assert pump(3, lambda: app.focus_name() == "playPausePhotos")
    assert not [m for m in receiver.received if m["command"].startswith("photos.")]
    app.close()
    receiver.close()
