# Screens: design to browser

Each design phone screen (`design/Phone/Pxx-*.png`) that the browser app implements is listed
below. Screenshots are rendered in WebKit at 390×844 @3x with the installed web app's safe-area
insets (top 47, bottom 34), a fixed clock (2026-12-21 20:42 UTC) and the mock receiver loaded
with `protocol/fixtures/`.

- Ours: `docs/screens/Pxx-<name>.png`
- Side by side (design left, browser right): `docs/screens/compare/Pxx-<name>-compare.png`
- Regenerate: `cd web && npm run screens` (or `node tests/browser/screens.mjs P08 P09`)
- Spec: `tests/browser/screens-spec.mjs` (path, fixture and the steps to reach each state)

**Not implemented, by design.** P06 (Android share sheet) and P20 (Android screen-capture
permission) are Android system surfaces. A web page cannot show them and must not imitate
them. On iPhone, the Shortcut stands in for P06 and Control Center Screen Mirroring for P20.

| ID | Design | Source | Fixture / state | Tests |
|---|---|---|---|---|
| P01 | Setup | `screens/setup.js` `setupScreen`, `apkSheet` | household; `info.artwork`, `info.android_apk` | screens P01 (+ APK sheet), a11y |
| P02 | Find a TV (browser variant) | `setup.js` `connectScreen`, `codeScreen` | household info | screens P02 (+ code entry), a11y |
| P03 | iPhone setup | `setup.js` `iphoneScreen`, `shortcutGuideScreen` | `info.shortcut_url` sample; no link (guide) | screens P03 ×3, a11y |
| P04 | Pairing approval | `setup.js` `pairScreen`, `pairWaitScreen` | pairing offer via `/pair#…`, pending | screens P04; flows: approve, decline, wrong TV |
| P05 | Dashboard (Home tab) | `screens/cast.js` `homeScreen` | household | screens P05; flows: tabs |
| P07 | Browser sender | `cast.js` `castScreen` | household; link typed | screens P07; flows: hand-off |
| P08 | Media preview | `cast.js` `previewScreen` | resolve Alpine Light `?t=734` (start 12:14 "from the link") | screens P08; flows: hand-off, play now |
| P09 | Remote | `screens/control.js` `remoteScreen` | household | screens P09; flows: CSRF; a11y at 320 wide |
| P10 | Shared queue (Queue tab) | `control.js` `queueScreen` | household | screens P10; flows: stale revision |
| P11 | Cast history | `screens/more.js` `historyScreen` | household history | screens P11 |
| P12 | Your TVs | `more.js` `tvsScreen`, `playersScreen` | household + two remembered addresses | screens P12 |
| P13 | Immich picker | `screens/photos.js` `pickerScreen` | photos album | screens P13 |
| P14 | Photo controls | `photos.js` `photoControlsScreen` | photos | screens P14 |
| P15 | Local transfer | `photos.js` `fileScreen` | 32 MB file at 42%, upload slowed | screens P15 ×2; flows: cancel → DELETE |
| P16 | Guest browser | `screens/guest.js` `guestScreen` | guest-request (guest view), `/g#i=…` | screens P16; flows: guest |
| P17 | Music controls | `control.js` `nowScreen` | music | screens P17; a11y at 320 wide |
| P18 | Ready in Stremio | `cast.js` `sentScreen` | resolve The Crossing (ambiguous) → ready | screens P18 |
| P19 | Screen mirroring | `more.js` `mirrorScreen` | household, AirPlay on | screens P19 |
| P21 | Preferences (More tab) | `more.js` `moreScreen` | household + two remembered TVs | screens P21 |
| P22 | Offline recovery | `cast.js` `offlineScreen` | network cut while sending | screens P22; flows: reconcile, resend after confirm |
| P23 | Player override | `cast.js` `openWithScreen` | two players for YouTube | screens P23 |
| P24 | Guest request | `guest.js` `guestRequestScreen` | guest view, asked to play now | screens P24; flows: guest to queue, cancel, declined |

Every row above is also covered by the axe-core, 200% text, 320-wide, landscape and VoiceOver
semantics passes in `tests/browser/a11y.test.mjs`. RTL is checked on the four tab screens and
the sender.

## Intentional differences

These come from the browser platform, the fixtures, or rules that outrank the picture:

- **No status bar, home indicator or Safari chrome in our renders.** The design draws the iOS
  status bar on every screen and Safari's address bar on P16 and P24. Those belong to the
  system. Our renders reserve the same safe-area space.
- **Font.** The design uses a geometric sans. The app uses the system font (`-apple-system`,
  SF Pro on iPhone, with Dynamic Type through `font: -apple-system-body`). No web font is
  downloaded. Text widths differ slightly as a result.
- **P01 is the setup page for any browser.** On Android it offers the APK (only from
  `/downloads/*.apk`, with version, size, SHA-256 and signer shown before download). On iPhone
  it leads to P03.
- **P02 browser variant.** A browser cannot search the local network, so "nearby TVs" is
  replaced by "This address" plus code, scan and address entry. The page says so.
- **P03 Add Shortcut** appears only when the receiver reports a real signed iCloud link
  (`info.shortcut_url`). The render uses an all-zero sample id from the mock. Without a link,
  the same card shows "Build the Shortcut" (render `P03-iphone-setup-no-shortcut`). The address
  hint names the host to type, because the Shortcut asks for it on import.
- **P04 device name.** The design shows "Alex's Pixel" (Android). The browser render pairs
  "Alex's iPhone".
- **P11 history rows.** The design has no options button. In ours, tapping the title opens the
  options (as the footer line says) and the replay button is separate.
- **P12 other TVs.** Each TV address is its own origin with its own sign-in, so other TVs open
  their own page instead of showing live status. "Preferred TV" is set in the Shortcut, not
  here. A "Forget other TVs on this phone" action replaces per-row delete buttons.
- **P15** uses a JPEG from the sample artwork. The design shows a video file. The progress,
  cancel and retry behaviour is the same.
- **P16 "Guest access ends at"** appears once the guest has joined. Before that, the browser
  only has the invite, which carries no expiry. The join happens on first preview.
- **P17 colours.** The design tints the music screen coral. We keep the product's mint accent
  on controls and use the album art as the backdrop.
- **P19 on iPhone** explains Control Center Screen Mirroring (AirPlay), because a web page
  cannot start mirroring. Android browsers are sent to the Android app. The design's "Continue
  to Android" is the Android app's flow.
- **P21** lists only what a browser can do. Media controls and nearby discovery are Android
  app features, so a single note explains that. "How it works" is added.
- **P22** says "Unconfirmed" or "Not received" instead of "Not sent". Those are the states
  the client actually knows. The resend confirmation appears only after the receiver confirms
  the cast never arrived.
- **Tab bar on wide screens** (≥700 px) is centred at 600 px. That layout is not in the design.
