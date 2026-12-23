# Couchloom Cast on the TV

The Plasma Bigscreen app for Couchloom Cast, written in PySide6 and QML on KDE Bigscreen UI
(`org.kde.bigscreen.ui`, pinned commit `ef7d939b8de6485ae2a64a7bce21182cd7991df6`). It is
driven with the remote's D-pad, OK and Back only.

The app holds no state of its own. It connects to the receiver's local socket
`$XDG_RUNTIME_DIR/couchloom-cast/ui.sock` (newline-delimited JSON, `protocol/CONTRACT.md` §8):

- **Model.** It shows the owner snapshot, applies the events that follow and sends commands.
- **Times.** The receiver works in seconds. The model turns them into the milliseconds that
  `PlayerOverlay` uses once, and turns a seek back into seconds once.
- **Decisions.** When the receiver raises a decision (incoming cast T05, pairing T17, movie
  match T08, recovery T20), it appears on a layer-shell overlay above whatever is playing.
- **Mirroring.** A phone's screen (T12) fills the TV. The app keeps the remote's keys on a clear
  overlay over it and shows its controls only for a moment (`docs/SCREENS.md`, "Mirroring and the
  remote").

See `docs/SCREENS.md` (screen index, states, intentional differences) and `docs/COMPONENTS.md`
(the KDE Bigscreen UI types per screen, and every custom piece with its reason).

## Run

```sh
couchloom-cast                        # full screen; connects to the receiver
couchloom-cast --windowed             # a 1280 x 720 window
couchloom-cast --socket PATH          # another receiver socket
couchloom-cast --surface [KIND]       # what the receiver runs to show a decision: only the
                                      # decision surface opens; the app quits when it is done
couchloom-cast --reduced-motion       # no animation (also COUCHLOOM_CAST_REDUCED_MOTION=1)
```

The window is laid out on a 1280 × 720 logical plane. On a 1080p TV the app restarts itself
once with `QT_SCALE_FACTOR=1.5`, and on 4K with `3`. Set `COUCHLOOM_CAST_SCALE=off` to keep the
system scale.

Reduced motion also follows the system's own animation setting. An accessible (high-contrast)
system colour scheme replaces the Couchloom Cast colours everywhere.

Sample screens, for tests and screenshots only (refused without the test switch; clock fixed at
8:42 PM):

```sh
COUCHLOOM_CAST_TEST=1 couchloom-cast --fixture household-owner --screen T07
```

## Requirements

- Python 3.12, PySide6 (6.8 or later) and KDE Frameworks 6 Kirigami, from the distribution:
  they must be built against the same Qt as KDE Bigscreen UI.
- KDE Bigscreen UI at the pinned commit, installed as the QML module `org.kde.bigscreen.ui`.
- `layer-shell-qt` (`org.kde.layershell`), so decisions can appear over other apps on Wayland.
  Without it, a stay-on-top window is used; a compositor may refuse to raise it over another
  full-screen app.
- `segno` (pip), for QR codes.

## Install

The suite installer (`packaging/install.sh`) installs this package and puts these in place:

- the command `~/.local/bin/couchloom-cast`;
- the desktop entry `couchloom-cast.desktop` (`packaging/desktop/`);
- the icon `couchloom-cast.svg` (from `src/couchloom_cast_tv/data/`) under
  `icons/hicolor/scalable/apps/`.

The app's Wayland app id is `couchloom-cast`, the same as the desktop entry, so the TV shows
the right name and icon. In the Flatpak (`packaging/flatpak/`) both are
`io.github.plasmabigscreensuite.CouchloomCast`; there the app finds the receiver's socket in the
Flatpak's shared runtime folder, starts the receiver with `flatpak-spawn` when nothing answers,
and checks and opens the other suite apps through Bigscreen Bridge.

By hand. The environment **must** be made with `--system-site-packages`: PySide6, Kirigami and
KDE Bigscreen UI come from the system (distribution packages), never from pip.

```sh
python3.12 -m venv --system-site-packages ~/.local/share/couchloom-cast/tv
~/.local/share/couchloom-cast/tv/bin/pip install ./tv
install -Dm644 ../packaging/desktop/couchloom-cast.desktop ~/.local/share/applications/couchloom-cast.desktop
install -Dm644 src/couchloom_cast_tv/data/couchloom-cast.svg \
    ~/.local/share/icons/hicolor/scalable/apps/couchloom-cast.svg
```

## Check on a clean machine

Before the first start, check that every QML import resolves against the system's Qt:

```sh
COUCHLOOM_CAST_TEST=1 QT_QPA_PLATFORM=offscreen python3.12 tools/qmlcheck.py
# 52/52 compile
```

If KDE Bigscreen UI or Kirigami is missing or built for another Qt, the app does not show a
blank screen. It opens a window that names the missing module and says how to install it.

## Tests

Tests never touch the machine's own session. `tools/tv-run.sh` gives each run its own `HOME`
and `XDG_*` folders, its own D-Bus session (`dbus-run-session`) and Qt's offscreen platform. It
runs at low priority and waits while the load average is above 4.

```sh
tools/tv-run.sh python3 -m pytest tests/unit tests/component     # no receiver needed
COUCHLOOM_CASTD=/path/to/couchloom-castd tools/tv-run.sh python3 -m pytest tests/integration
```

CI runs one level per job with coverage of `src` (`tools/ci-setup.sh [unit]`, then
`tools/ci-tests.sh unit|component|integration`). Unit and integration are one pytest process each.
At the component level every test of `test_ui.py` is a process of its own with its own private
session, four at a time, because PySide6 can abort when UI tests share a process. Together the
three levels cover every line of `src/couchloom_cast_tv`.

- `tests/unit`: pure logic on in-memory fakes. Time and unit conversion, scaling for 720p,
  1080p and 4K, high-contrast themes, applying events, the model on an in-memory backend
  (snapshots, events, commands, seeking in seconds, artwork), QR codes and pictures, i18n, and
  the fixture gate.
- `tests/component`: the model against a fake receiver on a real local socket (snapshot,
  events, command round trips, refusals, the position ticker, reconnecting and `hello`), the
  socket's framing and retries, `main` and `python -m couchloom_cast_tv`, starting other apps
  through fake `kstart`/`gtk-launch`, and the real app offscreen on KDE Bigscreen UI: D-pad walks
  of twelve screens with the focus ring checked against every clipping parent, Back and focus
  return, drawers and confirm dialogs, every decision surface, mirroring, long strings, right-to-left,
  reduced motion, and pictures at 720p, 1080p and 4K.
- `tests/integration`: the model and the app against the real `couchloom-castd --fixture` over
  `ui.sock`. Covers snapshot, `request.decide` and `pairing.decide` round trips, settings
  events, a receiver restart, the receiver's list shapes, artwork and history replay, and T05
  answered with OK in `--surface` mode, and mirroring ended with the remote.

Screens are rendered with GPU drawing in a nested compositor (`tools/tv-run-wayland.sh`, which
runs `kwin_wayland --virtual` with its own socket and the same private folders).

## Known limits

- **Pictures** come over the local socket (`art.get {path}` → base64 bytes). An older receiver
  that answers "Unknown command" gets placeholders instead.
- **History replay** (`history.replay {history_id, action}`): Play again and Add to queue on a
  history entry, and OK on a Recent casts card on Home. In the receiver's fixture mode the
  history rows are display-only, so a replay there is refused as an unknown entry.
- **Focus after a decision.** Giving focus back to another app is the receiver's job through the
  integrations' surface coordinator (see `docs/SCREENS.md`).
- **T06 and T12.** The video and the mirrored phone are the media part's own mpv windows. The
  TV app draws only the controls over them. Lining T06 up and stacking its overlay above mpv
  depends on that part; T12 needs one full-screen window with a black background and no key
  bindings.
- **Couchside and Stremio TV.** Both are started by their desktop ids
  (`io.github.shreyasajj.Couchside`, `io.github.shreyasajj.StremioTV`) with `kstart`, or
  `gtk-launch` as a fallback.
