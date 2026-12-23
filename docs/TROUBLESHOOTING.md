# Troubleshooting: mirroring and casting

Start with the doctor and the log. Pairing, updates, browser access and the problem codes of failed
playback are in [DIAGNOSTICS.md](../packaging/docs/DIAGNOSTICS.md); firewalls and VLANs in
[NETWORK.md](NETWORK.md).

Parts marked **Waiting for** describe work on another branch and say only what is known today.

## Commands for each install

| | Flatpak | Per-user install (`get.sh`) |
|---|---|---|
| Doctor | `python3 "$(flatpak info --show-location io.github.plasmabigscreensuite.CouchloomCast)/files/bin/couchloom-cast-doctor"` | `couchloom-cast-doctor` |
| The receiver's log | `journalctl --user _COMM=couchloom-castd -n 200` | `journalctl --user -u couchloom-castd -n 200` |
| Starts, stops and crashes | `journalctl --user -u couchloom-castd -n 50` | the same log |
| Service | `systemctl --user status couchloom-castd` | the same |
| Restart (ends what is playing) | `systemctl --user restart couchloom-castd` | the same |
| Settings | `~/.var/app/io.github.plasmabigscreensuite.CouchloomCast/config/couchloom-cast/` | `~/.config/couchloom-cast/` |

**In the Flatpak, `journalctl -u couchloom-castd` does not show the receiver's own lines**, only
systemd's: `flatpak run` moves the receiver out of the service. Use `_COMM=couchloom-castd`.

`flatpak run --command=couchloom-cast-doctor io.github.plasmabigscreensuite.CouchloomCast` works too, but
from inside the sandbox it cannot see the firewall, the services or a ping. Run the commands as the
TV's user, over SSH or in a terminal on the TV.

To watch a mirror as it happens, add `-f` to the log command and start mirroring.

## What the mirroring lines mean

Lines start with `Mirror <id>:`. No address is ever logged. In order, for a mirror that works:

| Line | Meaning |
|---|---|
| `waiting for the phone's offer` | the phone asked to mirror and the TV is ready |
| `offer with video codecs …; candidates …` | what the phone can send, and how many addresses of each kind it gave |
| `answer with video codecs …; candidates …` | what the TV can take, and how many addresses it offered |
| `ICE checking` | the two are trying to reach each other |
| `phone sent N usable candidate(s), M not on the home network` | the phone has no more addresses; `0 usable` can still work |
| `ICE completed` | UDP gets through both ways |
| `DTLS connected`, `connection connected` | the link is encrypted and ready |
| `first frame after N s, WxH` | the first picture was decoded |
| `picture now WxH` | the picture's size changed, usually because the phone was turned |
| `ended after N frame(s)` | the mirror ended after it had shown a picture, or was stopped |

`phone sent …` can come a little earlier or later than here.

A mirror that never showed a picture ends with `failed (<code>): <message>`, and the phone shows the
message:

| Message | Code | How far it got | Look at |
|---|---|---|---|
| The phone did not start sharing | `timeout` | no offer in 20 s | the phone: was Android's screen-sharing question answered? Is the app still open? |
| The phone and the TV could not reach each other on this network | `timeout` | answered, no `ICE completed` | UDP between them: [NETWORK.md](NETWORK.md); Wi-Fi client isolation; a VPN on the phone |
| The phone's video link could not be secured | `timeout` | ICE, no DTLS | try again; if it stays, report it with these lines |
| The phone's screen never arrived | `timeout` | connected, no frame | the phone's screen was off or the app shows only protected content; report it with these lines |
| The phone's offer was not usable | `unsupported_media` | the offer was refused | update Couchloom Cast on both |

When the phone says at once that mirroring is not installed on this TV, the doctor says `aiortc is
missing or does not load`. The Flatpak carries aiortc.

## Symptoms

### The picture freezes, or arrives in bursts

1. Is it the network or the TV? `couchloom-cast-doctor --peer <phone address>` while mirroring, then
   `ping` the phone from the TV for a minute: losses or times that jump point to Wi-Fi.
2. Put the phone on 5 GHz or 6 GHz Wi-Fi near the access point, and the TV on a cable.
3. Look at the TV's load (`top`): the receiver decodes the picture on the processor.
4. If the picture stops for good, the TV notices a phone that vanished only after about half a minute
   without an answer.

**Waiting for `feat/mirror-receiver`:** the frame rates, losses and longest pause the TV measures, and how
to read them.

### No sound while mirroring

The released version mirrors the picture only; the phone's sound stays on the phone.

**Waiting for `feat/mirror-audio` and `feat/mirror-receiver`:** turning on the phone's sound, apps that do not
allow it, and what the TV reports. The doctor's sound line already says whether the TV has a sound
output.

### No picture at all

1. The phone shows a reason, and the log has it: see the table above.
2. The phone says it is mirroring and the TV shows nothing: the doctor must say that mpv is there. Without
   mpv the receiver takes the picture and has nothing to show it with.
3. The app on the phone is protected (banking, some video services): Android sends black for those.

**Waiting for `feat/mirror-fullscreen`:** the TV's full-screen view, turning the phone, and what the remote does
while mirroring.

### The phone says it was sent, but the app did not open

1. Find the cast in the log. `Command <id>: <player> opened it, …` means the app confirmed it.
   `<player> has not confirmed it yet`, then `Command <id> failed: timeout (<player> did not confirm)`, means the
   app was asked and did not answer.
2. For YouTube, films and Couchside the bridge does the opening: `systemctl --user status bigscreen-bridge`.
3. Open the app on the TV by hand once. If it does not start there either, the fault is in the app.

**Waiting for `feat/native-routing`:** what the phone shows for each step, and opening the app's screen again
without playing twice.

### It opened in the wrong app

Pick the app on the phone before sending, or set the TV's default under Settings → Default players. A link
that opens in the web browser has a note on the phone that says why; see the codes in
[DIAGNOSTICS.md](../packaging/docs/DIAGNOSTICS.md).

**Waiting for `feat/native-routing`:** how the TV chooses when an app is closed, missing or cannot be controlled.

### Music Assistant is not connected

The phone or the TV says `Music Assistant is not connected on this TV (Settings → Connections)`: no address
and token are stored. Enter them on the TV under Settings → Connections. Another message there comes from
trying to connect: check that Music Assistant's web page opens from the same network, and that the token
is still valid.

`No Music Assistant speaker is set` means it is connected, but the TV does not know which speaker is its own:
choose one in the same place.

**Waiting for `feat/native-routing`:** what happens to a Spotify link when Music Assistant has no Spotify.

## Reporting a problem

Send the doctor's output, the `Mirror …` or `Command …` lines and both versions. The log has no addresses,
tokens or titles by design. The doctor's output has the TV's home addresses and, when it is set, its
browser address; take them out if you mind.
