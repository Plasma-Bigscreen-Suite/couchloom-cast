# Couchloom Cast: what was verified, 21 December 2026

Labels are the ones in [TEST-PLAN.md](TEST-PLAN.md): **automated** (fakes and fixtures),
**rendered** (a real screen drawn from a fixture), **hardware** (a real television or phone),
**untested**. Nothing in this report was run on real phones, on the live television session, or
against the real VacuumTube, Stremio TV, Couchside, Music Assistant, Immich or Home Assistant.

## Automated results

CI levels, run exactly as `.github/workflows/ci.yml` runs them: the Python packages on Python 3.12
on Linux (Debian container, `dbus-daemon`, mpv and ffmpeg), the web app on Node 24, the TV app in
the pinned Fedora 45 container with KDE Bigscreen UI built from the suite's pinned commit. Combined
line coverage: **100%** (16,153 of 16,153 lines in 113 files: Python 11,378, TV app 872,
JavaScript 3,903). No exclusions (`docs/COVERAGE.md`).

| Part | unit | component | integration |
|---|---|---|---|
| protocol | 120 passed | 4 passed | |
| receiver | 101 passed | 248 passed | 5 passed (the real `couchloom-castd`) |
| media | 180 passed | 55 passed | 6 passed (the real mpv and ffmpeg) |
| adapters | 182 passed | 101 passed | 4 passed |
| integrations | 66 passed | 78 passed | 3 passed |
| packaging | 27 passed | 24 passed | 2 passed |
| TV app | 143 passed | 70 passed | 5 passed |
| web and Shortcut | 85 passed | 109 passed, 1 skipped (`plutil` is macOS only) | 8 passed |
| `tests/e2e` (acceptance scenarios) | | | 29 passed |

Before this, the gate was 91%: 92.1% of 12,318 lines, because Node counted only the files its
tests loaded (the screens, UI helpers, router and service worker were outside the number; honestly
counted, the web app stood at 22%), the TV app's Python (84%) ran outside the gate, and the Python
packages stood at 90%.

Run by hand, outside CI:

| Suite | Where it ran | Result |
|---|---|---|
| TV app QML | TV box, private session, offscreen | 55 of 55 QML files compile |
| Web in WebKit against a mock | Mac | 22 passed; zero WCAG 2.1 A/AA findings on 19 screens |
| Web in WebKit against the real receiver, pages served by the receiver | Mac | 6 passed |
| Android JVM tests (in `couchloom-cast-android`) | Mac | 115 passed, 18 of them screenshot tests |
| Privacy check (`packaging/checks/privacy.py`) | Linux | clean |

The end-to-end suite covers the brief's acceptance scenarios 1 to 6 with fakes that speak the
real wire formats, including: one open and one seek to 12:14 after the right video id is ready;
the guest request races with no second cast; The Crossing 1961/2023 with no autoplay; one Immich
asset only, the nine-item album from photo four, and zero writes to Immich on the wire; a
transfer cancelled at 42% leaving no file; a sign-in page, an invalid address, expired media and
addresses inside the home network refused while the current show continues.

## Rendered screens

| Set | State |
|---|---|
| T01–T20, television | All 20 rendered at 1920×1080 (`tv/docs/screens/`) with side-by-side sheets (`tv/docs/compare/`). Close to the design after one refinement round. Known differences: system font instead of Inter; the selected rail tile is about 68×54 units instead of a 44-unit square, the T06 seek line has no knob and switches are slightly smaller (all three are drawn by KDE Bigscreen UI and are not restylable through its public API); on T02 the lower right of the backdrop is brighter than the design, so "View history" and the last card's caption have less contrast. Full list in `tv/docs/SCREENS.md`. |
| P01–P24, browser | 27 renders at 390×844@3x (`web/docs/screens/`) with sheets. P06 and P20 are Android system surfaces and are not imitated. Differences from real browser chrome are in `web/docs/SCREENS.md`. |
| Android app screens | 18 renders at 1170×2532 with sheets, in the `couchloom-cast-android` repository (`docs/screens/`). P06 and P20 are system surfaces and are not drawn. Differences from native controls are in its `docs/SCREENS.md`. |

## Build outputs

- Android debug APK (built in `couchloom-cast-android`): 52,369,558 bytes. It contains no
  Google Play services or Firebase packages (checked with `apkanalyzer`).
- Shortcut files: `shortcuts/dist/*.unsigned.shortcut`. Unsigned; they cannot be installed until
  the owner signs them on an Apple device. No iCloud link exists.
- KDE Bigscreen UI private-prefix build recipe: two fresh builds gave identical bytes.

## Changes in the other suite repositories

Uncommitted, each in a worktree beside the existing checkout, branch `feat/couchloom-cast` from
`origin/main`. Details and install steps: [integrations/UPSTREAM.md](../integrations/UPSTREAM.md).

| Worktree | Change | Its own tests on the TV box |
|---|---|---|
| `bigscreen-remote-cast` | `org.bigscreen.Remote.Navigation` (`Press`, `Keys`: a closed list) and `VolumeTarget` | 1131 passed, 100% coverage; 1 failure that also fails on unmodified `origin/main` (the host has `qml6`) |
| `bigscreen-bridge-cast` | A `cast` component with send, enqueue, stop and control | 1503 passed, 100% coverage; 1 failure in a test that needs docker |
| `ha-bigscreen-bridge-cast` | Couchloom Cast entities, services and icons | 324 passed, 100% coverage |
| `plasma-bigscreen-suite-cast` | Contracts sections 5, 6, 8 and a new section 14 | 728 passed, 100% coverage |

## Untested, and what each needs

| What | Needs |
|---|---|
| Real YouTube playback and seek in VacuumTube; Stremio TV details; Couchside and Music Assistant; Immich | The owner's go-ahead to use the live television. Commands: `adapters/README.md`, "Real-app verification". |
| The decision surfaces over a real full-screen app; focus returning to that app; mpv lined up with the player chrome (T06, T12) | The live session |
| CEC wake, HDMI input selection, step-only volume; Home Assistant with the changed bridge and integration | The television and Home Assistant. Steps: `tests/e2e/MATRIX.md`. |
| mDNS discovery on the LAN (every test ran with it off) | The LAN and a phone |
| Browser access with a certificate from a public CA, its renewal, and an iPhone (the generated Caddy and nginx texts were run with real proxies in containers and test certificates) | An owned host name and a reverse proxy (the TV box has none today) |
| Android on a device: Sharesheet, discovery, QR scanning, lock-screen controls, MediaProjection consent, TalkBack, GrapheneOS | A phone. About 45 checks in `docs/DEVICE-CHECKS.md` in `couchloom-cast-android`. |
| Mirroring from a real phone (WebRTC has only run in loopback; Android may hide local addresses behind `.local` names) | A phone and the TV |
| iPhone: camera pairing, the signed Shortcut, Home Screen web app, VoiceOver | An iPhone. 26 checks in `web/docs/DEVICE-CHECKS.md`. |
| AirPlay | An iPhone, iPad or Mac. The Flatpak brings UxPlay; the per-user install needs the distribution's `uxplay` and GStreamer libav packages, and says so without them |

## Known gaps

- The TV app has no control for renewing the certificate or replacing the TV's identity; the
  receiver supports both as commands.
- In fixture mode the receiver shows history rows without storing them, so a replay from the TV
  has only been tested as far as the receiver accepting the command.
- `versions.toml` and the suite installer entry wait for a first release; the proposed text is in
  `integrations/UPSTREAM.md`.
