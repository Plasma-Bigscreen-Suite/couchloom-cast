# Couchloom Cast: what was verified, 21 December 2026

Labels are the ones in [TEST-PLAN.md](TEST-PLAN.md): **automated** (fakes and fixtures),
**rendered** (a real screen drawn from a fixture), **hardware** (a real television or phone),
**untested**. Nothing in this report was run on real phones, on the live television session, or
against the real VacuumTube, Stremio TV, Couchside, Music Assistant, Immich or Home Assistant.

## Automated results

| Suite | Where it ran | Result |
|---|---|---|
| Receiver and protocol | Mac, Python 3.12 | 352 passed, 94% branch coverage |
| Adapters | Mac | 76 passed, 1 skipped (private bus is Linux only) |
| Media | Mac | 80 passed, 6 skipped (real mpv is on the TV box) |
| Adapters and media together | TV box, private session, real mpv with no picture or sound | 163 passed, 90% line coverage (run before the last receiver changes; neither package changed since) |
| Integrations | Mac and TV box | 71 passed |
| Packaging | Mac and TV box | 16 passed |
| End to end (`tests/e2e`): real receiver, real plugins, wire-level fakes | Mac | 28 passed, 1 skipped (`SO_PEERCRED` is Linux only; it passed on the TV box in the earlier run of 27 + 2 expected failures, since fixed) |
| TV app | TV box, private session, offscreen | 82 passed, 5 of them against the real receiver process; 55 of 55 QML files compile |
| Web unit | Mac, Node 24 | 48 passed |
| Web in WebKit against a mock | Mac | 22 passed; zero WCAG 2.1 A/AA findings on 19 screens |
| Web in WebKit against the real receiver, pages served by the receiver | Mac | 6 passed |
| Shortcut generator | Mac | 9 passed |
| Android JVM tests (in `couchloom-cast-android`) | Mac | 115 passed, 18 of them screenshot tests |
| Privacy check (`packaging/checks/privacy.py`) | Mac | clean |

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
| Browser access through a real Caddy or nginx with a real certificate, and renewal | Caddy installed on the TV box (it is not there today) and an owned host name |
| Android on a device: Sharesheet, discovery, QR scanning, lock-screen controls, MediaProjection consent, TalkBack, GrapheneOS | A phone. About 45 checks in `docs/DEVICE-CHECKS.md` in `couchloom-cast-android`. |
| Mirroring from a real phone (WebRTC has only run in loopback; Android may hide local addresses behind `.local` names) | A phone and the TV |
| iPhone: camera pairing, the signed Shortcut, Home Screen web app, VoiceOver | An iPhone. 26 checks in `web/docs/DEVICE-CHECKS.md`. |
| AirPlay | `uxplay` and `gstreamer1.0-libav` on the television; today it reports itself unsupported |

## Known gaps

- The TV app has no control for renewing the certificate or replacing the TV's identity; the
  receiver supports both as commands.
- In fixture mode the receiver shows history rows without storing them, so a replay from the TV
  has only been tested as far as the receiver accepting the command.
- `versions.toml` and the suite installer entry wait for a first release; the proposed text is in
  `integrations/UPSTREAM.md`.
