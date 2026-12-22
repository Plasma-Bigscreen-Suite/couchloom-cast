"""A stand-in for Bigscreen Bridge's Control interface on the private session bus (tools/tv-run.sh):
``org.bigscreen.Bridge`` at ``/org/bigscreen/Bridge``, ``Control.Execute(s) -> s``.

    python3 fake_bridge.py LOG

Answers ``get_state`` with Couchside installed and Stremio TV not, ``focus`` with ok for an
installed app and ``not_found`` otherwise, and appends every request to LOG (one JSON per line).
Prints ``ready`` once the name is owned.
"""

from __future__ import annotations

import json
import sys

from PySide6.QtCore import ClassInfo, QCoreApplication, QObject, Slot
from PySide6.QtDBus import QDBusConnection

INSTALLED = {"couchside": True, "stremio": False}


@ClassInfo({"D-Bus Interface": "org.bigscreen.Bridge.Control"})
class Control(QObject):
    def __init__(self, log: str) -> None:
        super().__init__()
        self.log = log

    @Slot(str, result=str)
    def Execute(self, request: str) -> str:
        data = json.loads(request)
        with open(self.log, "a", encoding="utf-8") as log:
            log.write(json.dumps(data) + "\n")
        if data["command"] == "get_state":
            apps = [{"id": app, "installed": on} for app, on in INSTALLED.items()]
            return json.dumps({"id": data["id"], "ok": True, "result": {"apps": apps}})
        if INSTALLED.get(data.get("app")):
            return json.dumps({"id": data["id"], "ok": True, "result": {"focused": data["app"]}})
        error = {"code": "not_found", "message": "Not installed"}
        return json.dumps({"id": data["id"], "ok": False, "error": error})


def main() -> int:
    app = QCoreApplication(sys.argv[:1])
    bus = QDBusConnection.sessionBus()
    control = Control(sys.argv[1])
    assert bus.registerObject("/org/bigscreen/Bridge", control, QDBusConnection.RegisterOption.ExportAllSlots)
    assert bus.registerService("org.bigscreen.Bridge"), bus.lastError().message()
    print("ready", flush=True)
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
