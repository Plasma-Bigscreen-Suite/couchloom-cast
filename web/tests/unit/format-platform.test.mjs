// Display helpers (core/format.js), platform detection (core/platform.js) and the session
// loader's error path (core/api.js).
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { clock, spokenDuration, livePosition, bytes, timeOfDay, dayLabel, relativeDay, safeArt, mediaKind, firstName } from '../../src/js/core/format.js';
import { detectPlatform, defaultDeviceName } from '../../src/js/core/platform.js';
import { createApi, errorMessage, ApiError } from '../../src/js/core/api.js';

const NOW = Date.parse('2026-12-21T20:42:00Z');

test('clock and spokenDuration handle unknown, zero, hours and singular units', () => {
  assert.equal(clock(null), '');
  assert.equal(clock(-1), '');
  assert.equal(clock(Infinity), '');
  assert.equal(clock(0), '0:00');
  assert.equal(clock(59.9), '0:59');
  assert.equal(spokenDuration(undefined), 'unknown length');
  assert.equal(spokenDuration(NaN), 'unknown length');
  assert.equal(spokenDuration(0), '0 seconds');
  assert.equal(spokenDuration(3661), '1 hour 1 minute 1 second');
  assert.equal(spokenDuration(7200), '2 hours');
});

test('livePosition moves only while playing and stays within 0 and the duration', () => {
  assert.equal(livePosition(null), null);
  assert.equal(livePosition({ position: null }), null);
  assert.equal(livePosition({ position: 10, rate: 1, position_at: 'not a time' }, NOW), 10);
  assert.equal(livePosition({ position: 10, rate: 1, position_at: '2026-12-21T20:41:00Z' }, NOW), 70, 'no status counts as playing');
  assert.equal(livePosition({ position: 10, rate: 2, status: 'playing', position_at: '2026-12-21T20:41:00Z', duration: 60 }, NOW), 60);
  assert.equal(livePosition({ position: -5, rate: 0 }, NOW), 0);
});

test('bytes picks a unit and one decimal below ten', () => {
  assert.equal(bytes(null), '');
  assert.equal(bytes(Infinity), '');
  assert.equal(bytes(512), '512 B');
  assert.equal(bytes(1536), '1.5 KB');
  assert.equal(bytes(18874368), '18 MB');
  assert.equal(bytes(5 * 1024 ** 4), '5120 GB', 'GB is the largest unit');
});

test('timeOfDay, dayLabel and relativeDay', () => {
  assert.equal(timeOfDay('nonsense'), '');
  assert.match(timeOfDay('2026-12-21T20:30:00Z', 'en-US'), /^\d{1,2}:30\s?(AM|PM)$/);
  assert.equal(dayLabel('nonsense', NOW), '');
  assert.match(dayLabel('2026-12-01T12:00:00Z', NOW, 'en-US'), /^[A-Z][a-z]+day, Dec \d+$/);
  const today = new Date(NOW); today.setHours(9, 5, 0, 0);
  assert.equal(relativeDay(today.toISOString(), NOW), timeOfDay(today.toISOString()));
  const yesterday = new Date(NOW); yesterday.setDate(yesterday.getDate() - 1); yesterday.setHours(12);
  assert.equal(relativeDay(yesterday.toISOString(), NOW), 'Yesterday');
});

test('safeArt allows only receiver artwork paths', () => {
  assert.equal(safeArt('/api/v1/art/../session'), null);
  assert.equal(safeArt(42), null);
  assert.equal(safeArt('/api/v1/art/a.jpg'), '/api/v1/art/a.jpg');
});

test('mediaKind groups the contract media types', () => {
  assert.equal(mediaKind(null), 'other');
  assert.equal(mediaKind('music_album'), 'music');
  for (const t of ['youtube_video', 'stream', 'file']) assert.equal(mediaKind(t), 'video');
  for (const t of ['movie', 'series', 'episode']) assert.equal(mediaKind(t), 'film');
  assert.equal(mediaKind('immich_album'), 'photos');
  assert.equal(mediaKind('mirror'), 'mirror');
  assert.equal(mediaKind('webpage'), 'other');
});

test('firstName takes the first word', () => {
  assert.equal(firstName('Maya Lind'), 'Maya');
  assert.equal(firstName(null), '');
  assert.equal(firstName('   '), '');
});

const nav = (o) => ({ userAgent: '', maxTouchPoints: 0, ...o });
const mm = (standalone) => (q) => ({ matches: standalone && q === '(display-mode: standalone)' });

test('detectPlatform: iPhone, iPad (also as a touch Mac), Android and desktop', () => {
  const iphone = detectPlatform(nav({ userAgent: 'Mozilla/5.0 (iPhone; CPU iPhone OS 18_2 like Mac OS X)' }), mm(false));
  assert.deepEqual({ ios: iphone.ios, ipad: iphone.ipad, kind: iphone.kind, pair: iphone.pairPlatform }, { ios: true, ipad: false, kind: 'ios', pair: 'ios' });
  const touchMac = detectPlatform(nav({ userAgent: 'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7)', maxTouchPoints: 5 }), mm(false));
  assert.equal(touchMac.ipad, true);
  assert.equal(touchMac.ios, true);
  const mac = detectPlatform(nav({ userAgent: 'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7)' }), mm(false));
  assert.equal(mac.kind, 'desktop');
  assert.equal(mac.pairPlatform, 'web');
  const android = detectPlatform(nav({ userAgent: 'Mozilla/5.0 (Linux; Android 15; Pixel 8)', clipboard: { readText: async () => '' } }), mm(true));
  assert.deepEqual({ kind: android.kind, standalone: android.standalone, clip: android.clipboardRead }, { kind: 'android', standalone: true, clip: true });
  const homeScreen = detectPlatform(nav({ userAgent: 'iPhone', standalone: true }), undefined);
  assert.equal(homeScreen.standalone, true, 'navigator.standalone on iOS');
  const none = detectPlatform(undefined, undefined);
  assert.deepEqual({ kind: none.kind, standalone: none.standalone, clip: none.clipboardRead }, { kind: 'desktop', standalone: false, clip: false });
});

test('defaultDeviceName follows the platform', () => {
  assert.equal(defaultDeviceName({ ipad: true, ios: true }), 'iPad');
  assert.equal(defaultDeviceName({ ios: true }), 'iPhone');
  assert.equal(defaultDeviceName({ android: true }), 'Android phone');
  assert.equal(defaultDeviceName({}), 'Web browser');
});

test('loadSession passes on errors other than 401 and a second caller shares the request', async () => {
  let n = 0;
  const api = createApi({ fetch: async () => { n += 1; return { ok: false, status: 503, statusText: 'Service Unavailable', text: async () => '' }; } });
  const [a, b] = await Promise.allSettled([api.loadSession(), api.loadSession()]);
  assert.equal(a.reason.code, 'unavailable');
  assert.equal(b.reason.code, 'unavailable');
  assert.equal(n, 1, 'one request for both callers');
  assert.equal(api.session, null);
});

test('a cached session is reused until forced; forget drops it', async () => {
  let n = 0;
  const api = createApi({ fetch: async () => { n += 1; return { ok: true, status: 200, text: async () => JSON.stringify({ role: 'device', csrf: `c${n}` }) }; } });
  await api.loadSession();
  await api.loadSession();
  assert.equal(n, 1);
  await api.loadSession(true);
  assert.equal(api.csrf, 'c2');
  api.forget();
  assert.equal(api.csrf, null);
  assert.equal(api.session, null);
});

test('status codes map to contract codes; a body that is not JSON is ignored', async () => {
  const cases = [[400, 'invalid_request'], [401, 'unauthorized'], [403, 'forbidden'], [404, 'not_found'], [409, 'conflict'], [410, 'expired'], [413, 'too_large'], [429, 'rate_limited'], [501, 'unsupported'], [503, 'unavailable'], [500, 'internal'], [418, 'invalid_request']];
  for (const [status, code] of cases) {
    const api = createApi({ fetch: async () => ({ ok: false, status, statusText: '', text: async () => '<html>' }) });
    const e = await api.get('/api/v1/state').catch((x) => x);
    assert.equal(e.code, code, `HTTP ${status}`);
    assert.equal(e.message, code);
  }
  const unreadable = createApi({ fetch: async () => ({ ok: true, status: 200, text: async () => { throw new Error('stream'); } }) });
  assert.equal(await unreadable.get('/api/v1/state'), null);
});

test('a caller abort is reported as aborted, including one already aborted', async () => {
  const api = createApi({ fetch: (u, o) => new Promise((_, rej) => { if (o.signal.aborted) rej(o.signal.reason); o.signal.addEventListener('abort', () => rej(o.signal.reason)); }), timeoutMs: 0 });
  const ctrl = new AbortController();
  const p = api.get('/api/v1/pair/x', { signal: ctrl.signal });
  ctrl.abort();
  assert.equal((await p.catch((e) => e)).code, 'aborted');
  assert.equal((await api.get('/api/v1/pair/x', { signal: AbortSignal.abort() }).catch((e) => e)).code, 'aborted');
});

test('errorMessage has a sentence for every contract code', () => {
  const codes = ['timeout', 'unauthorized', 'forbidden', 'not_found', 'conflict', 'stale_revision', 'rate_limited', 'expired', 'unavailable', 'unsupported', 'too_large'];
  const msgs = codes.map((c) => errorMessage(new ApiError(c)));
  assert.equal(new Set(msgs).size, codes.length);
  for (const m of msgs) assert.match(m, /^[A-Z].*\.$/);
  assert.equal(errorMessage(new ApiError('invalid_request')), 'The TV could not use that.');
  assert.equal(errorMessage(null), 'Something went wrong on the TV.');
});
