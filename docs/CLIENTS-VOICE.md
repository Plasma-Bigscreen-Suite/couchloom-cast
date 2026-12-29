# Voice clients: the phone as the TV's microphone

For anyone writing a client that talks to the TV's assistant: an iPhone or iPad app, a web page, or
another phone app. It restates the voice part of the contract
([`protocol/CONTRACT.md`](../protocol/CONTRACT.md) section 17) from the client's side, and adds notes
for iOS and for browsers.

**Status.** There is no iOS client and no web voice client. Nothing in this document was run on iOS
hardware, in an iOS simulator, in a browser, or against a television or the receiver. This page was
checked against contract section 17 and `protocol/fixtures/voice/` as committed at `bfd9a29` on the
`feat/voice` branch: where they differ, the contract wins and this page needs a fix.

Sections 1 to 8 are the protocol and the rules every client follows. Sections 9 to 11 are platform
notes: advice, not contract. Section 13 lists what nobody has verified yet.

Words: **TV** is the Couchloom Cast receiver on the television. **Client** is any paired device. A
**turn** is one request to the assistant, from its start to the end of its answer.

## 1. What you build on

Voice uses the transport a paired client already has (contract sections 2, 3, 4 and 10):

- TLS to the TV's native listener, port 8771 by default. The certificate is self-signed (P-256). Its
  name is `couchloom-cast.local`, whatever address you connect to.
- The identity is the **pin**: SHA-256 of the certificate's SubjectPublicKeyInfo in DER, as unpadded
  base64url, 43 characters. Learned at pairing (`platform: "ios"` is already accepted by
  `POST /api/v1/pair/start`). A renewed certificate keeps the pin; a rotated key changes it, and the
  client must pair again. Never accept a different key silently.
- `Authorization: Bearer <device token>`. The token is returned once at pairing. It never goes in a
  URL.
- After pairing the client uses the stored host and port. No multicast is needed, so a TV on another
  VLAN works if TCP 8771 is routed to it ([NETWORK.md](NETWORK.md)).

The TV gives the TLS handshake and then the first whole request 10 s each, so connect when there is
something to send; do not keep idle connections open ahead of a press.

Audio and text go only to the TV. The client never talks to Home Assistant and holds no credential
for it.

## 2. May this client offer voice

Check in this order.

1. `GET /api/v1/info` (no authentication) has `capabilities.assist`, and `capabilities.assist.protocol`
   is `1`. If not, **show no voice control and send no voice route or key**: an older receiver answers
   unknown routes with 404 and refuses unknown request keys.
2. `GET /api/v1/assist` (bearer token):

```json
{
  "protocol": 1,
  "available": true,
  "reason": null,
  "busy": false,
  "allowed": {"use": true, "audio": true, "text": false},
  "sources": ["phone_microphone", "text"],
  "destinations": ["tv", "silent"],
  "audio": {"encoding": "pcm_s16le", "sample_rate": 16000, "channels": 1, "frame_ms": 20},
  "live_transcription": false,
  "limits": {"listen_seconds": 15, "hold_seconds": 30, "text_chars": 500,
             "burst_ms": 2000, "starts_per_minute": 12},
  "conversation": {"open": false, "expires_in": 0}
}
```

| Field | Use |
| --- | --- |
| `available`, `reason` | `reason` when unavailable: `not_installed` (no assistant on the TV), `outdated` (assistant too old), `not_configured`, `disconnected` (from Home Assistant), `locked` (TV screen). |
| `busy` | A turn is running on the TV, from any source. It is not broadcast; read it when you need it. |
| `allowed` | What **this device** may do. |
| `sources`, `destinations` | What the TV offers now; empty while unavailable. Offer only these. |
| `limits` | Use these numbers, not constants of your own. |
| `conversation` | This device's own open conversation. There is no id. |
| `live_transcription` | `true` only if partial transcripts will come. |

A turn can still end in `unavailable`/`disconnected` just after status said it was available, while
the assistant on the TV is starting. Show it like any other unavailability; a later press works.

Permissions are `assist_use` (needed for anything), `assist_remote_audio` (microphone) and
`assist_text` (typed requests). All are off until the owner of the TV turns them on **on the TV**
(Couchloom Cast, Phones, this phone). There is no request for them from the client: say where the owner
turns them on. Guests never have them. They appear in `you.permissions` in the snapshot and in the
`permissions` event on `/api/v1/events`; a client with `assist_use` also gets `"assist":
{"available", "reason"}` in the snapshot and an `assist` event with the same body when it changes.

## 3. The session socket

`GET /api/v1/assist/session`, WebSocket upgrade, with the same authentication as `/api/v1/events`.
One turn per socket; the TV closes it after the terminal message. A follow-up is a new socket.

Refused before the upgrade, as an ordinary HTTP status: `401 unauthorized`; `403 forbidden` (guest,
or no `assist_use`); `429 rate_limited` with `Retry-After` (more than 12 sockets in a minute from this
device, so abandoned presses count too).

Text frames are JSON objects with `type`; binary frames are audio. The TV refuses unknown types and
keys from a client (`error` `invalid_request`, close 1008). **A client ignores unknown types and keys
from the TV.** The TV pings every 10 s; a client must answer pings. Messages from the client may be at
most 8192 bytes: a longer one closes the socket with 1009 and no terminal message. Messages from the
TV can be larger than that (two texts of up to 4000 characters):
set the client's receive limit to at least 64 KiB.

### 3.1 Client to TV

`start` is the first message, within 5 s of the upgrade (else close 4408).

```json
{"type": "start", "command_id": "3f0c9a1e5b7d4c2a8e6f1d0b9a8c7e6f", "source": "phone_microphone",
 "mode": "tap", "destination": "tv", "new_conversation": false,
 "audio": {"encoding": "pcm_s16le", "sample_rate": 16000, "channels": 1}}
```

```json
{"type": "start", "command_id": "7a2b4c6d8e0f4a1b9c3d5e7f9a1b3c5d", "source": "text",
 "text": "turn off the hallway light", "destination": "silent", "new_conversation": false}
```

| Key | Rule |
| --- | --- |
| `command_id` | Required. 16 to 64 of `[A-Za-z0-9_-]`. New for every press and every sent text; never reused (the TV refuses a repeat for 10 minutes). |
| `source` | Required. `phone_microphone` or `text`. |
| `mode` | Audio only, required there. `tap`: Home Assistant decides when speech ends. `hold`: the client decides, with `audio_end`. |
| `audio` | Audio only, required there. Exactly the three values above. |
| `text` | Text only, required there. 1 to 500 Unicode code points after trimming, one line, no control characters. |
| `destination` | Optional, default `tv`. `tv`: the TV shows and may speak the answer. `silent`: the TV's assistant shows and says nothing; the action still happens. |
| `new_conversation` | Optional, default `false`. `true` drops this device's open conversation first. |

A text request and audio keys never mix: `mode` or `audio` with `text` is refused.

**Audio frames** (binary): raw PCM, signed 16-bit little-endian, 16 kHz, mono, no header. Each frame
has an even number of bytes from 320 to 3200 (10 to 100 ms); 640 bytes (20 ms) is recommended. Send
only after `ready` and only while the state is `listening`. Frames that arrive after the TV left
`listening` are dropped without an error. A last piece shorter than 320 bytes is padded with zero
bytes to 320 (or dropped): a shorter frame ends the turn with an error.

`{"type": "audio_end"}`: no more audio, in either mode. Once. One that crosses the end of `listening`
on its way is ignored.

`{"type": "cancel"}`: stop the turn. Valid at any time after `start`, more than once too. It also stops
the TV speaking the answer. It cannot undo what has already been done.

### 3.2 TV to client

`ready` answers an accepted `start`:

```json
{"type": "ready", "state": "listening", "continues": false,
 "limits": {"listen_seconds": 15, "hold_seconds": 30}, "live_transcription": false}
```

`state` is `listening` for audio, `processing` for text. `continues`: this turn continues this
device's conversation.

| Message | Meaning |
| --- | --- |
| `{"type": "state", "state": …}` | `listening`, `processing`, `executing`, `responding`. Sent on change. **Leaving `listening` means: stop the recorder now** and discard unsent audio. |
| `{"type": "transcript", "text", "final"}` | What was heard; the whole text so far, at most 4000 characters. `final: false` only with `live_transcription`. Not sent for typed requests. |
| `{"type": "response", "text", "final"}` | The answer so far (whole text, not a delta), at most 4000 characters. May never be sent. |

Exactly one **terminal message** ends a turn, then the TV closes with 1000 unless a code below says
otherwise.

```json
{"type": "result", "transcript": "turn off the hallway light", "response": "Turned off the light",
 "action": true, "follow_up": false, "reply_seconds": 0, "spoken": "tv"}
```

For a typed request `transcript` is the text that was sent. `action`: something was done, not only
answered. `follow_up`: the assistant asked a question back;
for `reply_seconds` offer "tap to answer". **Never open the microphone by itself.** `spoken`: `tv` or
`none`. The result comes when the answer text is known; the TV may still be speaking it.

```json
{"type": "cancelled", "reason": "client"}
```

`reason`: `client`, `tv` (someone at the TV cancelled or took over), `locked`, `revoked` (this device
was removed, signed out or got a new token; close 4401), `permission` (`assist_use` or the source's
permission was withdrawn; close 4403), `shutdown` (close 1001). **Act on the `reason`**: some platforms
cannot read close codes from 4000 up. On `revoked` treat the device as unpaired; on `permission` keep
the pairing and read status again.

```json
{"type": "error", "code": "conflict", "reason": "busy", "message": "The assistant is in use",
 "action_may_have_run": false}
```

`message` is plain text that can be shown. Decide by `code` and `reason`, and treat an unknown pair as
a plain failure. When `action_may_have_run` is `true`, say so.

| `code` | `reason` | Meaning, and what the client says or does |
| --- | --- | --- |
| `invalid_request` | `malformed`, `unexpected` | A client bug. Close 1008. |
| `forbidden` | `permission` | The permission for this source is missing. Point to the TV. |
| `conflict` | `busy` | Another turn is running, or this device has another session. This includes the TV still speaking the last answer, so an early "tap to answer" can get it. Offer to try again. |
| `conflict` | `duplicate` | This `command_id` was used in the last 10 minutes. Nothing runs. |
| `unavailable` | `not_installed`, `outdated`, `not_configured`, `disconnected`, `locked` | As in status. |
| `unavailable` | `assist_gone` | The assistant stopped during the turn. |
| `unavailable` | `stalled` | No audio for 3 s while listening, or the TV could not take it on. |
| `unsupported` | `source`, `destination`, `encoding` | The TV does not offer it. |
| `too_large` | `too_long`, `overflow` | `too_long`: more audio than a turn may have. `overflow`: audio faster than allowed, **or** Home Assistant took more than about three seconds to start taking the speech. Show `message`, or words that fit both, such as "The TV could not take the audio. Try again". Close 4409. |
| `expired` | `no_speech` | Nothing was heard. |
| `expired` | `timeout` | Home Assistant did not answer in time. |
| `internal` | `speech`, `intent`, `internal` | Recognition, the agent or something else failed. |

### 3.3 Close codes

| Code | Meaning |
| --- | --- |
| 1000 | After a terminal message. |
| 1001 | The TV is shutting down or restarting. |
| 1008 | The client broke the protocol. |
| 4401 | Device revoked, signed out or token rotated. Treat as unpaired. |
| 4403 | The permission was withdrawn during the turn. Read status again. |
| 1009 | The client sent a message over 8192 bytes. No terminal message. |
| 4408 | No `start` within 5 s. No terminal message. |
| 4409 | After `overflow` or `too_long`, or the client does not read what it is sent. |

Some platform WebSocket APIs cannot report codes from 4000 up (see section 9.5). Decide from the
terminal message; use the close code only when no message came.

## 4. States

```
            start ok                audio_end | speech end            answer known
 CONNECTED ---------> LISTENING -------------------------> PROCESSING ------------> ENDED (result)
     |                    |                                    |  (executing and responding
     | start ok (text) ---+----------------------------------> |   arrive as `state` only)
                          |  cancel, socket lost, stalled,     |
                          v  tv, locked, revoked               v
                        ENDED (cancelled | error)            ENDED (cancelled | error)
```

**When the socket is lost** (no close frame, or a close without a terminal message):

- While `LISTENING` and before `audio_end`: the TV cancels the turn. A broken socket is never treated
  as the end of speech.
- After `audio_end`, or for text after `ready`: the turn still runs on the TV. Nothing is kept for the
  client, no follow-up is offered. Tell the person that **the request may already have been carried
  out**.
- **Never send a `start` again by yourself.** A person's retry is a new press and a new `command_id`.

A socket that fails between `start` and `ready` leaves it unknown whether the turn began. Treat typed
text there like the second case.

## 5. The microphone button

```
down ----------------> start recording into a start buffer (at most 2 s); open the socket
up before 400 ms ----> a tap:  send start{mode: "tap"};  on ready send the buffer, then live frames
                       a second tap sends audio_end
still down at 400 ms > a hold: send start{mode: "hold"}; on ready send the buffer, then live frames
                       release sends audio_end
```

- The buffer is why the first word is not lost: speech from button down is sent, whatever the mode
  turns out to be. The TV accepts the first 2 s all at once (it takes up to 3 s of audio in a burst,
  then 32 000 bytes per second). Send live audio at the speed it is recorded.
- Release, or the second tap, before `ready`: stop recording, keep the buffer, and after `ready` send
  the buffer and then `audio_end`.
- Cancel before `start` was sent: close the socket and discard the audio. Nothing ran.
- If `ready` has not come when the buffer is full, do not drop the oldest audio: that sends a request
  with its first words missing. Stop recording, close the socket and say the TV did not answer.
- A buffer that stopped filling because the button was released, and typed text, need their own limit
  on the wait for `ready` (the Android app uses 10 s). For text, say the request may have been carried
  out: it left with `start`.
- In tap mode the recorder stops when the state leaves `listening`.
- `hold_seconds` bounds a hold and `listen_seconds` the TV's wait for speech. At `hold_seconds` in
  hold mode, send `audio_end` and stop.

Typed requests need no recorder: open the socket, send `start` with `text`, wait.

## 6. Limits

| What | Value |
| --- | --- |
| Turns per TV | 1, whoever started it |
| Session sockets per device | 1; a second gets `conflict`/`busy` |
| Session sockets opened per device | 12 a minute, then `429` |
| Upgrade to `start` | 5 s |
| Text | 500 Unicode code points after trimming |
| Audio frame | 320 to 3200 bytes, even |
| Audio rate | burst 96 000 bytes, then 32 000 bytes/s |
| Audio per turn | hold mode `hold_seconds` + 2 s; tap mode `listen_seconds` + 60 s; never more than 90 s |
| No frame while listening | 3 s ends the turn |
| Whole session | 200 s from `start` |

Conversations are kept by the TV, one per device, for a few minutes (the assistant's setting, 300 s by
default). The next turn from the same device continues it unless it says `new_conversation`. No
conversation id ever reaches a client. The TV also forgets the conversation when the assistant
restarts, the device is removed or `assist_use` is withdrawn.

## 7. What a client must and must not do

Must:

- Have its own opt-in ("Use this phone's microphone for the assistant"), off by default, and ask for
  the system microphone permission only after it. A permission granted for another feature is not
  consent for voice.
- Record only between button down and the end of listening, only in the foreground, and show that it
  is recording for all of that time.
- Stop the recorder and cancel a turn that is still listening when the app is left, the device is
  locked, a call or another interruption takes the microphone, or the permission is lost.
- Stop as soon as the state leaves `listening`, and on every error, close or cancel.
- Show a cancel control in every state. After a cancel once listening has ended, say that the request
  may already have been carried out.
- Pin the TV's key on every connection, and keep the token in the platform's secure storage.

Must not:

- Listen in the background, listen for a wake word, or open the microphone without a press.
- Write audio, transcripts, typed text or answers to disk, logs, analytics or crash reports. Never
  log the token.
- Send a turn again by itself, or queue one to send later.
- Use any voice route or key on a TV without `capabilities.assist`.
- Send audio anywhere but the paired TV.

What the assistant can do is decided by Home Assistant and its setup, not by the client. Do not
promise particular commands.

## 8. Response destinations

Version 1 has `tv` and `silent`. The client always gets the transcript and the answer as text. There
is no spoken answer on the client. `destinations` is a list so that later values can be added: ignore
values you do not know. Remember the person's choice per TV; default `tv`.

## 9. iOS and iPadOS notes

Advice for the future app. Apple API facts were checked against Apple's documentation on 2026-12-29
where a link is given; the rest is from general knowledge and marked in section 13. **None of it was
built or run.**

### 9.1 Permission and Info.plist

- `NSMicrophoneUsageDescription`, for example: "Your voice is sent to your paired television, only
  while the microphone button is in use, so its assistant can act on what you say."
- Ask with [`AVAudioApplication.requestRecordPermission`](https://developer.apple.com/documentation/avfaudio/avaudioapplication/requestrecordpermission(completionhandler:))
  (iOS 17; `AVAudioSession.requestRecordPermission` before that), when the person turns the opt-in on,
  not on the first press: the prompt would interrupt the press. Without the permission iOS records
  silence, so check it before every turn.
- `NSLocalNetworkUsageDescription`: an outgoing TCP connection to the local network needs the person's
  consent ([TN3179](https://developer.apple.com/documentation/technotes/tn3179-understanding-local-network-privacy)).
  Pairing meets this first. A TV behind a router may not count as local network; test both.
- **No `audio` entry in `UIBackgroundModes`.** That absence is deliberate.
- No speech recognition permission: recognition is not done on the phone.

### 9.2 Audio session

- Category `.record`, mode `.measurement`. Measurement mode keeps system signal processing to a
  minimum ([docs](https://developer.apple.com/documentation/avfaudio/avaudiosession/mode-swift.struct/measurement)).
  Compare recognition against mode `.default` on a real phone before settling.
- `.record` silences nearly all other output on the phone while active
  ([docs](https://developer.apple.com/documentation/avfaudio/avaudiosession/category-swift.struct/record)).
  That is acceptable for a turn of a few seconds; deactivate with `.notifyOthersOnDeactivation` so
  other audio can resume. `.playAndRecord` is not needed: version 1 plays nothing on the phone.
- No Bluetooth headset microphone in the first version, as in the Android app: do not set
  [`.allowBluetoothHFP`](https://developer.apple.com/documentation/avfaudio/avaudiosession/categoryoptions-swift.struct/allowbluetoothhfp)
  (older SDKs: `.allowBluetooth`), and offer no setting for it. A Bluetooth link takes a while to set up
  and can cost the first words. The built-in, wired or USB microphone is used. Do not use
  `.defaultToSpeaker`: it is for `.playAndRecord` only.
- `setAllowHapticsAndSystemSoundsDuringRecording(true)`, or haptics may be muted while recording.

### 9.3 Capture

`AVAudioEngine` with a tap on the input node is enough; `AudioQueue` can record 16 kHz Int16 directly
and is the alternative if conversion or start time disappoints.

- Activate the session, then read `inputNode.outputFormat(forBus: 0)`. It is the hardware's format,
  usually Float32 at 48 or 44.1 kHz, and it changes with the route. Install the tap with that format.
  (`installTap` is deprecated from the 27 releases in favour of `installAudioTap`.)
- Convert with one `AVAudioConverter` per turn to `AVAudioFormat(commonFormat: .pcmFormatInt16,
  sampleRate: 16000, channels: 1, interleaved: true)`. Keep the converter for the whole turn (its
  resampler has state) and drain it at the end so the last word is not cut.
- The tap's buffer size is only a request. Collect the converted bytes and cut frames of 640 bytes.
  The tap runs off the main thread: copy out, then hand to the sender's queue.
- iPhones are little-endian, so Int16 samples go on the wire as they are.
- On `AVAudioEngineConfigurationChange` the engine stops. End the turn (cancel while listening) rather
  than splicing a new format into it.
- Activating the session and starting the engine takes time at button down. Measure it; the target is
  about 150 ms. Do not keep the engine running between presses to make it faster: the recording
  indicator would be on.

### 9.4 Interruptions, routes, background, lock

While listening, each of these stops the engine, sends `cancel` and closes. After `audio_end` the
recorder is already off: keep the socket if the app can, else section 4 applies.

| Event | How |
| --- | --- |
| Phone or FaceTime call, alarm, Siri | `AVAudioSession.interruptionNotification` `.began`; on the 27 releases and later, the session's life-cycle notifications ([docs](https://developer.apple.com/documentation/avfaudio/handling-audio-interruptions)). Never resume a turn afterwards. |
| Headset removed or connected | `routeChangeNotification`. `oldDeviceUnavailable` while listening cancels. A change during start-up is normal: start capture after it settles. |
| App backgrounded, screen locked | Scene phase leaving the foreground. Cancel while listening. Use a short `beginBackgroundTask` so `cancel` gets out; if it does not, the broken socket cancels anyway. |
| Permission changed in Settings | iOS ends the app's process; nothing to handle beyond checking at start. |

`setPrefersNoInterruptionsFromSystemAlerts(true)` keeps a banner-style incoming call from stopping a
recording until it is answered; treat answering as the interruption.

### 9.5 Connection

`URLSessionWebSocketTask` from a `URLRequest` to `wss://<host>:<port>/api/v1/assist/session` with the
`Authorization` header. Apple lists `Authorization` among
[reserved headers](https://developer.apple.com/documentation/foundation/nsurlrequest) that the system
may overwrite or drop; setting it on the request works in common practice, and the protocol has no
other way, so prove it first.

**Pinning**, in the session delegate's `urlSession(_:didReceive:completionHandler:)`, for the
server-trust challenge:

1. Take the leaf certificate (`SecTrustCopyCertificateChain`, first element) and its public key.
2. `SecKeyCopyExternalRepresentation` gives the 65-byte X9.63 point, not the SPKI. Build the SPKI DER
   by putting the P-256 header in front,
   `30 59 30 13 06 07 2A 86 48 CE 3D 02 01 06 08 2A 86 48 CE 3D 03 01 07 03 42 00`
   (or use CryptoKit: `P256.Signing.PublicKey(x963Representation:).derRepresentation`).
3. SHA-256, base64url without padding, compare with the stored pin.
4. Equal: `.useCredential` with `URLCredential(trust:)`. Else `.cancelAuthenticationChallenge`.

Do not run the system's trust or host name evaluation: a self-signed certificate for another name
fails both. The pin is the identity. Refuse redirects.

**App Transport Security is the main unknown.** Apple states that where ATS applies, a delegate can
only
[tighten trust, not accept a self-signed certificate](https://developer.apple.com/documentation/security/preventing-insecure-network-connections).
Set [`NSAllowsLocalNetworking`](https://developer.apple.com/documentation/bundleresources/information-property-list/nsapptransportsecurity/nsallowslocalnetworking)
(IP addresses, `.local` and unqualified names; since iOS 17 IP addresses are otherwise refused). Whether
pinning a self-signed certificate then works must be shown on a device **before anything else is
built**. A TV stored under a full DNS name is under ATS, so connect by IP address. If `URLSession`
cannot do it, use Network framework (`NWConnection` with `NWProtocolWebSocket` and
`sec_protocol_options_set_verify_block`), to which
[ATS does not apply](https://developer.apple.com/documentation/security/preventing-insecure-network-connections);
it gives no HTTP status for a refused upgrade, and `/info` and `/assist` need the same treatment.

**URLSession specifics.**

- A refused upgrade shows as a failed send or receive; read the status from
  `task.response as? HTTPURLResponse`. The JSON body is not available: call `GET /api/v1/assist` to
  learn why.
- `URLSessionWebSocketTask.CloseCode` has no cases for 4401, 4403, 4408 or 4409. Do not depend on
  them (section 3.3).
- Keep one receive loop running; send frames in order from one queue. If sends pile up beyond about
  2 s of audio, the link is too slow: cancel.
- Set `maximumMessageSize` to at least 64 KiB (the default is larger).
- Invalidate the session when done; it holds its delegate.
- Time out yourself as well: no `ready` (section 5), or nothing for longer than 200 s.

### 9.6 Feedback and text

- A light impact at button down, another when recording ends, a success or error notification at the
  terminal message. Animate from the local audio level, not from the TV.
- VoiceOver cannot hold a button easily: a double tap acts as tap mode. Announce recording and the
  answer.
- Text mode: one field, sent once per submit. Trim, turn newlines into spaces, and count Unicode
  scalars (`text.unicodeScalars.count`), not Swift `Character`s. It needs no microphone permission and
  is the fallback when permission is denied.

## 10. A web client later

**Possible, but only behind the owner's HTTPS address.** Not on the TV's own port.

| Path | Works | Why |
| --- | --- | --- |
| Browser to the native listener (8771) | No | It serves no pages, the certificate is self-signed (a warning nobody is to be asked to bypass), a page cannot pin a key, and a browser `WebSocket` cannot send `Authorization`. |
| `http://<TV address>` | No | Not a [secure context](https://developer.mozilla.org/en-US/docs/Web/API/MediaDevices/getUserMedia): `navigator.mediaDevices` does not exist. |
| The browser listener behind the owner's reverse proxy (`browser.origin`, contract section 13) | Should work | Secure context, same origin, `wss:`, cookie and `Origin` sent by the browser. |

What that third path needs:

- The web app sends `Permissions-Policy: … microphone=() …` today (`web/README.md`), which blocks the
  microphone. It becomes `microphone=(self)`, only when a voice screen ships.
- The proxy forwards WebSocket upgrades (it already must for `/api/v1/events`).
- A browser `WebSocket` cannot set headers, so the session socket can only be checked by cookie,
  `Host` and `Origin`, like the events socket.
- A refused upgrade gives a page no HTTP status, only an error and close code 1006. Read
  `GET /api/v1/assist` before connecting; a `429` cannot be told from a network failure.
- **The proxy ends TLS**, so audio, transcripts and answers pass through it in the clear. Say so in the
  app's privacy text. The native path has no such middle.
- Text mode needs only the socket and can come first.

Capture: `getUserMedia({audio: {channelCount: 1}})` from the button press; an `AudioContext` at its
default rate (asking it or the track for 16 kHz is not reliable across browsers); an `AudioWorklet`
that low-pass filters and resamples to 16 kHz, clamps to Int16 and posts 640-byte frames. Watch
`bufferedAmount` for backpressure. Stop the tracks after each turn so the browser's indicator goes
out. Treat `visibilitychange` to hidden like leaving an app. Character limits count code points
(`[...text].length`). iOS Safari and Home Screen web apps need their own testing.

## 11. Later surfaces

None is part of version 1 and none needs a protocol change. Each uses the same socket.

| Surface | What it would need |
| --- | --- |
| App Intents (Siri, Shortcuts) | A text intent ("tell the TV …") can run without opening the app, with `source: "text"`. A voice intent must bring the app to the foreground to record. The token must be readable where the intent runs, and the local network and pinning work there too. |
| Control Center control, Lock Screen or Home Screen widget | They cannot record. They open the app on the voice screen; the person presses the button there, or the app starts a tap turn visibly and only after an unlock. |
| Apple Watch | watchOS blocks `URLSessionWebSocketTask` and Network framework except in narrow cases such as audio streaming and calls ([TN3135](https://developer.apple.com/documentation/technotes/tn3135-low-level-networking-on-watchos)). A watch app would relay through the iPhone (WatchConnectivity), and that path needs its own design. |
| Android quick settings tile, home screen widget | Open a visible screen of the app, which then records. Not from the tile or widget itself, and not from the lock screen without unlocking. |

## 12. Conformance checklist

The shared fixtures are in `protocol/fixtures/` in the `{"_comment", "_schema", "value"}` shape. Test
against them with a fake TV that replays the flows. A flow is an ordered list of
`{"from": "phone" | "tv", "message" | "binary_bytes" | "close", "note"?}`; here "phone" means your
client. How many frames there are and how `state` and `response` are split is an example; the order of
the other messages is not.

### Flows (`voice/flows/`)

| Fixture | The client passes when |
| --- | --- |
| `tap.json` | It sends `start` `mode: "tap"` on a short press, sends nothing binary before `ready`, sends the buffered audio first and in order, stops recording when the state leaves `listening`, shows transcript and result, and accepts close 1000. |
| `hold.json` | It sends `mode: "hold"` at 400 ms and `audio_end` once, on release, after the last frame. |
| `text.json` | It sends `start` with `text` and no `mode` or `audio`, records nothing, and shows the response and result without expecting a transcript. |
| `follow-up.json` | It offers "tap to answer" for `reply_seconds`, keeps the microphone closed until the tap, then opens a new socket with a new `command_id` and no `new_conversation`. |
| `cancel.json` | It sends `cancel`, stops recording at once without waiting for the answer, and ends on `cancelled` `client`. |
| `busy.json` | On `conflict`/`busy` it stops recording, discards the buffer, says the assistant is in use and does not retry. |
| `revoke.json` | It stops recording, ends on `cancelled` `revoked`, forgets the token and asks to pair again (close 4401). |

### Messages

- [ ] Sends exactly the shape of `voice/start-tap.json`, `start-hold.json`, `start-text.json`,
  `audio-end.json`, `cancel.json`.
- [ ] Never produces anything in `voice/invalid/`: `unknown-key`, `text-and-audio`, `text-with-mode`,
  `text-too-long`, `empty-text`, `control-character`, `short-command-id`, `wrong-sample-rate`.
- [ ] Parses `ready-listening.json`, `ready-processing.json`, `state.json`,
  `transcript-partial.json`, `transcript-final.json`, `response.json`, `result.json`,
  `result-follow-up.json`, `result-silent.json`, `cancelled-client.json`, `cancelled-tv.json`,
  `cancelled-revoked.json`, `cancelled-permission.json`, `error-busy.json`, `error-no-speech.json`, `error-permission.json`,
  `error-unavailable.json`, `error-assist-gone.json`, `error-overflow.json`, `error-duplicate.json`,
  also with an extra unknown key.
- [ ] Parses `responses/info-assist.json`, `assist-status.json`, `assist-status-not-allowed.json`,
  `assist-status-unavailable.json`, `snapshot-device-assist.json`, `event-assist.json`.
- [ ] `voice/tone-1s.pcm` (32 000 bytes) goes out as 50 frames of 640 bytes, byte for byte.

### Behaviour

- [ ] No voice control and no voice request without `capabilities.assist` (section 2).
- [ ] No recorder without the opt-in and the system permission (section 7).
- [ ] No frame after `audio_end`, after the state left `listening`, or after a terminal message.
- [ ] A release before `ready` still delivers buffer and `audio_end`.
- [ ] A full buffer before `ready`: nothing dropped, socket closed, "the TV did not answer".
- [ ] `cancelled` `permission` keeps the token; `cancelled` `revoked` removes it, also when the platform
  reports no close code.
- [ ] Socket lost while listening: recorder off, nothing sent again. Lost after `audio_end`: "may
  already have been carried out", nothing sent again.
- [ ] Background, lock, call, permission loss: recorder off, turn cancelled.
- [ ] A wrong pin is refused, and no token is sent to that server.
- [ ] No audio, transcript, typed text, answer or token in files or logs.

## 13. Not verified

- Everything on hardware: no iOS app exists; nothing ran on an iPhone, iPad, Watch, simulator or
  browser.
- Pinning a self-signed certificate through `URLSession` under ATS, by IP address and by name; the
  same with Network framework.
- Whether `URLSessionWebSocketTask` delivers the `Authorization` header, what `task.response` holds
  after a refused upgrade, and what `closeCode` shows for 4000-range codes.
- Audio: capture start time, recognition
  quality by mode, haptics while recording, route and interruption order, and that `.record` without the
  Bluetooth option keeps a connected headset's microphone out.
- Local network prompt for a TV on another VLAN.
- From general knowledge, not checked against documentation: `.notifyOthersOnDeactivation`,
  `setPreferredInput`, `AVAudioConverter` draining, the engine configuration change behaviour, the
  haptics default, process restart on a permission change, App Intents, Control Center and widget
  limits, Android tile and widget limits, browser resampling and iOS web app behaviour.
- No client has been run against the fixtures or the receiver.
