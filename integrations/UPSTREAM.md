# Changes in the suite repositories

Couchloom Cast needs small, additive changes in four suite repositories. Each one is a git
worktree beside its repository, on branch `feat/couchloom-cast`, created from `origin/main`. The
changes are **uncommitted** for review. Older televisions keep working: nothing existing is
renamed or removed, and every new key, command, entity and interface is optional for the reader.

Order of merging: `plasma-bigscreen-suite` (the contract) first, then `bigscreen-remote` and
`bigscreen-bridge`, then `ha-bigscreen-bridge`. The bridge's integration level tests the bridge
against the integration, and it passes with and without the integration change.

Tests below ran on the build host (Linux, Python 3.12.3; 3.14.6 for Home Assistant) in
`~/src/bigscreen-suite/couchloom-cast-e2e/<repo>/`. Each run had a private HOME, private XDG
folders and no session bus address, under `nice`. Live installs were never touched.

## plasma-bigscreen-suite: the contract

- Worktree: `/Users/shre/Documents/projects/bigscreen-suite/plasma-bigscreen-suite-cast`, base `2361fe1`.
- `docs/contracts.md`:
  - New section 14, "Couchloom Cast": `org.bigscreen.Cast` speaks section 1 as component `cast`. It covers the states, the redacted Home Assistant view, the commands, and why there is no second media player. It also covers the bridge and integration additions, and decisions on the TV (`Guard` with owner `cast`, then focus back, then `End`). Passive notices are Glance notifications.
  - `cast` is added as an interruption owner (section 5).
  - The `cast_*` bridge commands are listed (section 6).
  - Remote: `org.bigscreen.Remote.Navigation` (`Press`, `Keys`) and `VolumeTarget`. CEC volume is steps only (section 8).
- `src/bigscreen_contract/fakes/bridge.py`: the reference fake bridge accepts owner `cast`.
  - Test: `tests/component/test_fake_peers.py::test_couchloom_cast_guards_while_its_name_is_on_the_bus`.
- Tests: `pytest --cov`: 728 passed, 100% combined coverage. `ruff check` and `ruff format --check` are clean.
- Not changed yet: `versions.toml` and the installer's `components.py`. Both need a published Couchloom Cast release with a `get.sh` and its SHA-256. When there is one, add:

  ```toml
  [repositories.couchloom-cast]
  version = "X.Y.Z"
  entry = { asset = "get.sh", sha256 = "<sha256 of that release's get.sh>" }
  env = { COUCHLOOM_CAST_VERSION = "v{version}" }
  ```

  Also add a `Component("couchloom-cast", "cast", "Couchloom Cast", "Couchloom Cast", xdg=True, record="update-state.json", uninstall=("uninstall.sh",), private_config=True, screen="current/share/couchloom-cast/qml")`.

## bigscreen-remote: keys for a phone remote, and where volume goes

- Worktree: `/Users/shre/Documents/projects/bigscreen-suite/bigscreen-remote-cast`, base `880475b`.
- Changes in `adapters/dbus_api.py`, `daemon.py`, `README.md` and two component test files:
  - New interface `org.bigscreen.Remote.Navigation`. `Press(s)` takes only `up`, `down`, `left`, `right`, `ok`, `back` or `home`, and presses and releases that key on the remote's own action keyboard through `Daemon._on_nav_key`, the same path as the TV remote's CEC keys. Any other key fails with `org.bigscreen.Remote.Error.InvalidKey`.
  - New `Keys` property.
  - New `VolumeTarget` property (`cec.volume_target`).
- Why: `RoomControl.key` must go through a verified interface. Before this change the remote had none, and raw CEC (`SendCec`) or input injection over the network is not allowed.
- Tests: `pytest --cov`: 1131 passed, 1 failed, 100% coverage. The failure is `tests/component/test_install.py::test_install_warns_when_the_app_cannot_run`. It fails the same way on unchanged `880475b` on this host, because the host has `qml6` installed. Ruff is clean.

## bigscreen-bridge: Couchloom Cast as the fourth component

- Worktree: `/Users/shre/Documents/projects/bigscreen-suite/bigscreen-bridge-cast`, base `1e91a2a`.
- Changes:
  - `components.py`: `cast` is added to the names, states and `features`.
  - `component_commands.py`: `cast_send`, `cast_enqueue`, `cast_stop` and `cast_control`, with validators.
  - `local.py` and `sessions.py`: `cast` is an interruption owner.
  - `events.py`: availability events only.
  - `docs/protocol.md`: a "Couchloom Cast" section.
  - Tests at the unit, component and integration levels. The integration tests skip the cast cases with an integration that has none.
- Why: Home Assistant reaches the TV through the bridge's paired connection. A component name gets Couchloom Cast into the snapshot and the command path, and lets it own interruptions. There is no second broker and no Home Assistant token on the TV.
- Tests:
  - Unit and component on Python 3.12: 1127 passed.
  - All levels in the Home Assistant lock, against the integration worktree: 1503 passed, 100% combined coverage of `bigscreen-bridge/src`.
  - One failure: `bigscreen-status/tests/test_keys.py`, which needs `docker`. The host has none.
  - Ruff is clean.

## ha-bigscreen-bridge: entities and actions

- Worktree: `/Users/shre/Documents/projects/bigscreen-suite/ha-bigscreen-bridge-cast`, base `343efbc`.
- Changes:
  - `components.py` entities, all on the TV's existing device and only while the bridge reports `components.cast`:
    - sensor Couchloom Cast (state and the redacted view; a private session keeps only `private` and `status`);
    - sensor queue;
    - binary sensor active;
    - button Stop casting (only while stopping is allowed);
    - event entity.
  - `services.py`, `services.yaml`, `strings.json`, `translations/en.json` and `icons.json`: the `cast_send`, `cast_enqueue`, `cast_stop` and `cast_control` actions.
  - Tests in `tests/component/test_couchloom_cast.py` and `tests/unit/test_cast_logic.py`.
  - No media player and no MQTT Discovery.
- Tests:
  - `pytest tests/unit tests/component`: 324 passed.
  - With the bridge's integration level against this worktree (376 passed): 100% combined coverage.
  - Ruff is clean. `strings.json` equals `en.json`.
- The README is not changed. This repository lists a feature only after it has run against a real bridge on a TV. Add it after the owner's check below.

## Installing for a trial on the TV (owner)

1. Bridge: in `bigscreen-bridge-cast`, run its `install.sh`. Turn the bridge's nightly update off until the change is released.
2. Remote: in `bigscreen-remote-cast`, run its `install.sh`.
3. Home Assistant: copy `ha-bigscreen-bridge-cast/custom_components/bigscreen_bridge` into Home Assistant's `custom_components`, then restart Home Assistant.
4. Check on the TV:
   - `busctl --user get-property org.bigscreen.Remote /org/bigscreen/Remote org.bigscreen.Remote.Navigation Keys` lists the seven keys.
   - `Press s ok` selects the focused item.
   - With Couchloom Cast running, Bridge Status lists `cast` among the components.
5. In Home Assistant:
   - Developer Tools: call `bigscreen_bridge.cast_enqueue` with a YouTube link. The queue sensor goes up and no new media player appears.
   - Stop casting is unavailable until "Home Assistant may stop" is on in Couchloom Cast's Connections screen.
