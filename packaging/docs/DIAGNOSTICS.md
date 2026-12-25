# Couchloom Cast: diagnostics

Freezing or missing pictures while mirroring, and casts that open the wrong app or none:
[TROUBLESHOOTING.md](../../docs/TROUBLESHOOTING.md). Firewalls and a phone on another network (VLAN):
[NETWORK.md](../../docs/NETWORK.md).

Start with the doctor. It changes nothing and asks nothing of other machines, except the test of your
browser address unless you pass `--offline`, and three pings to a phone whose address you give it with
`--peer`:

```sh
couchloom-cast-doctor            # one line per check: ok, warn or fail, with what to do
couchloom-cast-doctor --json     # the same, for scripts
couchloom-cast-doctor --offline  # skip the test of the browser address
couchloom-cast-doctor --peer 192.168.10.23  # also look at the way to the phone with this address
couchloom-cast-doctor --proxy-config caddy   # print the reverse proxy's configuration (or nginx)
```

With the Flatpak, run its doctor on the host, where it can see the services and the firewall:

```sh
python3 "$(flatpak info --show-location io.github.plasmabigscreensuite.CouchloomCast)/files/bin/couchloom-cast-doctor"
```

| Check | What it looks at |
|---|---|
| Receiver | `systemctl --user is-active / is-enabled couchloom-castd.service` |
| Running version (Flatpak, from the host) | the running receiver is the installed Flatpak's, not one left from before an update |
| Phones | something listens on the native TLS port (8771 unless `receiver.json` says otherwise) |
| Browser upstream | something listens on `127.0.0.1:8772` (only a failure when browser access is on) |
| Port for the proxy | the TLS port (8773) is open while the reverse proxy runs on another computer |
| Local socket | `$XDG_RUNTIME_DIR/couchloom-cast/ui.sock` exists and only you can open it |
| TV certificate | `identity.cert.pem` is readable and valid; a warning 30 days before it ends |
| Browser access | off, or the result of the receiver's own test (the same as **Test** on the TV); when the receiver does not answer, only the certificate of your browser address, with a warning 14 days before it ends |
| KDE Bigscreen UI | `org.kde.bigscreen.ui` is installed (warns; casting works without it) |
| mpv | `mpv` is on `PATH` (warns; direct videos, files and screen mirroring need it, YouTube, films and photos do not) |
| aiortc | the receiver's Python loads it; for the Flatpak from the host, its files are there (warns; only screen mirroring needs it) |
| libpulse-simple | the library a mirroring phone's sound is played with loads (warns; the picture is mirrored without it). Not from the host for the Flatpak: its runtime has it |
| Sound output | the sound server names a default output, and it is not the dummy one (warns). The name is not printed |
| Addresses | the interfaces that are up and the home addresses mirroring offers to phones; public ones are only counted and never offered. Warns about a second network, a missing IPv4 address, and bridges or VPNs when the TV has nothing else to offer |
| Network address | the receiver answers on the TV's own address, not only on 127.0.0.1. The TV asks itself, so this proves nothing about the network |
| UDP | a UDP port can be opened on each address, as each mirror does, from the range in `media/mirror.json` when there is one ([NETWORK.md](../../docs/NETWORK.md#a-smaller-udp-range)); nothing is sent |
| Firewall | whether ufw, firewalld or nftables is on. Their rules need root, so it says which ports to look for instead; inside the Flatpak it says it cannot check |
| Phone (`--peer`) | whether the phone is behind a router, is connected to the receiver now, and answers a ping. It cannot prove that the phone's UDP reaches the TV, and says so |

The receiver's own log is in the user journal:

```sh
journalctl --user _COMM=couchloom-castd -n 200     # the receiver's lines, for both installs
journalctl --user -u couchloom-castd -n 50         # systemd's: when the service started and stopped
```

With the Flatpak the second one shows none of the receiver's own lines, because `flatpak run` moves
the receiver out of the service into a scope of its own.

The log holds no tokens, cookies, invite links, signed URLs, album keys or temporary paths; the e2e
suite checks this after every scenario. When you share a log, it is still worth reading it first.

Folders, all private to your user:

| What | Where |
|---|---|
| Settings (`receiver.json`, `settings.json`, `media/*.json`) | `~/.config/couchloom-cast/` |
| Identity, paired devices, history | `~/.local/share/couchloom-cast/` |
| Thumbnails and transfers in progress | `~/.cache/couchloom-cast/` |
| Local socket, ready file | `$XDG_RUNTIME_DIR/couchloom-cast/` |
| Installed releases | `~/.local/share/couchloom-cast/releases/`, `current` points at the one in use |

## Pairing

**The phone cannot find the TV.** Phones find the TV by mDNS (`_couchloom-cast._tcp`) on the local
network. Check that the phone and the TV are on the same network and that the network passes
multicast (guest networks and some mesh systems do not). Across a router (another VLAN) it never
finds the TV: enter the address by hand ([NETWORK.md](../../docs/NETWORK.md)). On the TV, `avahi-browse -rt _couchloom-cast._tcp`
should list it. If `receiver.json` has `"mdns": false`, enter the address by hand on the phone.

**The code is refused.** Pairing codes last a short time and are used once. Open Settings → Pair a
phone on the TV again for a new one.

**The numbers on the phone and the TV differ.** Do not allow it. The confirmation number is derived
from the TV's certificate as the phone saw it; a different number means the phone is not talking
to this TV directly.

**A paired phone suddenly says the TV is not the one it paired with.** The TV's identity was
replaced (`identity.rotate`), which makes a new key: every phone has to pair again, on purpose.
Renewing the certificate (`identity.renew`; the certificate lasts ten years) keeps the key, so phones stay paired.

**Safari or a guest page says "Browser access is off" or gets 403.**
- On the TV, open Settings → Browser access. It needs the address phones open
  (`https://cast.home.example` in the examples) and a reverse proxy in front of the receiver. All
  steps: `web/docs/DEPLOY.md`.
- Choose **Test** there, or run the doctor. What they report:

| The test says | Do this |
|---|---|
| The name is not known, or points to an address phones cannot use | Fix the DNS record; it must be the LAN address of the proxy's computer |
| Nothing answers | Start the proxy; open its port (443) in that computer's firewall |
| Not HTTPS, not trusted, expired, another name | Fix the certificate in the proxy; its log says why a renewal failed |
| The proxy cannot reach this TV | On the TV itself: is the receiver running? On another computer: copy the configuration again (the TV's address or certificate changed), or open port 8773 in the TV's firewall |
| The proxy connects from another address | Enter the address the test names under "Reverse proxy runs on" |
| The secret is missing | Copy the configuration again |
| Another site, a redirect, a sign-in | Another rule in the proxy takes the name; give this one its own site without the proxy's own login |
| `Host`, `Origin`, cookies, WebSocket, security headers | Compare your site with **Proxy configuration** on the TV; those lines are missing or changed |
| The port for the proxy could not be opened | Another program uses 8773; choose another `browser_lan_port` in `receiver.json` |

- The address must be exactly what the browser shows, including a port other than 443. The receiver
  refuses requests whose host or origin differs.
- The test passes and the phone still fails: the phone uses another DNS server (a VPN or a profile),
  or is not on this network.

**A guest link does not work.** An invite lasts 2 hours unless the owner adds time; ending or
expiry closes its sessions and replaces the link. Open guest access on the TV for a new QR code.

## Failed playback

Every failed cast has a reason on the phone and on the TV. The codes:

| Code | Meaning | What to do |
|---|---|---|
| `sign_in_required` | the site needs an account the TV does not have | open it in the app it belongs to |
| `drm` | the video is protected | play it in its own app on the TV |
| `unsupported_media` | the link is not a video, audio or photo the TV can play | send the page's video link instead |
| `expired` | a temporary link ran out before the TV fetched it | share it again |
| `invalid_url` | not a web address | check the link |
| `blocked_address` | the link points at this TV, a local or private address | links to your own network are refused on purpose |
| `no_match` | no film or episode matched the title | pick from the alternatives or search on the TV |
| `provider_unavailable` | the service it needs is not reachable (see below) | check that service |
| `player_missing` | the app that plays it is not installed or not set up | see below |

**YouTube opens nothing.** YouTube plays in VacuumTube through the Bigscreen bridge. Check that
the bridge is running (`systemctl --user status bigscreen-bridge`) and that
`~/.config/bigscreen-bridge/config.json` exists and is private (0600).

**Films open the right title but do not start.** That is by design: films and episodes open in
Stremio at the title, and you pick the stream. Nothing is played or skipped for you.

**A direct video or HLS link fails at once.** Run the doctor: mpv must be installed. Then check
the log for the problem code.

**A Twitch or Vimeo link opens in the browser instead of the video player.** The note under it
says why: "This Twitch channel is offline", "Vimeo needs sign-in for this video", "… keeps this
video for subscribers", "… took too long to answer", or "… could not be read; the site may have
changed". The receiver's log has the same outcome per link (`journalctl --user
_COMM=couchloom-castd | grep yt-dlp`, no addresses or titles). The doctor reports the bundled yt-dlp
(`ok  yt-dlp 2026.12.12 is bundled`; `warn  yt-dlp is not bundled` on an older install, where
these links always open in the browser). Sites change often and an older yt-dlp stops finding
their streams: if links that used to play now say "could not be read", update
(`couchloom-cast-update --now`); a new yt-dlp arrives with the next release, usually within a day
or two of its publication. A queued Twitch or Vimeo item finds its stream again when it starts,
so a channel that went offline in the meantime fails then with the same reason.

**Music says `player_missing`.** Music plays through Music Assistant, and the message says what is
missing: the connection, or this TV's speaker. Set them on the TV under Settings → Connections or with
`couchloom-cast-connect` ([TROUBLESHOOTING.md](../../docs/TROUBLESHOOTING.md#music-assistant-is-not-connected)).

**Photos from a private album are refused.** The phone needs the private albums permission,
given to that device on the TV.

## AirPlay

The TV says what is wrong under Settings, Connections, **AirPlay receiver**; the doctor says the same
with the command that helps.

**What it needs.** The phone and the TV on the same network: AirPlay finds the TV by mDNS, which does
not cross into a guest network or another VLAN, and which "client isolation" on an access point
blocks. The host's `avahi-daemon` running. These ports open when a firewall runs:

| Port | What |
|---|---|
| UDP 5353 | mDNS: finding the TV |
| TCP 7100, 7101, 7102 | connecting, mirroring, music (7101 is the announced one) |
| UDP 7100, 7101, 7102 | sound and timing |

With ufw, for a home network of 192.168.1.0/24:
`sudo ufw allow from 192.168.1.0/24 to any port 7100:7102 proto tcp`, the same with `proto udp`, and
`sudo ufw allow 5353/udp`. The receiver never changes a firewall. UDP from the TV to the phone must
get out too.

| The TV says | Reason | What to do |
|---|---|---|
| Not installed | `not_installed` | per-user install: `sudo apt install uxplay gstreamer1.0-libav avahi-daemon`, then restart the receiver |
| lacks the decoders | `codecs` | install GStreamer's libav plugins |
| Set a password | `password_missing` | choose one there |
| uxplay is too old | `access_unsupported` | another kind of access, or a newer `uxplay` |
| Another program uses the ports | `port_in_use` | <code>ss -lntup &#124; grep -E ':710[0-2]'</code>; often a second UxPlay |
| Avahi is not running | `no_mdns` | `sudo systemctl enable --now avahi-daemon` |
| stopped and is being started again | `stopped` | nothing, once; when it repeats, the log below |
| stopped answering | `not_answering` | nothing: UxPlay ran but took no connections, and is started again |
| is not running: it keeps stopping | `failing` | the log below says why. It is tried again every 5 minutes, and at once when you change who can use AirPlay |
| Not reachable | `not_visible` | `avahi-browse -rt _airplay._tcp` on another computer must list the TV |

**Is it alive?** On the TV: Settings, Connections, **AirPlay receiver**, OK. Under the title it says
since when UxPlay runs, how often it had to be started again and its version. The doctor says the
same, and when UxPlay last proved to work. The receiver makes sure every 30 seconds that UxPlay takes a
connection and that Avahi announces the TV. It starts UxPlay again when it ends, when it took no
connection for 90 seconds or when its name was gone for 3 minutes, but never for the last two while a
phone is connected.

**The log.** What UxPlay said and each start, stop and restart with its reason:

```sh
couchloom-cast-doctor --airplay-log                # per-user install: the last 200 lines
flatpak run --command=couchloom-cast-doctor io.github.plasmabigscreensuite.CouchloomCast --airplay-log
journalctl --user -t couchloom-uxplay -n 200       # both installs; also from before a restart
journalctl --user -t couchloom-uxplay -f           # live, while you try something
```

UxPlay's lines are shown only when they are of a known, harmless kind, at most 30 a minute, with
names, addresses and links masked. Never a PIN, the password or what is played. For everything UxPlay
says, turn AirPlay off on the TV and run `uxplay -d` yourself.

**UxPlay's version.** With the Flatpak it comes with Couchloom Cast: a newer UxPlay arrives with a
nightly update ([how](../flatpak/README.md)). With the per-user install it is the distribution's
package: `sudo apt upgrade uxplay`, then `systemctl --user restart couchloom-castd`.

**The phone connects and nothing shows.** UDP is blocked, or the app's video is protected: Netflix,
Disney+ and the Apple TV app mirror as a black picture. Of the apps that send a video by themselves,
only YouTube works.

**The PIN is asked for again.** The TV remembers devices in its state folder (`airplay/registered`);
a reinstall that deleted the data forgot them.

**Sharing a link from an iPhone** is not AirPlay: use the Shortcut or the web app, which need the
browser address in Settings.

## Unavailable optional services

Couchloom Cast keeps working without any of these; only the features that need them stop, and
they say so.

| Service | Without it | How to check |
|---|---|---|
| Bigscreen bridge | YouTube, app focus, Home Assistant entities | `systemctl --user status bigscreen-bridge` |
| Couchloom Remote (`org.bigscreen.Remote`) | Wake the TV, remote keys from the phone | `systemctl --user status bigscreen-remote`; wake needs CEC and the device's permission |
| Home Assistant | the Couchloom Cast entities; casting itself is unaffected | Home Assistant → Bigscreen bridge integration |
| Music Assistant | music | its web page; the player named in `media/music_assistant.json` |
| Immich | photos and albums | its web page; the key in the TV's connection settings |
| Glance | the small "Added to queue by …" notices | `systemctl --user status plasma-glance` |
| KDE Bigscreen UI | the TV app's screens (it shows only a message) | `bigscreen-suite doctor` |
| Reverse proxy | Safari and guests | the doctor's browser certificate check |

**Home Assistant shows "unsupported" for Couchloom Cast.** The bridge needs the release that knows
the `cast` component; until then the entities are not offered at all. When it is current, restart
the bridge after the receiver has started once.

**Home Assistant shows no title while something plays.** Private sessions (private albums, guest
casts the owner marked private) are never published to Home Assistant, by design.

## Install and uninstall

- `install.sh` never needs sudo and never fails because KDE Bigscreen UI is missing; it prints a
  warning with the next step.
- `uninstall.sh` removes the program, the unit, the launcher and the menu entry and keeps your
  settings and paired devices; `uninstall.sh --purge` removes those too.
- A failed upgrade can be rolled back: see [below](#upgrading-and-going-back).

## Upgrading and going back

The release notes on GitHub are made from the commits; what an owner has to know or do is here.

**To the release with sound and smooth mirroring** (its phones' log lines say `first picture`, older ones `first frame`). Nothing has to be done: the
nightly update installs it, and phones stay paired.

- The TV and the phone can be updated in any order. An older phone app mirrors the picture as before,
  smoothly; a newer one on an older receiver does the same. Sound needs both.
- The per-user install can mirror for the first time: it now brings aiortc. It uses the system's mpv and
  `libpulse-simple` (`libpulse0` on KDE neon). The doctor names what is missing.
- Mirroring uses home-network addresses only. A phone that has only a public IPv6 address, or that comes
  in through a VPN with one, can no longer mirror.
- Behind a firewall the UDP ports can now be narrowed: [NETWORK.md](../../docs/NETWORK.md#a-smaller-udp-range).
- A song Music Assistant cannot play opens a search in Couchside instead of failing. An app that cannot be
  controlled is no longer chosen by itself.

**Going back.** Turn automatic updates off, or the next night brings the newer release again; this does
both:

```sh
curl -fsSL https://github.com/Plasma-Bigscreen-Suite/couchloom-cast/releases/latest/download/get.sh |
    COUCHLOOM_CAST_VERSION=v0.4.1 sh -s -- --no-auto-update            # the per-user install
curl -fsSL https://github.com/Plasma-Bigscreen-Suite/couchloom-cast/releases/latest/download/get.sh |
    COUCHLOOM_CAST_VERSION=v0.4.1 sh -s -- --flatpak --no-auto-update  # the Flatpak
```

Settings, pairings and connections are kept, and `media/mirror.json` is ignored by older releases. A
search that is still in the queue or the history cannot be opened by them; remove it. The per-user install
also keeps the release before the current one: point `~/.local/share/couchloom-cast/current` at that
folder in `releases/` and `systemctl --user restart couchloom-castd`. To follow the releases again:
`systemctl --user enable --now couchloom-cast-update.timer`.

## The Flatpak's receiver does not start after an update

`journalctl --user _COMM=couchloom-castd` repeats `address already in use`: the receiver of 0.3.0 or
older is still running, because its service could not stop it. Releases after that end it by
themselves. By hand:

```sh
pkill -x couchloom-castd; systemctl --user restart couchloom-castd
```

## Updates

TV preferences shows the version, the last check and its result. On the host:

```sh
journalctl --user -u couchloom-cast-update -n 50        # every run: what it found and did
systemctl --user list-timers couchloom-cast-update.timer # when the next night run is
cat ~/.local/share/couchloom-cast/update/state.json      # the Flatpak's: ~/.var/app/io.github.plasmabigscreensuite.CouchloomCast/data/couchloom-cast/update/
couchloom-cast-update --now                              # try again, without waiting for playback
```

| On the TV | What it means | What to do |
|---|---|---|
| Skipped: something was playing | It waited 4 hours for playback to end. | Nothing: it tries again at the next start-up or night, or press Update now. |
| Failed: GitHub could not be reached | No network, or GitHub was down. | It tries again every 5 minutes and after the next start-up; check the TV's network. |
| Failed: the download did not match its checksum | A damaged or changed file; nothing was installed. | Try again later; if it stays, report it. |
| Failed: the release has nothing for this TV | No Flatpak for this TV's architecture in the release. | Install from a newer release when there is one. |
| Failed: the updater did not start | `couchloom-cast-update.path` is off or missing. | `systemctl --user enable --now couchloom-cast-update.path`, or install again. |
| Failed: it was interrupted | The TV was switched off, or the updater stopped, half way. The installed version stayed. | Nothing: it tries again a minute after start-up. |
| Updates are not set up on this TV | A development install, or one from before updates existed. | Install again with `get.sh`. |
