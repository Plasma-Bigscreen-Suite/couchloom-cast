# Couchloom Cast contract, version 1

The one shared agreement between the receiver, the TV app, the phone and browser clients, the
playback adapters and the suite integrations. Change it here first, additively, and record the
change in `protocol/CHANGES.md`. Python types for it live in `protocol/src/couchloom_protocol/`.

Units on every wire and in every Python interface: **seconds** (float) for positions and
durations, **0..1** for volume, **UTC ISO 8601** (`2026-12-21T20:42:00Z`) for instants. The TV app
converts seconds to QML milliseconds exactly once, in its model layer.

## 1. Processes and ownership

| Process | Package | Owns |
|---|---|---|
| `couchloom-castd` (systemd user service) | `receiver/` | TV identity, pairing, sessions, permissions, the queue, history, command deduplication, the gateway. It keeps running when the TV view closes or another app has focus. |
| `couchloom-cast` (window, `.desktop` entry) | `tv/` | Every screen T01–T20. It holds no state of its own: it renders the receiver's local snapshot and sends local commands. |
| in-process plugins of the receiver | `adapters/`, `media/` | Player adapters, resolvers, direct player, transfers, Immich reader, mirror receiver, AirPlay supervisor. Loaded through the ports in `couchloom_protocol.ports`. |
| suite glue | `integrations/` | Couchloom Remote (CEC, volume, allow-listed navigation), Home Assistant, Glance. Also ports. |

Paths: config `~/.config/couchloom-cast/`, state `~/.local/share/couchloom-cast/`, runtime
`$XDG_RUNTIME_DIR/couchloom-cast/` (0700), temporary media `~/.cache/couchloom-cast/transfers/`.
All honour the `XDG_*` variables so tests run in private directories.

## 2. Listeners

| Listener | Default | For | Auth |
|---|---|---|---|
| Native TLS | `0.0.0.0:8771`, the TV's own long-lived identity certificate (self-signed, Ed25519/P-256) | Android app | Certificate pin (SPKI SHA-256, base64url) learned at pairing, then bearer device token |
| Browser upstream | `127.0.0.1:8772` plain HTTP, only reachable through the owner's reverse proxy | Safari web app, guests, Shortcut handoff | `browser_origin` must be configured; exact `Origin`/`Host` match, `Secure; HttpOnly; SameSite=Strict` cookie, CSRF header |
| Browser upstream for a proxy on another machine | `0.0.0.0:8773`, closed unless `browser.origin` and `browser.proxy_address` are set (section 13); TLS with the identity certificate | The same as the browser upstream | The one peer address `browser.proxy_address` and the shared secret in `X-Couchloom-Proxy`, then every rule of the browser upstream |
| Local UI | Unix socket `$XDG_RUNTIME_DIR/couchloom-cast/ui.sock` (0600) | TV app, integrations, tests | Same Unix user |

The network listeners serve the same `/api/v1` routes through one authorization layer.
With no `browser_origin` configured, the browser listener serves only a page that says how to
enable browser pairing; nothing is ever served that asks a person to bypass a certificate warning.
The bridge's bearer token and the Immich, Music Assistant and Home Assistant credentials never leave the receiver.

On each network listener the TLS handshake and then the first whole request, with its body, have 10 s each, and
so has the body of a later request. At most 128 connections that never carried a valid credential are open,
counted from the moment they are accepted, before TLS: one more closes another, of the address that holds the
most, idle ones first. A connection that carried a valid credential (a token, a cookie, or in a pairing or a
guest's joining the code, offer or invite) has no such limit.

Discovery: mDNS `_couchloom-cast._tcp`, TXT `tv_id`, `name`, `protocol=1`, `fp=<first 16 chars of the pin>`. Never a secret.

## 3. Identities and roles

`tv_id`: UUID, persisted, independent of address and name. `device_id`: UUID per paired phone or browser. Guests get a `guest_id` per invite session.

| Role | Gets |
|---|---|
| `owner` | Local UI socket only. Everything. |
| `device` | A paired phone or browser. Permissions per device: `interrupt` (`play_now`, `ask`, `queue_only`, `block`; new devices start at `ask`), `wake`, `remote`, `private_albums`, `history`, `configure` (section 13; false for new devices), `assist_use`, `assist_remote_audio`, `assist_text` (section 17; false for every device until the owner grants them). A device can never change its own permissions. |
| `guest` | One TV, until the invite ends. May resolve, queue, ask to play now, see the queue (titles and first names only), manage its own pending items. Nothing else. |

Every route checks the role and permission on the receiver. Errors use
`{"ok": false, "error": {"code", "message"}}` with codes: `invalid_request`, `unauthorized`,
`forbidden`, `not_found`, `conflict`, `stale_revision`, `rate_limited`, `expired`, `unavailable`,
`unsupported`, `too_large`, `internal`.

## 4. Pairing and guests

- `GET /api/v1/info` (no auth): `{"protocol":1,"tv_id","name","version","pairing":"available"|"closed","browser_origin":string|null,"pin":string}`.
- The TV (T03) asks the receiver for a pairing offer: an 8-character code from `23456789ABCDEFGHJKMNPQRSTVWXYZ` shown as `7KQ4-MXD2`, valid 5 minutes, one use, withdrawn after 5 wrong tries, replaced by **New code**. The QR carries `https://<origin or tv address>/pair#v=1&tv=<tv_id>&pin=<pin>&o=<one-time offer token>`; the fragment never reaches a server log.
- `POST /api/v1/pair/start` `{"device_name","platform":"android"|"ios"|"web","code"|"offer","client_nonce"}` → `{"pairing_id","confirm_code","expires_at"}`. `confirm_code` equals the code on the TV; for a code typed after discovery it is bound to the TLS session's pin so a relay shows a different value. T17 shows device name and code; nothing is granted without **Allow pairing**; timeout is a decline.
- `GET /api/v1/pair/{pairing_id}` (long poll ≤25 s) → `{"state":"pending"|"approved"|"declined"|"expired"|"canceled", "device_id"?, "token"?}`. The token is returned once (native) or set as the cookie (browser). `POST /api/v1/pair/{pairing_id}/cancel`.
- Rate limit: 20 pairing attempts a minute per address, 32 paired devices.
- Guests: the TV (T04) creates an invite (default 2 hours, **Add 30 minutes**, **End access**). QR: `https://<browser_origin>/g#i=<invite token>`. `POST /api/v1/guest/join` `{"invite","name"}` → cookie session `{"guest_id","expires_at"}`. Ending or expiry closes the sessions, expires their pending requests and rotates the invite.
- `GET /api/v1/session` → `{"role","device_id"|"guest_id","name","permissions":{...},"private_session":bool,"csrf":string}`. `DELETE /api/v1/session` signs out.

## 5. Media, commands and results

```jsonc
// Media: what is to be shown. `ref` is typed and safe to persist; never a signed URL or a path.
{"type": "youtube_video",            // youtube_video | youtube_playlist | youtube_live | movie | series | episode
                                      // | music_track | music_album | music_playlist | music_search | immich_assets | immich_album
                                      // | file | stream | webpage | mirror
 "ref": {"video_id": "…"},           // per type, see couchloom_protocol.media
 "title": "Alpine Light", "subtitle": "Nature documentary", "source": "YouTube",
 "artwork": "/api/v1/art/9f…",       // opaque, receiver-served, permission-checked; null when none
 "duration": 2707.0,                  // null when unknown
 "live": false}
```

`POST /api/v1/resolve` `{"input":{"kind":"url","url"}|{"kind":"immich","album_id"?,"asset_ids":[…],"start_index"?,"live"?}|{"kind":"transfer","transfer_id"}|{"kind":"mirror"}|{"kind":"history","history_id"}}`
→ `{"preview_id","candidates":[{"media":Media,"start_time":734.0|null,"start_time_source":"link"|null,"players":[{"id","name","verified":bool,"default":bool,"note"?}],"actions":["play_now"|"ask"|"queue"],"notes":[…]}],"ambiguous":bool,"problem":{"code","message","alternatives":[…]}|null}`.
Resolving never starts playback and never changes the TV. `problem.code`: `sign_in_required`, `drm`, `unsupported_media`, `expired`, `invalid_url`, `blocked_address`, `no_match`, `provider_unavailable`, `player_missing`.
`ambiguous: true` means a person chooses (on the phone or on the TV, T08), even with one candidate: a
match found only by title, or a substitute from another service. A `problem` may come with
candidates: they are the real choices left (for example similar catalog titles to confirm and the
page in the TV's browser), offered only for a person to pick with `candidate`. Shared links and
what each one resolves to: `fixtures/share/payloads.json` (added 2026-12-23).
A `stream` whose `ref.url` is a Twitch or Vimeo page (the form the resolver writes:
`https://www.twitch.tv/<channel>`, `…/videos/<id>`, `https://clips.twitch.tv/<slug>`,
`https://player.vimeo.com/video/<id>[?h=<hash>]`) is the stream yt-dlp finds for that page; the
direct player finds and checks it again when it opens the item, because such addresses are signed
and expire, and the browser opens the page itself (added 2026-12-23).

`POST /api/v1/commands`
`{"command_id": uuid (client-made, stable across retries), "tv_id", "preview_id", "candidate": 0, "action": "play_now"|"ask"|"queue", "player": id|null, "start_time": seconds|null, "remember_player": bool, "private": bool}`
→ `{"command_id","status","item_id"|null,"request_id"|null,"revision"}`.

- The sender is taken from the authenticated session, never from the body. A wrong `tv_id` is `conflict`.
- The same `command_id` always returns the first outcome; a different body with the same id is `conflict`. Deduplication is in the receiver's store and survives reconnects and receiver restarts.
- `GET /api/v1/commands/{command_id}` reconciles an uncertain result. `POST /api/v1/commands/{command_id}/cancel`. `POST /api/v1/commands/{command_id}/queue` turns a pending ask into a queue item atomically: exactly one of approve, decline, cancel, expire and to-queue wins.

Statuses (distinct, never merged): `queued`, `awaiting_approval`, `opening`, `ready`, `playing`,
`paused`, `ended`, `declined`, `expired`, `canceled`, `failed`. `ready` means the adapter
observed the app showing the item (for example Stremio details) without confirmed playback;
`playing` needs an observed player state for the same item. A photo sent as a file is `playing` while it
is on the TV, with `capabilities` `["stop"]` and no `position` or `duration`; it stays until it is
stopped, skipped or replaced, so what is queued behind it waits. A status carries
`"detail": {"code","message","player"?}` when there is something to say.

Routing and progress (added 2026-12-23, `info.capabilities.player_availability` and `.command_progress`):

- `players[]` in a preview and in `GET /api/v1/players` carry `availability`: `ready` (running and
  answering), `launchable` (closed, can be started and controlled), `unreachable` (should answer and
  does not now), `uncontrollable` (installed, but its control hook or connection is missing) or
  `missing`. `default` is true only for `ready` and `launchable`; `note` explains the others. When no
  player can open anything the preview has a `problem` with that reason, and a command that names no
  player is refused `unavailable` with the same `problem`.
- `detail` also has `phase` (`resolving`, `opening_app`, `searching`, `shown`, `playing`), `shown`, what
  the app was observed to show (`item`, `search`, `now_playing`, `app`), and `partial`
  `{"code":"ui_not_opened","message","retry":"show"}` when the music plays and the app's screen did not
  open. `player` is one of the `players[]` listed for the candidate, unless a person at the TV chose
  another match; `player_name` names it either way. `opening` is acceptance, not success. An app that
  accepts an item and never confirms it gets `ready` when it was seen to show it, else `opening` with
  code `uncertain`, after a minute.
- `POST /api/v1/commands/{command_id}/show` opens the app's screen again for what is on the TV now and
  answers like `GET /api/v1/commands/{command_id}`. It never plays anything. `conflict` when the
  command is no longer on the TV. On the UI socket: `commands.show {command_id}`.
- `music_search` `{"query"}`: a music link Music Assistant cannot play exactly. It opens a search in
  Couchside and plays nothing; exact recordings found on other services may follow as more candidates.
- Fixtures `responses/command-opening.json`, `command-shown.json`, `command-partial.json`,
  `resolve-music-search.json`, `resolve-uncontrollable.json`.

## 6. Snapshot and events

`GET /api/v1/state` and the first message of `GET /api/v1/events` (WebSocket) give a snapshot
tailored to the viewer (guests and devices without a permission get redacted fields, private
sessions show as `{"private": true}` to everyone else). See `protocol/fixtures/*.json`.

```jsonc
{"type":"snapshot","protocol":1,"session_id":"…","revision":412,
 "tv":{"id","name","version"},
 "receiver":{"state":"ready"|"starting"|"degraded","browser_origin":…,"airplay":{"enabled":false,"reachable":false,"name":…, … section 14},"cec":{"connected":bool,"tv_power":"on"|"standby"|"unknown","active_source":bool}},
 "now_playing": null | {"item_id","command_id","status","media":Media,"player":{"id","name"},"sender":{"id","name","role"},
     "position":734.0,"position_at":"…Z","duration":2707.0,"rate":1.0,"capabilities":["play","pause","seek","stop","next","previous","captions","shuffle","repeat"],
     "volume":{"mode":"absolute"|"step"|"none","level":0.36|null,"muted":false,"target":"Living Room speaker"},"detail":…},
 "queue":{"items":[{"item_id","command_id","status":"queued","media":Media,"player":…,"sender":…,"added_at","can":["move","remove","retry"]}],"contributors":3,"paused_reason":null|"awaiting_person"|"player_unavailable"|"stopped"|"tv_in_use"},
 "requests":[{"request_id","command_id","sender":…,"media":Media,"will_pause":"Alpine Light"|null,"expires_at","default_action":"queue"|"decline","note"?:string|null}],
 "photos": null | {"album":{"id","title","count"},"items":[{"asset_id","kind":"photo"|"video","duration":…,"thumb":"/api/v1/art/…","location":…}],"index":3,"playing":true,"options":{"duration":8,"transition":"crossfade","loop":true,"fit":"fit","live":false}},
 "mirror": null | {"mirror_id","sender":…,"kind":"webrtc"|"airplay","state":"connecting"|"live","width","height","audio"?:"off"|"playing"|"unavailable","stalled"?:bool,"window"?:int,"content"?:"screen"|"video"},
 "transfers":[{"transfer_id","name","size","received","state":"receiving"|"validating"|"ready"|"failed"|"canceled"}],
 "you":{"role","id","name","permissions":…,"private_session":false}}
```

After the snapshot the socket sends `{"type":"event","revision":n,"event":"…","data":{…}}` with
strictly increasing revisions per `session_id`: `now_playing`, `queue`, `request`, `command`
(`{"command_id","status","detail"}`), `photos`, `mirror`, `transfer`, `receiver`, `permissions`,
`revoked`. A client that sees a gap, a new `session_id` or a reconnect takes a new snapshot.
Position is not streamed; clients interpolate from `position`, `position_at` and `rate`.

`paused_reason` `stopped`: someone stopped playback, or a cast that interrupted something is over
(section 15); `tv_in_use` (2026-12-23): something plays that nobody cast, and the next item's sender has
to ask first. `queue.skip` from the owner or a trusted phone starts the queue in both cases. A request
with `default_action` `"decline"` (2026-12-23) is about a mirrored screen or AirPlay, which cannot wait
in the queue: offer to allow (`play_now`) or decline; `queue` is `invalid_request`. `note` is one more
line for the person at the TV.

## 7. Queue, control, remote

- `POST /api/v1/queue/move` `{"item_id","before": item_id|null,"base_revision"}` → `stale_revision` returns the current queue. `DELETE /api/v1/queue/{item_id}`, `POST /api/v1/queue/skip`, `POST /api/v1/queue/{item_id}/retry`, `POST /api/v1/queue/clear`. Guests: only their own `queued` items.
- `POST /api/v1/control` `{"command_id","action":"play"|"pause"|"stop"|"seek"|"seek_by"|"next"|"previous"|"volume_set"|"volume_up"|"volume_down"|"mute"|"unmute"|"captions"|"shuffle"|"repeat","value"?,"item_id"}`. Rejected with `unsupported` unless listed in `now_playing.capabilities` / `volume.mode`; `item_id` must be the current item (no seek on something that replaced it).
- `POST /api/v1/remote` `{"key":"up"|"down"|"left"|"right"|"ok"|"back"|"home"}` (permission `remote`; closed list). `POST /api/v1/remote/text` `{"text"}` only while the receiver reports a focused, authorized text field. `POST /api/v1/remote/power` `{"on":bool}` (permission `wake` for on).
- Photos: `POST /api/v1/photos/control` `{"action":"next"|"previous"|"goto"|"play"|"pause"|"options","index"?,"options"?}`. `GET /api/v1/immich/albums`, `GET /api/v1/immich/albums/{id}` (permission `private_albums`), thumbnails only through `/api/v1/art/`.
- Transfers: `POST /api/v1/transfers` `{"name","size","mime"}` → `{"transfer_id","chunk"}`; `PUT /api/v1/transfers/{id}?offset=n` (raw bytes, bounded); `DELETE /api/v1/transfers/{id}`. Size cap and free-space check on the receiver; files are removed on cancel, expiry, session end and at start-up after a crash.
- Mirror: `POST /api/v1/mirror` `{"command_id","audio"?:bool,"profile"?:string,"sound_ahead"?:number}` → `{"mirror_id","ice":[],"audio"?:bool}` (section 10, Mirroring with sound) then signalling messages `{"type":"mirror_signal","mirror_id","sdp"|"candidate"}` on the events socket (authenticated, same session). `DELETE /api/v1/mirror/{id}`. `GET /api/v1/mirror/{id}/stats` (the sender only).
- History (opt-in on T16): `GET /api/v1/history`, `DELETE /api/v1/history/{id}`, `DELETE /api/v1/history`, `PUT /api/v1/session/private` `{"private":bool}`. History rows hold Media `ref`s only.
- Devices: `GET /api/v1/players?type=…`, `PUT /api/v1/players/default` `{"type","player"}` (only with `remember_player` consent and the permission to configure).

## 8. Local UI socket

Newline-delimited JSON, one object per line, both directions, on `ui.sock`. The receiver sends
the owner snapshot on connect and then the same events plus owner-only ones
(`pairing_request`, `pairing_offer`, `guest_invite`, `settings`, `surface`). The TV app sends
`{"id","command",…}` and gets `{"id","ok","result"|"error"}`:

`pairing.offer`, `pairing.cancel`, `pairing.decide {pairing_id, allow}`, `guest.open`,
`guest.extend`, `guest.end`, `request.decide {request_id, decision: "play_now"|"queue"|"decline"}`,
`match.choose {command_id, candidate}`/`match.cancel`, `queue.*`, `control.*`, `photos.*`,
`mirror.stop {mirror_id?, restore_focus?: bool}`, `mirror.stats {mirror_id}`,
`commands.show {command_id}`, `recovery.choose`, `settings.get`, `settings.set {key, value}`,
`devices.list`, `devices.set_permission`, `devices.revoke`, `connections.list`,
`connections.test {connection}`, `connections.configure {connection, values}`,
`connections.import {connection, source}`, `connections.disconnect {connection}`, `players.list`,
`players.set_default`, `players.reset`, `history.*`, `tv.rename`.

An entry of `connections.list` has `fields.fields[]` to fill in. Since 2026-12-23 a field may have
`choices [{"id","name"}]` (Music Assistant's speakers, after a successful test), and `values` may hold
only the ones to change.

`connections.test`, `.configure`, `.import` and `.disconnect` answer `{"id","name","state","detail"}`
(`connection_status`). `configure` and `import` try the new settings first and keep them only when the
service accepts them; else `state` is `error`, `detail` says why, and what was there goes on. Values that
are not given stay; for Music Assistant that includes the speaker, unless the server does not have it: then
the TV's own is used and `detail` says so. `connections.import {"connection":"music_assistant",
"source":"couchside"}` uses the address and token Couchside has on this TV. When Couchside is not signed
in, or its sign-in cannot be read, the answer is `ok: false`, `unavailable`, with a `message` to show as it
is; another connection or source is `invalid_request`. The token is in no answer, event or log. These
commands exist on this socket only, never in the HTTP API. For `airplay` they change the TV's settings
(section 14).

`surface` events tell the TV app which decision surface to raise over another app
(`incoming_cast` T05, `pairing_request` T17, `match` T08, `recovery` T20, `mirror` T12). The
receiver starts the TV app with a fixed command when none is connected, and restores the
previous app's focus through the bridge when the surface closes. `mirror.stop` with
`restore_focus: false` (the person pressed Home) ends the mirror without bringing that app back;
the default is true.

Settings keys (per TV): `tv.name`, `cec.wake_and_switch` (false), `guest.decision`
(`ask`|`queue_only`|`block`), `history.enabled` (false), `artwork.colors` (`artwork`|`theme`),
`airplay.enabled` (false; the Flatpak starts with it on, section 14), `airplay.access`
(`anyone`|`pin`|`password`, default `pin`), `browser.origin` (null), `browser.proxy_address` (null;
section 13), `cast.after` (`keep_paused`|`resume`, default `keep_paused`; section 15), `mirror.fill_landscape` (true; section 10), `setup.done` (false).

## 9. Fresh install

Private access, public invites, history and AirPlay are off (the Flatpak, which brings its AirPlay
program, starts with AirPlay on and a PIN for every new device: section 14); no devices; no queue; `setup.done`
false so the TV app opens T01. Sample titles, rooms, codes and pictures exist only in
`protocol/fixtures/` and are loaded only with `couchloom-castd --fixture <name>` (refused
unless `COUCHLOOM_CAST_TEST=1`).

## 10. Additions (2026-12-21)

Additive; logged in `CHANGES.md`. Each shape has a schema in `couchloom_protocol.schemas` and a
fixture in `fixtures/responses/` (`{"_comment","_schema","value"}`; `value` validates against
`_schema`).

- **Pin.** The pin is the SHA-256 of the certificate's SubjectPublicKeyInfo (DER) in unpadded
  base64url: always **43 characters** (`[A-Za-z0-9_-]{43}`). mDNS `fp` is its first 16.
- **Text input.** Snapshots for the TV (`owner`) and phones (`device`) carry
  `text_input {"focused": bool, "authorized": bool, "label": string|null}`; guests never get it.
  `focused`: a text field has focus on the TV now (checked about once a second while a phone or
  the TV is connected). `authorized`: this viewer may type (`remote` permission). `label` is
  null in version 1. Changes arrive as the event `text_input` with the same object.
  `POST /api/v1/remote/text` still answers `409 conflict` when nothing is focused.
- **Responses** (bodies are the object itself; schema names in brackets):
  `POST /api/v1/resolve` [`resolved`] as in section 5, fixtures `resolve.json`, `resolve-matched.json`
  (one exact title, sent at once by quick share), `resolve-unconfirmed.json` (one match to confirm)
  and `resolve-choices.json` (a problem with the choices left);
  `GET /api/v1/immich/albums` [`immich_albums`] `{"albums":[{"id","title","count"}]}`;
  `GET /api/v1/immich/albums/{id}` [`immich_album`] `{"album":{"id","title","count"},"items":[{"asset_id","kind":"photo"|"video","duration","thumb","location"}]}`
  (`thumb` is a receiver `/api/v1/art/…` path); both need `private_albums`.
  `GET /api/v1/players[?type=<media type>]` [`players`]
  `{"players":[{"id","name","installed","reachable","media_types":[…],"verified","note","default_for":[…]}],"defaults":{"<media type>":"<player id>"|null}}`.
  `GET /api/v1/history` [`history`] `{"enabled":bool,"items":[row…]}`.
- **Stale revision.** `409` [`stale_revision`]
  `{"ok":false,"error":{"code":"stale_revision","message"},"queue":Queue,"revision":int}`: the
  latest queue as this caller may see it sits at the top level next to `error`, with the
  snapshot revision it belongs to. Apply it, then retry with that `queue.revision` as `base_revision`.
- **Mirroring signals.** The phone always makes the offer. Phone → TV on the events socket:
  `{"type":"mirror_signal","mirror_id","sdp":{"type":"offer","sdp"}}`, then optional
  `{"type":"mirror_signal","mirror_id","candidate":{"candidate","sdpMid"?,"sdpMLineIndex"?}|null}`
  (`null` = end of candidates). TV → phone [`mirror_signal_out`]: one
  `{"type":"mirror_signal","mirror_id","sdp":{"type":"answer","sdp"}}` that already carries the
  TV's host candidates (the TV does not trickle; other implementations may send `candidate`
  messages in the same shape). Only LAN host candidates are used. State is reported through the
  `mirror` block (`connecting` → `live` → gone). When the TV ends a mirror that never showed a
  picture it first sends `{"type":"mirror_signal","mirror_id","problem":{"code","message"}}`
  (`timeout` with what was missing: no offer, no network route, no secure link or no picture;
  `unsupported_media` for an unusable offer), so the phone can show the reason. Without WebRTC
  support or a video player on the TV, `POST /api/v1/mirror` answers `503 unavailable` with a plain
  message. A `problem` can also end a mirror that was live: `internal` when the TV's window failed
  twice.
- **A mirror and its phone's events socket.** The sender keeps an events socket open while it mirrors:
  closing the last one ends the mirror at once, like `DELETE /api/v1/mirror/{id}` (which needs no
  socket). Since 2026-12-26 a socket that breaks off, without a WebSocket close, does not while the
  picture still comes: picture and sound have a connection of their own. The mirror then goes on for 15
  seconds, and a new events socket of the same paired device takes it over. There is nothing to send;
  its snapshot has the `mirror` block with the same `mirror_id`. The mirror ends when the device stays
  away, or once nothing has come from it for 3 seconds (`stalled`) in that time, also if it is back. A
  mirror without a picture yet, and an older receiver, do not wait. A phone whose new snapshot has no
  `mirror` block with its `mirror_id` is no longer mirrored and should say so.
- **Landscape fills the screen** (added 2026-12-27). A mirrored picture that is wider than tall and wider
  than the TV's screen is scaled to the screen's height, and as much is cut off its left as off its right;
  its shape is kept. Black bars beside a film go first: when they have been there for 2 seconds and are
  not the same on both sides (players keep clear of the camera), what is between them is centred instead. A 20:9 phone on a 16:9 TV loses about a tenth on each side. Nothing is ever cut at the
  top or bottom: portrait, and landscape narrower than the screen (a tablet), are shown whole, with bars.
  The TV's owner can turn it off (`mirror.fill_landscape`), also during a mirror. The `mirror` block's
  `width` and `height` are still the whole picture. Phones send the same as before, are not told and have
  nothing to do. AirPlay is not affected.
- **Mirroring with sound, and its numbers** (added 2026-12-23). `/info`'s `capabilities.mirror`
  `{audio, video_codecs[], stats}` says what this TV can do; `null`, or no `capabilities`, means an
  older receiver or a TV that cannot mirror. **Only then** may a phone send `audio` and `profile` in
  `POST /api/v1/mirror`: older receivers refuse unknown keys. `audio: true` asks for the phone's sound
  and the answer's `audio` says whether this session will play it; only then does the offer carry one
  send-only Opus section. A sound section nobody asked for, or that cannot be played, is answered
  `inactive`; the picture is mirrored all the same. `profile` (at most 32 characters) is for the TV's
  log; any value is accepted. Of the offered video codecs the answer keeps those the TV decodes, in the
  phone's order (VP8, H.264 constrained baseline and baseline with packetization mode 1).
  The `mirror` block's `width` and `height` are the picture on the screen now; `audio` is `off` (not
  asked for, or nothing heard yet), `playing`, or `unavailable` (asked for, but the offer had no
  sound after all, or the TV has no output now; it keeps trying). Silence is sound: a phone that
  mutes itself sends silence and the state stays `playing`.
  **Lip sync** (added 2026-12-25). With sound, the TV holds each picture until the sound with the same
  time by the phone's stamps is about to be heard, for 0.15 s at most; without sound it holds none. Many
  phones do not stamp both alike. A phone that knows by how much says so with `sound_ahead` in `POST
  /api/v1/mirror`: the seconds (−0.5 to 0.5) by which the stamps on its sound are earlier than those on
  the picture of the same moment, both as sent. It must come from a measurement of that model, or from
  the time stamps of its recorder; a phone that does not know leaves it out, and the TV takes 0. **Only**
  a receiver whose `capabilities.mirror` has `sound_ahead: true` takes the key; others refuse it.
  `GET /api/v1/mirror/{mirror_id}/stats`
  for the sender, and `mirror.stats {mirror_id}` on the UI socket, answer [`mirror_stats`]; `404`
  also from a receiver without them. A value that was not measured is `null`. `longest_stall` is the
  longest time a picture that had started to arrive was waited for, so a still screen is not a
  stall; `dropped` counts decoded pictures replaced by a newer one; `pending` is how many wait now
  (one, or two while the next arrives); `audio.drift` is how far the sound is behind the picture
  (negative: ahead): when it left the TV's sound output against when the TV's window took the picture, each
  since the phone's own time stamp on it. Not in it: the panel, the speaker, and what the phone did before
  it stamped them; a sender that stamps a packet of sound when it is complete, as libwebrtc may, makes it
  read one packet (20 ms) too low. `sound_ahead` is taken off it, so from a phone that does not send it,
  it is wrong by what that would be (a Pixel 10 without it: about 54 ms too high). Optional `video.hold`:
  `delay`, what pictures lately waited for their sound, and `queued`, how many wait now; they are not part
  of `pending`. Receivers since 2026-12-23 also say, all optional: `audio.latency`, the time from a sound
  packet's arrival at the TV to its leaving the sound output; `audio.output_latency`, the sound server's
  own part of it; `audio.ran_out`, how often the sound had a gap because nothing was left to play (a lower
  bound: the sound server's clock may not show a gap of one of its blocks, 5 ms);
  `audio.left_out`, how many packets (20 ms each) were skipped because they came too late; and
  `audio.splices`, how often 10 to 30 ms of sound were left out (`removed`) or said twice (`repeated`) to
  follow the network, at places where that does not stand out. `forced` counts those of the repeated that
  were made at a worse place because a gap was near.
  `stalled` in the `mirror` block is true while nothing at all has come from the phone for 3 seconds (not
  while its screen stands still: a phone that is there is always heard); after 10 the session ends.
  `silent` in the stats is that time in seconds.
  `window` in the `mirror` block counts the picture windows that have shown a picture: 0 before the
  first, 1 with it, and one more each time the TV had to replace the window. A new window takes the
  keyboard when it appears, so the TV app takes it back whenever the number grows.
  An AirPlay session (`kind: "airplay"`) has none of `audio`, `stalled` and `window`, its size is null and
  its `mirror.stats` answers `unavailable`: UxPlay draws the picture and says nothing about it.
  Fixtures `responses/mirror-started.json`, `mirror-stats.json`, `mirror-stats-connecting.json`,
  `requests/mirror-start.json`, `requests/mirror-start-sound.json`, `mirror-start-sound-ahead.json`.
- **History for phones.** Device snapshots never carry `history`; phones read
  `GET /api/v1/history` (only their own rows; the `history` permission is required). The `history`
  event `{"changed":true}` goes to the TV only. Fixture `snapshot-device.json` is a phone's view.
- **Photos kept by the player.** When the `immich_viewer` player keeps the slideshow itself, the
  `photos` block mirrors it; `POST /api/v1/photos/control` behaves the same.
- **Substitute matches.** A candidate found on a different music service than the link carries
  a note to that effect and makes the preview `ambiguous`: it is shown as a match on the TV and
  never played without a person choosing it.
- `immich_album` refs may carry `asset_ids` (a partial selection, never `live`).
- **Info additions.** `GET /api/v1/info` (no sign-in) [`info`] also carries:
  `shortcut_url` (the owner's link to the signed Cast to Couchloom Shortcut, exactly
  `https://www.icloud.com/shortcuts/<32 hex>`, from the TV setting `shortcut.url`; null until set),
  `artwork` (always null in version 1: this answer needs no sign-in, so it never shows what is
  playing), `android_apk` (`{"version","sha256","size","url","signer_sha256"?,"min_android"?,"package"?}`
  with `url` = `/downloads/<file>.apk` on the browser origin, or null when the TV offers no APK)
  and `airplay` (`{"enabled","reachable","name"}`; `name` is null while AirPlay is off; more in section 14).
  Fixture `responses/info.json`.
- **Web app.** The browser listener serves the web app (`web/src`, installed under
  `share/couchloom-cast/web`) at `/` once `browser.origin` is set; before that every path answers
  the "browser pairing is not set up" page. The app's routes (`APP_PATHS` in `web/src/js/routes.js`)
  fall back to `index.html`; other unknown paths, `/api/…` and `/downloads/…` never fall back (404).
  Headers are the ones in `web/README.md`, with `Cache-Control: no-cache` (revalidated) on every
  static file and `Service-Worker-Allowed: /` on `/sw.js`. `/downloads/<file>.apk` exists only
  when an APK is configured. **The native TLS listener serves no pages and no downloads**: a
  browser there would meet the TV's self-signed certificate. The TV's Android-setup QR (P01) must
  point at `<browser_origin>/setup` (and the APK at `<browser_origin>/downloads/…`); without a
  browser origin or without an APK, P01 says the download is not offered by this TV.
- **Local socket additions.** `integration.submit` (Home Assistant through `integrations/`; sender
  role `integration`), `art.get {path}` → `{mime, size, data(base64)}`, `history.replay
  {history_id, action?}`. The TV app is launched as `couchloom-cast --surface <kind>`.
- **Music destination.** `OpenRequest.room` is null for this TV's own music player; a name only
  for a specifically configured destination.

## 11. Inside the Flatpak (2026-12-21)

Additive; logged in `CHANGES.md`. Applies only when `/.flatpak-info` exists (the
`io.github.plasmabigscreensuite.CouchloomCast` Flatpak, `packaging/flatpak/`); outside a Flatpak
nothing changes.

- **Runtime folder.** Flatpak gives every sandbox instance its own `XDG_RUNTIME_DIR` and shares
  only `$XDG_RUNTIME_DIR/app/<app id>` between instances and with the host. The receiver, the TV
  app, the media plugin and the integrations put `couchloom-cast/` (with `ui.sock`) there:
  `$XDG_RUNTIME_DIR/app/<app id>/couchloom-cast/ui.sock` (`couchloom_protocol.sandbox`).
- **Folders.** Config and data are the sandbox's own (`~/.var/app/<app id>/config` and `data`);
  the bridge token is read from the host's `~/.config/bigscreen-bridge/config.json`.
- **Launching the TV app.** The receiver's `tv_app_command` is `couchloom-cast` inside the sandbox
  as outside. The TV app starts the receiver with `flatpak-spawn couchloom-castd` (a new instance
  of the same app) when nothing answers on `ui.sock`; normally the host's systemd user unit runs it.

## 12. Updates (2026-12-23)

Additive; logged in `CHANGES.md`. The updater (`packaging/update`, `couchloom-cast-update`) runs on
the host, outside any sandbox, from systemd user units: every night (`couchloom-cast-update.timer`)
and when the TV asks (`couchloom-cast-update.path`). The receiver never installs anything itself.

- **The shared folder.** `<state dir>/update/` (`~/.local/share/couchloom-cast/update/`; inside the
  Flatpak the app's own data folder, `~/.var/app/<app id>/data/couchloom-cast/update/` on the host).
  The receiver writes `request` [`update_request`] `{"force": bool, "at", "auto"?: bool}`; the
  host's path unit starts the updater, which removes it. The updater writes `state.json` [`update_state`]
  `{"phase", "phase_at", "version", "install": "flatpak"|"user", "latest", "checked_at",
  "started_at", "last"}` whole (renamed into place); the receiver only reads it.
- **Phases** (`UPDATE_PHASES`): `idle`, `requested` (the receiver's own: asked, not started yet),
  `checking`, `waiting` (something plays), `downloading`, `installing`, `restarting`. A phase
  older than 6 hours, or one that no running updater (it holds a lock on `update/lock`) stands behind a
  minute after a start-up, is shown as `idle` with the result `interrupted`; a request the updater has
  not started on within a minute ends as `not_started`.
- **Results** (`last`, part of [`update`] and [`update_state`]): `{"outcome": "updated"|"up_to_date"|"skipped"|"failed",
  "reason": UPDATE_REASONS|null, "detail": English text|null, "from", "to", "trigger":
  "timer"|"request"|"manual", "at"}`. Reasons: `busy`, `auto_off`, `offline`, `rate_limited`,
  `no_release`, `no_package`, `checksum`, `install_failed`, `unknown_version`, `not_started`,
  `interrupted`. The TV app words `reason` itself (translatable); `detail` is for logs and the doctor.
- **Owner snapshot and event.** The owner snapshot carries `update` [`update`] `{"available",
  "version", "install", "phase", "phase_at", "latest", "checked_at", "requested_at", "last"}`;
  `available` is false when no updater has written `state.json` (a development install). The
  owner-only event `update` carries the same object whenever it changes. Phones and guests never
  get it.
- **Local socket.** `update.request {force?: bool}` → the `update` object. `unavailable` without an
  updater; `conflict` while something would be interrupted (`busy` below) unless `force` is true,
  so the TV app asks the person first. A request while one is under way changes nothing unless
  `force`. `update.status` → [`update_status`] `{"busy": "playing"|"mirroring"|"transfer"|"assistant"|null,
  "update"}`: the updater asks this before it installs. `busy`: `playing` while `now_playing` is
  `opening`, `ready`, `playing` or `paused` or a slideshow plays; `mirroring` while a mirror is
  open; `transfer` while a file is `receiving` or `validating`; `assistant` while a phone's
  request to the assistant runs (section 17).
- **After a start-up (2026-12-25).** 60 s after the receiver starts or the TV wakes from sleep, when
  the last result is `failed` or `skipped` or the run was interrupted, `update.auto` is true and no
  updater runs, the receiver writes `request` with `"auto": true` by itself: once for each start-up, at
  least 15 minutes after `started_at`. The updater runs it as a night run (`trigger` `timer`) and
  ignores it when the host's timer is off.
- **Setting.** `update.auto` (true): the nightly run is skipped (`auto_off`) when false. Update now
  works either way.

## 13. Browser access (2026-12-23)

Additive; logged in `CHANGES.md`. The owner's HTTPS address in front of the browser upstream, set on
the TV (T23) or by a phone the owner allows to.

- **Settings.** `browser.origin`: `https://host[:port]`, normalised (lower case, IDNA, no `:443`, no
  trailing `/`); refused with a path, user info, query, another scheme, a name no phone can use
  or an IP address (unless `browser_allow_ip_origin` in `receiver.json`). `browser.proxy_address`:
  null while the reverse proxy runs on the TV, else the one private address it connects from.
- **Upstream.** `tv`: `http://127.0.0.1:8772`. `lan`: `https://<TV address>:8773`, open only while both
  settings are set. The proxy checks the identity certificate (name `couchloom-cast.local`) and sends
  `X-Couchloom-Proxy: <secret>`. The secret is random, kept in a 0600 file, given out only by
  `browser.config`, and replaced after `browser.off`. Host, Origin, cookie and CSRF rules do not change.
- **State.** The owner snapshot carries `browser` [`browser`], and the owner-only event `browser` the same
  object whenever it changes: `{"state": "off"|"set_up"|"problem", "reason": BROWSER_REASONS|null,
  "origin", "checking": bool, "upstream": {"place": "tv"|"lan", "url", "proxy_address", "listening"},
  "phone": {"setup_url", "shortcut_url"}, "last": browser_check|null}`. Phones and guests never get
  the event.
- **Test** [`browser_check`]. The receiver opens its own origin with a one-time nonce only it can
  answer: `{"at", "origin", "ok", "reason", "steps": [{"id", "state": "pass"|"warn"|"fail"|"skipped",
  "reason", "detail"}]}`, steps in the order of `BROWSER_STEPS`: `name`, `connection`, `certificate`,
  `receiver`, `headers`, `cookies`, `websocket`, `page`. A `warn` does not fail the test. Clients word
  `reason` themselves; `detail` is an address, a host, a status or a number of days. The origin may
  resolve to a private address for this test and for nothing else.
- **Local socket.** `browser.status` → [`browser`]; `browser.test` → [`browser`] at once, the result
  arrives as the event; `browser.config {proxy: "caddy"|"nginx"}` → [`browser_config`] `{"proxy",
  "text"}`; `browser.off` clears both settings, the secret and the last result → [`browser`].
  `conflict` without an origin.
- **Permission `configure`** (false for new devices; T15). It opens these routes, on the native
  listener only: a browser session gets `forbidden`, so what browsers may do is never decided from a
  browser.
  - `GET /api/v1/settings` → [`device_settings`]; `PUT /api/v1/settings` `{"key", "value"}`
    [`settings_put`] for `DEVICE_SETTINGS`: `browser.origin`, `browser.proxy_address`, `shortcut.url`.
  - `GET /api/v1/browser` → [`browser`]; `DELETE /api/v1/browser` turns it off.
  - `POST /api/v1/browser/test` → `{"check": browser_check}`, answered when the test ends (up to 45 s).
  - `GET /api/v1/browser/config?proxy=caddy|nginx` → [`browser_config`].

## 14. AirPlay (2026-12-23)

The receiver runs UxPlay, an AirPlay receiver, as a program of its own and watches it. The Flatpak
brings it; the per-user install uses the distribution's `uxplay` when there is one. AirPlay carries
an iPhone's, iPad's or Mac's screen, its sound, and the videos of the YouTube app. It carries no
links: those come through the Shortcut and the web app.

**State.** `receiver.airplay` and `GET /api/v1/info`'s `airplay` gain optional keys (a receiver whose
AirPlay part cannot say leaves them out):

```jsonc
{"enabled":true,"reachable":true,"name":"Living Room TV",   // as before; reachable: phones can find it
 "available":true,                                          // the AirPlay program is on this TV
 "running":true,
 "reason":null|"not_installed"|"codecs"|"password_missing"|"access_unsupported"|"port_in_use"
          |"no_mdns"|"starting"|"stopped"|"not_visible"
          |"not_answering"|"failing",                         // why it is on and not reachable
 "access":"anyone"|"pin"|"password",
 "password_set":false,"active":false,                       // receiver.airplay only, never in info
 "health":{"version":"1.73.7","running_since":"…Z"|null,    // the same; optional
           "checked_at":"…Z"|null,"restarts":2,
           "last_exit":null|{"at":"…Z","reason":"not_answering","status":-15}}}
```

`active` is true while a phone is connected. The password itself is never sent.

**Watching the program** [`airplay_health`, `airplay_log`]. The receiver starts UxPlay again when it
ends (after 1, 2, 5, 10, 30, 60 and then every 300 seconds), and also when it still runs but took no
connection for 90 seconds (`not_answering`) or its name was not announced for 180 (`not_visible`);
never for these two while a phone is connected. After five failures in a row the reason is
`failing`, and it is still tried. `health` counts from the receiver's start: `restarts` are the ones
nobody asked for, `status` is the exit status, negative for a signal, `checked_at` the last time
UxPlay took a connection (a new time alone sends no event). UI socket command `airplay.log` →
`{"lines":[{"at","text"}],"left_out":n}`: the last 200 lines, without names, addresses, PINs or
titles; `unavailable` when the AirPlay part keeps none.

**Who may use it.** `airplay.enabled` and `airplay.access` are settings. `pin`: a device that
connects for the first time enters the four digits the TV shows; UxPlay remembers it afterwards.
`password`: every device enters the password (`AIRPLAY_PASSWORD_PATTERN`: 6 to 64 printable ASCII
characters without spaces, quotes or backslashes, not starting with a dash). `settings.set` changes
the settings; `connections.configure {"connection":"airplay","values":{"access"?,"password"?,
"enabled"?:"true"|"false"}}` changes several at once, so a password and its access never disagree.
Each change restarts UxPlay, which disconnects the phone: while `active` it is refused with
`conflict`, unless the command has `"force": true`.

**The PIN.** Owner snapshot key and owner-only event `airplay_pin`:
`{"airplay_pin": null | {"pin_id","pin":"0420","expires_at"}}`, with the surface
`{"kind":"airplay_pin","id":pin_id}`. It goes when the phone is in or leaves, after two minutes, or
with the UI socket command `airplay.close_pin {pin_id}`. No other viewer gets it.

**A session** is what plays, like a cast: `now_playing` with `player.id` `"airplay"`,
`capabilities` `["stop"]` and a sender without an id (the name the phone gives itself).

| What the phone sends | `now_playing.media` | `mirror` |
|---|---|---|
| Its screen | type `mirror`, live | `kind` `"airplay"`, `content` `"screen"`; `width` and `height` null |
| A video from an app (YouTube) | type `mirror`, live | the same with `content` `"video"` |
| Sound | type `music_track`, `ref` `{"provider":"airplay","item_id"}`, with title, artist, album, cover and position when the app says them | – |

- A picture raises the `mirror` surface over what is on the TV. UxPlay draws it over the whole
  screen; the surface only says whose it is and offers Stop.
- What played before goes to the front of the queue. When the phone leaves it waits there, or goes on
  when `cast.after` is `resume` (section 15), as for any Play now with sound. A Play now cast ends the AirPlay session, which never goes back to the queue: only the
  phone can start it again. Other casts queue or ask as usual. The TV shows one mirror at a time:
  while another phone mirrors, an AirPlay picture is refused, and the reverse is a `conflict`.
- `mirror.stop`, `DELETE /api/v1/mirror/{id}` and `control` `stop` end it. The iPhone is not paired,
  so any paired device may stop it, as with other playback.
- History, when it is on, gets one row per track with a title, and never the PIN, the device's
  address or its screen. An iPhone has no private session of its own, so nothing is written while
  any paired phone has one. A row cannot be played again (`unsupported`).
- `update.status` is busy during a session, so the nightly update waits.
- AirPlay does not wake the TV.

## 15. The TV's sound output (2026-12-23)

An app may have the sound output to itself: Stremio TV does while it passes Dolby sound on to a
soundbar. Nothing else is heard then, so before a cast makes sound the receiver has the bridge pause
what plays and close its output, waits for that, and only then starts the cast. AirPlay is the exception
(below).

**Which casts.** Those whose sound comes from the receiver: a mirrored phone with sound, media in the
receiver's own player (`direct`), and AirPlay, music included. It does not for a mirrored phone without
sound, which leaves the film's sound alone, or for casts into another app (VacuumTube, Couchside, Stremio
TV, the browser): these take the screen, and the app from before gives up its sound with it.

**AirPlay cannot wait.** UxPlay plays by itself: it opens the sound output when the phone's sound
arrives, and only its log tells. The receiver asks the bridge for the output when a session shows up there,
at the same time as UxPlay opens its own, and cannot hold UxPlay back. So the first moments may be silent
while an app that had the output to itself lets go. The other casts that take the output, media in the
receiver's own player and a mirrored phone with sound, wait for the bridge's answer first.

**How long.** From before the cast's sound (AirPlay: from when its session shows up) until its own output
is closed: the phone left, the item ended with no other cast after it, the cast failed, the AirPlay
program died, or the receiver shut down.
What plays now and a mirrored phone can sound at the same time and hold the output each for itself; what
was paused goes on, if at all, after the last of them.

**Afterwards.** Setting `cast.after`: `keep_paused` (default) leaves what was paused paused; `resume`
lets it go on. The value when the cast ends counts; when the receiver dies in the middle of one, the
value when it began. It is the same for a film and for an earlier cast, which waits at the front of the queue with
`paused_reason` `stopped`. Skipping goes on with it at once.

**Bridge calls.** `Interruptions.Begin("cast", reason, {"release_audio":true,"resume":bool})` once the
receiver owns `org.bigscreen.Cast`, and `End(id, {"resume":bool})`. A bridge that answers `InvalidArgs`
gets `{"release_audio":true}`, one without these forms the old `Begin`; after either, when things are
to stay paused, the receiver also sends `pause` to each app the answer names, which keeps the bridge from
resuming it. Without a bridge a cast starts as it always did.

**What came of it.** Owner snapshot key and owner-only event `sound` [`event-sound.json`]:

```jsonc
"sound": null |                       // no cast holds the output, or there is no bridge
  {"output":"free"|"busy"|"unknown",  // let go; still held after the wait; the app cannot say
   "apps":["Stremio TV"],             // the ones that did not say they let go
   "message":null|"…"}                // to show as it is
```

The cast plays in every case; `busy` and `unknown` mean that it may be silent. The log and
`couchloom-cast-doctor` say the same.

**Who may.** A device that may Play now takes the sound at once. Everyone else is asked about on the TV
first (`incoming_cast`), also when what plays was started with the remote; until someone allows it the
film plays on untouched.

- Commands wait as `awaiting_approval`, as before. An item a guest or an `ask` device put in the queue
  waits with `tv_in_use` while something plays that nobody cast.
- `POST /api/v1/mirror` with sound stays open until the TV answers, 25 s at most. Then it is as always,
  or `forbidden` (declined) or `expired` (nobody answered), with a `message` that says so.
- AirPlay has no accounts. With `pin` and `password` someone at the TV let the phone in, so it counts as
  trusted. With `anyone` it is a guest: when something plays the receiver disconnects it, and the TV asks
  with a `note` to connect again. Allowed, it gets in within two minutes; declined or unanswered, it is
  turned away for two minutes without another question.

## 17. The assistant from a phone (2026-12-29)

Additive; logged in `CHANGES.md`. A paired phone is the TV's microphone and keyboard for its assistant
(Couchloom Assist): it sends speech or a typed request, and gets what was heard and the answer. The
receiver checks who asks and passes the request on inside the TV; speech is recognised and actions are
decided by the TV's own Home Assistant pipeline. Neither the receiver nor the phone holds a Home Assistant
credential for it. This section is all a client needs; the fixtures are `responses/info-assist.json`,
`assist-status*.json`, `snapshot-device-assist.json`, `event-assist.json` and the folder `voice/`.

### 17.1 Whether to offer it

`GET /api/v1/info` has `"capabilities": {"assist": {"protocol": 1}}` when this receiver speaks this
section. **Only then** may a client use the routes below. It does not say whether an assistant is
installed or who may use it.

Three permissions, set by the owner on the TV (`devices.set_permission`), all false for every device until
then, also for one paired before they existed:

| Permission | Allows |
|---|---|
| `assist_use` | Any use of the assistant from this device. The other two do nothing without it. |
| `assist_remote_audio` | Sending this device's microphone audio (`source` `phone_microphone`). |
| `assist_text` | Sending typed requests (`source` `text`). |

Guests never have them. They are in `you.permissions` and the `permissions` event like the others. A device
with `assist_use` also gets `"assist": {"available": bool, "reason": string|null}` in its snapshot, and the
event `assist` with the same body when it changes; when `assist_use` is granted, the `permissions` event is
followed by an `assist` event. Nobody else gets either, and a busy assistant is not announced.

### 17.2 Status

`GET /api/v1/assist` [`assist_status`], for a paired device with any permissions; a guest gets `403`.

```jsonc
{"protocol":1,"available":true,
 "reason":null|"not_installed"|"outdated"|"not_configured"|"disconnected"|"locked",
 "busy":false,                                       // a turn runs on this TV, anybody's
 "allowed":{"use":true,"audio":true,"text":false},   // this device
 "sources":["phone_microphone","text"],              // what the TV takes now; empty while unavailable
 "destinations":["tv","silent"],
 "audio":{"encoding":"pcm_s16le","sample_rate":16000,"channels":1,"frame_ms":20},
 "live_transcription":false,                         // true: `transcript` messages with final false come
 "limits":{"listen_seconds":15,"hold_seconds":30,"text_chars":500,"burst_ms":2000,"starts_per_minute":12},
 "conversation":{"open":false,"expires_in":0}}       // this device's own; seconds
```

`reason`: no assistant on this TV; one too old for this; not set up with Home Assistant; Home Assistant does
not answer; the TV's screen is locked. Ignore sources, destinations and keys you do not know.

### 17.3 A session

`GET /api/v1/assist/session` upgrades to a WebSocket: **one socket, one turn**. Everything about the turn
stays on it. Authentication is that of `GET /api/v1/events`: the bearer token in the `Authorization` header
on the native listener; the cookie and an exact `Host` and `Origin` on the browser listener, without the CSRF
header, which a browser cannot send with a WebSocket. Never put a token or text in the
URL. Refused before the upgrade with an ordinary error body: `401 unauthorized`; `403 forbidden` (a guest, or
no `assist_use`); `429 rate_limited` with `Retry-After` (more than 12 sockets in a minute from this device).

Text frames are JSON objects with `type`; binary frames are audio. The receiver refuses unknown types and
unknown keys; a client ignores unknown types and keys from the TV.

**Phone → TV**

`start` [`assist_start`], the first message, within 5 s of the upgrade:

```jsonc
{"type":"start","command_id":"…","source":"phone_microphone","mode":"tap"|"hold",
 "audio":{"encoding":"pcm_s16le","sample_rate":16000,"channels":1},
 "destination":"tv"|"silent","new_conversation":false}
{"type":"start","command_id":"…","source":"text","text":"turn off the hallway light",
 "destination":"tv"|"silent","new_conversation":false}
```

| Key | Rule |
|---|---|
| `command_id` | 16 to 64 of `[A-Za-z0-9_-]`, made once for each press or sent text. Used again within 10 minutes, it is `conflict`/`duplicate` and nothing runs; the receiver keeps every one for that long. |
| `source` | Needs its permission. |
| `mode` | Audio only, required. `tap`: Home Assistant hears when the speech ends. `hold`: the phone says so with `audio_end`. |
| `audio` | Audio only, required. These values are the only ones. |
| `text` | Text only, required. 1 to 500 Unicode code points after trimming, one line, no control characters. |
| `destination` | Optional, `tv`. `tv`: the TV shows and speaks the answer, and ducks what plays as for its own remote. `silent`: the TV shows and says nothing; the answer is text on the phone. What the request does happens either way. |
| `new_conversation` | Optional, false. True forgets this device's open conversation first. |

Binary frames: only after `ready`, only for `phone_microphone`, only while the state is `listening`. Raw PCM,
signed 16-bit little-endian, 16 kHz, mono; an even number of bytes from 320 to 3200 (10 to 100 ms); 640
(20 ms) is best. The phone fills a last piece shorter than 320 bytes with zero bytes up to 320, or drops it: a
shorter frame ends the turn. A frame that comes after the state left `listening` was on its way and is dropped.

`{"type":"audio_end"}` [`assist_audio_end`]: no more audio, in either mode. Once. One that crosses the end
of `listening` on its way is ignored.

`{"type":"cancel"}` [`assist_cancel`]: stop the turn. At any time after `start`, any number of times. It also
stops the TV speaking the answer. It cannot undo what Home Assistant has already done.

**TV → phone**

- `ready` [`assist_ready`] `{"state":"listening"|"processing","continues":bool,"limits":{"listen_seconds",
  "hold_seconds"},"live_transcription":bool}`: the turn was accepted. `processing` for text. `continues`: it
  goes on with this device's conversation.
- `state` [`assist_state`] `{"state":"listening"|"processing"|"executing"|"responding"}`, on a change.
  **Leaving `listening` means: stop the recorder.**
- `transcript` [`assist_transcript`] `{"text","final"}`: all that was heard so far; `final: false` only with
  `live_transcription`. Not for a typed request.
- `response` [`assist_response`] `{"text","final"}`: all of the answer so far. May not come at all.
- Then exactly one of these, and the socket closes:
  - `result` [`assist_result`] `{"transcript","response","action","follow_up","reply_seconds","spoken"}`.
    `action`: Home Assistant did something, not only answered. `follow_up`: it asked back; offer "Tap to
    answer" for `reply_seconds`. The TV never opens the phone's microphone. `spoken` `tv`|`none`. It comes when
    the answer is known: the TV may still be speaking.
  - `cancelled` [`assist_cancelled`] `{"reason"}`: `client`, `tv` (somebody at the TV cancelled or took over),
    `locked`, `revoked` (this device was removed, signed out or got a new token; close 4401), `permission`
    (`assist_use` or the permission of the source was taken away; close 4403), `shutdown` (close 1001). Act on the
    reason: some platforms cannot read close codes from 4000 up.
  - `error` [`assist_error`] `{"code","reason","message","action_may_have_run"}`. `message` is for a person and
    never holds what was said. `action_may_have_run`: the request had reached the agent, so say that it may
    have been carried out.

Texts are at most 4000 characters.

| `code` | `reason` | When |
|---|---|---|
| `invalid_request` | `malformed`, `unexpected` | Bad JSON, an unknown key or type, a bad frame size; a message that does not belong here. |
| `forbidden` | `permission` | The permission of this `source` is missing. |
| `conflict` | `busy` | Another turn runs on this TV, or this device has another session. |
| `conflict` | `duplicate` | This device used this `command_id` in the last 10 minutes. |
| `unavailable` | `not_installed`, `outdated`, `not_configured`, `disconnected`, `locked` | As in the status. |
| `unavailable` | `assist_gone` | The assistant stopped during the turn. |
| `unavailable` | `stalled` | No audio for 3 s while listening, or the TV could not take it on. |
| `unsupported` | `source`, `destination`, `encoding` | Not offered by this TV. |
| `too_large` | `too_long`, `overflow` | More audio than a turn may have; audio faster than allowed, or Home Assistant taking more than about three seconds to start while the speech waits on the TV. |
| `expired` | `no_speech`, `timeout` | Nothing was heard; no answer in time. |
| `internal` | `speech`, `intent`, `internal` | Recognition failed, the agent failed, anything else. |

Close codes: 1000 after a terminal message; 1001 the receiver stops; 1008 after `invalid_request`; 4401 the
device was removed, signed out or got a new token; 4403 `assist_use` or the permission of the source was taken
away; 4408 no `start` in 5 s (without a terminal message); 4409 after `overflow` and `too_long`, or when the
phone does not read what it is sent; 1009 after a message of more than 8192 bytes.

### 17.4 Limits

One turn for each TV, whoever started it, and one session socket for each device. 12 sockets a minute for each
device. Audio comes at the speed of speech: 32 000 bytes/s, with 96 000 bytes of slack, so the first 2 s may be
sent at once. A turn takes at most `hold_seconds` + 2 s of audio with `hold`, `listen_seconds` + 60 s with
`tap`, and never more than 90 s. On its way to the assistant at most 160 000 bytes (5 s) wait: a full start buffer
and three seconds of live audio. Three seconds without a frame while listening end the turn. A session ends 200 s
after `start`. A text message has at most 8192 bytes. The receiver pings every 10 s.

### 17.5 When the socket breaks

- While listening, before `audio_end`: the turn is cancelled. A broken socket is never the end of the speech, so
  half a sentence is never carried out.
- After `audio_end` or the end of listening, and for text after `ready`: the turn runs to its end on the TV, as
  its destination says. Nothing is kept for the phone. Say that the request may have been carried out.
- **Never send a `start` again by yourself.** A person's second try is a new `command_id`.
- The receiver remembers nothing over a restart: no turn, conversation or `command_id`.

### 17.6 The button

- Button down: record into a buffer (2 s at most) and open the socket, both at once.
- Up within 400 ms: a tap. Send `start` with `mode` `tap`; a second tap sends `audio_end`.
- Still down at 400 ms: a hold. Send `start` with `mode` `hold`; letting go sends `audio_end`.
- After `ready` send the buffer first, then live frames, so the first word is not lost. Letting go, or the
  second tap, before `ready` keeps the buffer: after `ready` send it, then `audio_end`.
- If `ready` has not come when the buffer is full, do not drop the oldest audio: stop recording, close the
  socket and say that the TV did not answer.
- Record only between button down and the end of `listening`, only with the app in front, and show it.

### 17.7 Conversations

The receiver keeps one conversation for each device in memory, for the time the assistant gives (300 s), and
uses it for that device's next turn unless `new_conversation` is set. Its id is never sent to a phone and never
used for another device or for the TV's own remote and wake word. It is forgotten when the device is removed,
when `assist_use` is taken away and when the assistant restarts.

### 17.8 Privacy

Audio, transcripts, typed requests and answers are held in memory while the turn runs. They are not
written to disk, not put into the history and not logged; the log has one line for each turn with the device id,
source, mode, destination, duration, bytes and outcome. They go only to the socket that started the turn: the
events socket, the TV app's socket and Home Assistant's view of Couchloom Cast never carry them.

### 17.9 Flows

`fixtures/voice/flows/*.json` [`assist_flow`] are whole sessions as ordered lists of `{"from":"phone"|"tv",
"message"|"binary_bytes"|"close", "note"?}`: `tap`, `hold`, `text`, `follow-up` (two sockets), `cancel`, `busy`,
`revoke`. A client and a receiver are right when each can play its side. How many frames there are and how
`state` and `response` are split is an example; the order of the others is not. `fixtures/voice/invalid/*.json`
are `start` messages to refuse, with the answer in `_error`; `voice/tone-1s.pcm` is one second of a 440 Hz tone.
