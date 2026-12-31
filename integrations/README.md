# couchloom-integrations

Couchloom Cast's links to the rest of the TV: Couchloom Remote (power, input, volume, keys), Home
Assistant (through Bigscreen Bridge), Glance (passive notices) and the bridge's interruptions and
focus. A `couchloom_cast.plugins` entry point (`integrations`); Python 3.12, `dbus-next==0.2.3`,
session bus only. The suite-side changes it relies on are listed in [UPSTREAM.md](UPSTREAM.md).

| Module | Provides |
| --- | --- |
| `remote.py` | `RemoteRoomControl`, the `RoomControl` port, on `org.bigscreen.Remote` |
| `home_assistant.py`, `redact.py`, `settings.py` | `org.bigscreen.Cast` (the bridge's `cast` component), the `StatePublisher` that feeds it, the `home_assistant` `Connection` (T13) |
| `receiver_client.py` | Home Assistant's requests, handed to the receiver over `ui.sock` |
| `glance.py` | `GlanceToasts`, a `StatePublisher`: "Added to queue by Jules" as a passive Glance notification |
| `focus.py` | `SurfaceCoordinator`: guard the player and give focus back around T05, T08, T12, T17 and T20 |
| `screensaver.py` | `ScreenSaver`: while a `mirror` surface is open, an idle inhibition through the desktop portal, and `stop` on Couchloom Ambient (`org.bigscreen.Ambient`) when it opens |
| `assist.py` | `Assistant`, the `Assistant` port: Couchloom Assist's state, and turns handed to it over a passed socket |
| `testing/` | `PrivateBus` and fakes of Remote, the bridge's local interfaces, Glance, Ambient, Assist and the desktop portal, for private buses only |

## Room control (Couchloom Remote)

- `state()` reads `TvPower`, `ActiveSource`, `CecConnected` and (when present) `VolumeTarget` at
  once. Without Remote, or with its adapter unplugged, the volume mode is `none`.
- `wake_and_select()` reads first and sends only what is missing: `PowerOn` unless the TV is on,
  `MakeActiveSource` unless this computer is the input. It then watches the properties for up to
  4 s. It makes at most 3 attempts, then answers `timeout`. With the adapter unplugged it answers
  `player_unreachable` and sends nothing.
- Volume is CEC steps only: `volume_up`, `volume_down`, `mute` (a toggle). The mode is `step` and
  no level is ever guessed. `volume_set` and `unmute` are `unsupported`.
- Keys are `up down left right ok back home`, through `org.bigscreen.Remote.Navigation.Press`.
  Without that interface (an older Remote) keys are `unsupported`. `SendCec`, other key codes,
  text, shell and desktop input are never used. `text_entry_active()` is false: nothing reports a
  focused, authorized text field yet, so `/remote/text` stays refused.
- `COUCHLOOM_CAST_VOLUME_TARGET` names the speakers in the UI; otherwise Remote's
  `cec.volume_target` is used.

## Home Assistant

Transport: Couchloom Cast owns `org.bigscreen.Cast` at `/org/bigscreen/Cast` and speaks the
bridge's component contract. The bridge puts its state in `components.cast` and forwards
`cast_send`, `cast_enqueue`, `cast_stop` and `cast_control` (suite `docs/contracts.md` section 14).
The paired bridge connection is reused, so there is no second broker and no Home Assistant token
on the TV.

- Off until the owner shares it (T13 Connections → Home Assistant). The settings are
  `home-assistant.json` in the receiver's config folder (0600): `enabled`, `interrupt`
  (`ask`|`queue_only`|`play_now`), `allow_queue`, `allow_stop`, `allow_control`, `share_titles`.
- What Home Assistant gets (`redact.ha_view`) is the receiver's *publisher* snapshot reduced to
  state, queue length, allowed controls, volume mode, CEC state and the number of pending
  requests. Titles are included only with `share_titles`. It never gets a name, device, id,
  reference, artwork, position, or anything of a private session.
- `StateChanged` is emitted only when that view changes. Playback progress causes no signal and no
  read, so there is no feedback loop. Retries carry the same request id, which maps to the same
  `command_id` (uuid5), so nothing is ever cast twice.
- Requests go over `ui.sock` (`receiver_client.py`). The proposed command is `integration.submit`
  (below). Until the receiver has it, the client uses `resolve` + `commands.submit` with the
  owner's rights and turns `ask` into `queue`, so Home Assistant never interrupts without the
  owner.

## Contract for the receiver (agent 1) and the TV app (agent 2)

### Decision surfaces over another application

`SurfaceCoordinator` is the missing piece behind CONTRACT section 8, "restores the previous app's
focus through the bridge when the surface closes". The plugin gives it to the receiver with
`registry.set_surface_coordinator(coordinator)` when the registry has that method. It is also
reachable as `registry.couchloom_integrations.surfaces`.

What the receiver should do:

1. **Before** it emits a `surface` event that *opens* a surface (`_open_surface`), call
   `ticket = await coordinator.opening(kind)` (kinds: `incoming_cast`, `pairing_request`,
   `match`, `recovery`, `mirror`). Emit the event only after it returns; it answers within
   about 1.5 s, also without a bridge. The bridge's guard must exist before the TV app takes the
   keyboard: Stremio TV pauses itself on losing focus, and only a guard taken first lets the
   bridge resume it.
2. Keep one ticket per open surface, keyed by `(kind, id)`. The first ticket of a stack
   remembers the application that was in front (`ticket.previous_app`).
3. When a surface closes (`_close_surface`), emit the event first, then
   `await coordinator.closed(ticket, restore_focus=...)`:
   - `restore_focus=False` when the answer starts something on the TV: `request.decide` with
     `play_now`, a `match.choose`, or a `recovery.choose` that opens a player. The new
     application keeps the focus; the guard still ends.
   - `restore_focus=True` for every other answer (queue, decline, expiry, cancel, pairing
     allowed or declined), but only when it is the **last** open surface. Close the earlier
     tickets of a stack with `restore_focus=False`.
   `closed` gives focus back with the bridge's `Control.Execute {"command":"focus","app":…}`
   (only the bridge's fixed list: couchside, stremio, flimmer, vacuumtube), then calls
   `Interruptions.End`. It is safe to call twice.
4. At shutdown, `await coordinator.close_all()` (ends guards without moving focus). The bridge
   also ends `cast` guards by itself when `org.bigscreen.Cast` leaves the bus.

Without the bridge, or with a bridge that does not know the `cast` owner, `opening` returns a
ticket without a guard and `closed` still restores the focus. Nothing fails.

The TV app (agent 2) does nothing for this. It shows the surface on the `surface` event and hides
it on the closing event. It must not call `focus` itself.

### The sound output

`SoundOutput` (`sound.py`) is CONTRACT section 15's side of the bridge; the plugin gives it to the receiver with
`registry.set_sound_output(output)` when the registry has that method. `take(resume=…)` returns once what played
let go of the output, or the bridge gave up waiting (3 s); `release(hold, resume=…)` ends the interruption.
`playing()` names the apps that play, for the question on the TV. Bridges from before `resume` (v0.14.0) or before
options (v0.13.1) get the older forms and an explicit `pause`. `testing.FakeBridge` plays all three:
`begin_options`, and `film(…)` for what holds the output.

### The TV's assistant

`Assistant` (`assist.py`) is the bus side of CONTRACT section 17; the plugin gives it to the receiver with
`registry.set_assistant(assistant)` when the registry has that method. `state()` is what `get_state` of
`org.bigscreen.Assist` said last (`remote_input`); it is read again when the name's owner or Assist's state changes.
`open(request)` makes a socket pair, passes one end with `org.bigscreen.Assist.Input.Open`, from the connection that
owns `org.bigscreen.Cast`, and gives back an `AssistTurn` or an `AssistRefused` with the reason for the phone.

On the socket a frame is a type byte (1 audio, 2 JSON), two bytes of length (big endian) and the payload. At most
160 000 bytes (5 s of audio) wait for Assist; a turn for which no more fits for a second fails. A cancel overtakes audio that
still waits. The passed end is closed only once dbus-next has written the message, and descriptors
that others send to this connection are closed. Nothing of a turn is logged.

`testing.FakeAssist` is the other side for tests, with a `Script` for each turn. It and `assist.py` are checked
against `tests/fixtures/assist-input`, an unchanged copy of `tests/fixtures/input` in plasma-assist at commit
b78922e7eab577a41944e79333fb786a04b52323, with `SHA256SUMS`: when it changes there,
copy the folder again, renew the sums (`shasum -a 256`) and name the new commit here.

### Passive notices

`GlanceToasts` is a `StatePublisher`. It compares queue snapshots and shows "Added to queue by
<first name>" (several items: "N items added to the queue") as a Glance notification:
`presentation` `passive`, top right, 6 s, key `couchloom-cast.queue`. It shows nothing for the
first snapshot, private items, or items still waiting for a decision. If Glance refuses
(`locked`) or is absent, the notice is dropped. Interactive decisions are never Glance overlays:
they are the TV app's surfaces above.

### Requested from the receiver: `integration.submit` on ui.sock

```json
{"id": "...", "command": "integration.submit", "source": "home_assistant", "command_id": "<uuid>",
 "input": {"kind": "url", "url": "https://..."}, "action": "play_now" | "ask" | "queue",
 "start_time": 734 | null}
```

The receiver resolves the URL, applies its own rules with Home Assistant as the sender
(`{"id": "home_assistant", "name": "Home Assistant", "role": "integration"}`; `ask` becomes a T05
request), deduplicates on `command_id`, and answers `{"command_id", "status"}`. Until it does,
the fallback above applies.

## Tests

```sh
pip install -e ../protocol -e ".[test]"
python -m pytest tests          # unit + component; component tests need dbus-daemon (Linux, or Homebrew dbus)
ruff check . && ruff format --check .
```

Every bus in a test is a `PrivateBus`: its own `dbus-daemon` without service files. The fakes
refuse any other address (`RealBusRefused`). No test reads the session bus, the display or the
home folder.
