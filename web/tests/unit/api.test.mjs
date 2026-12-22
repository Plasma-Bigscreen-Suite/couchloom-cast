import { test } from 'node:test';
import assert from 'node:assert/strict';
import { createApi, ApiError, CSRF_HEADER, errorMessage } from '../../src/js/core/api.js';

const json = (status, data) => ({ ok: status >= 200 && status < 300, status, statusText: '', text: async () => JSON.stringify(data) });

/** Fake fetch with a handler per call; records url, method, headers and options. */
function fakeFetch(handler) {
  const calls = [];
  const f = async (url, opts) => { calls.push({ url, ...opts }); return handler(url, opts, calls.length); };
  f.calls = calls;
  return f;
}

test('the CSRF header name matches the protocol constant', () => {
  assert.equal(CSRF_HEADER, 'X-Couchloom-CSRF');
});

test('unsafe requests load the session first and send the CSRF header; GET does not', async () => {
  const f = fakeFetch((url) => url.endsWith('/session') ? json(200, { ok: true, role: 'device', csrf: 'c1' }) : json(200, { ok: true }));
  const api = createApi({ fetch: f });
  await api.get('/api/v1/state');
  assert.equal(f.calls[0].headers[CSRF_HEADER], undefined);
  await api.post('/api/v1/control', { action: 'pause' });
  const post = f.calls.find((c) => c.method === 'POST');
  assert.equal(post.headers[CSRF_HEADER], 'c1');
  assert.equal(post.headers['Content-Type'], 'application/json');
  assert.equal(post.credentials, 'same-origin');
  assert.equal(post.redirect, 'error');
  assert.equal(post.cache, 'no-store');
  assert.equal(JSON.parse(post.body).action, 'pause');
});

test('a CSRF rejection refreshes the session once and retries', async () => {
  let n = 0;
  const f = fakeFetch((url, opts) => {
    if (url.endsWith('/session')) return json(200, { ok: true, csrf: `c${++n}` });
    if (opts.headers[CSRF_HEADER] === 'c1') return json(403, { ok: false, error: { code: 'forbidden', message: 'Bad CSRF value', reason: 'csrf' } });
    return json(200, { ok: true, done: true });
  });
  const api = createApi({ fetch: f });
  const r = await api.post('/api/v1/queue/skip', {});
  assert.equal(r.done, true);
  const posts = f.calls.filter((c) => c.method === 'POST');
  assert.deepEqual(posts.map((p) => p.headers[CSRF_HEADER]), ['c1', 'c2']);
});

test('a CSRF rejection is retried only once', async () => {
  const f = fakeFetch((url) => url.endsWith('/session') ? json(200, { ok: true, csrf: 'x' }) : json(403, { ok: false, error: { code: 'forbidden', message: 'csrf', reason: 'csrf' } }));
  const api = createApi({ fetch: f });
  await assert.rejects(api.post('/api/v1/control', {}), { code: 'forbidden' });
  assert.equal(f.calls.filter((c) => c.method === 'POST').length, 2);
});

test('a plain permission refusal is not retried', async () => {
  const f = fakeFetch((url) => url.endsWith('/session') ? json(200, { ok: true, csrf: 'x' }) : json(403, { ok: false, error: { code: 'forbidden', message: 'Not allowed' } }));
  const api = createApi({ fetch: f });
  await assert.rejects(api.post('/api/v1/remote/power', {}), { code: 'forbidden' });
  assert.equal(f.calls.filter((c) => c.method === 'POST').length, 1);
});

test('401 clears the cached session; noSession skips the session load', async () => {
  const f = fakeFetch((url) => {
    if (url.endsWith('/session')) return json(200, { ok: true, csrf: 'c1' });
    if (url.endsWith('/guest/join')) return json(200, { ok: true });
    return json(401, { ok: false, error: { code: 'unauthorized', message: 'Pair again' } });
  });
  const api = createApi({ fetch: f });
  await api.post('/api/v1/guest/join', { invite: 'x' }, { noSession: true });
  assert.equal(f.calls.length, 1, 'no session request before join');
  await api.loadSession();
  assert.equal(api.csrf, 'c1');
  await assert.rejects(api.post('/api/v1/control', {}), { code: 'unauthorized' });
  assert.equal(api.csrf, null);
  assert.equal(api.session, null);
});

test('loadSession returns null when not paired', async () => {
  const api = createApi({ fetch: fakeFetch(() => json(401, { ok: false, error: { code: 'unauthorized', message: 'x' } })) });
  assert.equal(await api.loadSession(), null);
});

test('only /api/v1/ paths are requested', async () => {
  const f = fakeFetch(() => json(200, {}));
  const api = createApi({ fetch: f });
  await assert.rejects(api.get('https://evil.example/api/v1/state'), { code: 'invalid_request' });
  await assert.rejects(api.get('/downloads/x.apk'), { code: 'invalid_request' });
  assert.equal(f.calls.length, 0);
});

test('network errors and 5xx are uncertain; 4xx and ok:false are not', async () => {
  const down = createApi({ fetch: async () => { throw new TypeError('Load failed'); } });
  const e1 = await down.get('/api/v1/state').catch((e) => e);
  assert.equal(e1.code, 'network');
  assert.equal(e1.uncertain, true);
  const five = createApi({ fetch: async () => json(502, null) });
  const e2 = await five.get('/api/v1/state').catch((e) => e);
  assert.equal(e2.uncertain, true);
  const bad = createApi({ fetch: async () => json(200, { ok: false, error: { code: 'conflict', message: 'Changed' } }) });
  const e3 = await bad.get('/api/v1/state').catch((e) => e);
  assert.equal(e3.code, 'conflict');
  assert.equal(e3.uncertain, false);
});

test('timeouts abort the request and are uncertain', async () => {
  const api = createApi({ fetch: (u, o) => new Promise((_, rej) => o.signal.addEventListener('abort', () => rej(new Error('aborted')))), timeoutMs: 20 });
  const e = await api.get('/api/v1/state').catch((x) => x);
  assert.equal(e.code, 'timeout');
  assert.equal(e.uncertain, true);
});

test('errorMessage speaks plainly for each code', () => {
  assert.match(errorMessage(new ApiError('network')), /same network/);
  assert.equal(errorMessage(new ApiError('invalid_request', 'Pick a TV')), 'Pick a TV');
  assert.match(errorMessage({}), /Something went wrong/);
});

test('the receiver\'s CSRF refusal (message only, no reason) is retried once', async () => {
  let n = 0;
  const f = fakeFetch((url, opts) => {
    if (url.endsWith('/session')) return json(200, { ok: true, csrf: `c${++n}` });
    if (opts.headers[CSRF_HEADER] === 'c1') return json(403, { ok: false, error: { code: 'forbidden', message: 'Missing or wrong CSRF token; reload the page' } });
    return json(200, { ok: true });
  });
  await createApi({ fetch: f }).post('/api/v1/control', {});
  assert.equal(f.calls.filter((c) => c.method === 'POST').length, 2);
});

test('stale_revision keeps the top-level queue and revision on the error body', async () => {
  const body = JSON.parse((await import('node:fs')).readFileSync(new URL('../../../protocol/fixtures/responses/stale-revision.json', import.meta.url), 'utf8')).value;
  const api = createApi({ fetch: fakeFetch((url) => url.endsWith('/session') ? json(200, { ok: true, csrf: 'c' }) : json(409, body)) });
  const e = await api.post('/api/v1/queue/move', {}).catch((x) => x);
  assert.equal(e.code, 'stale_revision');
  assert.equal(e.body.revision, 26);
  assert.equal(e.body.queue.items.length, 1);
});
