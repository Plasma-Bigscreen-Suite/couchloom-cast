"""Couchside and Stremio TV from inside the Flatpak, through Bigscreen Bridge.

On the host the TV app finds the other Bigscreen apps by their desktop files and starts them with
``kstart``/``gtk-launch`` (``model.py``). Inside the Flatpak neither works: the host's desktop
files and launchers are not in the sandbox. Instead of a hole to run host commands
(``flatpak-spawn --host`` behind ``org.freedesktop.Flatpak``), the app asks the bridge, which
already owns launching and focusing the TV apps: ``org.bigscreen.Bridge.Control.Execute`` on the
session bus with ``get_state`` (which apps are installed) and ``focus`` (start or raise one by its
fixed id, never a command). The manifest's ``--talk-name=org.bigscreen.Bridge`` is all it needs.

Request and reply are the bridge's JSON envelope (``bigscreen-bridge`` ``docs/protocol.md``):
``{"id", "command", "app"?}`` → ``{"id", "ok": true, "result"}`` or ``{"id", "ok": false, "error"}``.
"""

from __future__ import annotations

import json
import time
import uuid
from collections.abc import Callable

NAME = "org.bigscreen.Bridge"
PATH = "/org/bigscreen/Bridge"
INTERFACE = "org.bigscreen.Bridge.Control"
STATE_TIMEOUT_MS = 1500  # the bridge answers get_state within about a second
FOCUS_TIMEOUT_MS = 30_000  # a cold launch waits for the app's window (25 s in the bridge)
CACHE_SECONDS = 10.0

Reply = Callable[[dict], None]


def parse_reply(text: object) -> dict:
    """The bridge's reply as a dict; anything unreadable is a refusal."""
    try:
        data = json.loads(text) if isinstance(text, str) else None
    except ValueError:
        data = None
    if not isinstance(data, dict):
        return {"ok": False, "error": {"code": "unavailable", "message": "Bigscreen Bridge did not answer"}}
    return data


def installed_apps(reply: dict) -> set[str]:
    """The ids of the installed apps in a ``get_state`` reply."""
    result = reply.get("result") if reply.get("ok") else None
    apps = result.get("apps") if isinstance(result, dict) else None
    return {
        app["id"]
        for app in apps or []
        if isinstance(app, dict) and isinstance(app.get("id"), str) and app.get("installed") is True
    }


class DBusBridge:
    """``Control.Execute`` over QtDBus: a short blocking call for state, an asynchronous one for
    ``focus`` (a cold launch takes seconds; the window must not freeze meanwhile). ``bus`` is the
    session bus unless a test gives another connection."""

    def __init__(self, bus=None) -> None:
        self._bus = bus
        self._watchers: set = set()

    def _connection(self):
        if self._bus is None:
            from PySide6.QtDBus import QDBusConnection

            self._bus = QDBusConnection.sessionBus()
        return self._bus if self._bus.isConnected() else None

    @staticmethod
    def _message(request: dict):
        from PySide6.QtDBus import QDBusMessage

        message = QDBusMessage.createMethodCall(NAME, PATH, INTERFACE, "Execute")
        message.setArguments([json.dumps(request)])
        return message

    def call(self, request: dict) -> dict:
        from PySide6.QtDBus import QDBus, QDBusMessage

        bus = self._connection()
        if bus is None:
            return parse_reply(None)
        reply = bus.call(self._message(request), QDBus.CallMode.Block, STATE_TIMEOUT_MS)
        if reply.type() != QDBusMessage.MessageType.ReplyMessage or not reply.arguments():
            return parse_reply(None)
        return parse_reply(reply.arguments()[0])

    def call_async(self, request: dict, done: Reply) -> bool:
        from PySide6.QtDBus import QDBusPendingCallWatcher

        bus = self._connection()
        if bus is None:
            return False
        watcher = QDBusPendingCallWatcher(bus.asyncCall(self._message(request), FOCUS_TIMEOUT_MS))
        self._watchers.add(watcher)

        def finished(w) -> None:
            self._watchers.discard(w)
            arguments = [] if w.isError() else w.reply().arguments()
            done(parse_reply(arguments[0] if arguments else None))
            w.deleteLater()

        watcher.finished.connect(finished)
        return True


class BridgeApps:
    """Which TV apps are installed, and starting one, through the bridge."""

    def __init__(self, bridge=None, clock: Callable[[], float] = time.monotonic) -> None:
        self._bridge = bridge if bridge is not None else DBusBridge()
        self._clock = clock
        self._installed: set[str] = set()
        self._checked_at: float | None = None

    def installed(self, app: str) -> bool:
        now = self._clock()
        if self._checked_at is None or now - self._checked_at > CACHE_SECONDS:
            reply = self._bridge.call({"id": str(uuid.uuid4()), "command": "get_state"})
            self._installed = installed_apps(reply)
            self._checked_at = now
        return app in self._installed

    def launch(self, app: str, failed: Callable[[], None]) -> bool:
        """Ask the bridge to start or raise ``app``; ``failed`` runs if it says no. False when
        the request could not be sent at all (no session bus)."""

        def done(reply: dict) -> None:
            if not reply.get("ok"):
                failed()

        return self._bridge.call_async({"id": str(uuid.uuid4()), "command": "focus", "app": app}, done)
