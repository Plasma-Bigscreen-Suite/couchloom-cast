"""`couchloom-cast`: the Couchloom Cast window for Plasma Bigscreen (PySide6 + KDE Bigscreen UI)."""

from __future__ import annotations

import argparse
import logging
import os
import sys
from datetime import UTC, datetime
from pathlib import Path

from .sandbox import config_home, ensure_receiver, flatpak_id

APP_ID = "couchloom-cast"  # the desktop entry packaging installs (couchloom-cast.desktop)
QML_DIR = Path(__file__).parent / "qml"
SCHEME = Path(__file__).parent / "colors" / "CouchloomCast.colors"
DESIGN_HEIGHT = 720  # the screens are composed on a 1280 x 720 logical plane


def desktop_file_name() -> str:
    """The desktop entry the window belongs to: ``couchloom-cast``, or inside the Flatpak its app
    id (the Flatpak's entry is ``<app id>.desktop``), so the TV shows the right name and icon."""
    return flatpak_id() or APP_ID


def _socket_answers(path: Path) -> bool:
    from PySide6.QtNetwork import QLocalSocket

    probe = QLocalSocket()
    probe.connectToServer(str(path))
    answered = probe.waitForConnected(1000)
    probe.abort()
    return answered


def _start_detached(program: str, args: list[str]) -> bool:
    from PySide6.QtCore import QProcess

    return QProcess.startDetached(program, args)[0]


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="couchloom-cast", description="Couchloom Cast on the TV")
    parser.add_argument(
        "--socket", help="the receiver's local UI socket (default: $XDG_RUNTIME_DIR/couchloom-cast/ui.sock)"
    )
    parser.add_argument("--fixture", help="render a fixture snapshot (tests only, COUCHLOOM_CAST_TEST=1)")
    parser.add_argument("--screen", help="open this screen first (fixture mode only), e.g. T07")
    parser.add_argument(
        "--surface",
        nargs="?",
        const="any",
        metavar="KIND",
        help="started by the receiver to show a decision (incoming_cast, pairing_request, match,"
        " recovery or mirror): only the decision surface opens, and the app quits after it; or photos,"
        " for which the app's window opens",
    )
    parser.add_argument("--windowed", action="store_true", help="a 1280x720 window instead of full screen")
    parser.add_argument("--debug-focus", action="store_true", help="log every focus change")
    parser.add_argument(
        "--reduced-motion",
        action="store_true",
        help="no animation (also COUCHLOOM_CAST_REDUCED_MOTION=1 or the system setting)",
    )
    return parser.parse_args(argv)


def design_scale(screen_height: float) -> float:
    """QT_SCALE_FACTOR that makes the screen DESIGN_HEIGHT logical units tall (1 when close)."""
    if screen_height <= 0:
        return 1.0
    factor = screen_height / DESIGN_HEIGHT
    return 1.0 if abs(factor - 1.0) < 0.03 else round(factor, 4)


def _maybe_rescale(app) -> bool:
    """Restart once with a scale that gives the 1280 x 720 plane, unless one is set already."""
    if os.environ.get("QT_SCALE_FACTOR") or os.environ.get("COUCHLOOM_CAST_SCALE") == "off":
        return False
    if os.environ.get("QT_QPA_PLATFORM", "").startswith("offscreen"):
        return False
    screen = app.primaryScreen()
    if screen is None:
        return False
    factor = design_scale(screen.size().height())
    if factor == 1.0:
        return False
    os.environ["QT_SCALE_FACTOR"] = str(factor)
    os.environ["COUCHLOOM_CAST_SCALE"] = "off"
    os.execv(sys.executable, [sys.executable, "-m", "couchloom_cast_tv", *sys.argv[1:]])
    return True  # not reached


def accessible_system_theme(app) -> bool:
    """True when the person chose a high-contrast system theme: then its colours win."""
    if os.environ.get("COUCHLOOM_CAST_SYSTEM_COLORS") == "1":
        return True
    try:
        from PySide6.QtCore import Qt

        hints = app.styleHints()
        accessibility = getattr(hints, "accessibility", None)
        if accessibility is not None:
            preference = accessibility().contrastPreference()
            if preference == Qt.ContrastPreference.HighContrast:
                return True
    except Exception:  # older Qt: no contrast preference to read
        pass
    kdeglobals = config_home() / "kdeglobals"
    try:
        text = kdeglobals.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return False
    return any(line.startswith("ColorScheme=") and "contrast" in line.lower() for line in text.splitlines())


def apply_colors(app) -> bool:
    """Use the Couchloom Cast colour scheme for every KDE control, unless an accessible system
    theme is in use. Returns whether the scheme was applied."""
    if accessible_system_theme(app):
        return False
    from PySide6.QtGui import QColor, QPalette

    app.setProperty("KDE_COLOR_SCHEME_PATH", str(SCHEME))
    palette = QPalette()
    roles = {
        QPalette.ColorRole.Window: "#0C1118",
        QPalette.ColorRole.WindowText: "#F5F8FA",
        QPalette.ColorRole.Base: "#111821",
        QPalette.ColorRole.AlternateBase: "#1C2630",
        QPalette.ColorRole.Text: "#F5F8FA",
        QPalette.ColorRole.Button: "#1C2630",
        QPalette.ColorRole.ButtonText: "#F5F8FA",
        QPalette.ColorRole.Highlight: "#8AF0D3",
        QPalette.ColorRole.HighlightedText: "#092920",
        QPalette.ColorRole.ToolTipBase: "#1C2630",
        QPalette.ColorRole.ToolTipText: "#F5F8FA",
        QPalette.ColorRole.PlaceholderText: "#B4C1CD",
        QPalette.ColorRole.Link: "#BAB5FF",
        QPalette.ColorRole.LinkVisited: "#BAB5FF",
        QPalette.ColorRole.BrightText: "#FFCD99",
    }
    for role, colour in roles.items():
        palette.setColor(role, QColor(colour))
    for role in (QPalette.ColorRole.WindowText, QPalette.ColorRole.Text, QPalette.ColorRole.ButtonText):
        palette.setColor(QPalette.ColorGroup.Disabled, role, QColor("#B4C1CD"))
    app.setPalette(palette)
    return True


def reduced_motion(args: argparse.Namespace) -> bool:
    """Whether to drop animation: the flag, the environment, or (in QML) the system's own setting."""
    return (
        bool(getattr(args, "reduced_motion", False)) or os.environ.get("COUCHLOOM_CAST_REDUCED_MOTION") == "1"
    )


def fixture_clock(snapshot: dict) -> datetime:
    """The fixture's frozen clock (8:42 PM in the pictures), as UTC."""
    text = snapshot.get("clock") or "2026-12-21T20:42:00"
    moment = datetime.fromisoformat(text.replace("Z", "+00:00"))
    return moment if moment.tzinfo else moment.replace(tzinfo=UTC)


def build(args: argparse.Namespace):
    """Create the application, model and engine; returns (app, engine, model, backend)."""
    from PySide6.QtGui import QGuiApplication, QIcon
    from PySide6.QtQml import QQmlApplicationEngine
    from PySide6.QtQuickControls2 import QQuickStyle

    from .fixture import FixtureBackend, artwork_dir, load_fixture
    from .images import ArtProvider, ArtStore, QrProvider
    from .localized import Localized
    from .model import CastModel
    from .uisocket import SocketBackend
    from .windowwatch import WindowWatch

    app = QGuiApplication.instance() or QGuiApplication(sys.argv[:1])
    app.setApplicationName("couchloom-cast")
    app.setApplicationDisplayName("Couchloom Cast")
    app.setOrganizationDomain("couchloom.org")
    app.setDesktopFileName(desktop_file_name())
    app.setWindowIcon(QIcon(str(Path(__file__).parent / "data" / "couchloom-cast.svg")))
    if not os.environ.get("QT_QUICK_CONTROLS_STYLE"):
        QQuickStyle.setStyle("org.kde.desktop")
    themed = apply_colors(app)

    if args.fixture:
        snapshot = load_fixture(args.fixture)
        backend = FixtureBackend(snapshot)
        model = CastModel(
            backend,
            fixture_mode=True,
            clock=fixture_clock(snapshot),
            art_store=ArtStore(artwork_dir(args.fixture)),
        )
    else:
        backend = SocketBackend(Path(args.socket) if args.socket else None)
        model = CastModel(backend)
        if ensure_receiver(backend.path, _socket_answers, _start_detached):
            logging.getLogger(__name__).info("Started the receiver (couchloom-castd)")

    engine = QQmlApplicationEngine()
    localized = Localized(engine)
    engine.rootContext().setContextObject(localized)
    engine.rootContext().setContextProperty("cast", model)
    windows = WindowWatch(engine)
    engine.rootContext().setContextProperty("windowWatch", windows)
    engine.rootContext().setContextProperty("startScreen", args.screen if args.fixture else "")
    engine.rootContext().setContextProperty("appColors", themed)
    engine.rootContext().setContextProperty("debugFocus", bool(args.debug_focus))
    engine.rootContext().setContextProperty("windowed", bool(args.windowed))
    engine.rootContext().setContextProperty("reducedMotionSetting", reduced_motion(args))
    engine.rootContext().setContextProperty("surfaceOnly", bool(args.surface))
    engine.addImageProvider("qr", QrProvider())
    engine.addImageProvider("art", ArtProvider(model._art))
    engine._keep = (localized, model, backend, windows)  # owned by Python; keep alive with the engine
    return app, engine, model, backend


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(
        level=os.environ.get("COUCHLOOM_CAST_LOG", "INFO"), format="%(levelname)s %(name)s: %(message)s"
    )
    args = parse_args(sys.argv[1:] if argv is None else argv)
    from PySide6.QtGui import QGuiApplication

    from .fixture import FixtureRefused

    probe = QGuiApplication.instance() or QGuiApplication(sys.argv[:1])
    _maybe_rescale(probe)
    try:
        app, engine, model, _backend = build(args)
    except FixtureRefused as why:
        print(f"couchloom-cast: {why}", file=sys.stderr)
        return 2
    engine.load(str(QML_DIR / "Main.qml"))
    if not engine.rootObjects():
        return 1
    apply_colors(app)  # again: the library's scheme manager may have changed it outside Plasma
    model.start()
    return app.exec()
