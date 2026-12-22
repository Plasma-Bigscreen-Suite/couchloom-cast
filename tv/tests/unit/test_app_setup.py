"""The app's start-up decisions: arguments, the 1280 x 720 plane, colours and motion."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from couchloom_cast_tv import app as tv_app
from couchloom_cast_tv.app import (
    accessible_system_theme,
    apply_colors,
    design_scale,
    fixture_clock,
    parse_args,
    reduced_motion,
)


@pytest.mark.parametrize(
    "height, factor", [(720, 1.0), (1080, 1.5), (2160, 3.0), (730, 1.0), (0, 1.0), (-1, 1.0), (768, 1.0667)]
)
def test_design_scale_gives_the_1280_by_720_plane(height, factor):
    assert design_scale(height) == factor


def test_reduced_motion_from_flag_and_environment(monkeypatch):
    monkeypatch.delenv("COUCHLOOM_CAST_REDUCED_MOTION", raising=False)
    assert not reduced_motion(parse_args([]))
    assert reduced_motion(parse_args(["--reduced-motion"]))
    monkeypatch.setenv("COUCHLOOM_CAST_REDUCED_MOTION", "1")
    assert reduced_motion(parse_args([]))


def test_surface_flag_with_or_without_a_kind():
    assert parse_args(["--surface"]).surface == "any"
    assert parse_args(["--surface", "incoming_cast"]).surface == "incoming_cast"
    assert parse_args([]).surface is None


def test_the_other_flags():
    args = parse_args(["--socket", "/run/sample.sock", "--windowed", "--debug-focus"])
    assert (args.socket, args.windowed, args.debug_focus) == ("/run/sample.sock", True, True)
    assert args.fixture is None and args.screen is None
    with pytest.raises(SystemExit):
        parse_args(["--no-such-flag"])


def test_the_fixture_clock_is_utc_unless_it_says_otherwise():
    assert fixture_clock({}) == datetime(2026, 12, 21, 20, 42, tzinfo=UTC)
    assert fixture_clock({"clock": "2026-12-20T09:05:00Z"}) == datetime(2026, 12, 20, 9, 5, tzinfo=UTC)
    local = fixture_clock({"clock": "2026-12-20T09:05:00+02:00"})
    assert local.utcoffset() == timedelta(hours=2) and local.hour == 9


# -- the one restart that gives the 1280 x 720 plane -------------------------------------------------


class Size:
    def __init__(self, height: int) -> None:
        self._height = height

    def height(self) -> int:
        return self._height


class Screen:
    def __init__(self, height: int) -> None:
        self._height = height

    def size(self) -> Size:
        return Size(self._height)


class FakeApp:
    """Only what _maybe_rescale and accessible_system_theme read from a QGuiApplication."""

    def __init__(self, screen_height: int | None = 1080, hints=None) -> None:
        self.screen_height = screen_height
        self.hints = hints

    def primaryScreen(self):
        return None if self.screen_height is None else Screen(self.screen_height)

    def styleHints(self):
        if isinstance(self.hints, Exception):
            raise self.hints
        return self.hints


@pytest.fixture
def rescale_env(monkeypatch):
    """A session on a real display (not offscreen) with no scale chosen yet; execv is recorded."""
    for name in ("QT_SCALE_FACTOR", "COUCHLOOM_CAST_SCALE"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("QT_QPA_PLATFORM", "wayland")
    calls: list[tuple] = []
    monkeypatch.setattr(tv_app.os, "execv", lambda *args: calls.append(args))
    return calls


def test_rescale_restarts_once_with_the_design_scale(rescale_env, monkeypatch):
    monkeypatch.setattr(tv_app.sys, "argv", ["couchloom-cast", "--windowed"])
    assert tv_app._maybe_rescale(FakeApp(2160)) is True
    assert rescale_env == [
        (tv_app.sys.executable, [tv_app.sys.executable, "-m", "couchloom_cast_tv", "--windowed"])
    ]
    assert tv_app.os.environ["QT_SCALE_FACTOR"] == "3.0"
    assert tv_app.os.environ["COUCHLOOM_CAST_SCALE"] == "off"  # the restarted app does not again


@pytest.mark.parametrize(
    "env, height",
    [
        ({"QT_SCALE_FACTOR": "2"}, 2160),  # the person chose a scale
        ({"COUCHLOOM_CAST_SCALE": "off"}, 2160),  # already restarted, or turned off
        ({"QT_QPA_PLATFORM": "offscreen"}, 2160),  # tests and pictures
        ({}, None),  # no screen
        ({}, 720),  # already the design plane
    ],
)
def test_rescale_does_nothing_when_not_needed(rescale_env, monkeypatch, env, height):
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    assert tv_app._maybe_rescale(FakeApp(height)) is False
    assert rescale_env == []


# -- high-contrast themes keep their colours -----------------------------------------------------------


class Accessibility:
    def __init__(self, preference) -> None:
        self.preference = preference

    def contrastPreference(self):
        return self.preference


class Hints:
    def __init__(self, preference) -> None:
        self._accessibility = Accessibility(preference)

    def accessibility(self):
        return self._accessibility


@pytest.fixture
def config_home(tmp_path, monkeypatch):
    monkeypatch.delenv("COUCHLOOM_CAST_SYSTEM_COLORS", raising=False)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    return tmp_path


def test_the_environment_asks_for_system_colours(monkeypatch):
    monkeypatch.setenv("COUCHLOOM_CAST_SYSTEM_COLORS", "1")
    assert accessible_system_theme(FakeApp(hints=RuntimeError("never asked")))


def test_qt_high_contrast_preference(config_home):
    from PySide6.QtCore import Qt

    assert accessible_system_theme(FakeApp(hints=Hints(Qt.ContrastPreference.HighContrast)))
    assert not accessible_system_theme(FakeApp(hints=Hints(Qt.ContrastPreference.NoPreference)))


@pytest.mark.parametrize("hints", [object(), RuntimeError("an older Qt")], ids=["no-hint", "error"])
def test_without_a_contrast_preference_kdeglobals_decides(config_home, hints):
    assert not accessible_system_theme(FakeApp(hints=hints))  # no kdeglobals
    (config_home / "kdeglobals").write_text("[General]\nColorScheme=BreezeDark\n", encoding="utf-8")
    assert not accessible_system_theme(FakeApp(hints=hints))
    (config_home / "kdeglobals").write_text("[General]\nColorScheme=BreezeHighContrast\n", encoding="utf-8")
    assert accessible_system_theme(FakeApp(hints=hints))


def test_kdeglobals_in_the_home_folder_without_xdg_config_home(tmp_path, monkeypatch):
    monkeypatch.delenv("COUCHLOOM_CAST_SYSTEM_COLORS", raising=False)
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    monkeypatch.setenv("HOME", str(tmp_path))
    (tmp_path / ".config").mkdir()
    (tmp_path / ".config" / "kdeglobals").write_text("ColorScheme=Contrast\n", encoding="utf-8")
    assert accessible_system_theme(FakeApp(hints=object()))


def test_the_couchloom_scheme_is_applied(qapp, config_home):
    from PySide6.QtGui import QColor, QPalette

    assert apply_colors(qapp) is True
    assert qapp.property("KDE_COLOR_SCHEME_PATH") == str(tv_app.SCHEME)
    assert tv_app.SCHEME.is_file()
    palette = qapp.palette()
    assert palette.color(QPalette.ColorRole.Window) == QColor("#0C1118")
    assert palette.color(QPalette.ColorRole.Highlight) == QColor("#8AF0D3")
    disabled = palette.color(QPalette.ColorGroup.Disabled, QPalette.ColorRole.Text)
    assert disabled == QColor("#B4C1CD")


def test_an_accessible_theme_keeps_its_own_colours(qapp, monkeypatch):
    monkeypatch.setenv("COUCHLOOM_CAST_SYSTEM_COLORS", "1")
    before = qapp.palette()
    assert apply_colors(qapp) is False
    assert qapp.palette() == before
