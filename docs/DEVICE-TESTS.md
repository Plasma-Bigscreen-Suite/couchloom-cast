# Device tests: a real phone, the real TV, a routed VLAN

What automated tests cannot prove. Every item here is **manual, needs hardware**, and is `untested` (the
labels are in [TEST-PLAN.md](TEST-PLAN.md)) until someone runs it and writes down the result. A pass in a
loopback test, an emulator or an offscreen render does not count here.

The phone app's own checks (Sharesheet, permissions, TalkBack, updates) are in `docs/DEVICE-CHECKS.md` of
couchloom-cast-android (D01-D102); this list refers to them instead of repeating them. What the automated
end-to-end tests cover is in [tests/e2e/MATRIX.md](../tests/e2e/MATRIX.md).

Items marked with a branch wait for it: the expected result is the acceptance goal, not something the
released version does.

| Mark | Branch |
|---|---|
| sender | `feat/mirror-sender` (couchloom-cast-android) |
| audio | `feat/mirror-audio` (couchloom-cast-android) |
| share | `feat/share-classification` (couchloom-cast-android) |

## Before you start

- Write down: phone model, Android or GrapheneOS build, app version, TV, receiver version, Flatpak or
  per-user install, Wi-Fi band, and the network setup (N1-N5 below).
- On the TV run the doctor with `--peer <phone address>` and keep its output.
- Keep the receiver's log open; [TROUBLESHOOTING.md](TROUBLESHOOTING.md) has the command for each install.
- Record each result as: item, date, setup, passed or failed, what was seen, and the `Mirror …` or
  `Command …` lines of a failure.

## Networks

Run V01, V04 and V08 on each of these; the rest on the one you use.

| # | Setup | Expect | Status |
|---|---|---|---|
| N1 | Phone and TV on one network | the TV is found by itself; mirroring connects | manual, needs hardware |
| N2 | Separate routed VLANs, only the two rules of [NETWORK.md](NETWORK.md) | not found by itself; pairing with **Enter address** and the code works; mirroring connects | partly passed 2026-12-23 (first run, below); mirroring still to do |
| N3 | N2 without the UDP rule | casts and the remote work; mirroring ends within 25 s with "could not reach each other on this network" on the phone | manual, needs hardware |
| N4 | The TV also has Docker, a VPN or a second network card up | mirroring still connects; the doctor lists only the real interfaces, and warns about a second network | manual, needs hardware |
| N5 | N2 with `media/mirror.json` `{"ports": "47800-47819"}` and only those UDP ports let through; ten mirrors one after the other | the doctor names the range; each mirror connects | manual, needs hardware |

**First run, 2026-12-23**, a Pixel 10 on N2 with the TV's firewall on: pairing with the address and the
code worked, and TCP and one UDP test port reached the TV. The phone's hardware H.264 encoder made
570x1280 at about 30 pictures a second while scrolling and in a video, and about 4 on a still screen, which
is expected. That measures the phone, not what the TV showed: V01-V13 are still to do.

## Mirroring: picture

| # | Waits for | Do | Expect | Status |
|---|---|---|---|---|
| V01 | sender | Mirror steady motion for 2 minutes at 720p30 | smooth, no freeze; the log's `received`, `decoded` and `shown` are close to 30 and `longest stall` stays under half a second | manual, needs hardware |
| V02 | sender | The same at 1080p30 | as V01, or an honest step down in quality | manual, needs hardware |
| V03 | sender | Scroll a long page fast for 30 s | the TV follows; no freeze after stopping | manual, needs hardware |
| V04 | sender | Type in a text field | each letter appears without a noticeable wait | manual, needs hardware |
| V05 | sender | Leave a still screen for 60 s, then open an app | the picture stays, the change appears at once | manual, needs hardware |
| V06 | sender | Play a video that allows capture for 5 minutes | smooth | manual, needs hardware |
| V07 | | Turn the phone to landscape and back | portrait: the whole picture, as high as the screen. Landscape: as V15. Never stretched, and the window does not close | manual, needs hardware |
| V08 | | Turn it ten times, quickly and slowly | as V07 each time | manual, needs hardware |
| V09 | | Block the renderer for 5 s (`kill -STOP`, then `-CONT`, on the mirror's own mpv process) | after it, the current picture within a second, not 5 s of old ones | manual, needs hardware |
| V10 | sender | Loss, jitter and a narrow link on the router (for example `tc netem`: 2% loss, 30 ms jitter, 3 Mbit/s) | quality drops, the picture keeps moving, and it recovers when the limits go | manual, needs hardware |
| V11 | sender | Mirror for 30 minutes | no growing delay, memory or heat problem; note the doctor's and the TV's figures at the start and end | manual, needs hardware |
| V12 | | Turn the phone's Wi-Fi off while mirroring | after 3 s the log says the phone is silent; after 10 the mirror ends and the app from before is back | manual, needs hardware |
| V13 | | End the renderer (`kill` the mirror's own mpv process) | another window opens by itself; killed again within a minute, the mirror ends and the phone says why; never a black screen that stays | manual, needs hardware |
| V14 | | While mirroring, reset only the phone's TCP connection to the TV (for example with a firewall rule), let it back after 5 s; then again for 20 s | the short break: the picture never stops and the log says `control connection broke off`, then `is back`; the long one: the mirror ends after 15 s | manual, needs hardware |
| V15 | | A phone longer than 16:9 on its side: open a film in full screen, then any app with something at its edges; turn **Fill the screen in landscape** (TV preferences) off and on during the mirror; also with the TV at 4K and a desktop scale such as 225% | on: no black bars on any side, circles stay round, a 16:9 film shows whole, and about a tenth of the phone is cut off left and right; off: the whole phone with bars above and below. The change comes within a second, without a new window | manual, needs hardware |
| V16 | | A phone with a camera hole on its side: a 16:9 film in its own gallery or files player, which keeps clear of the camera, then the phone turned half round; tap for the player's buttons; a film with dark scenes; then the home screen | within about 2 seconds of the film's start, and of the turn, it moves once and fills the screen: no black strip and nothing of the film missing. Buttons and dark scenes move nothing. The home screen is in the middle again after about 2 seconds | manual, needs hardware |

## Mirroring: sound

All wait for audio.

| # | Do | Expect | Status |
|---|---|---|---|
| S01 | Local music in an app that allows capture | heard on the TV | manual, needs hardware |
| S02 | Local video | heard, in step with the picture | manual, needs hardware |
| S03 | Start with the sound switch off, then with it on | silent; then heard | manual, needs hardware |
| S04 | Turn the sound off and on during a mirror | follows within a second; the picture does not stop | manual, needs hardware |
| S05 | Refuse Android's audio permission | picture only, and the phone says why; no crash, no repeated question | manual, needs hardware |
| S06 | An app that forbids capture | picture only or silence, said on the phone; other apps are still heard | manual, needs hardware |
| S07 | Turn the phone while sound plays | no gap longer than a moment, still in step | manual, needs hardware |
| S08 | Lip sync with a clapper video, at the start and after 30 minutes | not noticeably out of step either time | manual, needs hardware |
| S09 | Stop, then mirror again | sound works the second time | manual, needs hardware |
| S10 | Speak near the phone during S01 | the voice is never heard on the TV | manual, needs hardware |
| S11 | Stop mirroring while music plays | the TV is silent at once and the phone plays by itself again | manual, needs hardware |
| S12 | The per-user install on a TV without `libpulse-simple`, or with the sound server stopped | the picture is mirrored; the phone and the doctor say there is no sound | manual, needs hardware |
| S13 | Play a 440 Hz tone for 11 minutes and record what the TV plays; note the log's last line about sound | `ran out 0 time(s), 0 packet(s) left out`; no silent 10 ms; every 10 s within 0.05 % of the average pitch | failed 2026-12-23 before the fix (19 times, 10 silences, 0.11 %); to do again |
| S14 | Flash and beep together, at least 20 times, on a quiet network and while scrolling; note `drift` and `latency` of `mirror.stats` at each beep | the measured offsets' median within 40 ms; measured less `drift` stays the same from run to run (it is the phone's own: about -55 ms on a Pixel 10); `latency` below 100 ms ten seconds after the start on a quiet network | manual, needs hardware |
| S15 | Mirror a piano piece and one with long held chords for five minutes each, scrolling now and then; listen, and note `splices` of `mirror.stats` | no clicks, doubled notes or wavering; less than three splices a minute after the first ten seconds, hardly any forced | manual, needs hardware and ears |

## Taking the sound from a film

With a soundbar on HDMI eARC, and a film with Dolby Atmos in Stremio TV with direct output, so that nothing else can
play (`cat /proc/asound/card*/pcm*p/sub0/status` shows it running). Needs the bridge and the Stremio TV that release the
sound; T10 needs older ones.

| # | Do | Expect | Status |
|---|---|---|---|
| T01 | A trusted phone mirrors with sound over the film | the film pauses, the soundbar leaves Atmos, and the phone is heard from its first seconds; the log says `Sound output for a mirror: free` | manual, needs hardware |
| T02 | Mirror without sound over the film | as before this change: the film's sound is not asked to let go, and the log has no such line | manual, needs hardware |
| T03 | AirPlay from a music app over the film, with a PIN | the film pauses and the music is heard; note how much of its start is missing | manual, needs hardware |
| T04 | Cast a video file to the TV's own player over the film | the film pauses, then the video starts with sound | manual, needs hardware |
| T05 | End T01, T03 and T04 with After a cast ends on Keep paused, then on Resume | the film stays paused; then it goes on, in Atmos, from where it was | manual, needs hardware |
| T06 | A phone whose rule is Ask mirrors with sound; decline, let it expire, then allow | the film plays on without a gap in its sound; only after Allow it pauses | manual, needs hardware |
| T07 | A guest casts from Safari over the film; decline, then allow | as T06 | manual, needs hardware |
| T08 | AirPlay with Anyone on this network over the film; decline; two minutes later allow, and connect again | the phone is disconnected at once and nothing of it is seen or heard; the TV asks; the second time it plays | manual, needs hardware |
| T09 | `kill -9` the receiver during T01 | the film stays paused with Keep paused, and goes on with Resume | manual, needs hardware |
| T10 | T01 with the bridge from before, then with the Stremio TV from before | the cast plays; the doctor says whether the output is known to be free; the film stays paused | manual, needs hardware |
| T11 | AirPlay music, then a second phone mirrors with sound; end one, then the other | the film goes on (Resume) only after both | manual, needs hardware |

## Mirroring: remote and focus

| # | Do | Expect | Status |
|---|---|---|---|
| F01 | With the remote over HDMI-CEC: every key while the controls are shown, then again while they are hidden | shown: the D-pad moves between Hide controls, Connection details and Stop mirroring; hidden: the D-pad does nothing and OK shows them. Nothing under the mirror ever moves; volume, mute and power work as always | manual, needs hardware |
| F02 | The same with the Android remote (Bigscreen Remote) | as F01 | manual, needs hardware |
| F03 | Back, with the controls hidden, shown, and with Connection details open | closes the details first; otherwise asks "Stop mirroring?" with Keep focused; a second Back keeps mirroring | manual, needs hardware |
| F04 | Mirror over the launcher, then over a playing app; end it with Stop mirroring each time | what was in front before is in front again, with the focus where it was | manual, needs hardware |
| F05 | The same, ended with Home, with a phone app that does not know the background | the home screen, not the app from before; the phone says that mirroring ended | manual, needs hardware |
| F06 | A Plasma Glance notice while mirroring, then open its panel and close it | the notice takes no keys; the panel has the keys while it is open, and mirroring has them again after it | manual, needs hardware |
| F07 | Meta (the home overlay) and the power menu while mirroring, each closed again | as the panel in F06; none of them ends the mirror | manual, needs hardware |
| F08 | Mirror for longer than Plasma Ambient's idle time without a key; then start a mirror while Ambient shows | Ambient does not start; the mirror is on the screen, not behind Ambient. Known: Ambient may come back at its next change of input, until its `stop` also clears the idle state (a change in plasma-ambient) | manual, needs hardware |
| F09 | `systemctl --user restart couchloom-castd` while mirroring | the mirror goes from the TV within 3 s, the remote works in what was behind it, and the phone says that mirroring ended | manual, needs hardware |
| F10 | An iPhone over AirPlay: its screen, a video from an app, then Back, Home and Stop | the picture is not covered; the same keys, without Connection details; "Stop video" for a video | manual, needs hardware |

## In the background

Watch the load with `top` on the TV (`couchloom-castd`, `couchloom-cast`, `mpv`). B01 to B05 need a phone app
that sends `background` (CONTRACT section 16); with an older one, Home ends the mirror (F05).

| # | Do | Expect | Status |
|---|---|---|---|
| B01 | Mirror with sound, press Home, wait a minute | the home screen at once, silence, no `mpv` of the mirror, `couchloom-castd` near what it takes when idle; the phone says "in the background" within 2 s | manual, needs hardware |
| B02 | From B01, open Couchloom Cast from its tile; again, from "Screen mirroring" in the task list | the picture is back about a second after "Screen mirroring" was chosen and about two and a half after the tile (the program has to start; measured at 4K), the sound with it, without a question on the phone, in step; the remote's keys are the mirror's; Home works again | manual, needs hardware |
| B03 | B01 and B02 with a phone whose screen stands still, and with a film in landscape | the same; the landscape picture fills the screen as before | manual, needs hardware |
| B04 | From B01, stop on the phone; and close "Screen mirroring" in the task list | the mirror ends on both | manual, needs hardware |
| B05 | From B01, mirror a second phone; from B01, cast a film | either comes to the front | manual, needs hardware |
| B06 | A film cast to the TV's own video player, then Home; back through the task list; again, back by opening Couchloom Cast | paused within about 2 s and shown as paused on the phone; it plays on from there, in front | manual, needs hardware |
| B07 | The film, then open and close a Glance panel | it plays on under it | manual, needs hardware |
| B08 | The film, then the power menu, and the home overlay (Meta) | known: the bridge does not know these, so the film may pause while they are open, and so it does under a small window of another program; it plays on after | manual, needs hardware |
| B09 | The film, then open Stremio TV from a phone; close it | the film pauses while Stremio TV is in front | manual, needs hardware |
| B10 | Photos in the slideshow, Home for a minute, and back | the same photo, and the slideshow goes on | manual, needs hardware |
| B11 | Pause the film by hand, Home, and back | it is still paused | manual, needs hardware |
| B12 | On the home screen with nothing cast: a guest's request, a trusted phone's cast, pairing | each comes to the front as always | manual, needs hardware |
| B13 | From a mirror, press Home twice, a few seconds apart; then with Stremio TV in front and the mirror waiting | the home screen stays both times; nothing comes back into view or can be heard | manual, needs hardware |
| B14 | From a playing film, press Home twice | the home screen stays; the film is still paused when it is opened | manual, needs hardware |
| B15 | From a mirror, press Home and at once choose "Screen mirroring" in the task list, as fast as you can; then open the home overlay over the mirror and choose "Screen mirroring", and the same with "Couchloom Cast screen mirroring" | the picture is there within about a second each time, never black with sound | manual, needs hardware |
| B16 | With the TV app closed, start a mirror and press Home 0, 0.5, 1, 2 and 3 s after the picture comes | until the TV app's window is there, usually 1 to 2 s after the picture, the picture comes back by itself (Home was too early to be noticed; press it again); after that the mirror waits; never black with sound | manual, needs hardware |
| B17 | From B01, mirror a second phone, press Home, open Couchloom Cast | the second phone's picture waits and comes back; the remote's keys are the mirror's each time | manual, needs hardware |
| B18 | After every return in B02, press OK and Back on the remote | the mirror's controls answer | manual, needs hardware |
| B19 | A film cast to the TV's own player, then mirror a phone; stop the mirror | the film pauses under the mirror and plays on after it; never both at once | manual, needs hardware |
| B20 | While a mirror runs, `systemctl --user restart` the receiver | it has stopped within about 10 s | manual, needs hardware |
| B21 | Cast photos over a mirror, with Couchloom Cast open and with it closed; then choose "Screen mirroring" in the task list | the photos are on the screen and change; the mirror waits, and comes back over them; when it then ends, from the remote or on the phone, the photos are in front again and go on where they were, and are never "playing" behind the home screen | manual, needs hardware |
| B22 | Cast a film over a mirror; open the task list | "Screen mirroring" is there and brings the mirror back; the film pauses under it, and Play on the phone says why it does not play | manual, needs hardware |
| B23 | With a mirror shown, and again with it waiting: a cast, a second mirror, and AirPlay with Anyone on this network, from a phone that is set to ask; the same from a trusted phone | the TV asks first and nothing changes until it is answered; the trusted phone goes at once | manual, needs hardware |
| B24 | Two seconds after a mirror started, and one after it came back, open a Glance panel; turn the phone while it is open | the panel has the remote's keys until it closes, then the mirror | manual, needs hardware |
| B25 | From B01 with a phone that stops capturing while it waits, open "Screen mirroring" | "Waiting for the screen of …" until the picture is there; nothing about the sound before that | manual, needs hardware |
| B26 | From B01, end the TV app (`pkill -f couchloom_cast_tv`), cast photos, open the task list | the photos are shown; "Screen mirroring" is there and brings the mirror back | manual, needs hardware |
| B27 | Cast a film, press Home (and again: open another app), wait 2 seconds, mirror a phone, end the mirror; the same with photos, without the wait | the home screen, or that app, is there again; the film or the photos stay paused until they are opened. Known: a film comes to the front when the mirror was asked for up to about 1 s after Home, or just before it | manual, needs hardware |

## Casting

| # | Waits for | Do | Expect | Status |
|---|---|---|---|---|
| C01 | share | Share a film from the IMDb app (it shares a picture and a link) | the film's page in Stremio TV, not a picture (also D35) | manual, needs hardware |
| C02 | share | The same with a series, then with one episode (Breaking Bad, "Pilot") | the series' page; then that episode in its season, called "Breaking Bad · S1 E1 · Pilot" on the phone, never a film called "Pilot" | manual, needs hardware |
| C03 | | Spotify track, Music Assistant has Spotify | it plays, Couchside shows it (also D36) | manual, needs hardware |
| C04 | | Spotify track, Music Assistant has no Spotify | Couchside opens a search for it; nothing plays by itself | manual, needs hardware |
| C05 | | A YouTube Music track | Couchside, not VacuumTube | manual, needs hardware |
| C06 | | A YouTube link with a time | VacuumTube at that time (also D40) | manual, needs hardware |
| C07 | share | A photo, then a video from the gallery | sent and shown (also D70) | manual, needs hardware |
| C08 | | C01, C03 and C06 with the TV app closed, then already running | both work; no second window | manual, needs hardware |
| C09 | | The same with the app not installed | a clear reason and other choices; nothing else opens by itself | manual, needs hardware |
| C10 | | The app is installed without its bridge hook | it is not used silently; the reason is shown | manual, needs hardware |
| C11 | | Music Assistant stopped | the reason; no endless "opening" | manual, needs hardware |
| C12 | share | Two TVs paired, the default one off | the phone says so; nothing is sent to the other TV | manual, needs hardware |
| C13 | | A guest asks while something plays | the TV asks; the answer is followed | manual, needs hardware |
| C14 | share | Tap send twice; and turn Wi-Fi off right after sending | one playback (also D41) | manual, needs hardware |
| C15 | share | A cast that is accepted and then fails (stop the player's app while it opens) | the phone changes from accepted to failed, with the reason | manual, needs hardware |
| C16 | share | Force-stop the phone app, then share from the Sharesheet | works from a cold start | manual, needs hardware |
| C17 | | `couchloom-cast-connect music_assistant --from-couchside`, in the Flatpak | connected without typing a token; C03 works after it | manual, needs hardware |
| C18 | | C03 with Couchside unable to open (its window closed at once) | the music plays once; the phone says Couchside did not open and opens it on request, without starting the song again | manual, needs hardware |
| C19 | | Settings, Connections, Music Assistant, **Use Couchside's sign-in** on the TV, with both Flatpaks; then with Couchside signed out; then with Couchside installed after the receiver started | connected, and C03 works; the TV says Couchside is not signed in; found after one restart of the receiver | manual, needs hardware |
| C20 | | Cast an album; during the first photo press Stop on the phone | the photos end at once; Pause, Next and Previous were offered too | manual, needs hardware |
| C21 | | With photos on the TV a guest asks; press Home over the question, then decline; the same without Home | the home screen stays; without Home the photos have the remote's keys again | manual, needs hardware |
| C22 | | Cast a film with Couchloom Cast closed; a guest asks to play another; allow it from a phone, and again with the remote | the question is gone within about a second, and the new film plays on; it never pauses, and Couchloom Cast does not come over it | manual, needs hardware |
| C23 | | With photos on the TV a guest asks; press OK on Add to queue; again, with another album cast from a trusted phone while the question is open | the photos go on, never paused; the question stays in front of the new album and OK still answers it | manual, needs hardware |

## GrapheneOS

Without Play services. Run N1 or N2, V01, V07, S01, S05, S10, C01, C06 and C16, and D01 and D12 of the
Android list. Each is manual, needs hardware.
