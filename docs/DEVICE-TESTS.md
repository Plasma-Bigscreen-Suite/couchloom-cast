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
| rx | `feat/mirror-receiver` |
| tv | `feat/mirror-fullscreen` |
| sender | `feat/mirror-sender` (couchloom-cast-android) |
| audio | `feat/mirror-audio` (couchloom-cast-android), with rx |
| share | `feat/share-classification` (couchloom-cast-android) |
| routing | `feat/native-routing` |

## Before you start

- Write down: phone model, Android or GrapheneOS build, app version, TV, receiver version, Flatpak or
  per-user install, Wi-Fi band, and the network setup (N1-N4 below).
- On the TV run the doctor with `--peer <phone address>` and keep its output.
- Keep the receiver's log open; [TROUBLESHOOTING.md](TROUBLESHOOTING.md) has the command for each install.
- Record each result as: item, date, setup, passed or failed, what was seen, and the `Mirror …` or
  `Command …` lines of a failure.

## Networks

Run V01, V04 and V08 on each of these; the rest on the one you use.

| # | Setup | Expect | Status |
|---|---|---|---|
| N1 | Phone and TV on one network | the TV is found by itself; mirroring connects | manual, needs hardware |
| N2 | Separate routed VLANs, only the two rules of [NETWORK.md](NETWORK.md) | not found by itself; pairing with **Enter address** and the code works; mirroring connects | manual, needs hardware |
| N3 | N2 without the UDP rule | casts and the remote work; mirroring ends within 25 s with "could not reach each other on this network" on the phone | manual, needs hardware |
| N4 | The TV also has Docker, a VPN or a second network card up | mirroring still connects; the doctor names the extra interfaces | manual, needs hardware |

## Mirroring: picture

| # | Waits for | Do | Expect | Status |
|---|---|---|---|---|
| V01 | rx, sender | Mirror steady motion for 2 minutes at 720p30 | smooth, no freeze; note the rates the TV measures | manual, needs hardware |
| V02 | rx, sender | The same at 1080p30 | as V01, or an honest step down in quality | manual, needs hardware |
| V03 | rx, sender | Scroll a long page fast for 30 s | the TV follows; no freeze after stopping | manual, needs hardware |
| V04 | rx, sender | Type in a text field | each letter appears without a noticeable wait | manual, needs hardware |
| V05 | rx, sender | Leave a still screen for 60 s, then open an app | the picture stays, the change appears at once | manual, needs hardware |
| V06 | rx, sender | Play a video that allows capture for 5 minutes | smooth | manual, needs hardware |
| V07 | tv, rx | Turn the phone to landscape and back | the picture fills the screen as far as its shape allows, centred on black, never stretched or cropped, and the window does not close | manual, needs hardware |
| V08 | tv, rx | Turn it ten times, quickly and slowly | as V07 each time | manual, needs hardware |
| V09 | rx | Block the renderer for 5 s (`kill -STOP`, then `-CONT`, on the mirror's own mpv process) | after it, the current picture within a second, not 5 s of old ones | manual, needs hardware |
| V10 | rx, sender | Loss, jitter and a narrow link on the router (for example `tc netem`: 2% loss, 30 ms jitter, 3 Mbit/s) | quality drops, the picture keeps moving, and it recovers when the limits go | manual, needs hardware |
| V11 | rx, sender | Mirror for 30 minutes | no growing delay, memory or heat problem; note the doctor's and the TV's figures at the start and end | manual, needs hardware |
| V12 | rx, tv | Turn the phone's Wi-Fi off while mirroring | the TV leaves the mirror by itself and the app from before is back | manual, needs hardware |
| V13 | rx, tv | End the renderer (`kill` the mirror's own mpv process) | it comes back by itself, or the mirror ends with a reason; never a black screen that stays | manual, needs hardware |

## Mirroring: sound

All wait for audio and rx.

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

## Mirroring: remote and focus

| # | Waits for | Do | Expect | Status |
|---|---|---|---|---|
| F01 | tv | Press every key of the TV remote while mirroring | nothing under the mirror moves; only the mirror's own controls react | manual, needs hardware |
| F02 | tv | Mirror over the launcher, and over a playing app; stop | the same app and the same place in it have the focus again | manual, needs hardware |

## Casting

| # | Waits for | Do | Expect | Status |
|---|---|---|---|---|
| C01 | share, routing | Share a film from the IMDb app (it shares a picture and a link) | the film's page in Stremio TV, not a picture (also D35) | manual, needs hardware |
| C02 | share, routing | The same with a series | the series' page | manual, needs hardware |
| C03 | routing | Spotify track, Music Assistant has Spotify | it plays, Couchside shows it (also D36) | manual, needs hardware |
| C04 | routing | Spotify track, Music Assistant has no Spotify | Couchside opens a search for it; nothing plays by itself | manual, needs hardware |
| C05 | routing | A YouTube Music track | Couchside, not VacuumTube | manual, needs hardware |
| C06 | routing | A YouTube link with a time | VacuumTube at that time (also D40) | manual, needs hardware |
| C07 | share | A photo, then a video from the gallery | sent and shown (also D70) | manual, needs hardware |
| C08 | routing | C01, C03 and C06 with the TV app closed, then already running | both work; no second window | manual, needs hardware |
| C09 | routing | The same with the app not installed | a clear reason and other choices; nothing else opens by itself | manual, needs hardware |
| C10 | routing | The app is installed without its bridge hook | it is not used silently; the reason is shown | manual, needs hardware |
| C11 | routing | Music Assistant stopped | the reason; no endless "opening" | manual, needs hardware |
| C12 | share | Two TVs paired, the default one off | the phone says so; nothing is sent to the other TV | manual, needs hardware |
| C13 | | A guest asks while something plays | the TV asks; the answer is followed | manual, needs hardware |
| C14 | share, routing | Tap send twice; and turn Wi-Fi off right after sending | one playback (also D41) | manual, needs hardware |
| C15 | share, routing | A cast that is accepted and then fails (stop the player's app while it opens) | the phone changes from accepted to failed, with the reason | manual, needs hardware |
| C16 | share | Force-stop the phone app, then share from the Sharesheet | works from a cold start | manual, needs hardware |

## GrapheneOS

Without Play services. Run N1 or N2, V01, V07, S01, S05, S10, C01, C06 and C16, and D01 and D12 of the
Android list. Each is manual, needs hardware.
