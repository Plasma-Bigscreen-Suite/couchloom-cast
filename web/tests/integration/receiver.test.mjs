// The web app against the real receiver: couchloom-castd in test mode with the household fixture
// (see support/receiver.mjs). The app runs in happy-dom; its requests and events socket go to the
// receiver's browser listener on loopback with the fixture's Host and Origin. The local UI socket
// plays the TV: it shows pairing offers and approves or declines.
import { test, before, after, afterEach } from 'node:test';
import assert from 'node:assert/strict';
import { startReceiver, ORIGIN } from '../support/receiver.mjs';
import { CookieJar, rawRequest } from '../support/net.mjs';

let rx;
let ui;
let page;
const device = new CookieJar(); // the browser paired in the first test, reused after it
before(async () => { rx = await startReceiver(); ui = rx.ui(); });
after(async () => { if (ui) ui.close(); if (rx) await rx.stop(); });
afterEach(async () => { if (page) { assert.deepEqual(page.errors, [], 'no errors logged by the app'); await page.close(); } page = null; });

const apiCalls = (re) => page.log.filter((e) => re.test(`${e.method} ${e.path}`));

test('pairing from the TV code: the fragment is dropped, the TV approves, the phone is signed in', async () => {
  const offer = await ui.call('pairing.offer');
  const qr = new URL(offer.qr);
  assert.equal(qr.origin, ORIGIN);
  page = await rx.open(qr.pathname + qr.hash, { jar: device, ua: 'desktop' });
  assert.equal(page.window.location.hash, '', 'the offer left the address bar before any request');
  await page.at('/pair');
  await page.see('Living Room TV');
  await page.fill('#dev-name', 'Test laptop');
  await page.click('Pair this browser');
  await page.at('/pair/wait');
  await page.see('Check your TV');
  assert.equal(page.$('.code-box').textContent, offer.code, 'both screens show the same code');
  const evt = await ui.waitFor((m) => JSON.stringify(m).includes('pairing_id') && JSON.stringify(m).includes('Test laptop'));
  const pairingId = JSON.stringify(evt).match(/"pairing_id":\s*"([^"]+)"/)[1];
  await ui.call('pairing.decide', { pairing_id: pairingId, allow: true });
  await page.at('/', { timeout: 15000 });
  await page.see('Alpine Light', { timeout: 10000 });
  const attrs = device.attrs['__Host-couchloom'];
  assert.ok(attrs.includes('secure') && attrs.includes('httponly') && attrs.includes('samesite=strict'), attrs.join('; '));
  const start = apiCalls(/^POST \/api\/v1\/pair\/start$/)[0];
  assert.equal(start.status, 200);
  assert.equal(start.origin, ORIGIN);
  assert.ok(page.log.every((e) => !e.path.includes('fixture-offer')), 'the offer never went into a URL');
  await page.wait(() => page.$('button.room').dataset.conn === 'live', { message: 'events stream live' });
});

test('home and remote show the receiver snapshot; keys and transport reach the receiver', async () => {
  page = await rx.open('/', { jar: device });
  await page.see('Alpine Light', { timeout: 10000 });
  // A phone sees only its own history: this one is new, so there are no recent casts.
  await page.wait(() => apiCalls(/^GET \/api\/v1\/history$/).some((e) => e.status === 200), { message: 'history checked' });
  assert.equal(page.$('section[aria-labelledby=recent-h]').hidden, true);
  assert.match(page.$('a.now-card').getAttribute('aria-label'), /^Now playing: Alpine Light, VacuumTube/);
  await page.go('/remote');
  await page.wait(() => page.$('button.room') && page.$('button.room').dataset.conn === 'live');
  await page.click('OK');
  await page.wait(() => apiCalls(/^POST \/api\/v1\/remote$/).some((e) => e.status === 200), { message: 'the OK key' });
  const pause = await page.find(/^(Pause|Play)$/);
  const label = pause.getAttribute('aria-label');
  pause.click();
  await page.wait(() => apiCalls(/^POST \/api\/v1\/control$/).some((e) => e.status === 200), { message: 'control accepted' });
  assert.ok(apiCalls(/^POST /).every((e) => e.csrf && e.origin === ORIGIN), 'every change carries the CSRF header and the origin');
  await page.wait(() => page.$('.transport .round.mint').getAttribute('aria-label') !== label, { message: 'the stream reports the new state', timeout: 10000 });
});

test('shared link hand-off: resolve, preview with the time in the link, add to the queue', async () => {
  page = await rx.open(`/cast#u=${encodeURIComponent('https://youtu.be/ALPINELIGHT?t=734')}`, { jar: device });
  assert.equal(page.window.location.hash, '');
  await page.at('/preview');
  await page.see('Alpine Light', { timeout: 15000 });
  await page.see('Start at 12:14');
  await page.click('Add to queue');
  await page.at(/^\/(queue|sent\/.+)$/, { timeout: 15000 });
  const post = apiCalls(/^POST \/api\/v1\/commands$/)[0];
  assert.equal(post.status, 200);
  await page.go('/queue');
  await page.wait(() => page.$$('.q-row strong').some((s) => s.textContent === 'Alpine Light'), { message: 'the new queue item', timeout: 10000 });
});

test('history, default players and your TVs read the receiver shapes', async () => {
  page = await rx.open('/history', { jar: device });
  await page.see('Cast history');
  await page.wait(() => !page.$('.skeleton'), { message: 'history loaded' });
  assert.equal(apiCalls(/^GET \/api\/v1\/history$/)[0].status, 200);
  await page.go('/tvs/players');
  await page.wait(() => !page.text().includes('Checking…'), { message: 'players loaded', timeout: 10000 });
  const rows = page.$$('.panel-row .main').map((m) => m.textContent);
  assert.ok(rows.includes('YouTube videosVacuumTube'), rows.join(' | '));
  await page.go('/tvs');
  await page.see('Paired TVs');
  await page.see('Wake TV when casting');
});

test('a change without the CSRF header, or from another origin, is refused by the receiver', async () => {
  const cookie = device.header();
  const body = Buffer.from(JSON.stringify({ action: 'pause', command_id: '0b0b0b0b-0000-4000-8000-000000000000' }));
  const headers = { host: 'cast.home.example', cookie, 'content-type': 'application/json' };
  const noCsrf = await rawRequest(rx.upstream, { method: 'POST', path: '/api/v1/control', headers: { ...headers, origin: ORIGIN }, body });
  assert.equal(noCsrf.status, 403);
  const elsewhere = await rawRequest(rx.upstream, { method: 'POST', path: '/api/v1/control', headers: { ...headers, origin: 'https://evil.example' }, body });
  assert.equal(elsewhere.status, 403);
});

test('guest: join from the invite, ask to play now, then add it to the queue instead', async () => {
  page = await rx.open('/g#i=fixture-invite-not-a-secret');
  assert.equal(page.window.location.hash, '');
  await page.see('Join the queue or ask to play something now.');
  await page.fill('#g-name', 'Jules');
  await page.fill('#g-link', 'https://youtu.be/COASTBYRAIL');
  await page.click('Preview');
  await page.wait(() => page.$('[aria-label="Ready to send"]'), { message: 'the preview', timeout: 15000 });
  const ask = page.control('Ask to play now');
  if (!ask.hidden) {
    ask.click();
    await page.at(/^\/g\/request\//, { timeout: 15000 });
    await page.see('Waiting for approval', { timeout: 15000 });
    await page.click('Add to queue instead');
  } else {
    await page.click('Add to queue');
    await page.at(/^\/g\/request\//, { timeout: 15000 });
  }
  await page.see('In the queue', { timeout: 15000 });
  assert.equal(apiCalls(/^POST \/api\/v1\/guest\/join$/)[0].status, 200);
  // A guest sees no remote.
  await page.go('/remote');
  await page.at('/g');
});

test('pairing with the typed code, declined on the TV: nothing is paired', async () => {
  const offer = await ui.call('pairing.offer');
  page = await rx.open('/connect/code', { ua: 'android' });
  await page.see('Pairing with Living Room TV');
  await page.fill('#pair-code', offer.code.toLowerCase());
  assert.equal(page.$('#pair-code').value, offer.code);
  await page.fill('#dev-name', 'Borrowed phone');
  await page.click('Pair');
  await page.at('/pair/wait');
  const evt = await ui.waitFor((m) => JSON.stringify(m).includes('Borrowed phone'));
  const pairingId = JSON.stringify(evt).match(/"pairing_id":\s*"([^"]+)"/)[1];
  await ui.call('pairing.decide', { pairing_id: pairingId, allow: false });
  await page.see('Living Room TV declined this phone. Nothing was paired.', { timeout: 15000 });
  assert.equal(page.jar.header(), '', 'no session cookie');
  assert.equal(apiCalls(/^POST \/api\/v1\/pair\/start$/)[0].status, 200);
});

test('signing out forgets this browser on the receiver', async () => {
  page = await rx.open('/more', { jar: device });
  await page.see('Sign out of this TV');
  await page.click('Sign out of this TV');
  await page.click(await page.find('Sign out', page.dialog()));
  await page.at('/setup');
  assert.equal(apiCalls(/^DELETE \/api\/v1\/session$/)[0].status, 200);
  const res = await rawRequest(rx.upstream, { path: '/api/v1/session', headers: { host: 'cast.home.example', cookie: `__Host-couchloom=${'x'}` } });
  assert.equal(res.status, 401);
  assert.equal(device.header(), '', 'the receiver cleared the cookie');
});
