# Coverage

CI gates **100% combined line coverage** (`gates: combined=100` in `.github/workflows/ci.yml`):
the union of the unit, component and integration levels of every job, merged line by line by the
shared report. Branches are reported, not gated.

## What counts

Every shipped source file, whether a test loads it or not:

| Part | Files | How unloaded files count |
|---|---|---|
| Python packages | `protocol/src`, `receiver/src`, `media/src`, `adapters/src`, `integrations/src` (their `testing/` helpers included: they ship) | `--cov=<package>/src` in each python.yml call |
| Packaging | `packaging/checks`, `packaging/doctor`, `packaging/flatpak/pydeps.py`, `packaging/update` (the updater), `packaging/uxplay` (its release bump) | `--cov` on the five folders |
| TV app | `tv/src/couchloom_cast_tv/*.py` | `--cov=src` in `tv/tools/ci-tests.sh` |
| Web app | every `.js` under `web/src` (screens, UI helpers, `app.js`, router, routes, the service worker) | `c8 --all --include='web/src/**/*.js'` in `web/tools/test-level.sh` |
| Shortcut generator | `shortcuts/build/**` | `c8 --all --include='shortcuts/build/**'` |

Child Python processes count too: the root `pyproject.toml` (and `tv/pyproject.toml` for the TV
app) sets `[tool.coverage.run] patch = ["subprocess"]`, so the real `couchloom-castd` that the
integration levels start, the doctor and `tools/try_open.py` add their lines.

## Not in the number

| What | Why |
|---|---|
| QML (`tv/src/couchloom_cast_tv/qml/`) | No line-coverage tool for QML. The component level loads every screen offscreen on KDE Bigscreen UI and `tv/tools/qmlcheck.py` compiles every file. |
| `web/tools/check-deploy.mjs`, `tv/tools/*.py`, `packaging/scripts/*.sh` and the other shell scripts | Developer and release tools, not shipped code. The shell scripts are syntax-checked in lint; `install.sh`, `uninstall.sh`, `get.sh` and `packaging/flatpak/stop-receiver.sh` are run by the packaging component tests; `packaging/flatpak/build.sh` and `lock.sh` are release tools (`build.sh` runs in the flatpak job). |
| What runs inside the Flatpak bundle | The same source files, already counted by their own jobs. The flatpak job checks the built bundle (`packaging/tests/integration/test_flatpak_bundle.py`) and reports its tests, not coverage. |
| Tests, fixtures and `design/` | Not source. |

## Exclusions

None. No `# pragma: no cover`, `c8 ignore` or `exclude_lines`/`exclude_also` setting is in force.
The rule (AGENTS.md): a line that truly cannot run in CI is first made testable (an injected
dependency, a stub binary on `PATH`); only then may it carry `# pragma: no cover - <reason>`, and
every such line is listed here with its reason.
