"""The real ``mpv`` and ``ffmpeg``: present, or every test here is skipped locally (an error in CI)."""

from __future__ import annotations

import os
import shutil

import pytest

MISSING = [tool for tool in ("mpv", "ffmpeg") if shutil.which(tool) is None]


def pytest_collection_modifyitems(config, items):
    if not MISSING:
        return
    reason = f"needs {' and '.join(MISSING)} (apt: mpv ffmpeg)"
    if os.environ.get("CI"):
        raise pytest.UsageError(f"the media integration tests cannot run: {reason}")
    here = os.path.dirname(__file__)
    for item in items:
        if str(item.fspath).startswith(here):
            item.add_marker(pytest.mark.skip(reason=reason))
