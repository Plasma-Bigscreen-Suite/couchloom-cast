# Screens

Every screen is rendered from a fixture and compared with its reference in `design/TV/`:

- Renders are in `screens/` (1920 × 1080: a 1280 × 720 logical plane at scale 1.5, made in a
  nested `kwin_wayland --virtual` on the TV with private dirs).
- Side-by-side sheets are in `compare/`, with the reference on the left and the app on the right.

To render the pictures again (fixtures only, `COUCHLOOM_CAST_TEST=1`):

```sh
COUCHLOOM_CAST_TEST=1 tools/tv-run-wayland.sh python3 tools/shoot.py /tmp/shots \
    T02-receiver-home=household-owner T07-shared-queue=household-owner:down
python3 tools/compare.py docs/screens ../design/TV docs/compare
```

## Index

Fixtures named without a folder are looked up in `tests/fixtures/` first, then in
`../protocol/fixtures/`.

| ID | Screen | QML | Fixture | Tests |
|---|---|---|---|---|
| T01 | Welcome | `WelcomePage.qml` | `welcome` | `test_every_screen_opens` |
| T02 | Receiver home | `HomePage.qml` | `household-owner` | D-pad walk, Back to opener, long strings, right-to-left, 720p/1080p/4K |
| T03 | Pair a phone | `PairPage.qml` | `pairing-offer` | D-pad walk |
| T04 | Guest access | `GuestPage.qml` | `guest-access` (also `guest-expired`, `guest-no-origin`) | D-pad walk |
| T05 | Incoming cast | `IncomingCastView.qml` | `guest-request` (also `long-strings-request`) | default action, play now, Back declines, long names; real receiver `--surface` test |
| T06 | Direct player | `PlayerPage.qml` | `direct-player` (also `direct-live`) | D-pad walk; seconds/milliseconds tests in `tests/unit/test_model.py` |
| T07 | Shared queue | `QueuePage.qml` | `household-owner` | D-pad walk, long strings |
| T08 | Movie matches | `MatchView.qml` | `match` | choose, Back cancels |
| T09 | Immich gallery | `PhotosPage.qml` | `photos` | D-pad walk |
| T10 | Slideshow | `SlideshowPage.qml` | `photos` | reduced motion |
| T11 | Slideshow options | `SlideshowOptions.qml` | `photos` | Back closes the drawer, focus returns to Options |
| T12 | Screen mirror | `MirrorView.qml` | `mirror-frame` (`mirror` in tests; `airplay-mirror` for an iPhone) | Back asks first, Stop sends `mirror.stop`; AirPlay: the panel goes away and any key brings it back |
| T13 | Connections | `ConnectionsPane.qml` | `household-owner` + `responses.json` (also `airplay-ready`, `airplay-problem`) | D-pad walk; real receiver list shapes; who can use AirPlay, its password, the question while a phone uses it, every reason it does not work; since when it runs, its restarts and version |
| T14 | Default players | `PlayersPane.qml` | `household-owner` + `responses.json` | D-pad walk; real receiver list shapes |
| T15 | Phone permissions | `PermissionsPane.qml` | `household-owner` | D-pad walk |
| T16 | TV preferences | `PreferencesPane.qml` | `household-owner` (also `update-idle`, `update-running`, `update-unavailable`) | D-pad walk to Update now, long strings, Update now (asks while something plays), the 1080p picture |
| T17 | Pairing request | `PairingRequestView.qml` | `pairing-pending` | allow, Back declines; real receiver `pairing.decide` |
| T18 | Couchside hand-off | `CouchsidePage.qml` | `music` | D-pad walk |
| T19 | AirPlay guide | `AirPlayPage.qml` | `airplay-ready` (also `household-owner`, `airplay-problem`) | D-pad walk; what it carries, state and access |
| T20 | Playback recovery | `RecoveryView.qml` | `recovery` | first way forward, Back closes |
| – | AirPlay PIN | `AirPlayPinView.qml` | `airplay-pin` | the PIN, Back puts it away |
| T21 | Phones | `DevicesPage.qml` | `household-owner` | `test_every_screen_opens` |
| T22 | Cast history | `HistoryPage.qml` | `household-owner` (also `history-off`) | confirm dialog Back keeps history |
| T23 | Browser access | `BrowserPane.qml` | `browser-ready` (also `browser-off`, `browser-untested`, `browser-problem`) | D-pad walk; address, proxy's place, Turn off asks first; the 1080p picture; real receiver commands |
| T24 | Proxy configuration | `BrowserProxyPage.qml` | `browser-ready` + `responses.json` | D-pad walk (the text scrolls first), Caddy and nginx, the code holds the whole text |
| T25 | Test of browser access | `BrowserTestPage.qml` | `browser-problem` (also `browser-testing`) | D-pad walk; every step and reason has words; the 1080p picture |
| T26 | Set up an iPhone | `BrowserPhonePage.qml` | `browser-ready` | both codes, and without a Shortcut link |

States with a way forward:

| State | Fixture | Way forward |
|---|---|---|
| Loading or connecting | (receiver not answering) | Try again |
| Receiver offline | `offline` | Try again |
| Empty TV | `empty` | Pair a phone |
| History off | `history-off` | Open TV preferences |
| Guest invite ended | `guest-expired` | New invite |
| No browser address | `guest-no-origin` | Open Browser access |
| Browser access has a problem | `browser-problem` | The reason with what to change; Test |
| No phones (T15, T21) | `empty` | Pair a phone |
| Nothing playing (T06) | `household-owner` without now playing | Back to Home |
| Live item (no seeking) | `direct-live` | A toast explains it |

## Intentional differences from the references

- **Rail.** The rail band is drawn 96 units wide (144 px at 1080p) with content from x≈146, as
  in the references, but KDE Bigscreen UI's `Sidebar` itself is 84 units and cannot be resized,
  so its entries are centred in the band. The selected entry is the library's raised tile
  (recoloured to the reference's slate and mint through Kirigami theme colours); its size comes
  from the library's private entry delegate, so it is about 68×54 units rather than a 44-unit
  square. The library also keeps the rail on the left in right-to-left layouts.
- **Font and icons.** The app uses the system KDE font (Noto Sans on the TV) and Breeze icons
  where Breeze has a close match. Where it has none (queue, photos, an outline gear for
  Settings, Connections plug, circled check, people, the 2×3 drag grip and the horizontal "…"),
  the app ships small symbolic SVGs of its own in `data/icons/` that recolour like Breeze icons.
  AirPlay is drawn (`AirPlayGlyph`).
- **Library text.** `PlayerOverlay`'s title is Light and its seek buttons and progress line are
  the library's own, so T06 has no round knob on its progress line. Recent casts on Home draw
  their own titles under the `MediaCard` (the card's labels cannot be made bolder).
- **T19.** The reference has two paragraphs; the screen has one line each for mirroring, music,
  videos and links, and says who may use AirPlay.
- **AirPlay PIN.** No reference: it follows T17 (dialog, glyph, large code).
- **T11 header.** `ContextDrawerHeader` shows a large centred icon and title.
- **Switches.** The `SwitchIndicator` is a little smaller than in the reference.
- **T09.** Location lines come from the fixture data.
- **T12.** The phone picture is a still from the fixture (`_mirror_frame`). On the TV it is the
  mirror player's own window, so the stand-in has no live phone interface.
- **T13.** The rows show the receiver's `detail` text. Set-up and changes happen on a phone (they
  need typing); the TV says where to do them.
- **T14.** The receiver lists players by media type. The rows group those types (YouTube, Movies
  and series, Music, Photos and albums, Direct streams, Web pages) and a choice is set for each
  type in its group. "Web pages" is a sixth row, below the five in the reference (the list
  scrolls). The photo player's name is the receiver's ("Immich").
- **T15, T16.** The rows sit a few units lower in the panel, to leave room for the focus ring.
- **T16 updates (not in the reference).** Two rows after Cast history: **Automatic updates** (the
  `update.auto` setting) and **Update now**, whose second line is the version and the last check
  ("Version 0.1.0 · Up to date · 3:31 AM") and whose value is the step under way. Update now while
  something plays asks first (the same question dialog as removing a phone). Both rows are
  dimmed when the TV has no updater (a development install).
- **T23–T26 Browser access (not in the reference).** The fifth Settings category, built from the
  existing rows, dialogs and QR panel. Other screens open it with `App.openBrowserAccess()` (T04 without
  an address, and the Browser access row in T16); use that name rather than a category number. The
  receiver sends reason codes; `BrowserText.qml` holds their words. T24 cuts lines after 76
  characters (the certificate); its code has the whole text.
- **T18.** The background tone and the accent come from the album art (Kirigami `ImageColors`).
  They are not the reference's hand-picked colours. The accent turns to mint when it would fall
  below 4.5:1 contrast. "Open Couchside" appears only when Couchside is installed.
- **T22 (and Recent casts on T02).** OK on a history entry offers Play again, Add to queue,
  Remove and Close (`history.replay`, `history.delete`). OK on a Recent casts card plays it again.
- **Artwork from a real receiver** comes over the local socket (`art.get`). Fixture renders read
  the sample pictures directly.
- **Glow.** The soft teal light from the top right is a still radial gradient (no motion), and it
  is not drawn when a high-contrast theme is active.

## When a decision surface closes

The receiver opens and closes surfaces with `surface` events. The TV app:

- shows the top surface on the overlay layer, keyboard exclusive, focused on its default button;
- hides it at once when a choice is sent, and brings it back if the receiver refuses the choice;
- hides it when the receiver's `surface` becomes null or names another decision;
- if the app's own window had focus before the surface opened, gives focus back to it;
- if the app was started only for the decision (`couchloom-cast --surface`), quits once nothing
  is left to decide, or after 20 seconds if nothing came up.

Giving focus back to the *other* app that was in front (Stremio TV, a player) is the receiver's
job: it calls the integrations' surface coordinator around each surface and restores focus on the
last close (except after Play now, a chosen match or a recovery choice that opens something).
