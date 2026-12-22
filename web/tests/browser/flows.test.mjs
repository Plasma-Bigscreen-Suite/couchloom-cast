// End-to-end flows in WebKit against the mock receiver (tests/mock/server.mjs).
// Run: npm run test:browser
import { test, before, after } from 'node:test';
import assert from 'node:assert/strict';
import { start, newPage, settle } from './harness.mjs';

const TV_ID = '5a1e7c1e-0000-4000-8000-00000000c457';
const PIN = 'p1nFixtureOnly0000000000000000000000000000w';
const OFFER = 'OfferFixtureOnly0001';
const LINK = 'https://youtu.be/ALPINELIGHT?t=734';

let env;
before(async () => { env = await start(); });
after(async () => { await env.close(); });

const mockLog = async () => (await (await fetch(`${env.mock.url}/__mock/log`)).json()).requests;
const scenario = (o) => fetch(`${env.mock.url}/__mock/scenario`, { method: 'POST', body: JSON.stringify(o) });

async function openPreview(page) {
  await page.goto(`${env.mock.url}/cast#u=${encodeURIComponent(LINK)}`);
  await page.getByRole('button', { name: 'Play now' }).waitFor();
}

test('hand-off: the fragment is removed before any request and never reaches the server', async () => {
  const { page, context, errors } = await newPage(env, { insets: false });
  await page.addInitScript(() => {
    const order = (window.__order = []);
    const f = window.fetch;
    window.fetch = function (...a) { order.push({ what: 'fetch', url: String(a[0]), hash: location.hash }); return f.apply(this, a); };
    const rs = history.replaceState;
    history.replaceState = function (...a) { order.push({ what: 'replace', url: String(a[2]) }); return rs.apply(this, a); };
    const W = window.WebSocket;
    window.WebSocket = function (...a) { order.push({ what: 'ws', url: String(a[0]), hash: location.hash }); return new W(...a); };
  });
  await openPreview(page);
  const order = await page.evaluate(() => window.__order);
  assert.equal(order[0].what, 'replace', JSON.stringify(order.slice(0, 3)));
  assert.equal(order[0].url, '/cast');
  assert.ok(order.filter((o) => o.what !== 'replace').every((o) => o.hash === ''), 'no request while the fragment is present');
  assert.equal(await page.evaluate(() => location.hash), '');
  assert.equal(new URL(page.url()).pathname, '/preview');
  const log = await mockLog();
  assert.ok(!log.some((r) => /ALPINELIGHT|youtu/i.test(r.path)), 'link never in a request line');
  // The preview shows the start time from the link and where it came from.
  await page.getByText('12:14').first().waitFor();
  assert.deepEqual(errors, []);
  await context.close();
});

test('hand-off: an oversized or malformed fragment is dropped with a message', async () => {
  const { page, context } = await newPage(env, { insets: false });
  await page.goto(`${env.mock.url}/cast#u=${'a'.repeat(7000)}`);
  await settle(page, 200);
  assert.equal(await page.evaluate(() => location.hash), '');
  await page.getByRole('heading', { level: 1 }).waitFor();
  await context.close();
});

test('pairing: QR offer, approve on the TV, then signed in', async () => {
  const { page, context, errors } = await newPage(env, { role: 'none', ua: 'desktop', insets: false });
  await page.goto(`${env.mock.url}/pair#v=1&tv=${TV_ID}&pin=${PIN}&o=${OFFER}`);
  assert.equal(await page.evaluate(() => location.hash), '');
  await page.getByLabel('Name this phone').fill('Test browser');
  await page.getByRole('button', { name: 'Pair this browser' }).click();
  await page.getByText('Check your TV').waitFor();
  await page.getByText('7KQ4-MXD2').waitFor();
  await scenario({ pairDecision: 'approve', pairDelay: 0 });
  await page.waitForURL((u) => !u.pathname.startsWith('/pair'), { timeout: 30000 });
  const session = await page.evaluate(async () => (await fetch('/api/v1/session')).status);
  assert.equal(session, 200);
  assert.deepEqual(errors, []);
  await context.close();
});

test('pairing: a declined request says so and pairs nothing', async () => {
  const { page, context } = await newPage(env, { role: 'none', ua: 'desktop', insets: false, scenario: { pairDecision: 'declined', pairDelay: 0 } });
  await page.goto(`${env.mock.url}/pair#v=1&tv=${TV_ID}&pin=${PIN}&o=${OFFER}`);
  await page.getByLabel('Name this phone').fill('Test browser');
  await page.getByRole('button', { name: 'Pair this browser' }).click();
  await page.getByText(/declined this phone/).waitFor({ timeout: 30000 });
  assert.equal(await page.evaluate(async () => (await fetch('/api/v1/session')).status), 401);
  await context.close();
});

test('pairing: an offer for another TV is refused before anything is sent', async () => {
  const { page, context } = await newPage(env, { role: 'none', ua: 'desktop', insets: false });
  await page.goto(`${env.mock.url}/pair#v=1&tv=00000000-0000-4000-8000-000000000001&pin=${PIN}&o=${OFFER}`);
  await page.getByText(/Nothing was sent/).waitFor();
  assert.ok(!(await mockLog()).some((r) => r.path.startsWith('/api/v1/pair')));
  await context.close();
});

const commandIds = (page) => page.evaluate(() => JSON.parse(sessionStorage.getItem('couchloom.commands.v1') || '[]').map((c) => c.command_id));
const posts = async () => (await mockLog()).filter((r) => r.method === 'POST' && r.path === '/api/v1/commands').length;

test('cast: play now opens on the TV and the phone returns home', async () => {
  const { page, context, errors } = await newPage(env, { insets: false });
  await openPreview(page);
  await page.getByRole('button', { name: 'Play now' }).click();
  await page.getByText('Opening on Living Room TV').first().waitFor();
  await page.waitForURL((u) => u.pathname === '/', { waitUntil: 'commit' });
  assert.equal(await posts(), 1);
  assert.equal((await commandIds(page)).length, 1);
  assert.deepEqual(errors, []);
  await context.close();
});

test('cast: lost response is reconciled by id, not resent', async () => {
  const { page, context } = await newPage(env, { insets: false, scenario: { commandFailure: 'drop' } });
  await openPreview(page);
  await page.getByRole('button', { name: 'Play now' }).click();
  await page.waitForURL((u) => u.pathname === '/', { waitUntil: 'commit', timeout: 15000 });
  const [id] = await commandIds(page);
  const log = await mockLog();
  assert.equal(await posts(), 1, 'posted once');
  assert.ok(log.some((r) => r.method === 'GET' && r.path === `/api/v1/commands/${id}`), 'reconciled by id');
  await context.close();
});

test('cast: never received, then resent only after confirmation, with the same id', async () => {
  const { page, context } = await newPage(env, { insets: false, scenario: { commandFailure: 'lost' } });
  await openPreview(page);
  await page.getByRole('button', { name: 'Play now' }).click();
  await page.waitForURL(/\/offline\?cmd=/, { waitUntil: 'commit', timeout: 15000 });
  const id = new URL(page.url()).searchParams.get('cmd');
  await page.getByText('Not received', { exact: false }).first().waitFor();
  await page.getByRole('button', { name: 'Try again' }).click();
  const dialog = page.getByRole('alertdialog');
  await dialog.waitFor();
  await dialog.getByRole('button', { name: 'Cancel' }).click();
  await page.getByText(/Not sent\. You can try later/).waitFor();
  assert.equal(await posts(), 1);
  await page.getByRole('button', { name: 'Try again' }).click();
  await page.getByRole('alertdialog').getByRole('button', { name: 'Send again' }).click();
  await page.waitForURL((u) => u.pathname === '/', { waitUntil: 'commit', timeout: 15000 });
  assert.equal(await posts(), 2);
  assert.deepEqual(await commandIds(page), [id], 'the resend reused the command id');
  await context.close();
});

test('CSRF: a state change without the header is refused by the receiver', async () => {
  const { page, context } = await newPage(env, { insets: false });
  await page.goto(`${env.mock.url}/remote`);
  const status = await page.evaluate(async () => (await fetch('/api/v1/control', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ action: 'pause', command_id: crypto.randomUUID() }) })).status);
  assert.equal(status, 403);
  // The app's own controls work, because they carry the header.
  await page.getByRole('button', { name: /^(Pause|Play)$/ }).first().click();
  await settle(page, 300);
  assert.ok((await mockLog()).some((r) => r.method === 'POST' && r.path === '/api/v1/control'));
  await context.close();
});

test('queue: a move against a stale revision shows the latest order', async () => {
  const { page, context } = await newPage(env, { insets: false });
  await page.goto(`${env.mock.url}/queue`);
  const menus = page.locator('[data-role=menu]');
  await menus.first().waitFor();
  await fetch(`${env.mock.url}/__mock/queue-changed-elsewhere`, { method: 'POST' });
  await menus.nth(1).click();
  await page.getByRole('button', { name: 'Move up' }).click();
  await page.getByText(/The queue changed on the TV/).waitFor();
  await context.close();
});

test('guest: ask to play now, then change to queue; and cancel', async () => {
  const { page, context, errors } = await newPage(env, { role: 'none', insets: false, scenario: { fixture: 'guest-request-guest-view' } });
  await page.goto(`${env.mock.url}/g#i=InviteFixtureOnly001`);
  assert.equal(await page.evaluate(() => location.hash), '');
  await page.getByLabel('Your name').fill('Jules');
  await page.getByLabel('Link to share').fill('https://youtu.be/COASTBYRAIL');
  await page.getByRole('button', { name: 'Preview' }).click();
  await page.getByRole('button', { name: 'Ask to play now' }).click();
  await page.getByText('Waiting for approval').waitFor();
  await page.getByRole('button', { name: 'Add to queue instead' }).click();
  await page.getByText(/In the queue/).waitFor();
  await page.goto(`${env.mock.url}/g`);
  await page.getByLabel('Link to share').fill('https://youtu.be/COASTBYRAIL');
  await page.getByRole('button', { name: 'Preview' }).click();
  await page.getByRole('button', { name: 'Ask to play now' }).click();
  await page.getByRole('button', { name: 'Cancel request' }).click();
  await page.getByText('Canceled', { exact: true }).waitFor();
  assert.deepEqual(errors, []);
  await context.close();
});

test('guest: the TV declining is shown plainly', async () => {
  const { page, context } = await newPage(env, { role: 'none', insets: false, scenario: { fixture: 'guest-request-guest-view' } });
  await page.goto(`${env.mock.url}/g#i=InviteFixtureOnly001`);
  await page.getByLabel('Your name').fill('Jules');
  await page.getByLabel('Link to share').fill('https://youtu.be/COASTBYRAIL');
  await page.getByRole('button', { name: 'Preview' }).click();
  await page.getByRole('button', { name: 'Ask to play now' }).click();
  await page.getByText('Waiting for approval').waitFor();
  await fetch(`${env.mock.url}/__mock/decide`, { method: 'POST', body: JSON.stringify({ status: 'declined' }) });
  await page.getByText('Declined', { exact: true }).waitFor();
  await context.close();
});

test('transfer: cancel part-way deletes the partial file on the TV', async () => {
  const { page, context } = await newPage(env, { insets: false, scenario: { slowUpload: 60 } });
  await page.goto(`${env.mock.url}/file`);
  await page.locator('#file-input').setInputFiles({ name: 'clip.mp4', mimeType: 'video/mp4', buffer: Buffer.alloc(8 * 1024 * 1024) });
  await page.getByRole('button', { name: 'Send to TV' }).click();
  await page.waitForFunction(() => Number(document.querySelector('[role=progressbar]')?.getAttribute('aria-valuenow')) >= 10, null, { timeout: 30000 });
  await page.getByRole('button', { name: 'Cancel transfer' }).click();
  const confirm = page.getByRole('alertdialog');
  if (await confirm.isVisible().catch(() => false)) await confirm.getByRole('button').first().click();
  await settle(page, 400);
  assert.ok((await mockLog()).some((r) => r.method === 'DELETE' && r.path.startsWith('/api/v1/transfers/')));
  await context.close();
});

test('tabs: four tabs, active one marked, real history, hidden in focused tasks', async () => {
  const { page, context } = await newPage(env, { insets: false });
  await page.goto(`${env.mock.url}/`);
  const bar = page.locator('#tabbar');
  assert.deepEqual((await bar.locator('a').allInnerTexts()).map((t) => t.trim()), ['Home', 'Remote', 'Queue', 'More']);
  assert.equal((await bar.locator('[aria-current=page]').innerText()).trim(), 'Home');
  await bar.getByText('Queue').click();
  await page.waitForURL(/\/queue$/);
  assert.equal((await bar.locator('[aria-current=page]').innerText()).trim(), 'Queue');
  await page.goBack();
  await page.waitForURL((u) => u.pathname === '/');
  await page.goto(`${env.mock.url}/cast`);
  assert.equal(await bar.isHidden(), true);
  await context.close();
});

test('the page runs under its own Content-Security-Policy without violations', async () => {
  const { page, context } = await newPage(env, { insets: false });
  const violations = [];
  page.on('console', (m) => { if (/Content Security Policy|Refused to/.test(m.text()) && !/stylesheet/.test(m.text())) violations.push(m.text()); });
  for (const p of ['/', '/remote', '/queue', '/more', '/photos', '/history']) { await page.goto(env.mock.url + p); await settle(page, 200); }
  assert.deepEqual(violations, []);
  await context.close();
});

test('service worker caches the shell only, never API responses or artwork', async (t) => {
  const { page, context } = await newPage(env, { insets: false, serviceWorkers: 'allow', fixedClock: false });
  await page.goto(`${env.mock.url}/`);
  const registered = await page.evaluate(async () => {
    if (!('serviceWorker' in navigator)) return false;
    const reg = await Promise.race([navigator.serviceWorker.ready, new Promise((r) => setTimeout(() => r(null), 10000))]);
    return !!reg;
  });
  if (!registered) { await context.close(); t.skip('service workers unavailable in this WebKit build'); return; }
  // Use the app while the worker is in control: artwork, API reads and a few screens.
  await page.reload();
  for (const p of ['/remote', '/queue', '/history']) { await page.goto(env.mock.url + p); await settle(page, 200); }
  const cached = await page.evaluate(async () => {
    const list = async () => {
      const out = [];
      for (const k of await caches.keys()) for (const r of await (await caches.open(k)).keys()) out.push(new URL(r.url).pathname);
      return out;
    };
    for (let i = 0; i < 50; i++) { const l = await list(); if (l.includes('/js/app.js')) return l; await new Promise((r) => setTimeout(r, 200)); }
    return list();
  });
  assert.ok(cached.includes('/js/app.js') && cached.includes('/index.html'), `shell cached: ${cached.join(',')}`);
  assert.ok(cached.every((p) => !p.startsWith('/api/') && !p.startsWith('/downloads/')), cached.join(','));
  await context.close();
});
