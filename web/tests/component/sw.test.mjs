// The offline shell (web/src/sw.js) against a fake service worker global: `self`, an in-memory
// Cache Storage and a fake network. Only the app's own static files are cached; API, downloads and
// other origins are never intercepted.
import { test, before, after } from 'node:test';
import assert from 'node:assert/strict';

const ORIGIN = 'https://cast.home.example';
const handlers = {};
const saved = {};
const events = { skipWaiting: 0, claim: 0 };
let network = null; // (request) => Response or throws

class FakeCache {
  constructor() { this.store = new Map(); }
  key(r) { return typeof r === 'string' ? r : new URL(r.url).pathname; }
  async addAll(reqs) { this.added = reqs; for (const r of reqs) this.store.set(this.key(r), answer(`cached ${this.key(r)}`)); }
  async put(k, res) { this.store.set(this.key(k), res); }
  async match(k) { return this.store.get(this.key(k)) || undefined; }
}
/** A same-origin network answer (Node's Response has a read-only `type`). */
function answer(body, status = 200, type = 'basic') {
  const r = { ok: status >= 200 && status < 300, status, type, body, text: async () => body, clone: () => answer(body, status, type) };
  return r;
}

/** Relative URLs resolve against the worker's origin, as in a real worker. */
class FakeRequest {
  constructor(url, init = {}) { this.url = new URL(url, ORIGIN).href; Object.assign(this, init); }
}

const caches = {
  all: new Map(),
  async open(name) { if (!this.all.has(name)) this.all.set(name, new FakeCache()); return this.all.get(name); },
  async keys() { return [...this.all.keys()]; },
  async delete(name) { return this.all.delete(name); },
};

before(async () => {
  for (const n of ['self', 'caches', 'fetch', 'Request']) saved[n] = Object.getOwnPropertyDescriptor(globalThis, n);
  globalThis.self = {
    location: { origin: ORIGIN },
    addEventListener: (type, fn) => { handlers[type] = fn; },
    skipWaiting: async () => { events.skipWaiting += 1; },
    clients: { claim: async () => { events.claim += 1; } },
  };
  globalThis.caches = caches;
  globalThis.Request = FakeRequest;
  globalThis.fetch = async (req) => network(req);
  await import('../../src/sw.js');
});
after(() => {
  for (const [n, d] of Object.entries(saved)) { if (d) Object.defineProperty(globalThis, n, d); else delete globalThis[n]; }
});

/** Dispatch a fetch event; returns the response promise or null when not intercepted. */
function fetchEvent(url, { method = 'GET', mode = 'cors' } = {}) {
  const request = { url, method, mode };
  let responded = null;
  handlers.fetch({ request, respondWith: (p) => { responded = p; } });
  return responded;
}

test('install caches every shell file fresh and activates at once', async () => {
  let waited;
  handlers.install({ waitUntil: (p) => { waited = p; } });
  await waited;
  const cache = await caches.open('couchloom-shell-v1');
  const paths = cache.added.map((r) => new URL(r.url).pathname);
  assert.ok(paths.includes('/index.html') && paths.includes('/js/app.js') && paths.includes('/js/screens/setup.js'));
  assert.ok(cache.added.every((r) => r.cache === 'reload'));
  assert.ok(!paths.some((p) => p.startsWith('/api/') || p.startsWith('/downloads/')));
  assert.equal(events.skipWaiting, 1);
});

test('activate removes older caches and takes control', async () => {
  await caches.open('couchloom-shell-v0');
  let waited;
  handlers.activate({ waitUntil: (p) => { waited = p; } });
  await waited;
  assert.deepEqual(await caches.keys(), ['couchloom-shell-v1']);
  assert.equal(events.claim, 1);
});

test('API, downloads, other origins, unknown files and non-GET requests are left alone', () => {
  network = () => { throw new Error('must not fetch'); };
  assert.equal(fetchEvent(`${ORIGIN}/api/v1/state`), null);
  assert.equal(fetchEvent(`${ORIGIN}/downloads/couchloom-cast-0.1.0.apk`), null);
  assert.equal(fetchEvent(`${ORIGIN}/api/v1/art/a.jpg`, { mode: 'navigate' }), null);
  assert.equal(fetchEvent('https://img.example/js/app.js'), null);
  assert.equal(fetchEvent(`${ORIGIN}/js/app.js`, { method: 'POST' }), null);
  assert.equal(fetchEvent(`${ORIGIN}/photo.jpg`), null);
});

test('shell files are fetched network-first and saved; a navigation is served index.html', async () => {
  const seen = [];
  network = (req) => { seen.push(req.url); return answer(`fresh ${req.url}`); };
  const res = await fetchEvent(`${ORIGIN}/js/app.js`);
  assert.equal(await res.text(), `fresh ${ORIGIN}/js/app.js`);
  const cache = await caches.open('couchloom-shell-v1');
  assert.equal(await (await cache.match('/js/app.js')).text(), `fresh ${ORIGIN}/js/app.js`);
  const nav = await fetchEvent(`${ORIGIN}/queue`, { mode: 'navigate' });
  assert.equal(seen.at(-1), `${ORIGIN}/index.html`, 'a navigation fetches the page shell');
  assert.equal(nav.status, 200);
  assert.ok(await cache.match('/index.html'));
});

test('an error or opaque response is passed on but not saved', async () => {
  const cache = await caches.open('couchloom-shell-v1');
  await cache.put('/css/app.css', answer('old css'));
  network = () => answer('gone', 404);
  assert.equal((await fetchEvent(`${ORIGIN}/css/app.css`)).status, 404);
  network = () => answer('opaque', 200, 'opaque');
  assert.equal(await (await fetchEvent(`${ORIGIN}/css/app.css`)).text(), 'opaque');
  assert.equal(await (await cache.match('/css/app.css')).text(), 'old css');
});

test('offline: the saved copy is served, or a plain 503 when there is none', async () => {
  network = () => { throw new TypeError('Failed to fetch'); };
  const cache = await caches.open('couchloom-shell-v1');
  await cache.put('/js/router.js', answer('saved router'));
  assert.equal(await (await fetchEvent(`${ORIGIN}/js/router.js`)).text(), 'saved router');
  cache.store.delete('/icons/mark.svg');
  const miss = await fetchEvent(`${ORIGIN}/icons/mark.svg`);
  assert.equal(miss.status, 503);
  assert.equal(miss.headers.get('Content-Type'), 'text/plain');
  assert.equal(await miss.text(), 'Offline');
});
