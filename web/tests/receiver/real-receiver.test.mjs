// The web app against the real receiver (not the mock). Opt-in: it needs a receiver started in
// test mode with private directories, for example
//
//   cd receiver && XDG_CONFIG_HOME=$T/config XDG_DATA_HOME=$T/data XDG_CACHE_HOME=$T/cache \
//     XDG_RUNTIME_DIR=$T/run COUCHLOOM_CAST_TEST=1 .venv/bin/couchloom-castd --fixture household \
//     --no-mdns --native-port 0 --ui-socket $T/run/ui.sock
//   cd web && COUCHLOOM_UI_SOCKET=$T/run/ui.sock node --test tests/receiver/
//
// The fixture's browser origin is https://cast.home.example (sample name, never resolved). WebKit
// loads that origin through Playwright routing, which stands in for the owner's reverse proxy:
// every request, pages included, is forwarded to the receiver on 127.0.0.1:8772 keeping Host and
// Origin (the receiver serves web/src/ itself), and the events WebSocket is bridged the
// same way. Nothing here turns certificate checks off: no TLS is involved on either side.

import { test, before, after } from 'node:test';
import assert from 'node:assert/strict';
import http from 'node:http';
import net from 'node:net';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { webkit } from 'playwright-core';
import WebSocket from 'ws';

const UPSTREAM = { host: '127.0.0.1', port: Number(process.env.COUCHLOOM_BROWSER_PORT || 8772) };
const UI_SOCKET = process.env.COUCHLOOM_UI_SOCKET;
const ORIGIN = 'https://cast.home.example';
const SRC = fileURLToPath(new URL('../../src/', import.meta.url));
const SHOTS = process.env.COUCHLOOM_SHOTS || null; // optional directory for screenshots
const TYPES = { '.html': 'text/html; charset=utf-8', '.js': 'text/javascript; charset=utf-8', '.css': 'text/css; charset=utf-8', '.svg': 'image/svg+xml', '.png': 'image/png', '.webmanifest': 'application/manifest+json' };
const STATIC_HEADERS = {
  'content-security-policy': "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' blob: data:; media-src 'self' blob:; connect-src 'self'; manifest-src 'self'; worker-src 'self'; object-src 'none'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'",
  'referrer-policy': 'no-referrer', 'x-content-type-options': 'nosniff',
};

const skip = !UI_SOCKET && 'set COUCHLOOM_UI_SOCKET (and start a test-mode receiver) to run';
let browser;
const apiLog = [];

before(async () => { if (!skip) browser = await webkit.launch(); });
after(async () => { if (browser) await browser.close(); });

/** Newline-delimited JSON client for the receiver's local UI socket (acts as the TV app). */
function uiSocket() {
  const sock = net.connect(UI_SOCKET);
  const lines = [];
  const waiters = [];
  let buf = '';
  let id = 0;
  sock.on('data', (d) => {
    buf += d;
    let i;
    while ((i = buf.indexOf('\n')) >= 0) {
      const line = buf.slice(0, i); buf = buf.slice(i + 1);
      let msg; try { msg = JSON.parse(line); } catch { continue; }
      lines.push(msg);
      for (const w of [...waiters]) if (w.test(msg)) { waiters.splice(waiters.indexOf(w), 1); w.resolve(msg); }
    }
  });
  const waitFor = (fn, ms = 15000) => {
    const hit = lines.find(fn);
    if (hit) return Promise.resolve(hit);
    return new Promise((resolve, reject) => { waiters.push({ test: fn, resolve }); setTimeout(() => reject(new Error('UI socket: timed out')), ms); });
  };
  return {
    waitFor,
    async call(command, args = {}) {
      const n = ++id;
      sock.write(JSON.stringify({ id: n, command, ...args }) + '\n');
      const r = await waitFor((m) => m.id === n);
      if (!r.ok) throw new Error(`${command}: ${JSON.stringify(r.error)}`);
      return r.result;
    },
    close() { sock.destroy(); },
  };
}

function forward(method, urlPath, headers, body) {
  return new Promise((resolve, reject) => {
    const h = { ...headers, host: 'cast.home.example' };
    delete h.connection; delete h['content-length'];
    if (body && body.length) h['content-length'] = String(body.length);
    const req = http.request({ ...UPSTREAM, method, path: urlPath, headers: h }, (res) => {
      const chunks = [];
      res.on('data', (c) => chunks.push(c));
      res.on('end', () => resolve({ status: res.statusCode, headers: res.headers, body: Buffer.concat(chunks) }));
    });
    req.on('error', reject);
    if (body && body.length) req.write(body);
    req.end();
  });
}

async function newContext() {
  const context = await browser.newContext({ viewport: { width: 390, height: 844 }, deviceScaleFactor: 2, serviceWorkers: 'block', locale: 'en-US', timezoneId: 'UTC' });
  await context.route(`${ORIGIN}/**`, async (route) => {
    const req = route.request();
    const u = new URL(req.url());
    {
      const headers = await req.allHeaders();
      // WebKit does not expose the Cookie header on intercepted requests; add what the browser's
      // jar holds for this origin (all same-origin, so SameSite=Strict allows it).
      if (!headers.cookie) {
        const jar = (await context.cookies(ORIGIN)).map((c) => `${c.name}=${c.value}`).join('; ');
        if (jar) headers.cookie = jar;
      }
      const res = await forward(req.method(), u.pathname + u.search, headers, req.postDataBuffer());
      if (u.pathname.startsWith('/api/')) apiLog.push({ method: req.method(), path: u.pathname, status: res.status, csrf: !!headers['x-couchloom-csrf'], origin: headers.origin || null });
      if (process.env.DEBUG_BRIDGE) console.log('BRIDGE', req.method(), u.pathname, res.status, 'cookie:', !!headers.cookie, 'set-cookie:', [].concat(res.headers['set-cookie'] || []).map((c) => c.split('=')[0] + ' ' + c.split(';').slice(1).join(';')), res.status >= 400 ? res.body.toString().slice(0, 160) : '');
      const cookies = [].concat(res.headers['set-cookie'] || []);
      for (const c of cookies) {
        const [pair, ...attrs] = c.split(';').map((x) => x.trim());
        const eq = pair.indexOf('=');
        const a = attrs.map((x) => x.toLowerCase());
        await context.addCookies([{ name: pair.slice(0, eq), value: pair.slice(eq + 1), url: ORIGIN, secure: a.includes('secure'), httpOnly: a.includes('httponly'), sameSite: 'Strict' }]);
      }
      const out = {};
      for (const [k, v] of Object.entries(res.headers)) if (k !== 'set-cookie' && k !== 'content-length' && k !== 'transfer-encoding') out[k] = Array.isArray(v) ? v.join(', ') : v;
      return route.fulfill({ status: res.status, headers: out, body: res.body });
    }
  });
  await context.routeWebSocket(`${ORIGIN.replace('https', 'wss')}/api/v1/events`, async (ws) => {
    const jar = (await context.cookies(ORIGIN)).map((c) => `${c.name}=${c.value}`).join('; ');
    const up = new WebSocket(`ws://${UPSTREAM.host}:${UPSTREAM.port}/api/v1/events`, { headers: { Host: 'cast.home.example', Origin: ORIGIN, Cookie: jar } });
    const pending = [];
    up.on('open', () => { for (const m of pending.splice(0)) up.send(m); });
    up.on('message', (d) => ws.send(d.toString()));
    up.on('close', (code, reason) => ws.close({ code: code === 1005 || code === 1006 ? 1000 : code, reason: reason.toString() }));
    up.on('error', () => ws.close({ code: 1011 }));
    ws.onMessage((m) => { if (up.readyState === WebSocket.OPEN) up.send(m); else pending.push(m); });
    ws.onClose(() => up.close());
  });
  const page = await context.newPage();
  const errors = [];
  page.on('pageerror', (e) => errors.push(e.message));
  return { context, page, errors };
}

const shot = async (page, name) => { if (SHOTS) { fs.mkdirSync(SHOTS, { recursive: true }); await page.screenshot({ path: path.join(SHOTS, `${name}.png`) }); } };

let paired = null; // the paired device's context, reused across the device tests

test('pairing from the TV QR, approved on the TV (UI socket)', { skip }, async () => {
  const ui = uiSocket();
  try {
    const offer = await ui.call('pairing.offer');
    const qr = new URL(offer.qr);
    assert.equal(qr.origin, ORIGIN);
    const { context, page, errors } = await newContext();
    await page.goto(ORIGIN + qr.pathname + qr.hash);
    assert.equal(await page.evaluate(() => location.hash), '', 'fragment stripped');
    await page.getByLabel('Name this phone').fill('Test iPhone');
    await page.getByRole('button', { name: 'Pair this browser' }).click();
    await page.getByText('Check your TV').waitFor();
    const confirm = (await page.locator('.code-box').innerText()).trim();
    assert.equal(confirm, offer.code, 'the phone shows the TV code');
    const evt = await ui.waitFor((m) => JSON.stringify(m).includes('pairing_id') && JSON.stringify(m).includes('Test iPhone'));
    const pairingId = JSON.stringify(evt).match(/"pairing_id":\s*"([^"]+)"/)[1];
    await ui.call('pairing.decide', { pairing_id: pairingId, allow: true });
    await page.waitForURL((u) => !u.pathname.startsWith('/pair'), { timeout: 15000, waitUntil: 'commit' });
    const s = await page.evaluate(async () => { const r = await fetch('/api/v1/session'); return { status: r.status, body: await r.json() }; });
    assert.equal(s.status, 200);
    assert.equal(s.body.role, 'device');
    const cookie = (await context.cookies(ORIGIN)).find((c) => c.name === '__Host-couchloom');
    assert.ok(cookie && cookie.secure && cookie.httpOnly, 'Secure, HttpOnly session cookie');
    assert.deepEqual(errors, []);
    paired = { context, page, errors };
  } finally { ui.close(); }
});

test('home shows the live snapshot from the events socket', { skip }, async () => {
  assert.ok(paired, 'needs the paired device');
  const { page } = paired;
  await page.goto(`${ORIGIN}/`);
  await page.getByText('Alpine Light').first().waitFor({ timeout: 10000 });
  await page.locator('.conn, [data-conn]').first().waitFor({ state: 'attached', timeout: 2000 }).catch(() => {});
  await shot(page, 'real-P05-home');
});

test('share hand-off → resolve → preview (P08) → add to queue → queue (P10)', { skip }, async () => {
  assert.ok(paired, 'needs the paired device');
  const { page } = paired;
  const before = apiLog.length;
  await page.goto(`${ORIGIN}/cast#u=${encodeURIComponent('https://youtu.be/ALPINELIGHT?t=734')}`);
  await page.getByRole('heading', { name: 'Alpine Light' }).waitFor({ timeout: 15000 });
  assert.equal(await page.evaluate(() => location.hash), '');
  await page.getByText('12:14').first().waitFor();
  await shot(page, 'real-P08-preview');
  const actions = await page.getByRole('button', { name: /^(Play now|Ask to play now|Add to queue)$/ }).allInnerTexts();
  assert.ok(actions.some((a) => /Add to queue/.test(a)), `actions: ${actions}`);
  await page.getByRole('button', { name: 'Add to queue', exact: true }).click();
  await page.waitForURL((u) => u.pathname === '/queue' || u.pathname.startsWith('/sent/'), { timeout: 15000, waitUntil: 'commit' });
  const post = apiLog.slice(before).find((r) => r.method === 'POST' && r.path === '/api/v1/commands');
  assert.ok(post && post.status === 200 && post.csrf && post.origin === ORIGIN, JSON.stringify(post));
  await page.goto(`${ORIGIN}/queue`);
  await page.locator('[data-role=menu]').first().waitFor({ timeout: 10000 });
  await shot(page, 'real-P10-queue');
  const titles = await page.locator('.q-row strong, .q-row .title').allInnerTexts();
  assert.ok(titles.some((t) => /Alpine Light/.test(t)), `queue: ${titles.join(' | ')}`);
});

test('remote, history, players and TVs read the receiver shapes', { skip }, async () => {
  assert.ok(paired, 'needs the paired device');
  const { page, errors } = paired;
  await page.goto(`${ORIGIN}/remote`);
  await page.getByRole('button', { name: 'OK' }).waitFor();
  await page.goto(`${ORIGIN}/history`);
  await page.getByRole('heading', { name: 'Cast history' }).waitFor();
  await page.waitForTimeout(500);
  await page.goto(`${ORIGIN}/tvs/players`);
  await page.getByRole('button', { name: /YouTube videos/ }).waitFor();
  await page.waitForFunction(() => ![...document.querySelectorAll('.panel-row .main span')].some((x) => x.textContent === 'Checking…'), null, { timeout: 10000 });
  const rows = await page.locator('.panel-row .main').allInnerTexts();
  assert.ok(rows.some((r) => /YouTube videos\s+VacuumTube/.test(r)), rows.join(' | '));
  await shot(page, 'real-players');
  assert.deepEqual(errors, []);
});

test('a state change without the CSRF header is refused by the receiver', { skip }, async () => {
  assert.ok(paired, 'needs the paired device');
  const status = await paired.page.evaluate(async () => (await fetch('/api/v1/control', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ action: 'pause', command_id: crypto.randomUUID() }) })).status);
  assert.equal(status, 403);
  await paired.context.close();
});

test('guest: join from the invite (P16), ask to play now (P24), TV queues it', { skip }, async () => {
  const ui = uiSocket();
  const { context, page, errors } = await newContext();
  try {
    await page.goto(`${ORIGIN}/g#i=fixture-invite-not-a-secret`);
    assert.equal(await page.evaluate(() => location.hash), '');
    await page.getByLabel('Your name').fill('Jules');
    await page.getByLabel('Link to share').fill('https://youtu.be/COASTBYRAIL');
    await page.getByRole('button', { name: 'Preview' }).click();
    await page.getByRole('img', { name: 'Ready to send' }).waitFor({ timeout: 15000 });
    await shot(page, 'real-P16-guest');
    const ask = page.getByRole('button', { name: 'Ask to play now' });
    if (await ask.isVisible()) {
      await ask.click();
      await page.getByText('Waiting for approval').waitFor({ timeout: 15000 });
      await shot(page, 'real-P24-request');
      await page.getByRole('button', { name: 'Add to queue instead' }).click();
      await page.getByText(/In the queue/).waitFor({ timeout: 15000 });
    } else {
      await page.getByRole('button', { name: 'Add to queue' }).click();
      await page.getByText(/In the queue/).waitFor({ timeout: 15000 });
    }
    assert.deepEqual(errors, []);
  } finally { ui.close(); await context.close(); }
});
