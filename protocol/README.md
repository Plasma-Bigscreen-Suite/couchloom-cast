# couchloom-protocol

The shared contract of Couchloom Cast: the document every component follows, the Python port
interfaces, strict validators with JSON Schema export, and sample fixtures. Version 1; changes
are additive and logged.

| File | What |
| --- | --- |
| [`CONTRACT.md`](CONTRACT.md) | The wire contract: processes, listeners, roles, pairing, media, snapshot and events, queue, local UI socket, fresh install, and the 2026-12-21 additions (section 10). |
| [`CHANGES.md`](CHANGES.md) | Every addition to the contract and the ports, newest first, with who and why. Read it before relying on anything not in the base contract. |
| `src/couchloom_protocol/ports.py` | The interfaces the receiver calls and plugins implement (`PlayerAdapter`, `Resolver`, `SafeFetcher`, `PhotoSource`, `TransferStore`, `RoomControl`, `MirrorReceiver`, `Connection`, `StatePublisher`, `Assistant`, `Registry`) and their optional extras (`TransferLifetimes`, `MirrorStateSource`, `SlideshowPlayer`). |
| `src/couchloom_protocol/constants.py` | Protocol number, media types, statuses, problem and error codes with HTTP statuses, permissions, the pairing code alphabet and helpers. |
| `src/couchloom_protocol/media.py` | Media `ref` validation per type (`validate_ref`, unknown keys refused), `media_key`, signed-URL detection, wire conversion. |
| `src/couchloom_protocol/schemas.py` | Validators for every request, response, snapshot and event (`schemas.validate(name, value)`); `couchloom-protocol-schemas <dir>` writes them as JSON Schema (draft 2020-12) for the Kotlin and web clients. |
| `src/couchloom_protocol/fixtures.py` | `fixture_names()`, `load_fixture(name)`, `fixture_dir()`, `artwork_dir()`; `COUCHLOOM_CAST_FIXTURES` and `COUCHLOOM_CAST_ARTWORK` override the folders. |
| `fixtures/*.json` | Snapshots in owner, device and guest views: `fresh`, `household`, `household-owner`, `guest-request` (+ `guest-request-guest-view`), `pairing-offer`, `pairing-pending`, `photos`, `mirror`, `music`, `recovery`, `match`. Each validates as a `snapshot`. |
| `fixtures/responses/*.json` | One example per response shape that is not a snapshot: `resolve`, `immich-albums`, `immich-album`, `players`, `history`, `stale-revision`, `mirror-signal-out`, `event-text-input`, and `snapshot-device` (a phone's view). Each holds `{"_comment", "_schema", "value"}`. |
| `fixtures/voice/` | The assistant from a phone (CONTRACT section 17): one file per message, `invalid/` (`start` messages to refuse, the answer in `_error`), `flows/` (whole sessions as ordered lists, for the fakes of both sides) and `tone-1s.pcm`. |

Fixtures are sample data. Their tokens and codes (`fixture-token-…`, `fixture-offer-not-a-secret`)
work only in a receiver started with `COUCHLOOM_CAST_TEST=1 … --fixture <name>`. Values
`fixture:<file>` in `artwork`/`thumb` name a picture in `design/Artwork`.

## Use

```sh
uv pip install -e protocol
python -c "from couchloom_protocol import schemas, fixtures; schemas.validate('snapshot', fixtures.load_fixture('household'))"
couchloom-protocol-schemas build/schemas
```

## Tests

Run from `receiver/` (its venv has the test tools):

```sh
.venv/bin/python -m pytest ../protocol/tests
```
