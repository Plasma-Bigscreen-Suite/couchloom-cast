# Troubleshooting: mirroring and casting

Start with the doctor and the log. Pairing, updates, browser access and the problem codes of failed
playback are in [DIAGNOSTICS.md](../packaging/docs/DIAGNOSTICS.md); firewalls and VLANs in
[NETWORK.md](NETWORK.md).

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
| `waiting for the phone's offer (sound …, profile …)` | the phone asked to mirror and the TV is ready; whether the phone wants its sound played and the TV can |
| `offer with video codecs …; candidates …` | what the phone can send, and how many addresses of each kind it gave |
| `answer with video codecs …; candidates …` | what the TV can take, and how many addresses it offered |
| `ICE checking` | the two are trying to reach each other |
| `phone sent N usable candidate(s), M not on the home network` | the phone has no more addresses; `0 usable` can still work |
| `ICE completed` | UDP gets through both ways |
| `DTLS connected`, `connection connected` | the link is encrypted and ready |
| `first picture after N s, WxH` | the TV's window took the first picture |
| `picture now WxH` | the picture's size changed, usually because the phone was turned |
| `sound playing`, `sound unavailable` | the phone's sound is heard, or the TV has no output to play it on (it keeps trying) |
| `CODEC WxH, pictures per second A received, B decoded, C shown; …` | what the TV measures, after 10, 20 and 30 seconds and then every minute: [below](#the-picture-freezes-or-arrives-in-bursts) |
| `the picture stood still for N s; …` | a picture that had started to arrive was waited for longer than a second |
| `the phone is silent`, `the phone is back` | nothing at all came from the phone for 3 seconds, and then it did |
| `nothing from the phone for 10 s` | the phone is gone: the mirror ends |
| `the window failed (…); opening another` | mpv stopped or took no picture for 8 seconds; it is replaced |
| `ended: N packets, pictures …` | the mirror ended after it had shown a picture, or was stopped, with its totals |

`phone sent …` can come a little earlier or later than here.

A mirror that never showed a picture ends with `failed (<code>): <message>`, and the phone shows the
message:

| Message | Code | How far it got | Look at |
|---|---|---|---|
| The phone did not start sharing | `timeout` | no offer in 20 s | the phone: was Android's screen-sharing question answered? Is the app still open? |
| The phone and the TV could not reach each other on this network | `timeout` | answered, no `ICE completed` | UDP between them: [NETWORK.md](NETWORK.md); Wi-Fi client isolation; a VPN on the phone |
| The phone's video link could not be secured | `timeout` | ICE, no DTLS | try again; if it stays, report it with these lines |
| The phone's screen never arrived | `timeout` | connected, no picture | the phone's screen was off or the app shows only protected content; report it with these lines |
| The TV could not show the phone's screen | `internal` | pictures came, mpv did not show them, or failed twice within a minute | the doctor's mpv line; the TV's own session must be running |
| The TV has no home network address to mirror over | `unsupported` | no address, or no free port in your own range | the doctor's address and UDP lines; [NETWORK.md](NETWORK.md#a-smaller-udp-range) |
| The phone's offer was not usable | `unsupported_media` | the offer was refused | update Couchloom Cast on both |

The phone can also be told at once:

| Message | Look at |
|---|---|
| Screen mirroring is not installed on this TV | aiortc is missing: update. The Flatpak always had it; the per-user install has it since the release that brought sound |
| The TV has no video player (mpv) to show the phone's screen in | install mpv (the Flatpak carries it) |
| Another screen is already being mirrored | one at a time: stop the other |

## Symptoms

### The picture freezes, or arrives in bursts

While it mirrors, the log says where the pictures are lost:

`Mirror …: H264 1920x1080, pictures per second 29.8 received, 29.8 decoded, 29.5 shown; 5.8 Mbit/s, 3
packet(s) lost; 2 picture(s) skipped, longest stall 0.1 s, window keeping up; sound playing, 35 ms behind
the picture, pictures held 70 ms for it, 105 ms in the receiver, ran out 0 time(s), 0 packet(s) left out, spliced
3 time(s), 0 of them forced`

| What it says | What it means | What to do |
|---|---|---|
| `received` is low, packets are lost | Wi-Fi or the router | 5 GHz or 6 GHz Wi-Fi near the access point; the TV on a cable; `ping` the phone for a minute and look for jumps |
| `received` is low, nothing is lost | the phone sends little: its screen stands still, it saves battery, or it is hot | move something on the screen and look again; a still screen is normal and is not a stall |
| `decoded` is lower than `received` | the TV's processor: it decodes in software | look at `top`; a lower quality on the phone |
| `shown` is lower than `decoded`, `window slow` | mpv does not keep up | other programs that use the graphics card |

- Below about 2 Mbit/s the picture stutters. After a bad moment on Wi-Fi it needs 2 to 10 seconds to be
  smooth again; the phone sets that pace.
- The TV shows the newest picture and skips older ones, so a pause is followed by the present, never by a
  replay.
- A phone that vanishes (Wi-Fi off, out of battery) is noticed after 3 seconds and its mirror ends after 10.
- `the phone's control connection broke off (…)`: the connection for commands and events was lost, in the
  brackets how. While the picture still comes the mirror goes on, and the phone has 15 seconds to connect
  again (`control connection is back`).
- `the phone disconnected (closed); stopping`: the app closed that connection itself, which ends the mirror.
- In releases before the one that brought sound (their log says `first frame`, not `first picture`) the picture
  stood still for seconds, moved, and stood still again even on a good network. That was the TV: update it.

### The remote while a phone is mirrored

The mirror has the remote's keys until it ends, so nothing behind it moves:

| Key | What it does |
|---|---|
| OK | shows the controls, with Hide controls focused; they go by themselves after 3 seconds |
| D-pad | moves between the controls; does nothing while they are hidden |
| Back | closes Connection details, else asks "Stop mirroring?" with Keep focused |
| Home | ends mirroring and shows the home screen |
| Volume, mute, power | as always |

- **Connection details** shows the same numbers as the log (rates, lost packets, pauses, sound), once a
  second while it is open. "Not available" means the TV does not measure that.
- "The phone has stopped sending its screen": nothing came for 3 seconds. The mirror ends after 10, or goes
  on when the phone is back.
- If the receiver stops or restarts, the mirror's controls go away after 3 seconds and the remote works in
  what is behind them.
- The screen saver stays away while a phone is mirrored, and one that shows when it starts is ended. If
  Couchloom Ambient comes back over the mirror at the next change of input, that is known: its `stop` does
  not clear that the TV was idle yet. Press a key on the remote before mirroring until Ambient has that fix.
- The whole phone screen is always shown, black around it where the shapes differ. There is no Fill or Zoom
  on purpose: they would cut off parts of the phone's screen.

### Sound with gaps, or out of step

The same line says how the sound does:

| What it says | What it means |
|---|---|
| `ran out N time(s)` | that many gaps at least, each because nothing was left to play. On a good network it stays 0. A single gap of 5 ms may be missing: the sound server's clock does not always show it. Releases up to 0.9.0 did not count gaps under 10 ms. A TV that is busy with something else causes them too. Releases before this figure stood next to "in the receiver" also counted, and caused, gaps with sound still there |
| `N packet(s) left out` | 20 ms of sound each, skipped after the network or the phone paused and then sent everything at once, or when the sound was still 0.1 s and more too late five seconds after a disturbance and the music offered no place for joints: one audible jump, not a delay that stays |
| `… ms in the receiver` | from a packet's arrival to its leaving the TV's sound output, with what the output itself says it needs. About 60 to 90 ms on a quiet network a few seconds after the start, up to 230 on a restless one, because late packets must find something still playing. It grows within seconds and comes down when the network was quiet for a minute, later while the music offers no good place. Far more than that, after the TV was busy for a second, comes down within ten seconds |
| `spliced N time(s)` | 10 to 30 ms of sound left out or said twice, to follow the network, where the sound matches itself so well that the joint does not stand out. A few in the first ten seconds and one or two a minute on a restless network are normal |
| `M of them forced` | the sound would have run out, so the best joint there was had to do: it may be heard in sustained music. Many of them mean what `ran out` means: the network. Releases up to 0.9.2 made several a second, and stayed up to 0.5 s late, after the TV had stopped the receiver for longer than 0.1 s |
| `… ms behind the picture` | the sound at the TV's output against the picture at its window, by the phone's own time stamps. About 35 is normal: the panel shows a picture about 20 ms later. More means that the sound is over 0.18 s late and pictures are held as long as they may be. A phone can stamp its sound earlier than its picture (a Pixel 10 by about 54 ms), and unless its app says so this figure is that much too high: judge by a clapper. Releases up to 0.9.1 held pictures for 30 ms at most and said 50 to 110 |
| `pictures held … ms for it` | how long pictures lately waited for their sound, 150 at most, because touches on the phone are seen that much later. 0 without sound |

More gaps with `packet(s) lost` or a high `jitter` are the network; without them, look at the TV's load.

### No sound while mirroring

Sound needs a phone app and a receiver that both know it; an older one mirrors the picture alone. In the log:

| Line | What it means |
|---|---|
| `waiting for the phone's offer (sound not wanted, …)` | the phone did not ask: its sound switch is off, or its app is older |
| `… (sound not available, …)` | the TV has no sound server or no `libpulse-simple` (package `libpulse0` on KDE neon; the Flatpak has it): run the doctor |
| `… (sound wanted, …)` and never `sound playing` | the phone asked and sent none: Android's audio question was refused, or the app forbids capture |
| `sound unavailable` | the TV's output is gone or refuses: it keeps trying, and the picture goes on |

`sound playing` with silence on the TV: the phone is muted or its app sends silence, or the TV's volume or
output is wrong. The sound goes to the output chosen in System Settings → Sound.

### No sound while something else holds it

A film with Dolby sound on a soundbar has the sound output to itself. The receiver has it pause and let go
before a cast makes sound. `couchloom-cast-doctor`, run during the cast, and the log say what came of it:

| Line | What it means |
|---|---|
| `Sound output for a cast: free` (or `for a mirror`) | the output is free; look for the reason above |
| `… did not let go of the TV’s sound in time …` | the app still held it after three seconds: stop the film on the TV |
| `… cannot say whether it let go …` | Stremio TV or Bigscreen Bridge is too old to say: update both. Until then stop the film first |
| no such line | there is no Bigscreen Bridge, the phone mirrors without sound, or the cast went to another app |

**The film does not go on after a cast.** That is the default. TV settings, TV preferences, **After a cast
ends**: Keep paused or Resume. An earlier cast waits in the queue: open it there and choose Play now. With an
older bridge, a player that is no Bigscreen app may go on all the same.

**The phone could not start mirroring while a film played.** A phone that may not interrupt has to be allowed on
the TV within 25 seconds. To skip the question, open the phone under Phones on the TV and set When TV is busy to Play now.

**AirPlay disconnects and the TV asks.** With "Anyone on this network" nobody has let the phone in, so it may not
interrupt by itself. Choose Allow, then connect again on the phone within two minutes. With a PIN or a password it
is not asked about.

### No picture at all

1. The phone shows a reason, and the log has it: see the table above.
2. The app on the phone is protected (banking, some video services): Android sends black for those.

### The phone says it was sent, but the app did not open

The phone is told each step: opening the app, searching, shown, playing. **Opening** means the app took it,
not that it plays; the phone never sends it a second time by itself.

| On the phone | What it means |
|---|---|
| "… accepted this but has not confirmed that it plays" | a minute went by without the app saying so: look at the TV |
| "… shows this, but it has not started playing" | normal for films: pick a stream on the TV |
| "The TV app did not confirm it opened this" | the app was asked and never answered: it failed |
| "Music is playing, but Couchside could not be opened." | the music plays; the phone offers to open the screen again, which never plays twice |

In the log, a cast is `Command <id>: <status>, <step>`, then `<player> opened it, …`, `<player> has not
confirmed it yet`, `the <player> screen was not opened: <code>` or `failed: <code> (<player>)`. Links are
named by service and kind (`It was a spotify track, read in 0.42 s`), never by address or title.

1. For YouTube, films and Couchside the bridge does the opening: `systemctl --user status bigscreen-bridge`.
2. Open the app on the TV by hand once. If it does not start there either, the fault is in the app.

### It opened in the wrong app, or no app can be chosen

Pick the app on the phone before sending, or set the TV's default under Settings → Default players. The TV
only picks an app by itself that can really open the link; the phone shows why another cannot, and the log
says `Player <player> is <state>` when that changes:

| State | What it means | What to do |
|---|---|---|
| `ready` | running and answering | |
| `launchable` | closed; it is started for the cast | |
| `unreachable` | open but not answering, or the bridge or Music Assistant is away | wait, or restart it; the queue waits for it |
| `uncontrollable` | installed without its bridge hook, or Music Assistant is not connected | install the app's current version, or connect it (below) |
| `missing` | not installed | install it |

When no app can open a link, the phone gets that reason and nothing opens. A link that opens in the web
browser has a note on the phone that says why; see the codes in
[DIAGNOSTICS.md](../packaging/docs/DIAGNOSTICS.md).

### Music Assistant is not connected

The phone or the TV says `Music Assistant is not connected on this TV (Settings → Connections)`: no address
and token are stored. When Couchside on this TV is signed in, open Settings → Connections → Music Assistant
on the TV and choose **Use Couchside's sign-in**. Otherwise use a terminal on the TV (over SSH, as the TV's
user), where a long token can be pasted:

```sh
couchloom-cast-connect                                    # what is connected, and what is not
couchloom-cast-connect music_assistant                    # asks for the address and a long-lived token
couchloom-cast-connect music_assistant --from-couchside   # or takes the ones Couchside has
couchloom-cast-connect music_assistant --speaker "Living Room"
```

In the Flatpak the command is `flatpak run --command=couchloom-cast-connect
io.github.plasmabigscreensuite.CouchloomCast`.

"Couchside is not signed in to Music Assistant, or Couchloom Cast may not read its sign-in" in the Flatpak:
sign in to Couchside first. If its settings folder did not exist yet when the receiver started (Couchside was
installed or opened for the first time later), restart the receiver once: `systemctl --user restart
couchloom-castd`. Only the Flatpak version of Couchside can be read from the Flatpak.

New settings are tried on a connection of their own for up to 15 seconds and kept only when they work; until
then, and when they fail, what was there goes on. The speaker chosen before stays. When the new server does not
have that speaker, the connection is saved all the same, music uses the TV's own speaker, and the TV says
so. The token is never printed. Another message comes from
trying to connect: check that Music Assistant's web page opens from the same network, and that the token is
still valid.

`No Music Assistant speaker is set` means it is connected, but the TV does not know which speaker is its own:
choose one in the same place or with `--speaker`. Without a choice the bridge names the TV's own.

### A song opens a search instead of playing

Music Assistant cannot play that exact link: it has no account for the service (`Music Assistant has no
Spotify account set up, so it cannot play this link`), the account may not play it, or Music Assistant is away.
The TV then searches Couchside for the title and artist the link's public page names, and plays nothing by
itself. The phone shows the reason, and the same recording from a service that does work as another choice.
To play such links directly, set the service up in Music Assistant.

### The assistant from a phone

The phone shows the microphone only when the owner allowed it: on the TV, the phone's permissions, "assistant" and
one of its two sources. Then the reason the phone gives says where to look:

| Reason | Look at |
|---|---|
| no assistant on this TV (`not_installed`) | Couchloom Assist (plasma-assist) is not running: `systemctl --user status plasma-assist` |
| too old (`outdated`) | update Couchloom Assist: this version takes no request from Couchloom Cast |
| not set up (`not_configured`) | `plasma-assist setup` on the TV |
| not connected (`disconnected`) | Home Assistant does not answer the TV, or the assistant has only just started: try again |
| locked (`locked`) | the TV's session is locked |
| busy (`busy`) | another request runs on this TV, from a phone or its own microphone. One at a time |
| stopped during the request (`assist_gone`) | Couchloom Assist's log; it may have been carried out |
| too slow (`overflow`, "Home Assistant was too slow to take the speech") | Home Assistant took more than about three seconds to start listening, while the speech waited on the TV: its load, and the network between the TV and it. Nothing was carried out; try again |
| no audio (`stalled`) | the connection between phone and TV: [NETWORK.md](NETWORK.md). The TV hears it over the same TCP port as everything else |

The receiver logs one line for each request, with the device id, source, duration, bytes and how it ended, and never
what was said:

```sh
journalctl --user _COMM=couchloom-castd -n 200 | grep -i -e "voice turn" -e assistant
```

`0 bytes` or a very short request that ended `error/no_speech` means that the phone's microphone gave nothing. With the
Flatpak, "The assistant could not be asked" in the log can mean that its permission for the assistant was taken away:
`flatpak info --show-permissions io.github.plasmabigscreensuite.CouchloomCast` must list
`org.bigscreen.Assist=talk`.

### An update did not install

TV preferences shows the last result under **Update now**. On the TV's host, the same with its details,
and every run:

```sh
cat ~/.var/app/io.github.plasmabigscreensuite.CouchloomCast/data/couchloom-cast/update/state.json   # the Flatpak
cat ~/.local/share/couchloom-cast/update/state.json                                                 # the per-user install
journalctl --user -u couchloom-cast-update -n 50
```

`last` is the last result: `outcome` is `updated`, `up_to_date`, `skipped` or `failed`, and `reason` says why.
After `skipped` or `failed` it is tried again by itself about a minute after the next start-up (the TV
starting, waking from sleep, or the receiver restarting), at the earliest 15 minutes after the last try, and at
night. The receiver's log then says `The last update did not finish: asked for another try after start-up`.

To try at once, with **Automatic updates** on or off:

```sh
couchloom-cast-update --now                     # does not wait for playback to end
systemctl --user start couchloom-cast-update    # as at night: waits for playback, needs Automatic updates and the timer on
```

If nothing is tried after a start-up, check that **Automatic updates** is on and that both units are:
`systemctl --user status couchloom-cast-update.timer couchloom-cast-update.path`. What each result means:
[DIAGNOSTICS.md](../packaging/docs/DIAGNOSTICS.md#updates).

## Reporting a problem

Send the doctor's output, the `Mirror …` or `Command …` lines and both versions. The log has no addresses,
tokens or titles by design. The doctor's output has the TV's home addresses and, when it is set, its
browser address; take them out if you mind.
