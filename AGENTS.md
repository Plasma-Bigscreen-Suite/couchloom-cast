# Couchloom Cast: notes for contributors

Local casting and control for KDE Plasma Bigscreen. Read `design/BRIEF.md` (the
brief), `protocol/CONTRACT.md` (the shared contract), `protocol/CHANGES.md` and `docs/TEST-PLAN.md` first.

## Rules

- Conventional commit messages. Never mention an AI assistant or its vendor in commits, pull requests, code, comments or docs; no co-author trailers or tool-attribution lines.
- Python 3.12 only (the television runs 3.12.3): no newer syntax or standard library. `dbus-next==0.2.3`, `aiohttp>=3.11,<4`. ruff, line length 110.
- Each directory has one owner (see the brief's table). Do not edit another owner's directory; ask for a contract change in `protocol/CHANGES.md` instead. `protocol/` changes are additive.
- The name on every user-facing surface is **Couchloom Cast**. Upstream names and identifiers stay where compatibility needs them (`org.bigscreen.Remote`, `bigscreen-bridge`, …).
- Sample data (Alpine Light, Living Room TV, 7KQ4-MXD2, cast.home.example, the pictures in `design/Artwork`) is for fixtures and screenshot tests only. Production starts empty and private.
- No secrets, tokens, signed URLs, private thumbnails or temporary paths in logs, fixtures, history or Home Assistant.
- Tests never use the real session bus, display, home directory or services of the machine they run on.
- Seconds on every wire and Python interface; the TV app converts to milliseconds once.
- The updater (`packaging/update`) runs on the host, also for the Flatpak, with the host's python3:
  standard library only. Its only outbound requests go to this repository's GitHub releases, and
  the Flatpak gains no permission for it (`packaging/flatpak/README.md`, Updates).

## CI rules (shared CI, shreyasajj/ci)

- Commit messages follow Conventional Commits (`feat:`, `fix:`, `docs:` ...); they decide the next
  release's version.
- Third-party actions are pinned to a full commit SHA and run on node24.
- Every dependency CI installs is pinned, indirect ones included: lock files (`package-lock.json`,
  `requirements-test.txt` and `tv/requirements-ci.txt` compiled with hashes from their `.in`
  files), never a bare `pip install <name>` or a `>=` range at install time. New releases arrive
  only through Dependabot, after its 7-day cooldown. The one exception is yt-dlp
  (`packaging/yt-dlp/requirements.txt`, its own hashed lock): checked daily, no cooldown, because
  Twitch and Vimeo change and an older release stops finding their streams. UxPlay, pinned in the
  Flatpak's manifest, which Dependabot cannot read, gets its pull requests from
  `uxplay-update.yml` (daily, the same cooldown, never auto-merged).
- Reporting stays read-only: report jobs read and comment, they never change the repository.
- The required check is `report / CI passed`; keep the job id `report` in `ci.yml`. It gates
  100% combined line coverage (`gates: combined=100`).

## Tests

Three levels, each in its own directory: `<part>/tests/unit`, `<part>/tests/component`,
`<part>/tests/integration` (for the web app `web/tests/{unit,component,integration}`, run by
`web/tools/test-level.sh`; for the TV app `tv/tools/ci-tests.sh LEVEL`). Put a new test in the level
it belongs to rather than adding a job.

- **unit**: pure logic. No process, socket, bus or server.
- **component**: one part with real sockets on loopback, a private D-Bus (`dbus-daemon`), private
  XDG folders and fakes of the other side (the web app against the mock receiver, the TV model
  against a fake receiver socket, install.sh with a stub `systemctl`).
- **integration**: real processes together: the real `couchloom-castd` with the real plugins
  (`tests/e2e`, the acceptance scenarios), the TV app and the web app against it, the doctor against
  it, the real mpv.

Every shipped source line is covered by the union of the levels: Python in every package (their
`testing/` helpers included), packaging's doctor and checks, the TV app's Python, every JavaScript
file of `web/src` and `shortcuts/build`. Files no test loads count as 0%. No coverage exclusions
without a one-line reason next to them, and every exclusion is listed in `docs/COVERAGE.md`; make
the line testable first (inject the dependency, put a stub binary on `PATH`), and delete dead code
rather than cover it. Write real assertions; never a test that only touches lines. Under `CI` a
missing tool (`dbus-daemon`, mpv, `couchloom-castd`) fails the run instead of skipping.

## Layout

`protocol/` contract and types · `receiver/` the daemon · `tv/` the Bigscreen app ·
`web/` Safari/guest app · `shortcuts/` Apple Shortcut · `adapters/` app adapters and resolvers ·
`media/` direct player, transfers, Immich, mirroring, AirPlay · `integrations/` Remote, Home
Assistant, Glance · `packaging/` (`packaging/flatpak/` the Flatpak, `packaging/update/` the host updater) · `tests/e2e/` the acceptance scenarios (integration) ·
`design/` the supplied references · `docs/`.
