// app.js and router.js: hand-off routing on load, route guards, the events stream's effect on the
// app (revocation, reconnects, command events), history navigation and the error screen. The app
// runs in happy-dom against the mock receiver over HTTP and WebSocket on loopback.
import { test, before, after, afterEach } from 'node:test';
import assert from 'node:assert/strict';
import { startMock, openMockApp, calls } from '../support/mock-app.mjs';
import { tick } from '../support/dom.mjs';

let mock;
let page;
before(async () => { mock = await startMock(); });
after(async () => { await mock.close(); });
afterEach(async () => { if (page) await page.close(); page = null; });

const TV = '5a1e7c1e-0000-4000-8000-00000000c457';
const OFFER = 'fixture-offer-not-a-secret';
const PIN = 'p1nFixtureOnly0000000000000000000000000000w';

test('the pairing QR opens iPhone setup on an iPhone, with the fragment gone before any request', async () => {
  page = await openMockApp(mock, { role: 'none', path: `/pair#v=1&tv=${TV}&pin=${PIN}&o=${OFFER}`, ua: 'iphone' });
  await page.at('/setup/iphone');
  assert.equal(page.window.location.hash, '');
  assert.equal(page.document.title, 'iPhone setup · Couchloom Cast');
  // The fragment never reached the receiver.
  assert.ok(mock.requestLog.every((r) => !r.path.includes(OFFER)));
  // Open web remote goes to the pairing screen with the offer kept in memory.
  await page.click('Open web remote');
  await page.at('/pair');
  await page.see('Pair this browser to cast and use the remote.');
});

test('the pairing QR opens setup on Android and the pairing screen on a desktop browser', async () => {
  page = await openMockApp(mock, { role: 'none', path: `/pair#v=1&tv=${TV}&o=${OFFER}`, ua: 'android' });
  await page.at('/setup');
  await page.see('Cast from your phone');
  await page.close();
  page = await openMockApp(mock, { role: 'none', path: `/pair#v=1&tv=${TV}&o=${OFFER}`, ua: 'desktop' });
  await page.at('/pair');
  await page.see('Living Room TV');
  assert.ok(page.control('Pair this browser'));
});

test('a damaged pairing link explains itself; a paired phone without an offer goes home', async () => {
  page = await openMockApp(mock, { role: 'none', path: '/pair#v=2&tv=x', ua: 'iphone' });
  await page.at('/pair');
  await page.see('Scan a fresh code');
  await page.see('That code link is damaged, expired or from a different version.');
  await page.close();
  page = await openMockApp(mock, { role: 'device', path: '/pair' });
  await page.at('/');
  await page.see('Send to TV');
});

test('the guest QR opens the guest screen; the cast hand-off routes by who is signed in', async () => {
  page = await openMockApp(mock, { role: 'none', path: '/g#i=fixture-invite-not-a-secret' });
  await page.at('/g');
  await page.see('Join the queue or ask to play something now.');
  await page.close();

  const shared = encodeURIComponent('https://youtu.be/ALPINELIGHT?t=734');
  page = await openMockApp(mock, { role: 'none', path: `/cast#u=${shared}` });
  await page.at('/setup');
  await page.see('Your shared link is waiting.');
  assert.deepEqual(JSON.parse(page.window.sessionStorage.getItem('couchloom.pending.v1')).url, 'https://youtu.be/ALPINELIGHT?t=734');
  await page.close();

  page = await openMockApp(mock, { role: 'guest', path: `/cast#u=${shared}` });
  await page.at('/g');
  // A joined guest with a waiting link gets its preview straight away.
  await page.see('Starts at 12:14 (time in the link)');
  await page.close();

  page = await openMockApp(mock, { role: 'device', path: `/cast#u=${shared}&a=queue` });
  await page.at('/preview');
  await page.see('Alpine Light');
  const buttons = page.$$('.bottom-actions button').map((b) => b.textContent);
  assert.deepEqual(buttons, ['Add to queue', 'Play now'], 'the queue Shortcut puts Add to queue first');
  await page.close();

  page = await openMockApp(mock, { role: 'device', path: '/cast#u=Nothing%20to%20see' });
  await page.at('/cast');
  await page.see('The shared text did not contain a web link.');
});

test('route guards: no session goes to setup, a guest stays on guest pages, unknown paths say so', async () => {
  page = await openMockApp(mock, { role: 'none', path: '/queue' });
  await page.at('/setup');
  await page.close();
  page = await openMockApp(mock, { role: 'none', path: '/preview' });
  await page.at('/setup');
  await page.close();
  page = await openMockApp(mock, { role: 'guest', path: '/' });
  await page.at('/g');
  await page.go('/remote');
  await page.at('/g');
  await page.close();
  page = await openMockApp(mock, { role: 'device', path: '/no/such/page/' });
  await page.see('This page does not exist in Couchloom Cast.');
  assert.equal(page.document.title, 'Not found · Couchloom Cast');
  assert.equal(page.$('#tabbar').hidden, true);
  await page.click('Go home');
  await page.at('/');
});

test('the TV not answering on load: setup says so and Retry reloads', async () => {
  page = await openMockApp(mock, { role: 'none', path: '/setup', scenario: { fail: { 'GET /api/v1/info': { status: 503, code: 'unavailable' } } } });
  await page.see('The TV is not answering at this address.');
  page.control('Retry').click();
  assert.equal(page.window.reloads, 1);
});

test('a network failure while loading the session counts as signed out', async () => {
  page = await openMockApp(mock, { role: 'device', path: '/', beforeBoot: (w) => { w.fetch.fail = (e) => e.path === '/api/v1/session'; } });
  await page.at('/setup');
});

test('the service worker is registered on a secure origin; a refused registration is harmless', async () => {
  const registered = [];
  const sw = { register: (url, o) => { registered.push([url, o.scope]); return Promise.reject(new Error('denied')); } };
  page = await openMockApp(mock, { role: 'device', path: '/help', serviceWorker: sw });
  await page.see('Why do I pair this browser?');
  assert.deepEqual(registered, [['/sw.js', '/']]);
});

test('in-app links use the router; modified clicks, other origins and prevented clicks do not', async () => {
  page = await openMockApp(mock, { role: 'device', path: '/' });
  await page.see('Send to TV');
  // Record what reached the window and keep the shim from following links by itself.
  const seen = [];
  page.window.addEventListener('click', (e) => { seen.push(e.defaultPrevented); e.preventDefault(); });
  const tabs = () => page.$$('#tabbar a');
  const queue = tabs()[2];
  queue.dispatchEvent(new page.window.MouseEvent('click', { bubbles: true, cancelable: true, metaKey: true }));
  await tick();
  assert.equal(page.path, '/', 'a cmd-click is left to the browser');
  assert.deepEqual(seen, [false]);
  const prevented = new page.window.MouseEvent('click', { bubbles: true, cancelable: true });
  prevented.preventDefault();
  queue.dispatchEvent(prevented);
  assert.equal(page.path, '/');
  const away = page.document.createElement('a');
  away.href = 'https://bedroom.home.example/'; away.setAttribute('data-nav', '');
  page.document.body.append(away);
  away.dispatchEvent(new page.window.MouseEvent('click', { bubbles: true, cancelable: true }));
  assert.equal(seen.at(-1), false, 'another origin is a normal link');
  away.remove();
  queue.dispatchEvent(new page.window.MouseEvent('click', { bubbles: true, cancelable: true }));
  assert.equal(seen.at(-1), true, 'the router took the click');
  await page.at('/queue');
  assert.equal(page.document.title, 'Shared queue · Couchloom Cast');
  assert.equal(tabs()[2].getAttribute('aria-current'), 'page');
  // The same path again renders in place; Back returns along the app's own history.
  await page.go('/queue');
  assert.equal(page.path, '/queue');
  await page.go('/history');
  await page.at('/history');
  await page.click('Back');
  await page.at('/queue');
  // Back with no earlier entry from this app goes up to the fallback instead.
  await page.close();
  page = await openMockApp(mock, { role: 'device', path: '/history' });
  await page.see('Cast history');
  await page.click('Back');
  await page.at('/more');
});

test('a screen that fails to render shows the error screen and logs it', async () => {
  page = await openMockApp(mock, { role: 'device', path: '/cast', scenario: { resolve: { preview_id: 'pv-empty', candidates: [], ambiguous: false, problem: null } } });
  await page.fill('#link', 'https://youtu.be/NOTHING');
  await page.click('Preview on phone');
  await page.see('No match was found.');
  // The player picker needs a candidate; opening it by address cannot show anything.
  await page.go('/open-with');
  await page.see('Something went wrong');
  await page.see('This screen could not be shown. Go back and try again.');
  assert.equal(page.errors.length, 1);
  assert.match(page.errors[0], /TypeError/);
  page.errors.length = 0;
});

test('events: a revoked session signs out; the unauthorized close too; a dropped socket reconnects', async () => {
  page = await openMockApp(mock, { role: 'device', path: '/remote' });
  await page.see('Living Room TV');
  await page.wait(() => page.$('button.room').dataset.conn === 'live', { message: 'live 1' });
  // A lost connection shows the banner and announces the reconnect.
  const ws = [...page.WS.open][0];
  ws.drop();
  await page.wait(() => page.$('button.room').dataset.conn === 'offline', { message: 'offline' });
  await page.see('Living Room TV is not answering. Reconnecting…');
  await page.wait(() => page.announced() === 'Lost connection to Living Room TV. Reconnecting.', { message: 'announce lost' });
  page.window.dispatchEvent(new page.window.Event('online'));
  await page.wait(() => page.$('button.room').dataset.conn === 'live', { message: 'live 2' });
  await page.wait(() => page.announced() === 'Connected to Living Room TV.', { message: 'announce connected ' + page.announced() });
  // The TV revoking this phone signs it out.
  mock.bump('revoked', {});
  await page.wait(() => page.$('button.room').dataset.conn === 'connecting' || page.$('button.room').getAttribute('aria-label').includes('Signed out'));
  await page.go('/queue');
  await page.at('/setup');
});

test('events: a 4401 close signs out; visibility brings a signed-in page back online', async () => {
  page = await openMockApp(mock, { role: 'device', path: '/remote' });
  await page.wait(() => page.$('button.room') && page.$('button.room').dataset.conn === 'live');
  [...page.WS.open][0].drop();
  await page.wait(() => page.$('button.room').dataset.conn === 'offline');
  Object.defineProperty(page.document, 'visibilityState', { value: 'visible', configurable: true });
  page.document.dispatchEvent(new page.window.Event('visibilitychange'));
  await page.wait(() => page.$('button.room').dataset.conn === 'live');
  [...page.WS.open][0].serverClose(4401);
  await page.wait(() => page.$('button.room').getAttribute('aria-label').includes('Signed out'));
  await page.go('/queue');
  await page.at('/setup');
});

test('after a reconnect, casts with an unknown outcome are checked with the receiver', async () => {
  page = await openMockApp(mock, { role: 'device', path: '/cast' });
  await page.wait(() => page.$('button.room') && page.$('button.room').dataset.conn === 'live', { message: 'live' });
  await page.fill('#link', 'https://youtu.be/ALPINELIGHT');
  await page.click('Preview on phone');
  await page.find('Play now');
  // The network drops while sending: neither the POST nor the check gets through.
  page.fetch.fail = (e) => e.path.startsWith('/api/v1/commands');
  await page.click('Play now');
  await page.at('/offline');
  const id = new URLSearchParams(page.window.location.search).get('cmd');
  await page.see('Unconfirmed');
  page.fetch.fail = null;
  // The stream drops and comes back: the app asks the receiver before anything else.
  [...page.WS.open][0].drop();
  await page.wait(() => calls(mock, new RegExp(`^GET /api/v1/commands/${id}$`)).length > 0, { message: 'reconcile request' });
  assert.equal(calls(mock, /^POST \/api\/v1\/commands$/).length, 0, 'never sent by the reconnect');
});

test('a command event from the stream updates the matching cast', async () => {
  page = await openMockApp(mock, { role: 'device', path: '/cast', scenario: { interrupt: 'ask' } });
  await page.fill('#link', 'https://youtu.be/ALPINELIGHT');
  await page.click('Preview on phone');
  await page.click('Ask to play now');
  await page.at(/^\/sent\//);
  await page.see('Waiting for approval');
  const res = await fetch(`${mock.url}/__mock/decide`, { method: 'POST', body: JSON.stringify({ status: 'declined' }) });
  assert.equal(res.status, 200);
  await page.see('The TV declined this request.');
  assert.ok(page.control('Send something else'));
});
