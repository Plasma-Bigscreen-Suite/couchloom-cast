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
| T05 | Incoming cast | `IncomingCastView.qml` | `guest-request` (also `long-strings-request`) | default action, play now, Back declines, what Play now replaces or pauses, long names; real receiver `--surface` test |
| T06 | Direct player | `PlayerPage.qml` | `direct-player` (also `direct-live`) | D-pad walk; seconds/milliseconds tests in `tests/unit/test_model.py` |
| T07 | Shared queue | `QueuePage.qml` | `household-owner` | D-pad walk, long strings |
| T08 | Movie matches | `MatchView.qml` | `match` | choose, Back cancels |
| T09 | Immich gallery | `PhotosPage.qml` | `photos` | D-pad walk |
| T10 | Slideshow | `SlideshowPage.qml` | `photos` | reduced motion |
| T11 | Slideshow options | `SlideshowOptions.qml` | `photos` | Back closes the drawer, focus returns to Options |
| T12 | Screen mirror | `MirrorView.qml`, `MirrorDetails.qml` | `mirror-frame` (also `mirror-landscape`, `mirror-connecting`, `airplay-mirror`) | `test_mirror.py`: nothing over the picture, OK, D-pad, Back and volume with the controls shown and hidden, sound and details, rotation, a lost phone or receiver; real receiver test |
| T13 | Connections | `ConnectionsPane.qml` | `household-owner` + `responses.json` (also `airplay-ready`, `airplay-problem`) | D-pad walk; real receiver list shapes; who can use AirPlay, its password, the question while a phone uses it, every reason it does not work; since when it runs, its restarts and version |
| T14 | Default players | `PlayersPane.qml` | `household-owner` + `responses.json` | D-pad walk; real receiver list shapes |
| T15 | Phone permissions | `PermissionsPane.qml` | `household-owner` | D-pad walk |
| T16 | TV preferences | `PreferencesPane.qml` | `household-owner` (also `update-idle`, `update-running`, `update-off`, `update-unavailable`) | D-pad walk to Update now, long strings, Update now (asks while something plays), the 1080p picture |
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
- **T12.** The reference frames the phone between a title and a Stop button on a teal backdrop. The
  app shows the phone's screen on the whole TV instead: as large as fits, black around it, and
  nothing else once the controls have gone. The controls are T05's card. The picture in the
  renders is a still from the fixture (`_mirror_frame`); on the TV it is the mirror player's own
  window.
- **T13.** The rows show the receiver's `detail` text. A menu has what is true for its
  service, and nothing is typed on the TV: Music Assistant connects with Couchside's sign-in on
  this TV (`connections.import`; the receiver reads it, the token never reaches the TV app) and its
  speaker is picked from the ones Music Assistant knows, first this TV's own; Home Assistant is
  shared or not; Immich shows the terminal command that asks for its address and API key. A row
  says "Checking…" until the receiver has tried the settings; settings that don't work are not kept.
- **T14.** The receiver lists players by media type. The rows group those types (YouTube, Movies
  and series, Music, Photos and albums, Direct streams, Web pages) and a choice is set for each
  type in its group. "Web pages" is a sixth row, below the five in the reference (the list
  scrolls). The photo player's name is the receiver's ("Immich").
- **T15, T16.** The rows sit a few units lower in the panel, to leave room for the focus ring.
- **T16 Fill the screen in landscape (not in the reference).** A switch after "After a cast ends", on by
  default (`mirror.fill_landscape`): a mirrored phone on its side fills the TV and loses its sides.
- **T16 updates (not in the reference).** Two rows after Cast history: **Automatic updates** (the
  `update.auto` setting) and **Update now**, whose second line is the version and the last check
  ("Version 0.1.0 · Up to date · 3:31 AM") and whose value is the step under way. After a run that did
  not finish, Automatic updates says "Tries again at start-up, never while something plays". Update now while
  something plays asks first (the same question dialog as removing a phone). Both rows are
  dimmed when the TV has no updater (a development install).
- **T23–T26 Browser access (not in the reference).** The fifth Settings category, built from the
  existing rows, dialogs and QR panel. Other screens open it with `App.openBrowserAccess()` (T04 without
  an address, and the Browser access row in T16); use that name rather than a category number. The
  receiver sends reason codes; `BrowserText.qml` holds their words. T24 cuts lines after 76
  characters (the certificate); its code has the whole text.
- **T18.** The background tone and the accent come from the album art (Kirigami `ImageColors`).
  They are not the reference's hand-picked colours. The accent turns to mint when it would fall
  below 4.5:1 contrast. "Open Couchside" appears only when Couchside is installed. When the
  music plays but Couchside's screen did not open (`partial` in the cast's detail), the line at the
  top says so and Open Couchside has the receiver open the screen again (`commands.show`).
- **T22 (and Recent casts on T02).** OK on a history entry offers Play again, Add to queue,
  Remove and Close (`history.replay`, `history.delete`). OK on a Recent casts card plays it again.
- **Artwork from a real receiver** comes over the local socket (`art.get`). Fixture renders read
  the sample pictures directly.
- **Glow.** The soft teal light from the top right is a still radial gradient (no motion), and it
  is not drawn when a high-contrast theme is active.

## In the background

While no window of this app has the keyboard, nothing in it is animated (`cast.awake`), and the clock and
the position of what plays count once in 5 seconds, for whoever still sees them under a panel. When no
window is on the screen (the home screen) they do not count at all, and Qt draws nothing. All of it is
brought up to date the moment the app is in front again. The receiver is told (`tv.window`), so photos
do not pass by unseen (CONTRACT section 16).

An app that the receiver started for a mirror or a question (`--surface`) stays for 3 seconds after it is
over: the next mirror may take its place. The receiver starts another app when this one leaves too early.

Photos are shown by the app's own window and nothing else. So that window opens, in front of everything, when
photos are cast; `--surface photos` starts the app for them.

## Mirroring and the remote

A mirrored phone is a session, not a question, so T12 holds the screen and every key from its
`surface` event until the snapshot's `mirror` goes.

| Key | Controls hidden | Controls shown |
|---|---|---|
| OK | shows them | the focused control; focus starts on Hide controls, so OK twice does nothing |
| D-pad | nothing (the key is used up) | moves between the controls |
| Back | "Stop mirroring?", focus on Keep | closes the connection details, else the same question |
| Home | the home screen; mirroring waits in the background, or ends (below) | the same |
| Volume, mute, power | as always | as always |

- **Controls** come up with the first picture and go after 3 seconds without a key, except while the
  details or the question is open. They name the phone, say whether its sound plays here
  (`mirror.audio`) and offer Hide controls, Connection details and Stop mirroring. Hiding them moves
  no focus out of the surface.
- **Back from the background** (`mirror.resuming`) the pane is black with "Waiting for the screen of …" until
  the phone's picture comes, which takes a few seconds with a phone that had stopped capturing. The controls
  come up after it.
- **A phone that vanishes** leaves its last picture until the receiver gives the connection up. The
  keys above work all that time. When the receiver says so (`mirror.stalled`: nothing for 3 seconds;
  it ends the session after 10), the controls come up with "The phone has stopped sending its
  screen" and stay until OK.
- **Connection details** ask the receiver (`mirror.stats`) once a second while they are open. What
  is not measured, or an older receiver that knows no such command, reads "Not available".
- **Windows on Wayland**, from the top: the overlay (`SurfaceWindowLayer`, clear, keyboard
  exclusive), the mirror player's window, `MirrorTask`, and a black curtain on the bottom layer over
  the home screen. The overlay never depends on the picture's size. The player fits the picture.
  Fill and zoom are not offered: they would need the player to crop.
- **Keyboard.** KWin activates every window that opens, also under an exclusive overlay, so the
  player's window would get the D-pad. It gives the keyboard to no window that asks for it, but to a
  layer-shell surface that begins to want it. So the overlay stops wanting it for a twentieth of a second
  (`takeKeys`). `MirrorGuard` takes the keyboard back within a fifth of a second whenever the player's window
  (`mirror.focused`) or another window of this app has it, and from nothing else: a Glance panel, the home
  overlay or the power menu that the person opens keeps it until it closes, also when the phone is turned.
  Known: a panel that is open in the very moment when the mirror's windows open (a start or a return) loses
  it to them and stays on the screen without it; close it and open it again. After a return that moment is
  over with the picture. After a start it lasts longer: the picture is the player's, and the app's windows
  open after it. With the TV app closed, a panel opened up to nearly 2 seconds after the first picture can lose
  the keyboard; with the app open already, up to about half a second. KWin gives it to every application window that opens and has no way to open one
  without, and the app needs `MirrorTask` to notice Home; to open that later would leave Home unnoticed for
  as long. Without `mirror.focused` (AirPlay, an older receiver) the
  keyboard is taken back from everything for 5 seconds after the session starts or its state, picture size
  or count of windows (`mirror.window`) changes; without the count the receiver is asked (`mirror.stats`).
- **Home** minimizes every application window, which an overlay is not. `MirrorTask`, a clear
  application window, goes with the others and so tells the app. When the phone can tell its person
  (`mirror.background` is there) and its picture has come, the app sends `mirror.show` with
  `shown: false` and lets go: the overlay, the curtain and the player's window are gone, and the
  mirror comes back when "Screen mirroring" is opened in the task list or Couchloom Cast is opened.
  `MirrorTask` stays in the list, minimized, also when a cast took the mirror's place. Couchloom Cast's window
  does not bring the mirror back while it shows photos; "Screen mirroring" does. That minimizes the app's
  window with everything else, so when the mirror ends the app opens it again for the photos, which rest until
  then. Not after Home, and not for photos that the person had left before the mirror (they have no
  `now_playing.under_mirror`; a film that was left has it all the same when the mirror was asked for up to about
  1 s after Home, or just before it, see CONTRACT section 16).
  An app that the receiver starts while a mirror waits (the one that had it is gone) puts
  "Screen mirroring" into the task list, minimized; one that a person opens does not, as it may not be the only
  one, but brings the mirror back.
  Otherwise it sends `mirror.stop` with `restore_focus: false`, and the session ends. Closing "Screen
  mirroring" in the task list always ends it. The app of an earlier start stays only for its task
  entry: the one that was opened shows the mirror.
- **The player's window** goes with Home too, and only the player can open it again: a program cannot
  raise a window that is minimized, and KWin tells no window that it was until the animation of that is
  over. So the picture would stay away and the sound go on after Home and a quick way back, after choosing
  "Screen mirroring" while it is shown (the home overlay minimizes everything first), and after Home before
  `MirrorTask` was there (the app takes a second or two to start). What does not depend on the moment is the
  keyboard: `MirrorTask` gets it when it is chosen and at no other time. Then the app sends `mirror.raise`,
  and the player opens a new window; when `MirrorTask` opens, the player looks whether its window went
  earlier. AirPlay's window belongs to UxPlay, so there the first two end the session, and the third is not
  noticed: Home once more helps.
- **"Couchloom Cast screen mirroring"** in the task list is the player's own window: Wayland has no way for a
  program like mpv to keep it out. Choosing it does what "Screen mirroring" does (`mirror.chosen`).
- **Home twice.** The home screen (Plasma Bigscreen 6.8.4) toggles each window of its task model, but the
  model leaves out what is minimized. So a second Home finds nothing, and what waits stays away. A
  mirror that something does bring back into view is shown and heard again. A film would be in view and
  stay paused until its window has the keyboard.
- **Another app over a mirror** without Home (something else opened it) changes nothing: the overlay
  still has the keys, and to it a panel that the person opened looks the same.
- **Never locked.** The surface goes when `mirror` goes (the phone stops or is lost), at once on
  Stop (also when the receiver doesn't answer: the stop is sent again on reconnection), and when the
  receiver has been away for 3 seconds. If the player dies the screen is black, and Back works.
- **Decisions** (T05, T17, T08, T20) show over mirroring, which is back when they are answered.
- **AirPlay** (`mirror.kind` is `airplay`) is the same session with the same keys. UxPlay draws the
  picture and fits it, so its size is not known and the picture counts as shown from the start. The
  controls say "AirPlay screen mirroring" or "AirPlay video" (then the button is "Stop video"), and
  Connection details are not offered: nothing is measured.
- **Screen saver and Ambient** are held off by the player's window, which keeps the TV from counting
  as idle while it is there, also under the overlay. This app holds nothing of its own.

Offscreen tests cannot see what a compositor does with these windows. After changing them, check
in a nested `kwin_wayland --virtual` with Plasma's Bigscreen shell which window gets the keys while
a player window opens, closes and opens again, and after Home and Meta.

## When a decision surface closes

The receiver opens and closes surfaces with `surface` events. The TV app:

- shows the top surface on the overlay layer, keyboard exclusive, focused on its default button;
- hides it at once when a choice is sent, and brings it back if the receiver refuses the choice;
- hides it when the receiver's `surface` becomes null or names another decision;
- if the app's own window had focus before the surface opened, gives focus back to it, unless the
  person went to the home screen meanwhile: then that stays;
- if the app was started only for the decision (`couchloom-cast --surface`), quits once nothing
  is left to decide, or after 20 seconds if nothing came up.

Giving focus back to the *other* app that was in front (Stremio TV, a player) is the receiver's
job: it calls the integrations' surface coordinator around each surface and restores focus on the
last close (except after Play now, a chosen match or a recovery choice that opens something).
