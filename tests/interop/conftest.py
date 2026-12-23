"""Mirroring against a real libwebrtc sender: Chromium (Playwright) plays the Android app.

A manual suite, like the web app's Playwright suites: it needs a Chromium build and runs in the
container that ``tests/interop/run.sh`` builds. It reuses the acceptance harness of ``tests/e2e``
(the real ``couchloom-castd`` with its real plugins, private HOME, XDG folders and bus). Without
Playwright or its Chromium every test here is skipped with the reason.
"""

import importlib.util
import os
import sys
from pathlib import Path

import pytest

E2E = Path(__file__).resolve().parents[1] / "e2e"
sys.path.insert(0, str(E2E))

_spec = importlib.util.spec_from_file_location("e2e_conftest", E2E / "conftest.py")
e2e = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(e2e)

private_env = e2e.private_env
world = e2e.world


def missing() -> str | None:
    reason = e2e.missing()
    if reason:
        return reason
    if importlib.util.find_spec("playwright") is None:
        return "needs Playwright for Python and its Chromium (tests/interop/run.sh)"
    return None


def pytest_collection_modifyitems(config, items):
    reason = missing()
    if reason is None:
        return
    if os.environ.get("CI"):
        raise pytest.UsageError(f"libwebrtc interoperability tests cannot run: {reason}")
    for item in items:
        item.add_marker(pytest.mark.skip(reason=reason))
