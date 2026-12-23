# Components: KDE Bigscreen UI types per screen

The TV app is built on KDE Bigscreen UI (`import org.kde.bigscreen.ui as BigscreenUI`), pinned at
commit `ef7d939b8de6485ae2a64a7bce21182cd7991df6` (version 0.1.0), with Kirigami for icons,
theme values and image colours. It uses only the library's public QML types. Nothing is forked
or copied from its private files, and there is no web view. Every type named in the brief exists
at the pin: `KeyNavigationGroup`, `EnterKeyHandler` and `BackHandler` included.

## Shared pieces

| File | Built on | Why it exists |
|---|---|---|
| `App.qml` | `ApplicationWindow`, `Sidebar` (rail), `Toast`, Kirigami `Action` | The window, the rail of sections, the page stack and notices. |
| `CastButton.qml` | `Button` | The 56-unit, radius-13 button with an icon and the mint `FocusRing`, plus the `primary` (mint) variant. |
| `CastRoundButton.qml` | `RoundButton` | Round transport buttons (T10, T18) with the same ring; `flat` for secondary ones. |
| `CastRow.qml` | `ButtonDelegate` | Settings and list rows: icon, title, description, value and chevron. Uses the delegate's leading and trailing slots. |
| `CastSwitchRow.qml` | `SwitchDelegate`, `SwitchIndicator` | On/off rows (T11, T15, T16). |
| `DrawerKeys.qml` | (none) | Keeps the focus in an open `ContextDrawer` when a choice row's list closes (Qt Quick gives it to the page underneath). |
| `CastComboRow.qml` | `ComboBoxDelegate` | Choice rows (T11, T14, T15, T16). |
| `ConfirmDialog.qml`, `TextDialog.qml` | `Dialog`, `DialogButtonBox`, `TextField` | Ask before removing things; edit the TV name, the browser address and the proxy's address. |
| `ConnectionLayer.qml` | `PlaceholderMessage`, `BusyIndicator` | Connecting, offline and timed-out states with Try again. |
| `SetupBackground.qml` | `AmbientBackground`, `BackdropImage` | Set-up screen backgrounds. |
| `ArtImage.qml` | Kirigami `ShadowedImage`, `Icon` | Receiver artwork with a rounded placeholder. |
| `Theme.qml` | Kirigami `Theme`, `Units` | Design tokens (see below). |
| `BrowserText.qml` | (plain QML) | The words for the receiver's step ids and reason codes of browser access (T23, T25). |

## Custom pieces and why

| Custom piece | Replaces | Reason |
|---|---|---|
| `FocusRing.qml` | the library's focus frame on our own buttons and rows | The design asks for a 3-unit mint ring with a dark gap drawn *outside* the control. The library draws its frame inside the control or as a scale-up. Library cards (`MediaCard`) keep their own focus look. |
| `Theme.qml` tokens | colour scheme values | The palette in the brief: canvas #0C1118, raised #1C2630, text #F5F8FA, secondary #B4C1CD, mint #8AF0D3, ink on mint #092920, lavender #BAB5FF, warning #FFCD99. When an accessible (high-contrast) system theme is active, every token takes the system's colour instead. The ink colour is called `mintInk` because QML reads any `on*` property name as a signal handler. |
| `colors/CouchloomCast.colors` + `apply_colors()` | the system colour scheme | So library controls (`Dialog`, `ComboBoxDelegate` popups, `Toast`) match the palette. It is skipped when a high-contrast theme is active. |
| `QrPanel.qml` + `images.QrProvider` | (none in the library) | QR codes for T03 and T04, drawn with `segno` as black on white with a quiet zone. |
| `Mark.qml` | an icon | The Couchloom Cast mark (an SVG in `data/`) at a fixed aspect ratio. |
| `TopBar.qml`, `Eyebrow.qml`, `InfoLine.qml`, `StatusDot.qml` | (none) | The brand, room and clock line, and small labelled icon lines. All built from `Label` and Kirigami `Icon`. |
| `DecisionPanel.qml` | `Dialog` background | The translucent, hairline-bordered card of T05 and T20. These are cards over a playing app, not modal dialogs, so the library's dialog scrim would hide too much. |
| `CanvasGlow.qml`, `SectionBackground.qml` | `AmbientBackground` | The references light the canvas with one soft teal radial glow from the top right; `AmbientBackground` draws moving blobs instead. A still `QtQuick.Shapes` radial gradient, not drawn under a high-contrast theme. `SectionBackground` also draws the 96-unit rail band and its hairline (the `Sidebar` is 84 units and cannot be widened). |
| `HeroBackdrop.qml` | `BackdropImage` | `BackdropImage` crops to the centre and fades the left and both vertical edges. The references fill the screen with the picture placed right (subject near 80% across, 60% down) and darken the left side only. An `Image` crop with a left gradient scrim and a light bottom shade. |
| `ProgressKnob.qml` | (none) | `ProgressBar` has no knob; the references show a round one at the position (T07, T18). A 14-unit circle placed at the bar's `visualPosition`, so it mirrors right-to-left. |
| `data/icons/couchloom-*-symbolic.svg` | Breeze icons | Breeze on the TV has no stacked-photos, outline gear (its `configure` icons are sliders), plug, circled check, people, 2×3 grip, horizontal "…" or "lines with play" icon. Same 24-unit grid and `ColorScheme-Text` class as Breeze symbolic icons, so Kirigami `Icon` recolours them. Used through `Theme.icon(name)`. |
| Sidebar colours (`App.qml`) | `Sidebar` entry styling | The selected entry's raised tile and icon colour come from the private `SidebarEntry`. The only public way to restyle them is to set `Kirigami.Theme.highlightColor` and `textColor` on the `Sidebar`: slate tile with a mint icon, mint while the rail has focus. The tile size cannot be changed. |
| Recent casts labels (`HomePage.qml`) | `MediaCard` labels | `MediaCard`'s labels have a fixed size and weight; the references show bolder titles. The card is used without labels and two `Label`s sit under it. |
| `AirPlayGlyph.qml` | a theme icon | Breeze has no AirPlay icon. A small `QtQuick.Shapes` drawing: a screen outline that is open at the bottom, with a triangle. |
| `AirPlayStatus.qml` | nothing | Not a control: AirPlay's state, access choices and reasons in words, shared by T13 and T19 so both say the same. |
| `AirPlayPinView.qml` | `Dialog` | The AirPlay PIN as a decision surface, built like T17. |
| `MirrorView.qml`, `MirrorDetails.qml` | `PlayerOverlay` | The phone's picture belongs to the mirror player (mpv, owned by the media part). `PlayerOverlay` is a transport for something with a position; a mirrored phone has none, so its temporary controls are T05's card with `CastButton`s. The details are a plain grid of `Label`s. |
| `MirrorGuard.qml`, `MirrorTask.qml`, `windowwatch.py` | (none) | Keep the remote's keys on the mirroring surface while the player opens windows, and notice Home (see "Mirroring and the remote" in SCREENS.md). `Window` in QML does not say whether the compositor shows it, so a small Python event filter does. |
| `SurfaceWindow.qml`, `SurfaceWindowLayer.qml`, `SurfaceContent.qml` | (none) | Decision surfaces are raised over other apps. On Wayland this is a layer-shell overlay (`org.kde.layershell`, scope `couchloom-cast-decision`, keyboard exclusive while shown). Elsewhere and in tests it is a plain stay-on-top window. |
| Permission rows (`PermissionsPane.qml`) | (none) | Built from `CastComboRow` and `CastSwitchRow`; one row per permission key in the contract. |
| Transport bindings (`PlayerPage.qml`, `model.py`) | — | `PlayerOverlay` works in milliseconds. The model converts the receiver's seconds to milliseconds once, and a seek back to seconds once (`seekMs`). |

## Per screen

| Screen | QML | KDE Bigscreen UI types | Custom |
|---|---|---|---|
| T01 Welcome | `WelcomePage.qml` | `Page`, `AmbientBackground`, `KeyNavigationGroup`, `Label` | CastButton, TextDialog (TV name) |
| T02 Receiver home | `HomePage.qml` | `Page`, `ContentRail`, `MediaCard`, `KeyNavigationGroup`, `Label` | TopBar, CastButton |
| T03 Pair a phone | `PairPage.qml` | `Page`, `KeyNavigationGroup`, `Label`, `BusyIndicator` | QrPanel |
| T04 Guest access | `GuestPage.qml` | `Page`, `KeyNavigationGroup`, `Label` | QrPanel, CastButton |
| T05 Incoming cast | `IncomingCastView.qml` | `BackHandler`, `KeyNavigationGroup`, `Label` | DecisionPanel, surface window |
| T06 Direct player | `PlayerPage.qml` | `Page`, `PlayerOverlay`, `ContextDrawer`, `ContextDrawerHeader`, `PlaceholderMessage` | none (the picture is the media part's mpv window) |
| T07 Shared queue | `QueuePage.qml` | `Page`, `ListView`, `ItemDelegate`, `ButtonDelegate`, `EnterKeyHandler`, `ProgressBar`, `ContextDrawer`, `PlaceholderMessage` | FocusRing on the now-playing card |
| T08 Movie matches | `MatchView.qml` | `ListView` (horizontal), `MediaCard`, `BackHandler`, `Label` | surface window |
| T09 Immich gallery | `PhotosPage.qml` | `Page`, `MediaGrid`, `MediaCard`, `PlaceholderMessage`, `KeyNavigationGroup` | — |
| T10 Slideshow | `SlideshowPage.qml` | `Page`, `KeyNavigationGroup`, `PlaceholderMessage` | CastRoundButton, two-layer crossfade |
| T11 Slideshow options | `SlideshowOptions.qml` | `ContextDrawer`, `ContextDrawerHeader`, `ComboBoxDelegate`, `SwitchDelegate` | ConfirmDialog (live album) |
| T12 Screen mirror | `MirrorView.qml` | `BackHandler`, `KeyNavigationGroup`, `BusyIndicator`, `Label` | DecisionPanel, CastButton, MirrorDetails, ConfirmDialog |
| T13 Connections | `ConnectionsPane.qml` | `ContextDrawer`, `ContextDrawerHeader`, `BusyIndicator`, `ButtonDelegate`, `ComboBoxDelegate`, `SwitchDelegate`, `Label` | ConfirmDialog |
| T14 Default players | `PlayersPane.qml` | `ComboBoxDelegate`, `BusyIndicator` | — |
| T15 Phone permissions | `PermissionsPane.qml` | `ComboBoxDelegate`, `SwitchDelegate`, `PlaceholderMessage` | permission rows |
| T16 TV preferences | `PreferencesPane.qml` | `ButtonDelegate`, `SwitchDelegate`, `ComboBoxDelegate` | TextDialog, ConfirmDialog (Update now while something plays) |
| T17 Pairing request | `PairingRequestView.qml` | `Dialog`, `DialogButtonBox`, `Label` | surface window, a custom modal scrim |
| T18 Couchside hand-off | `CouchsidePage.qml` | `Page`, `ProgressBar`, Kirigami `ImageColors`, `PlaceholderMessage` | artwork-derived colour (falls back to mint below 4.5:1 contrast) |
| T19 AirPlay guide | `AirPlayPage.qml` | `Page`, `KeyNavigationGroup`, `Label` | AirPlayGlyph |
| T20 Playback recovery | `RecoveryView.qml` | `BackHandler`, `KeyNavigationGroup`, `Label` | DecisionPanel |
| T21 Phones | `DevicesPage.qml` | `Page`, `ListView`, `PlaceholderMessage` | — |
| T22 Cast history | `HistoryPage.qml` | `Page`, `ListView`, `ContextDrawer`, `PlaceholderMessage` | ConfirmDialog |
| T23 Browser access | `BrowserPane.qml` | `ButtonDelegate`, `ContextDrawer`, `ContextDrawerHeader` | TextDialog, ConfirmDialog |
| T24 Proxy configuration | `BrowserProxyPage.qml` | `Page`, `KeyNavigationGroup`, `Label` | QrPanel, FocusRing |
| T25 Test of browser access | `BrowserTestPage.qml` | `Page`, `BusyIndicator`, `Label` | step lines |
| T26 Set up an iPhone | `BrowserPhonePage.qml` | `Page`, `Label` | QrPanel |
| Settings frame | `SettingsPage.qml`, `SettingsPane.qml` | `Page`, `KeyNavigationGroup`, `BackHandler` | the rows sit in a Flickable inset by the ring's reach, so the ring is never clipped |

## Library limits found at the pin

- The `Sidebar` rail is 84 units wide (`railWidth` is read-only; the design shows 96), and
  `ApplicationWindow` always places it on the left, even in right-to-left layouts. The selected
  entry's tile is drawn by the private `SidebarEntry` at the entry's full size (about 68×54
  units); only its colours can be changed, through Kirigami theme colours.
- `PlayerOverlay`'s title and labels and `MediaCard`'s labels cannot be restyled: weight and size
  are the library's own.
- `ContextDrawer` has no `edge` property; `ContextDrawerHeader` shows a large centred icon and
  title (T11).
- `Dialog` does not give focus back to its opener; the app does this itself (`openFocusItem` in,
  opener's `forceActiveFocus()` out).
- `BackHandler` only works in the active window, so the decision surface asks to be activated
  when it shows.
