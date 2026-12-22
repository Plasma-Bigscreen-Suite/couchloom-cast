# Couchloom Cast — implementation brief

Build **Couchloom Cast**, a local casting and control system for KDE Plasma Bigscreen. Deliver a real TV receiver, a native Android app that works on GrapheneOS without Google Play services, and an iPhone experience using Apple Shortcuts, a Safari web app and an optional compatible AirPlay receiver. Use this name in every user-facing surface. Use `couchloom-cast` for a new repository. Retain upstream names and identifiers where required for compatibility.

A person should be able to share a YouTube link from their phone, watch it open in their preferred TV app at the supplied time, put the phone down and keep watching. Music should reach their living room speaker. Movies should land on the right Stremio detail or episode. A family member should be able to show a particular photo without uploading anything. Mirroring always requires a deliberate action.

## Start here

1. Inspect the repository, local instructions and the linked upstream interfaces. Record the revisions, available build tools, application IDs, capabilities and missing integrations. Work in this repository. Preserve unrelated changes. For required upstream changes, prepare small reviewable patches and describe their installation. Do not publish, sign with someone else’s identity or change external repositories without authorization.
2. Load the visual references. `TV/` contains T01–T20 at 1920 × 1080. `Phone/` contains P01–P24 at 1170 × 2532. `Boards/` groups them four at a time. The design PDF has the same IDs, with each board followed by its four screens. If only boards are attached, the captions identify the screens. Build real layouts, focus, data and controls. Do not use screenshots as the interface. Keep board headings, device frames, PDF navigation and screen IDs out of production.
3. Use `Artwork/` for the proposed loop mark, icon and original design fixtures. The albums, titles, playback times, room names, device names, QR codes, pairing codes and URLs in the pictures are sample data. The pictures show a configured household, including optional services and permissions. Start a fresh install with private access, public invites, history and AirPlay off. Use deterministic fixtures in screenshot tests only. Production must generate fresh valid invites and use real artwork, metadata, providers and state. Never ship a fake connection or a sample catalog as active media.
4. Coordinate subagents as described below. Establish a shared schema, sample state snapshots and a short test plan first. Then proceed through implementation, integration, testing and documentation. Keep going after the first working route. Cover all features below. If hardware or credentials are missing, finish all independent work and clearly label the untested paths.

## Delegate to six subagents

The lead agent owns shared contracts, migration decisions, integration, dependency pins, code review, build verification and the final report. Assign separate directories or worktrees. Have each agent report changed files, interfaces consumed, tests run and unresolved dependencies. Resolve conflicting assumptions before merging.

| Agent | Ownership | Required output |
|---|---|---|
| 1. Receiver and sessions | `receiver/`, `protocol/` | LAN discovery, secure pairing, browser gateway, device permissions, session state, request deduplication, multi-user queue, history and guest expiry |
| 2. Plasma Bigscreen | `tv/` | Real KDE Bigscreen UI application, T01–T20, remote navigation, focus, dialogs, settings, overlays and screenshot tests |
| 3. Android and GrapheneOS | `android/` | Kotlin, Jetpack Compose, system shares, files, local discovery, remote, media controls, consent-based mirroring sender and APK build |
| 4. iPhone and web | `web/`, `shortcuts/` | Responsive Safari app, browser pairing, guest entry, install help, Apple Shortcut workflow, deep links, accessible web controls and deployment checks |
| 5. Playback and photos | `adapters/`, `media/` | VacuumTube, Stremio TV, Couchside and Music Assistant, direct playback, files, read-only Immich, mirroring receiver and optional UxPlay integration |
| 6. Suite integration and verification | `integrations/`, `packaging/`, `tests/e2e/` | Couchloom Remote, HDMI-CEC, Home Assistant, packaging, CI, privacy checks, end-to-end scenarios and device matrix |

Align these boundaries with an existing repository if one is present. Let the native receiver own session state independently of the TV view so switching apps never kills the cast. Prefer existing suite transports and libraries. Publish versioned contracts for new functionality. Keep platform-specific code behind small interfaces. Avoid duplicated background services.

## The casting flow

```mermaid
flowchart TD
  S["Share, paste or select media"] --> A{"Paired phone or guest?"}
  A -->|Neither| P["Pair or scan a guest invite"]
  P --> A
  A -->|Authorized| R["Resolve type, room and compatible player"]
  R --> D{"User action and TV policy"}
  D -->|Queue| Q["Add once to this TV's queue"]
  D -->|Ask| H{"TV decision"}
  H -->|Decline| N["Leave current playback alone"]
  H -->|Queue| Q
  H -->|Allow| W["Wake or switch input if permitted"]
  D -->|Play now| W
  Q -->|Turn arrives| W
  W --> C{"Available route"}
  C -->|App| F["Open typed content in the TV app"]
  C -->|Playable media| V["Play on TV or display selection"]
  C -->|Unavailable| E["Offer another route or explicit mirroring"]
  F --> T["Report observed state to phone"]
  V --> T
```

Treat `queued`, `awaiting_approval`, `opening`, `ready`, `playing`, `paused`, `ended`, `declined`, `expired`, `canceled` and `failed` as distinct results. App focus and a successful navigation response only establish what the adapter observed. Show “Ready in Stremio TV” until playback is confirmed. Keep sending the real result to the initiating phone even after the user changes apps.

A request needs a stable command ID, TV ID, sender identity derived from its authenticated session, media type, typed reference or temporary transfer handle, optional title and start time, selected player and requested action. Keep incoming links transient. Use a TV-owned session ID, ordered events and monotonically increasing revisions. Reconnect with a fresh snapshot. Deduplicate at the receiver across connections and reconcile an uncertain result before retrying. Never send the same interruption twice.

## Routing rules

Classify on the receiver. Let the phone preview a proposed action. Try structured app IDs and valid media URLs before offering mirroring. Check that an app is installed, reachable and capable of the requested operation. Offer a one-time compatible override or save it per media type and TV with permission. If a preferred app is missing, tell the person what changed and let them choose another.

| Input | Default behavior | Important edge case |
|---|---|---|
| YouTube video, playlist, Short or live link | Use the user’s VacuumTube `bigscreen-bridge` branch. Normalize supported URLs, validate IDs, preserve playlist context when supported and open via the existing bridge. | Check music hosts first. Read an explicit `t` or `start` value and wait for the correct media and seek capability. Never seek live media blindly. |
| Film, series or episode | Resolve known IDs first. Use an authorized catalog or library for title, year, season and episode lookup. Open the exact Stremio TV details or selected episode. | Show T08 if matches are ambiguous. Never select a source or start a movie automatically. For no match offer manual search. |
| YouTube Music, Apple Music and other supported music sources | Resolve the URL through configured Music Assistant providers to a track, album or playlist. Target the correct room’s Sendspin player. Use Couchside for the TV experience. | If necessary, offer a confirmed artist, title, release or ISRC match. Do not silently substitute content. Explain missing provider access. |
| Immich asset, set or album | Resolve only authorized IDs. Display the exact items in the original order, with photos, video, previous, next and slideshow. | Never upload, edit, delete, tag, favorite or create an album. Enforce this in the service interface and network tests. |
| Phone photo, video, audio or file | Use a bounded, private transfer to the TV. Track progress and support cancellation. Play the file from a managed temporary location. | No Immich write. Discard after the session, cancellation, expiry or cleanup following a crash. Respect queued media lifetimes. |
| Direct HTTP(S) media or accessible website | Prefer TV-side playback using a managed libmpv player for supported MP4, WebM, HLS, DASH and audio. For web pages use supported public metadata or an authorized provider resolver. | HTML alone is insufficient. Validate the actual resource. For login, DRM, unsupported codecs or expired URLs offer an honest recovery route through T20. |
| Explicit phone mirroring or AirPlay | Enter a separate, visible live session. Provide stop controls on both ends wherever the protocol permits. | Never start capture after a failed link. AirPlay does not guarantee the original URL, YouTube ID or player control. Do not infer them from the picture. |

For “Continue on TV”, use a supplied timestamp, explicit resume action or verified saved progress. Never claim access to another phone app’s current playhead. Show the source and let the sender switch the time off. Do not seek a different item that appeared while loading. Direct playback should survive the phone disconnecting once the TV owns the source. A transfer still in progress and live mirroring depend on the sender.

## Integrate with the actual Couchloom projects

- Start with the [suite repositories](https://github.com/orgs/Plasma-Bigscreen-Suite/repositories), [shared contracts](https://github.com/Plasma-Bigscreen-Suite/plasma-bigscreen-suite/blob/main/docs/contracts.md) and [bridge protocol](https://github.com/Plasma-Bigscreen-Suite/bigscreen-bridge/blob/main/docs/protocol.md). Check current branches and advertised capabilities. Retain the existing typed adapter contract and focus coordination. Keep its bearer token inside the trusted TV service. Preserve pinned TLS behavior and the bridge’s browser-origin restrictions.
- For [VacuumTube](https://github.com/Plasma-Bigscreen-Suite/VacuumTube/blob/bigscreen-bridge/docs/bigscreen-bridge.md), use the existing bridge adapter to reach the private local hook. Verify the actual video ID before seek or playback reporting. Distinguish bridge and hook vocabularies. For [Stremio TV](https://github.com/Plasma-Bigscreen-Suite/stremio-tv/blob/main/docs/bigscreen-bridge.md), use movie or series identifiers and the verified series ID plus video ID for episodes. Provide a typed lookup adapter where search is absent.
- [Couchside](https://github.com/Plasma-Bigscreen-Suite/couchside) handles navigation and display. Music Assistant owns playback and its own music queue. Map the TV’s chosen Sendspin destination correctly. Avoid duplicating music commands when the Cast queue advances. Observe the active provider’s actual end state.
- Reuse [Plasma Ambient’s Immich integration](https://github.com/Plasma-Bigscreen-Suite/plasma-ambient/blob/main/docs/immich.md) for read-only patterns. Verify exact asset support before relying on it. If necessary implement a dedicated read-only viewer or a small scoped extension. A random screensaver cannot fulfill an exact selection. Leave normal Ambient preferences intact after the cast.
- Use [Couchloom Remote](https://github.com/Plasma-Bigscreen-Suite/bigscreen-remote) on session bus `org.bigscreen.Remote` at `/org/bigscreen/Remote`. Check `CecConnected`, `TvPower` and `ActiveSource`. Invoke `PowerOn()` and `MakeActiveSource()` only after approval and only when needed. Bound retries. Support the configured volume target. If the adapter only has step controls, show plus, minus and mute. No guessed percentages. For navigation use a verified, allowlisted control interface or supply a minimal local extension. Do not expose arbitrary keys, raw CEC, shell commands or desktop input over the network.
- Extend [Home Assistant integration](https://github.com/Plasma-Bigscreen-Suite/ha-bigscreen-bridge) additively. Expose availability, receiver state, queue length, allowed media controls, send, enqueue and stop. Apply permissions and suppress private metadata. Avoid duplicate players and feedback loops. Reuse [Glance](https://github.com/Plasma-Bigscreen-Suite/plasma-glance) for supported overlays. Interactive TV decisions require a focusable surface that works over another foreground app and restores that app’s focus.


## Phone setup and casting

### iPhone and iPad

Support all three paths. Everyday link casting should work without distributing a native iOS app. Provide plain-language setup from the TV QR and a permanent “Phone setup & shortcuts” page.

1. **Apple Shortcut.** The TV opens T03. The camera opens a trusted setup URL. Offer “Add Shortcut” on P03 and show Apple’s normal confirmation. Provide a real distributable `Cast to Couchloom` Shortcut configured to show in Share Sheet for URLs, Safari pages and text containing a URL. Let the user set their receiver’s trusted origin during setup. Extract the shared link, preserve timestamps, choose among multiple links and open a P08 preview in Safari. Use an ephemeral handoff or a bounded, locally parsed fragment that is removed immediately before fetching resources. Keep the sender’s authentication in its own browser context. Never include reusable credentials in a shared Shortcut, link, clipboard or invite. If there is no input, open P07 with an explicit Paste action. Include optional shortcuts for opening the remote and adding to queue, subject to the same permissions.
2. **Safari web app.** Offer “Open web remote” immediately and show Share → Add to Home Screen, with Open as Web App where available. Supply a manifest, icons, safe-area layout, reconnect behavior and an offline shell without cached personal media. Re-pair if Safari and the installed app have isolated storage. Work with user-picked media and links. Do not assume an iOS web app can register as a universal native share target, discover local services by scanning the LAN or stay running in the background.
3. **Optional AirPlay.** Integrate a supervised [UxPlay](https://github.com/FDH2/UxPlay) receiver on Linux where supported. Provide an enable switch, unique room naming, receiver access controls, connection status and clear instructions for audio, supported video and Control Center → Screen Mirroring. Verify builds, codecs, source app behavior and device support. Direct URL handoff through the Shortcut is the reliable path for app-specific routing. Treat metadata and direct video as optional. Report incompatibilities honestly, including protected content. Disable the receiver by default until configured.

Follow Apple’s [Shortcut distribution](https://support.apple.com/guide/shortcuts/share-shortcuts-apdf01f8c054/ios) and [web app installation](https://support.apple.com/guide/iphone/open-as-web-app-iphea86e5236/ios) instructions. If signing or sharing needs an Apple device or owner account, provide the actual action list, import questions, build and release steps and a tested web fallback. Hide unavailable install actions behind a working setup guide. Never invent an iCloud URL, label an unsigned sample installable or promise App Store acceptance.

### Android and GrapheneOS

- Deliver a standard APK. Use platform networking, NSD/mDNS, Android Keystore, the system picker, a bundled offline QR reader and documented AndroidX libraries. No required Play services, Firebase, Google Cast SDK, account, always-on listener, special accessibility access or root. Support [GrapheneOS](https://grapheneos.org/usage) with Google components absent. Explain denied Network or nearby-device access. Manual address plus code handles failed discovery. Permission denial still needs an honest explanation.
- Register Android Sharesheet targets for text/URLs, images, video, audio and multiple items. Handle `ACTION_SEND`, `ACTION_SEND_MULTIPLE`, ClipData and temporary content URI grants. Validate incoming data. Preserve the pending share during pairing. Let the user choose a TV and review the destination before submitting.
- Use [Android media controls](https://developer.android.com/media/implement/surfaces/mobile) and Media3 or the appropriate platform session for genuine remote playback. Implement supported play, pause, seek, skip, stop, mute and volume actions, headset handling where appropriate and prompt cleanup on session end. Respect notification privacy. Expose pinned shortcuts to the remote, preferred room and link sender where supported.
- For Android mirror use [MediaProjection](https://developer.android.com/media/grow/media-projection), current foreground service rules and fresh OS consent per capture. Prefer an encrypted local WebRTC transport with authenticated signaling. Handle rotation, scaling, latency, network loss, supported audio and a visible Stop action. Release resources on revocation. Protected windows and restricted audio stay protected.

### Pairing, security and shared rooms

- Give each TV a stable identity independent of its address. Use authenticated, encrypted local communication. Discover by room name, then verify identity. TV-generated QR codes and one-use manual codes expire, rotate and require approval for persistent pairing. Bind the on-screen confirmation to the device and session, rate-limit attempts and invalidate codes after use. Support immediate phone revocation, key rotation and explicit re-pair after a changed identity.
- Add a dedicated, narrowly scoped Cast gateway for browser and mobile clients. The existing bridge rejects browser origins and its private certificate does not establish Safari trust. Keep its native pairing restricted. Provide a practical browser-trusted HTTPS setup, for example an owner-controlled hostname with local DNS and a valid certificate provisioned via DNS validation. Package a reverse-proxy example, a setup health check and renewal guidance. Do not require exposing the TV publicly. No bypassing certificate warnings. On an unconfigured installation, show how to enable browser pairing and continue offering supported native paths.
- Separate persistent pairing from guest QR access. A guest invite creates a short-lived, revocable browser session for one TV. Guests may queue and ask to play now. Default to no private album access, remote, wake, account settings, other rooms or history. Permit a host to extend or end the invitation. Expire outstanding requests and idle clients. Use origin validation, secure scoped cookies, CSRF protection, bounded requests and redacted logs. Enforce these checks on the receiver for every operation.
- Set interruption rules per device and room. Allow **Play now**, **Ask on TV**, **Queue only** and **Block**. A trusted device can be explicitly granted interruption rights. New devices start with Ask. Guest requests default to TV approval and a safe focus on **Add to queue**. Timeout leaves current playback untouched. A phone changing its request to queue must atomically cancel the interruption request. Handle simultaneous actions exactly once.
- The TV owns one ordered queue per room across music, video, photos and other supported items. Show identity, title, source, duration and available actions. Support reorder, remove, skip, retry and clear with role checks and confirmation. Guests can manage their own pending items only. Handle unknown durations, manual stops, unavailable players and streams with no natural end. Pause advancement on a Stremio entry awaiting a person. Do not let an old player’s end event advance a new session.
- History is opt-in, clearable, replayable and isolated by room and permission. Provide individual removal, clear all and private sessions. Resolve safe references again on replay. Do not persist signed URLs, private thumbnails, credentials or temporary file paths. Avoid recording private sessions in history, logs, Home Assistant or push notifications. Keep the chosen TV visible at submission. After reconnecting, revalidate the target before resending.
- Validate all URL, metadata, artwork, playlist, segment and redirect requests. Prevent arbitrary server-side network access, including loopback, link-local, private services and DNS rebinding. Allow owner-configured local sources such as Immich only through scoped adapters. Isolate direct player access and enforce the same limits on its nested requests. No browser-cookie extraction, hidden capture, shell interpolation or access-control bypass. Store service credentials on the TV only.

## Visual direction

Create a cinematic receiver that belongs on Plasma Bigscreen. Let the artwork occupy most of a playback screen. Use a restrained KDE settings layout where lists, values and focus are easy to read from across a room. Preserve the proportions, hierarchy, spacing, imagery and interaction priority in the pictures. Use dynamic colors subtly behind media. Keep the action color and focus treatment consistent.

### KDE component requirements

Use [KDE/bigscreen-ui](https://github.com/KDE/bigscreen-ui) throughout the television app. Import `org.kde.bigscreen.ui as BigscreenUI`. Inspect the [public component list](https://github.com/KDE/bigscreen-ui/blob/master/src/CMakeLists.txt), component sources and examples before writing QML. Prefer the real public types for every supported control. Add application-specific composition for the pairing QR, permission indicator and transport bindings. Record any necessary custom replacements and why the library could not cover them. Do not fork the whole visual toolkit, copy private QML or substitute an embedded web dashboard.

- Pin and test a compatible revision. The reviewed [build file](https://github.com/KDE/bigscreen-ui/blob/master/CMakeLists.txt) requests CMake 3.30, C++20, Qt 6.11 and KF 6.14. Verify against the actual target and include the QML module, Kirigami, translations, ColorScheme, CoreAddons and desktop control style in packaging. If a distro lacks it, provide a reproducible compatible build. Verify clean-machine imports.
- Use `ApplicationWindow`, `StackView`, `Page`, `ScrollablePage` and `Sidebar` with a compact rail. Use `KeyNavigationGroup`, `EnterKeyHandler` and `BackHandler` with the visible focus owner. Preserve an unbroken D-pad path, a visible focused item and return focus after dialogs. Back dismisses the top layer then returns to the previous view. A single press must never pop multiple layers.
- Compose media with `AmbientBackground`, `BackdropImage`, `HeroBanner`, `ContentRail`, `MediaCard`, `MediaGrid` and `PlayerOverlay`. Map controls to verified player capabilities. For direct video use `PlayerOverlay` and `SeekBar`. Convert bridge seconds to QML milliseconds exactly once at the boundary. Test both directions. Keep the overlay out of external apps’ own player views.
- Use `ContextDrawer`, `Dialog`, `DialogButtonBox`, `Toast`, `PlaceholderMessage` and `BusyIndicator` for temporary states. Use `ListView` and the public `ButtonDelegate`, `ItemDelegate`, `ComboBoxDelegate`, `SwitchDelegate` and theme controls for T13–T16. Preserve normal KDE theme, font, motion, keyboard and accessibility behavior.

### Dimensions and interaction

| Element | Reference geometry and styling |
|---|---|
| Palette | Canvas `#0C1118`, raised surface `#1C2630`, main text `#F5F8FA`, secondary `#B4C1CD`, focus/primary `#8AF0D3`, on-mint `#092920`, secondary brand loop `#BAB5FF`, warning `#FFCD99`. Use artwork-derived peach and violet for music only when legible. |
| TV | Compose on a 1280 × 720 logical plane, rendered at 1.5× for the PNGs. Keep important content about 5% from outer edges. Compact rail about 96 units wide. Main content starts near x=146 with the rail and x=64 without. Top brand baseline area near y=57. |
| TV type and focus | Use the KDE system font, with Inter as the reference. Titles 42–56 logical units, secondary headings 24–30, actions 19–21, metadata 16–19. Buttons about 56 high with 13-unit corners. Use a 3-unit mint focus ring, narrow dark separation and a clear selected state. Do not clip the focus ring in scroll views. |
| Phone | 390 × 844 logical reference, 3× PNG. Respect device insets. Side margins 20, gaps 12–20, button height 52, corner radius 14, panels 16–20, headings 22–30, body 15–17, secondary 13–14. Aim for 48-unit hit targets. Use platform text scaling and accessible scrolling. |
| Navigation | Home, Remote, Queue and More are the four phone destinations. Keep active icon and label mint. Hide the bar for a focused task. Keep primary actions within thumb reach. Use the OS back stack and actual browser controls. |
| Motion | Short 140–200 ms focus and panel transitions. Fade controls after about four inactive seconds when safe. Respect reduced motion, text expansion, RTL, high contrast, 720p, 1080p, 4K, compact phones and landscape. Avoid parallax or movement while choosing an action. |

The looping mint and lavender symbol is a proposed Couchloom Cast mark. Use it at the sizes in the references. Prefer KDE icon theme symbols on TV and equivalent native icons on phones. Pair color with a label, icon or checkmark. An accessible system theme takes priority over exact sample colors.


## Screen-by-screen implementation map

Use the PNG whose filename starts with the matching ID. The pictures depict representative states. Implement the other states described here using the same components, including disabled, loading, empty, denied, canceled, timed-out and offline. No dead buttons. Route unavailable actions to useful setup or recovery.

### Television

| ID | Required layout, default focus and outcome |
|---|---|
| T01 | **Welcome.** Full-bleed mountain artwork, left scrim, wordmark and clock. Editable room name. Focus Pair a phone. Set up later enters T02. |
| T02 | **Receiver home.** Compact left rail, readiness dot, large room title, Pair a phone and Guest access. Recent media rail below. No history means a calm invitation to cast. Devices opens pairing and the paired-device list. |
| T03 | **Pair a phone.** Left instructions and large manual code, right high-contrast QR with quiet zone and countdown. New code invalidates the previous one. Scan on iPhone leads to P03. Android offers P01 or opens the installed app. |
| T04 | **Guest access.** Distinct guest QR. Show end time and count. Add 30 minutes or End access. On expiry disable the invite and reset the displayed code. |
| T05 | **Incoming cast.** Compact lower-left approval over uninterrupted media. Show sender, guest status, thumbnail and what will pause. Focus Add to queue. Play now and Decline remain separate. Send the result to P24. |
| T06 | **Direct player.** Edge-to-edge video. Sender and title at upper left. Elapsed and remaining time above transport, rewind, focused play/pause, forward, captions, queue and overflow. Live media uses a live indicator when seeking is unavailable. |
| T07 | **Shared queue.** Left current item with progress. Right numbered count, contributors and upcoming list. Focus first upcoming row. Expose Move up/down through the remote action menu. |
| T08 | **Movie matches.** Explain why on the left. Offer posters, year and type on the right, along with Cancel. Select the 2023 match to open details. Make ambiguous TV episodes equally explicit. |
| T09 | **Immich gallery.** Title and count, Slideshow and Options, five-column grid, video duration badges. Focus the exact requested asset. Keep private data hidden until authorized. |
| T10 | **Slideshow.** Fit original proportions with neutral bars. Hide the bottom strip while viewing. On input show title, current index, previous, pause, next and options. |
| T11 | **Slideshow options.** Right drawer. Photo duration, transition, loop, fit and live album. Reference state uses eight seconds and crossfade. Live updates require explicit approval for a whole album. Preserve the current photo as new items arrive. |
| T12 | **Screen mirror.** Center the source with correct aspect ratio. Show a visible session badge, sender and Stop mirroring. Never stretch portrait content or hide the stop affordance permanently. |
| T13 | **Connections.** Two panes. Show verified status for Immich, Music Assistant, Home Assistant and AirPlay. Selecting a row opens setup, permission test, reconnect and disconnect with redacted credentials. |
| T14 | **Default players.** List five media categories with current player aligned right. Open only installed, compatible choices. Provide a reset action and an explanation for missing apps. |
| T15 | **Phone permissions.** Per-device interruption rule, wake, remote, private albums and revoke. Confirm removal. Do not allow the sender to elevate itself. |
| T16 | **TV preferences.** Room name, CEC wake and HDMI switching, guest decisions, history and artwork colors. Persist independently for each receiver. |
| T17 | **Pairing request.** Centered device and matching code dialog. Require explicit approval. No automatic grant on timeout. Decline invalidates the request and informs P04. |
| T18 | **Couchside handoff.** Square album art right, soft extracted color background, song and progress left, Open Couchside, pause and queue. Reflect Music Assistant state. |
| T19 | **AirPlay guide.** Separate current-room instructions for output and full-screen mirroring. Only advertise availability when the service is actually reachable. Link to receiver settings. |
| T20 | **Playback recovery.** Preserve existing playback. Explain why the new item failed and offer only relevant alternatives. Provide Find in Stremio for a known title, How to mirror and Close. |

### Phones and browser

| ID | Required layout and behavior |
|---|---|
| P01 | **Android setup.** TV hero, APK option, browser option and iPhone setup link. Offer Open app when supported. Show build version, verification and install guidance before download. |
| P02 | **Find a TV.** Named nearby rooms, refresh, QR scan, pairing code and manual address. A code must be scoped to a known receiver. Explain network isolation or permission denial. |
| P03 | **iPhone setup.** One clear Add Shortcut card, Apple confirmation guidance, Safari home-screen instructions, web remote and optional AirPlay guidance. Retain a way to pair without the Shortcut. |
| P04 | **Pairing approval.** Show the correct room, device, matching code and timer. Allow cancellation. Resume any pending share only after approval. |
| P05 | **Dashboard.** Connected-room selector, tappable current-media card, progress and pause. Three quick actions for Link, Photos and File. Recent casts below. A source picker distinguishes phone media from Immich. |
| P06 | **Android share sheet.** Register the Couchloom Cast target. This picture illustrates the OS surface. Android controls ordering and appearance. Never imitate the chooser inside the app. |
| P07 | **Browser sender.** Room, link input, clear, explicit Paste and Preview on phone. Handle clipboard denial with manual entry. Preview cannot start playback. |
| P08 | **Media preview.** Artwork, duration, title, source, destination, compatible player and optional Start at time. Play now or Add to queue. Apply the sender’s real permissions to labels. |
| P09 | **Remote.** Current room, now playing, large circular D-pad and OK. Back, Home, keyboard, power, seek, play/pause and volume. Provide mute and stop. Confirm power-off. Allow text only through an authorized, focused text entry interface. |
| P10 | **Shared queue.** Same current and upcoming media as T07, including contributors. Drag handles plus accessible move actions. Show pending changes and resolve conflicts with the latest TV revision. |
| P11 | **Cast history.** Group by day. Include private session switch, item options, replay through P08 and confirmed Clear all. Exclude media marked private. |
| P12 | **Your TVs.** Paired list with online and preferred status. Select a room, then configure its players and allowed wake behavior. Preferred shortcut target is explicit. Never send to another TV silently. |
| P13 | **Immich picker.** Three-column gallery, Select all, multi-selection, visible checkmarks, video badges and count-aware action. Disable live follow for a partial selection. A single photo is sent alone. Offer a separate, explicit full-album slideshow action. |
| P14 | **Photo controls.** Current image, index, location if permitted, thumbnail strip, swipe, previous, pause, next and options synchronized with T10–T11. Show only authorized items. |
| P15 | **Local transfer.** File preview, name, size, progress, temporary-copy notice and Cancel. Continue to playback only after validation. Handle low space, source loss and retry without leftover files. |
| P16 | **Guest browser.** No install. Name, link, resolved preview, invite expiry, Add to queue and Ask to play now. No paired-only controls. |
| P17 | **Music controls.** Artwork, title, artist, release, progress, transport, volume and queue. Show shuffle, repeat or seek only when supported. Let users identify the speaker. |
| P18 | **Ready in Stremio.** Correct poster, year or episode. Make the TV source-selection step explicit. Offer Open remote and Choose another match. No false playing indicator. |
| P19 | **Screen mirroring.** Explain who can see the screen, sensitive notifications and restricted audio. Continue to Android invokes the actual system prompt. iPhone receives system instructions from T19. |
| P20 | **Android media controls.** An OS-owned lock-screen and notification example. Publish accurate remote session, artwork, position and actions. Honor privacy settings. Never draw a fake lock screen. |
| P21 | **Preferences.** Your TVs, history, mirror, privacy, media controls, nearby discovery and phone setup. Surface only functions supported on that platform. |
| P22 | **Offline recovery.** Preserve a safe pending preview, explain the failure, Try again or Choose another TV. Reconcile prior command status and ask before sending again. |
| P23 | **Player override.** Only applicable handlers on this room’s TV. Select once by default. Persist only with the explicit toggle and permission. Identify browsers as page openers when playback is unverified. |
| P24 | **Guest request.** Display the submitted item and target, live waiting status, queue instead and cancel. Resolve to approved, queued, declined, expired or canceled. |

## Acceptance tests and release evidence

Build the first complete path from T03 to P04 and T17, then P06 or P07 to P08 to real VacuumTube playback and P09. Continue through the remaining routes. Use fixtures for repeatable tests and separate them from live-device checks.

1. **YouTube.** Share a video at 734 seconds from Android, GrapheneOS without Play services and an iPhone Shortcut. Confirm the TV opens the selected video once, seeks to 12:14 after readiness and reports the actual time. Try a missing default player, another room and an unsupported live seek. Confirm direct-video T06 independently using a TV-playable source.
2. **Guest interruption.** While Alex watches Alpine Light, Jules requests Coast by Rail via P16. T05 and P24 refer to the same request. Queue it without interrupting. Verify the order Violet Hour, Coast by Rail, Into the blue on T07 and P10. Race approval against cancel, restart, expiry and a duplicate submission. Verify no second cast.
3. **Film and music.** Resolve the two The Crossing fixtures. Select 2023 and verify Stremio details with no autoplay. Test a precise episode and an unknown title. Send Apple Music and YouTube Music links through configured Music Assistant providers. Confirm the correct room, one playback command and no false success when a provider is unavailable.
4. **Photos.** Send only the red bicycle on P13. Verify the TV receives exactly one authorized asset. Separately send the entire nine-item album starting at photo four. Confirm matching T09, T10 and P14. Show video six, enable album updates and confirm duplicates do not reorder the current photo. Verify no Immich mutation or upload. Cancel a phone transfer at 42% and verify cleanup.
5. **Streams and mirroring.** Test a playable website, direct playlist, sign-in page, invalid URL, expired media and denied screen capture. Verify the current show survives failed requests. Check real consent, Stop, rotation, unsupported audio, AirPlay availability and disconnection. Never promise protected playback.
6. **Room controls.** Test trusted interruption, guest denial, scoped browser sessions, history deletion, private playback, disconnected CEC, HDMI selection, Home Assistant updates, lock-screen controls and credentials revoked mid-session. Test certificate renewal and identity change. Make the pairing and guest setup work over a real network with no certificate bypass.
7. **UI.** Capture each implemented screen using the matching fixture and compare side by side against T01–T20 and P01–P24. Check every TV route with only direction keys, OK and Back, including modal dismissal, restored focus and no traps. Check Android TalkBack, iPhone VoiceOver, long strings, reduced motion, empty states and 200% phone font scaling. Document any intentional differences caused by native controls.

Deliver source, reproducible build and local install commands, a TV service and launch entry, Android debug APK and release-signing instructions, the browser deployment and DNS/TLS guide, Shortcut workflow and release instructions, tests and a capability matrix. Include diagnostic steps for pairing, failed playback and unavailable optional services. Keep credentials and private media out of logs and fixtures. Supply an updated screen-to-source index, screenshots and a short report listing verified results, device-only checks still pending and any needed upstream patches. Distinguish automated tests, emulators, actual hardware and untested paths.

