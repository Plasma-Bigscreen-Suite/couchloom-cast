# couchloom-castd: the Couchloom Cast receiver

The background service on the TV. It owns the TV's identity, pairing, guest sessions,
permissions, the queue, history, command deduplication and the network gateway. It keeps
running when the TV view is closed or another app has focus. The wire contract is
[`../protocol/CONTRACT.md`](../protocol/CONTRACT.md); additions are logged in
[`../protocol/CHANGES.md`](../protocol/CHANGES.md).

## Run

Python 3.12 only.

```sh
cd receiver
uv venv --python 3.12 .venv
VIRTUAL_ENV=.venv uv pip install -e ../protocol -e '.[test]'
# the real players, resolvers and services (optional; without them the receiver runs with no players):
VIRTUAL_ENV=.venv uv pip install -e ../media -e ../adapters
.venv/bin/couchloom-castd
```

Three listeners, and a fourth when the owner asks for it:

| Listener | Default | Who |
| --- | --- | --- |
| Native, TLS with the TV's own certificate | `0.0.0.0:8771` | the Android app (pins the certificate) |
| Browser, plain HTTP on loopback | `127.0.0.1:8772` | the web app, behind the owner's HTTPS reverse proxy |
| Browser, TLS on the LAN; closed unless `browser.proxy_address` is set | `0.0.0.0:8773` | the owner's reverse proxy on another computer: one address, with the shared secret |
| Local UI socket (`AF_UNIX`, 0600) | `$XDG_RUNTIME_DIR/couchloom-cast/ui.sock` | the TV app; 0700 directory, and on Linux the peer uid must match |

On each network listener (`connections.py`) the TLS handshake and the first whole request with its body have 10 s
each, and at most 128 connections without a valid credential are open, counted before TLS: one more closes
another, of the address that holds the most, idle ones first. A pairing in progress counts as a credential.

mDNS advertises `_couchloom-cast._tcp` with `tv_id`, `name`, `protocol=1` and `fp` (first 16
characters of the pin). Never a secret.

Once listening, the daemon writes `$XDG_RUNTIME_DIR/couchloom-cast/ready.json`
(`native_port`, `browser_port`, `ui_socket`, `pid`, `tv_id`, `pin`; mode 0600) and removes it on exit.
On SIGTERM/SIGINT, or when start-up fails part-way, it stops a running mirror and closes every
player, so player child processes (the direct player's mpv) never outlive it.

### Options

```
couchloom-castd [--config PATH] [--native-port N] [--browser-port N] [--native-host H]
                [--ui-socket PATH] [--no-mdns] [--ready-file PATH] [--log-level LEVEL]
                [--fixture NAME] [--fakes]
```

`--fixture` and `--fakes` work only with `COUCHLOOM_CAST_TEST=1`; with either, state lives in a
temporary directory and nothing of the real configuration is read or written.

### Sample data

```sh
COUCHLOOM_CAST_TEST=1 .venv/bin/couchloom-castd --fixture household --no-mdns
```

loads `protocol/fixtures/household.json` (other names: `fresh`, `household-owner`,
`guest-request`, `pairing-offer`, `pairing-pending`, `photos`, `mirror`, `music`, `recovery`,
`match`) with every port faked. Fixture credentials are not secrets and work only in this mode:
device tokens `fixture-token-<device_id>`, guest tokens `fixture-guest-<guest_id>`, the invite
`fixture-invite-not-a-secret` and the pairing offer `fixture-offer-not-a-secret`. The local socket
then also accepts `test.*` commands (`test.player`, `test.opens`, `test.room`, `test.mirror_live`,
`test.photos_add`, `test.sweep`, `test.idle`) to script the fakes from UI tests.

## Files

| Path | What |
| --- | --- |
| `~/.config/couchloom-cast/receiver.json` | how the daemon runs (below); optional |
| `~/.config/couchloom-cast/settings.json` | per-TV preferences changed from the TV app (`tv.name`, `players.default.<type>`, `history.enabled`, `browser.origin`, `browser.proxy_address`, `shortcut.url`, …) |
| `~/.local/share/couchloom-cast/receiver.db` | devices (hashed tokens), guests, commands, queue, history; sqlite, 0600 |
| `~/.local/share/couchloom-cast/identity.key.pem`, `identity.cert.pem` | the TV's P-256 key and self-signed certificate |
| `~/.local/share/couchloom-cast/browser-proxy.json` | the shared secret of a reverse proxy on another computer; 0600, removed when browser access is turned off |
| `~/.local/share/couchloom-cast/secret` | local HMAC key (CSRF tokens, art URLs) |

All honour `XDG_CONFIG_HOME`, `XDG_DATA_HOME`, `XDG_CACHE_HOME` and `XDG_RUNTIME_DIR`.

### `receiver.json` keys

Every key is optional; an unknown key or a wrong type stops the daemon with a message.

| Key | Default | Meaning |
| --- | --- | --- |
| `native_host`, `native_port` | `0.0.0.0`, `8771` | native TLS listener |
| `browser_host`, `browser_port` | `127.0.0.1`, `8772` | browser listener (keep it on loopback) |
| `browser_lan_port` | `8773` | TLS port for a reverse proxy on another computer; open only while the owner has set one |
| `browser_allow_ip_origin` | `false` | accept an IP address as the browser address (only with a certificate for that address) |
| `ui_socket` | `<runtime>/ui.sock` | local UI socket path |
| `mdns` | `true` | advertise over mDNS |
| `tv_app_command` | `["couchloom-cast"]` | how to start the TV app (`--surface <kind>` is appended) |
| `tv_app_launch` | `true` | open the TV app when a prompt needs the screen |
| `ask_timeout` | `120` | seconds before an unanswered "Ask on TV" expires (playback untouched) |
| `match_timeout` | `300` | seconds a "Which one?" choice stays open |
| `pairing_timeout` | `120` | seconds before an unanswered pairing request counts as declined |
| `offer_lifetime` | `300` | seconds a pairing code is valid |
| `guest_minutes`, `guest_extend_minutes`, `guest_idle_minutes` | `120`, `30`, `30` | guest session length, extension, idle end |
| `preview_lifetime` | `900` | seconds a `/resolve` preview can be submitted |
| `max_body` | `65536` | largest JSON body in bytes |
| `transfer_chunk`, `transfer_max_bytes` | 1 MiB, 4 GiB | file transfer chunk and size limits |
| `photos_poll_seconds` | `60` | live-album refresh (receiver-kept slideshows only) |
| `plugins` | `true` | load entry points of group `couchloom_cast.plugins` |
| `plugins_disabled` | `[]` | entry point names to skip |
| `log_level` | `INFO` | Python log level |
| `web_root` | installed copy | directory of the browser app (`web/src`); default: the first of `<prefix>/share/couchloom-cast/web`, `/usr/local/share/couchloom-cast/web`, `/usr/share/couchloom-cast/web`, then `web/src` in a source checkout |
| `android_apk` | `null` | the APK offered at `/downloads/<file>`: `{"path": "/…/couchloom-cast-1.0.0.apk", "version": "1.0.0", "signer_sha256"?: "<64 hex>", "min_android"?: 26, "package"?: "…"}`; size and SHA-256 are computed from the file |

## Browser app and downloads

Once `browser.origin` is set on the TV, the browser listener serves the web app at `/`: real
files under `web_root` (only `.html .css .js .mjs .json .webmanifest .svg .png .jpg .webp .ico
.woff2`), and `index.html` for the app's routes (read from `APP_PATHS` in `js/routes.js`).
Everything else is a JSON 404; `/api/` and `/downloads/` never fall back. Each path segment
is checked and the resolved file must stay inside `web_root`, so `..`, encoded traversal, hidden
files and symlinks out of the directory are refused. Static responses carry the CSP,
`Referrer-Policy: no-referrer`, `nosniff`, `Permissions-Policy`, `Cross-Origin-Opener-Policy`
and `Cache-Control: no-cache` (revalidated with `Last-Modified`); `/sw.js` also gets
`Service-Worker-Allowed: /`. API responses stay `no-store`.

`/downloads/<file>.apk` answers only when `android_apk` is configured and the file exists;
`GET /api/v1/info` then reports `android_apk {version, sha256, size, url, …}`, otherwise null.
The native TLS listener serves neither pages nor downloads (its certificate is self-signed).

## Plugins

Packages register implementations of the ports in
[`couchloom_protocol.ports`](../protocol/src/couchloom_protocol/ports.py) through the entry point
group `couchloom_cast.plugins` (`register(registry)`). A plugin that fails is logged and skipped;
the log says which plugins loaded. Optional port extras the receiver uses when present:
`TransferLifetimes` (`end_owner`, `extend`), `MirrorStateSource` (`state`, `subscribe`),
`SlideshowPlayer` (the `immich_viewer` player keeps the slideshow) and `Registry.tv_name`.
When a plugin offers a `SurfaceCoordinator` (integrations does), the receiver takes its focus
guard before showing a decision on the TV and gives the focus back to the previous app when the
last decision closes without starting something. The local socket also has `integration.submit`
(Home Assistant as the sender), `art.get` and `history.replay` (CONTRACT section 10).
Without a fetcher plugin the receiver's own `SafeFetcher` is used: public addresses only, checked
after DNS and on every redirect, the connection pinned to the checked address, no credentials,
bounded bodies.

## The assistant from a phone

`voice.py` is the receiver's side of CONTRACT section 17: `GET /api/v1/assist` and one WebSocket for each turn
(`/api/v1/assist/session`). It checks the device, its permissions, the message and audio limits, keeps one turn for
the TV and one conversation for each device (in memory, 300 s), and passes the turn to the plugin's `Assistant`
port (integrations). A turn whose phone has gone after the request was complete runs to its end; removing the
device or taking its permission cancels it in any state. The log line of a turn has the device id, source, mode,
destination, duration, bytes and outcome, and no word of it.

## Diagnosing pairing

Log lines never contain codes, tokens, pins, URLs with credentials or cookies. What to look for:

| Symptom | Cause and fix |
| --- | --- |
| Phone says "No pairing code is shown on the TV" (`expired`) | No offer is open, or it is older than `offer_lifetime`. Choose **Pair a phone** (or **New code**) on the TV. |
| "That code does not match the TV" (`forbidden`) | Mistyped code. After 5 wrong codes the offer is withdrawn (log: `Pairing offer withdrawn after 5 wrong attempts`). |
| "Too many attempts; wait a minute" (`rate_limited`) | More than 20 pairing calls a minute from one address. |
| The code on the phone differs from the TV | A typed code on the native app is bound to the certificate the phone saw. A different code means the phone is not talking to this TV directly (a relay or a stale address). Do not allow; re-scan the QR code. |
| Request appears and then disappears on the TV | Nobody answered within `pairing_timeout`; that counts as a decline. |
| Phone paired before cannot connect after **Rotate identity** | Rotation changes the pin and removes natively paired phones on purpose; pair again. **Renew certificate** keeps the pin. |
| Browser: "Wrong host" / "Wrong origin" / "Cross-site requests are refused" | `browser.origin` (TV app → Settings → Browser access; **Test** there names the header) must be exactly the HTTPS origin the reverse proxy serves, and the proxy must pass `Host` (or `X-Forwarded-Host`) and `Origin` unchanged. |
| Browser: "Missing or wrong CSRF token" | The page must send `X-Couchloom-CSRF` (from `GET /api/v1/session`) on every state change; reload the page. |
| Nothing found on the network | Check `mdns` is on and UDP 5353 is open; the native port must be reachable on the LAN. `ready.json` shows the bound ports. |

## Tests

```sh
cd receiver
.venv/bin/python -m pytest tests ../protocol/tests --cov --cov-report=term-missing
.venv/bin/ruff check src tests ../protocol/src ../protocol/tests
.venv/bin/ruff format --check src tests ../protocol/src ../protocol/tests
```

Tests come in three levels: `tests/unit` (pure logic: rules, redaction, configuration, the
fakes themselves), `tests/component` (a receiver in-process against the fakes in
`src/couchloom_receiver/testing/`, with real listeners on loopback and a private local socket)
and `tests/integration` (the real `couchloom-castd` process over real sockets).
`tests/component/test_plugins.py` loads the real media and adapters plugins when they are
installed and is skipped otherwise. Tests use private temporary directories and never the real
home, session bus, display or services.
