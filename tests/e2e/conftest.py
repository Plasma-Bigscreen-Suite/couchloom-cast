"""End-to-end acceptance (docs/TEST-PLAN.md scenarios 1-6) against the real receiver process.

Needs the workspace packages installed (protocol, receiver, adapters, media, integrations) and a
``dbus-daemon`` (Linux). What is missing is skipped with the reason; under ``CI`` it fails.
Every test gets a private HOME and XDG folders, a private bus and its own receiver; nothing here
reads the session bus, the display or the machine's services.
"""

import importlib.util
import os
import shutil
import sys
import tempfile
from pathlib import Path

import pytest

HERE = Path(__file__).parent
sys.path.insert(0, str(HERE))

NEEDED = {
    "couchloom_protocol": "protocol/",
    "couchloom_receiver": "receiver/ (couchloom-castd)",
    "couchloom_media": "media/",
    "couchloom_adapters": "adapters/ and its wire-level fakes",
    "couchloom_integrations": "integrations/",
}


def missing() -> str | None:
    absent = [where for module, where in NEEDED.items() if importlib.util.find_spec(module) is None]
    if absent:
        return "not installed: " + ", ".join(absent)
    if shutil.which("dbus-daemon") is None:
        return "needs dbus-daemon (Linux)"
    return None


def pytest_collection_modifyitems(config, items):
    reason = missing()
    if reason is None:
        return
    if os.environ.get("CI"):
        raise pytest.UsageError(f"end-to-end tests cannot run: {reason}")
    for item in items:
        item.add_marker(pytest.mark.skip(reason=reason))


@pytest.fixture(autouse=True)
def private_env(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir(mode=0o700)
    monkeypatch.setenv("HOME", str(home))
    for name in ("XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_CACHE_HOME", "XDG_STATE_HOME"):
        path = home / name.lower()
        path.mkdir(mode=0o700)
        monkeypatch.setenv(name, str(path))
    runtime = Path(tempfile.mkdtemp(prefix="cle2e-", dir="/tmp"))  # socket paths stay short
    runtime.chmod(0o700)
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(runtime))
    for name in ("DBUS_SESSION_BUS_ADDRESS", "DISPLAY", "WAYLAND_DISPLAY"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    yield
    shutil.rmtree(runtime, ignore_errors=True)


@pytest.fixture
async def world(tmp_path, request):
    """The television; ``@pytest.mark.receiver(ask_timeout=1.5)`` sets receiver.json keys."""
    from harness.world import start_world, stop_world

    marker = request.node.get_closest_marker("receiver")
    started = await start_world(tmp_path, receiver_config=dict(marker.kwargs) if marker else None)
    try:
        yield started
    finally:
        await stop_world(started)
    from couchloom_adapters.testing import fixtures as fx

    secrets = [started.apps.token, fx.MA_TOKEN, fx.IMMICH_KEY, *started.secrets()]
    leaked = [s for s in secrets if s and s in started.log()]
    assert not leaked, "a token or cookie reached the receiver's log"
    # The receiver's whole log: no signed URL, private path, LAN name or address (AGENTS.md).
    sys.path.insert(0, str(HERE.parents[1] / "packaging" / "checks"))
    import privacy

    findings = privacy.scan_text(started.log(), "couchloom-castd log")
    assert not findings, "\n".join(map(str, findings))


def pytest_configure(config):
    config.addinivalue_line("markers", "receiver(**keys): receiver.json for this test's television")
