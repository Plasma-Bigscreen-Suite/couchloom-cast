# Couchloom Cast for browsers

This is the phone app for iPhone (Safari and the Home Screen web app), for guests, and for any
browser that can reach the TV's address. It is plain ES modules and CSS, with no build step and
no runtime dependencies.

## How it is served

**The receiver serves `web/src/` at `/`** on its browser upstream, `127.0.0.1:8772`. The owner's
reverse proxy forwards HTTPS to that upstream (see [docs/DEPLOY.md](docs/DEPLOY.md)). Nothing
else hosts these files. The app and the API share one origin: `browser_origin`, for example
`https://cast.example.net`.

- **Static files**: everything under `web/src/`, at the same paths (`/index.html`,
  `/css/app.css`, `/js/…`, `/icons/…`, `/manifest.webmanifest`, `/sw.js`).
- **SPA fallback**: these paths return `index.html` with status 200: `/`, `/setup`,
  `/setup/iphone`, `/setup/iphone/shortcut`, `/connect`, `/connect/code`, `/pair`,
  `/pair/wait`, `/help`, `/cast`, `/preview`, `/open-with`, `/sent/*`, `/offline`, `/remote`,
  `/now`, `/queue`, `/more`, `/history`, `/tvs`, `/tvs/players`, `/mirror`, `/photos`,
  `/photos/*`, `/file`, `/g`, `/g/request/*`. The source of truth is `APP_PATHS` in
  `src/js/routes.js`. Other unknown paths should return 404. `/api/` and `/downloads/` never
  fall back.
- **Headers on static responses** (the mock in `tests/mock/server.mjs` sends exactly these):

  ```
  Content-Security-Policy: default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' blob: data:; media-src 'self' blob:; connect-src 'self'; manifest-src 'self'; worker-src 'self'; object-src 'none'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'
  Referrer-Policy: no-referrer
  X-Content-Type-Options: nosniff
  Permissions-Policy: camera=(), microphone=(), geolocation=()
  Cross-Origin-Opener-Policy: same-origin
  ```

  `/sw.js` also needs `Cache-Control: no-cache`. `index.html` repeats the CSP in a meta tag,
  because a meta tag cannot carry `frame-ancestors` and the header can.
  `connect-src 'self'` covers the same-origin `wss:` events socket in Safari and WebKit.
- These requests are tracked in `protocol/CHANGES.md` (web entries).

## What runs where

| Path | What |
|---|---|
| `src/js/app.js` | Boot. **The first statement reads and strips the URL fragment** (`core/fragment.js`), before any request. It then loads info and session, opens the events socket, and routes. |
| `src/js/router.js`, `routes.js` | History API router, guards (paired, guest, signed-out), tab bar |
| `src/js/core/` | Logic with no DOM: API client with CSRF, command store with reconcile, event stream, URL extraction, fragment parsing, formats. Unit-tested. |
| `src/js/ui/` | DOM helpers, icons, shared components (room selector, now-playing card, sheets) |
| `src/js/screens/` | Screens, by area: setup and pairing, cast and preview, remote and queue, more, photos and files, guest |
| `src/sw.js` | Offline shell. It caches only the files above. It never caches `/api/`, `/downloads/`, artwork or media. |
| `tests/mock/` | A mock receiver built from `protocol/fixtures/`, for browser tests and screenshots |
| `tools/check-deploy.mjs` | Checks a real deployment from outside (TLS, origin, headers, cookies, WebSocket, mixed content) |

Hand-off links (all parsed locally; the fragment never reaches a server):
- `/cast#u=<encoded link>[&a=queue]` comes from the Cast to Couchloom Shortcut
  ([../shortcuts/README.md](../shortcuts/README.md)).
- `/pair#v=1&tv=<tv_id>&pin=<pin>&o=<offer>` comes from the TV's pairing QR. The app checks
  `tv` and `pin` against `GET /api/v1/info` before it sends anything.
- `/g#i=<invite>` comes from the TV's guest QR. The invite is kept in memory only.

## Run it

```sh
cd web
npm install                  # dev tools only: playwright-core (WebKit), axe-core, ws
npx playwright-core install webkit   # once; about 70 MB

npm run mock                 # mock receiver + app on http://127.0.0.1:8790 (fixture: household)
npm test                     # unit and component tests (node --test, no coverage)
npm run test:browser         # WebKit: flows, accessibility, layout
npm run screens              # renders docs/screens/Pxx-*.png and the compare sheets
npm run check-deploy -- https://cast.example.net
```

The mock is plain HTTP on 127.0.0.1, so its cookie is not `Secure`. The real receiver's cookie
is `__Host-couchloom`, which is Secure, HttpOnly and SameSite=Strict, behind HTTPS. To sign in
on the mock, use `POST /__mock/login {"role":"device"|"guest"}`, or pair through `/connect`
and then `POST /__mock/scenario {"pairDecision":"approve"}`.

### Test levels and coverage

Each level is one command from the repository root. It writes JUnit XML to `$CI_RESULTS_DIR`
and Cobertura XML to `$CI_COVERAGE_DIR`. Coverage counts every `.js` file under `web/src/` and
every file under `shortcuts/build/`, loaded or not; the three levels together cover all lines.

```sh
npm ci --prefix web
export CI_RESULTS_DIR=$PWD/out/results CI_COVERAGE_DIR=$PWD/out/coverage
sh web/tools/test-level.sh unit          # pure logic and screens in a DOM shim (happy-dom)
sh web/tools/test-level.sh component     # the app against the mock receiver over loopback HTTP
                                         # and WebSocket; sw.js with a fake `self`; the Shortcut CLI
sh web/tools/test-level.sh integration   # the app against the real couchloom-castd in test mode
```

The integration level needs `couchloom-castd` on `PATH` (or `COUCHLOOM_CASTD` set to it). It
starts the receiver with `--fixture household`, private XDG directories and a private `HOME`,
and needs no display or WebKit. The WebKit suites below are optional.

### Against the real receiver (WebKit, optional)

`tests/receiver/real-receiver.test.mjs` runs the core path against a test-mode receiver: QR
pairing approved over the UI socket, the live snapshot, hand-off → resolve → preview → queue,
history, players, a CSRF refusal, and guest join → request → queue. The test uses private
directories, never the real home directory:

```sh
T=$(mktemp -d); mkdir -m 700 -p $T/run
cd receiver && HOME=$T XDG_CONFIG_HOME=$T/config XDG_DATA_HOME=$T/data XDG_CACHE_HOME=$T/cache \
  XDG_RUNTIME_DIR=$T/run COUCHLOOM_CAST_TEST=1 .venv/bin/couchloom-castd --fixture household \
  --no-mdns --native-port 0 --ui-socket $T/run/ui.sock &
cd web && COUCHLOOM_UI_SOCKET=$T/run/ui.sock node --test tests/receiver/*.test.mjs
```

Without `COUCHLOOM_UI_SOCKET` it is skipped. WebKit loads the fixture origin
`https://cast.home.example` through Playwright routing, which plays the reverse proxy. It
forwards `/api/` and the events socket to 127.0.0.1:8772 with `Host` and `Origin` unchanged.
Until the receiver serves `web/src/` itself, static files come from this directory.

## Docs

- [docs/SCREENS.md](docs/SCREENS.md): each design screen, its source, fixture, test, and the
  intentional differences
- [docs/DEPLOY.md](docs/DEPLOY.md): hostname, DNS, certificate, Caddy and nginx, renewal
- [docs/DEVICE-CHECKS.md](docs/DEVICE-CHECKS.md): what only a real iPhone can confirm
