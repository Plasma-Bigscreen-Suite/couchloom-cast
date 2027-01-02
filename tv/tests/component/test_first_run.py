"""The first start on a TV: a fake receiver, because a fixture opens only the screen it is asked for."""

from __future__ import annotations

from conftest import owner_snapshot, pump
from fake_receiver import FakeReceiver
from test_mirror import Live


def test_the_first_run_has_the_keys_and_home_after_it(qapp, tmp_path):
    snap = owner_snapshot()
    snap["settings"]["setup.done"] = False
    receiver = FakeReceiver(tmp_path / "ui.sock", snap)
    app = Live(receiver)

    def has_the_keys(page: str) -> bool:
        item = app.window.activeFocusItem()
        while item is not None and item.objectName() != page:
            item = item.parentItem()
        return item is not None

    assert pump(3, lambda: has_the_keys("welcomePage"))
    app.window.closeTop()
    assert pump(3, lambda: has_the_keys("homePage"))
    assert app.window.activeFocusItem().objectName() == "pairButton"
    app.close()
    receiver.close()
