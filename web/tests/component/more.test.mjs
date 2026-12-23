// P21 More, P11 cast history, P12 your TVs with default players and P19 mirroring
// (screens/more.js): the app in happy-dom against the mock receiver on loopback.
import { test, before, after, afterEach } from 'node:test';
import assert from 'node:assert/strict';
import { startMock, openMockApp, calls } from '../support/mock-app.mjs';
import { tick } from '../support/dom.mjs';
import { normalizePlayers } from '../../src/js/screens/more.js';

let mock;
let page;
before(async () => { mock = await startMock(); });
after(async () => { await mock.close(); });
afterEach(async () => { if (page) await page.close(); page = null; });

const BEDROOM = JSON.stringify([{ origin: 'https://bedroom.home.example', name: 'Bedroom TV' }]);
const lastToast = () => page.toasts().at(-1);
async function confirm(label) {
  const b = await page.wait(() => [...page.document.querySelectorAll('dialog[role=alertdialog] button')].find((x) => x.textContent === label), { message: `confirm ${label}` });
  b.click();
  await tick();
}
async function menu(name) {
  const b = await page.wait(() => page.dialog() && page.control(name, page.dialog()), { message: `menu item ${name}` });
  b.click();
  await tick();
}
/** Answer one GET path in the page's network with a fixed JSON body (shapes the mock never sends). */
const answer = (path, body) => (w) => {
  const real = w.fetch;
  w.fetch = async (u, o = {}) => (new URL(String(u), w.location.href).pathname === path && (o.method || 'GET') === 'GET'
    ? { ok: true, status: 200, statusText: 'OK', text: async () => JSON.stringify(body) } : real(u, o));
};

test('More lists TVs, history and help, and the private session switch talks to the TV', async () => {
  page = await openMockApp(mock, { path: '/more', local: { 'couchloom.tvs.v1': BEDROOM }, ua: 'iphone' });
  await page.see('Privacy & controls');
  const rows = page.$$('ul.panel-list a.panel-row').map((a) => [a.getAttribute('href'), a.textContent]);
  assert.deepEqual(rows, [
    ['/tvs', 'Your TVsLiving Room TV and 1 more'], ['/history', 'Cast history'], ['/mirror', 'Mirror screen'],
    ['/setup/iphone', 'Phone setup & shortcutsShare sheet Shortcut and Home Screen'], ['/help', 'How it works'],
  ]);
  const sw = page.$('#private');
  assert.equal(sw.checked, false);
  sw.checked = true;
  sw.dispatchEvent(new page.window.Event('change'));
  await page.wait(() => page.announced() === 'Private session on. New casts stay out of history.', { message: 'private on' });
  assert.equal(calls(mock, /^PUT \/api\/v1\/session\/private$/).length, 1);
  sw.checked = false;
  sw.dispatchEvent(new page.window.Event('change'));
  await page.wait(() => page.announced() === 'Private session off.', { message: 'private off' });
  mock.scenario().fail = { 'PUT /api/v1/session/private': { status: 403, code: 'forbidden', once: true } };
  sw.checked = true;
  sw.dispatchEvent(new page.window.Event('change'));
  await page.wait(() => lastToast() === 'The TV does not allow this from your phone.', { message: 'refused' });
  assert.equal(sw.checked, false, 'the switch goes back');
});

test('More without history permission and on Android; private set before the stream arrives', async () => {
  page = await openMockApp(mock, { path: '/more', scenario: { historyEnabled: false }, ua: 'android', beforeBoot: (w) => { w.WebSocket.refuse = true; } });
  await page.see('Privacy & controls');
  const rows = page.$$('ul.panel-list a.panel-row').map((a) => a.textContent);
  assert.deepEqual(rows, ['Your TVsLiving Room TV', 'Mirror screen', 'Phone setup & shortcuts', 'How it works']);
  const sw = page.$('#private');
  sw.checked = true;
  sw.dispatchEvent(new page.window.Event('change'));
  await page.wait(() => page.announced() === 'Private session on. New casts stay out of history.');
});

test('signing out asks first, then forgets this browser and goes to setup', async () => {
  page = await openMockApp(mock, { path: '/more' });
  await page.click('Sign out of this TV');
  await page.see('This browser stops controlling the TV.');
  await confirm('Cancel');
  assert.equal(page.path, '/more');
  await page.click('Sign out of this TV');
  await confirm('Sign out');
  await page.at('/setup');
  assert.equal(calls(mock, /^DELETE \/api\/v1\/session$/).length, 1);
  assert.equal(page.jar.header(), '', 'the receiver cleared the cookie');
});

test('history: grouped by day, private items hidden, options, replay, remove and clear', async () => {
  mock.reset();
  mock.history().push({ history_id: 'h5', at: '2026-12-21T10:00:00', title: 'Secret', player: 'VacuumTube', private: true });
  page = await openMockApp(mock, { path: '/history', reset: false });
  await page.wait(() => page.$$('.history-list li').length === 4, { message: 'four items' });
  assert.equal(page.$$('section h2.eyebrow').length, 2, 'two days');
  assert.ok(!page.text().includes('Secret'));
  for (const s of page.$$('section[aria-labelledby]')) assert.ok(page.document.getElementById(s.getAttribute('aria-labelledby')));
  const clear = page.control('Clear all');
  assert.equal(clear.disabled, false);
  await page.click(/^Alpine Light, VacuumTube .*\. Options$/);
  await menu('Replay (opens a preview first)');
  await page.at('/preview');
  await page.see('Alpine Light');
  await page.close();

  page = await openMockApp(mock, { path: '/history', reset: false });
  await page.wait(() => page.$$('.history-list li').length === 4);
  await page.click(/^Violet Hour, .*Options$/);
  await menu('Remove from history');
  await page.wait(() => page.$$('.history-list li').length === 3, { message: 'removed' });
  await page.wait(() => page.announced() === 'Violet Hour removed from history', { message: 'announced' });
  mock.scenario().fail = { 'DELETE /api/v1/history/h4': { status: 404, code: 'not_found', once: true } };
  await page.click(/^A day at the beach, .*Options$/);
  await menu('Remove from history');
  await page.wait(() => lastToast() === 'That is no longer on the TV.');
  assert.equal(page.$$('.history-list li').length, 3);
  await page.click('Replay Italian summer');
  await page.at('/preview');
  await page.go('/history');
  await page.wait(() => page.$$('.history-list li').length === 3);
  await page.click('Clear all');
  await confirm('Cancel');
  mock.scenario().fail = { 'DELETE /api/v1/history': { status: 503, code: 'unavailable', once: true } };
  await page.click('Clear all');
  await confirm('Clear all');
  await page.wait(() => lastToast() === 'The TV cannot do this right now.');
  await page.click('Clear all');
  await confirm('Clear all');
  await page.wait(() => lastToast() === 'History cleared');
  await page.see('No casts yet');
  assert.equal(page.control('Clear all').disabled, true);
  // The private switch is here too.
  const sw = page.$('#private-h');
  sw.checked = true;
  sw.dispatchEvent(new page.window.Event('change'));
  await page.wait(() => page.announced() === 'Private session on. New casts stay out of history.');
});

test('history: off by the owner, refused, unavailable, or failing', async () => {
  page = await openMockApp(mock, { path: '/history', beforeBoot: answer('/api/v1/history', { enabled: false }) });
  await page.see('History is off');
  await page.see('The TV owner can turn on cast history in TV preferences.');
  await page.close();
  page = await openMockApp(mock, { path: '/history', scenario: { historyEnabled: false } });
  await page.see('History is off');
  await page.close();
  page = await openMockApp(mock, { path: '/history', scenario: { fail: { 'GET /api/v1/history': { status: 503, code: 'unavailable' } } } });
  await page.see('History is off');
  await page.close();
  page = await openMockApp(mock, { path: '/history', scenario: { fail: { 'GET /api/v1/history': { status: 500, code: 'internal' } } } });
  await page.see('History is not available');
  await page.see('Something went wrong on the TV.');
  await page.close();
  page = await openMockApp(mock, { path: '/history', beforeBoot: answer('/api/v1/history', { history: [] }) });
  await page.see('No casts yet');
  await page.close();
  page = await openMockApp(mock, { path: '/history', beforeBoot: answer('/api/v1/history', null) });
  await page.see('No casts yet');
});

test('your TVs: this TV, the others, forgetting them, and whether this phone can wake the TV', async () => {
  page = await openMockApp(mock, { path: '/tvs', local: { 'couchloom.tvs.v1': BEDROOM } });
  await page.see('Paired TVs');
  await page.see('Allowed for this phone');
  assert.equal(page.$('.panel-row.selected .main span').textContent, 'Connected · This address');
  const other = page.$('a.panel-row[href="https://bedroom.home.example/"]');
  assert.equal(other.textContent, 'Bedroom TVOpens its own page');
  assert.ok(page.$('svg[aria-label=Allowed]'));
  mock.bump('permissions', { permissions: { wake: false } });
  await page.see('Ask the TV owner to allow it');
  assert.ok(page.$('svg[aria-label="Not allowed"]'));
  mock.snap().receiver.cec = { connected: false };
  mock.bump('receiver', mock.snap().receiver);
  await page.see('HDMI-CEC is not connected on this TV');
  await page.click('Forget other TVs on this phone');
  await confirm('Cancel');
  assert.ok(page.$('a.panel-row[href="https://bedroom.home.example/"]'));
  await page.click('Forget other TVs on this phone');
  await confirm('Forget');
  await page.wait(() => !page.$('a.panel-row[href="https://bedroom.home.example/"]'), { message: 'forgotten' });
  assert.equal(page.control('Forget other TVs on this phone'), null);
  assert.ok(!page.window.localStorage.getItem('couchloom.tvs.v1').includes('bedroom'));
});

test('your TVs before the first snapshot says it is checking', async () => {
  page = await openMockApp(mock, { path: '/tvs', beforeBoot: (w) => { w.WebSocket.refuse = true; } });
  await page.see('Checking…');
});

test('default players: the current app per kind of link, and changing it', async () => {
  page = await openMockApp(mock, { path: '/tvs/players' });
  await page.wait(() => page.$$('.panel-row').length === 5 && !page.text().includes('Checking…'), { message: 'all loaded' });
  const rows = page.$$('.panel-row .main').map((m) => m.textContent);
  assert.deepEqual(rows, ['YouTube videosVacuumTube', 'Movies and seriesStremio TV', 'MusicCouchside', 'Streams and video linksVideo player', 'Web pagesWeb browser']);
  await page.click(/^YouTube videos/);
  const choices = [...page.dialog().querySelectorAll('.menu-list button')].map((b) => b.textContent);
  assert.deepEqual(choices, ['VacuumTube', 'Web browser (opens the page only)']);
  await menu('Web browser (opens the page only)');
  await page.wait(() => lastToast() === 'Web browser opens youtube videos', { message: 'default changed' });
  assert.equal(page.$$('.panel-row .main span')[0].textContent, 'Web browser');
  mock.scenario().fail = { 'PUT /api/v1/players/default': { status: 403, code: 'forbidden', once: true } };
  await page.click(/^Music/);
  await menu('Couchside');
  await page.wait(() => lastToast() === 'The TV does not allow this from your phone.');
  await page.click('Back');
  await page.at('/tvs');
});

test('default players: none, one, several without a default, and a failed check', async () => {
  const shapes = {
    youtube_video: { players: [] },
    movie: { players: [{ id: 'stremio', name: 'Stremio TV' }] },
    music_track: { players: [{ id: 'a', name: 'Couchside' }, { id: 'b', name: 'Web browser', verified: false }] },
  };
  page = await openMockApp(mock, {
    path: '/tvs/players',
    scenario: { fail: { 'GET /api/v1/players': { status: 503, code: 'unavailable' } } },
    beforeBoot: (w) => {
      const real = w.fetch;
      w.fetch = async (u, o = {}) => {
        const url = new URL(String(u), w.location.href);
        const body = url.pathname === '/api/v1/players' && shapes[url.searchParams.get('type')];
        return body ? { ok: true, status: 200, statusText: 'OK', text: async () => JSON.stringify(body) } : real(u, o);
      };
    },
  });
  await page.wait(() => page.$$('.panel-row').length === 5 && !page.text().includes('Checking…'), { message: 'all answered' });
  const rows = page.$$('.panel-row .main').map((m) => m.textContent);
  assert.deepEqual(rows, ['YouTube videosNo compatible app on this TV', 'Movies and seriesStremio TV', 'MusicAsk each time',
    'Streams and video linksThe TV cannot do this right now.', 'Web pagesThe TV cannot do this right now.']);
  await page.click(/^YouTube videos/);
  assert.ok(page.dialog().textContent.includes('No installed app on this TV can open this.'));
});

test('normalizePlayers keeps installed, compatible players and marks the default', () => {
  assert.deepEqual(normalizePlayers(null, 'movie'), []);
  const r = {
    defaults: { movie: 'stremio' },
    players: [
      { id: 'stremio', media_types: ['movie'] },
      { id: 'old', installed: false },
      { id: 'yt', media_types: ['youtube_video'] },
      { id: 'any' },
      { id: 'fixed', default: false, default_for: ['movie'] },
      { id: 'listed', default_for: ['movie'] },
    ],
  };
  assert.deepEqual(normalizePlayers(r, 'movie').map((p) => [p.id, p.default]), [['stremio', true], ['any', false], ['fixed', false], ['listed', true]]);
});

test('mirror on iPhone: AirPlay steps when reachable, the reason when not', async () => {
  page = await openMockApp(mock, { path: '/mirror', ua: 'iphone' });
  await page.see('Screen Mirroring');
  await page.see('For sound only, use the AirPlay button in the music app and choose Living Room TV.');
  await page.see('If the TV shows a code, type it on your iPhone.');
  await page.see('AirPlay in the YouTube app sends its video.');
  await page.see('Mirroring cannot start from Safari');
  await page.see('Turn on a Focus or Do Not Disturb first.');
  await page.close();
  // The snapshot's view of AirPlay wins over the address info once it has arrived.
  mock.reset();
  mock.snap().receiver.airplay = { enabled: true, reachable: false, name: null };
  page = await openMockApp(mock, { path: '/tvs', ua: 'iphone', reset: false });
  await page.see('Allowed for this phone');
  await page.go('/mirror');
  await page.see('AirPlay on Living Room TV is turned on but not reachable right now.');
  await page.close();
  mock.reset({ info: { artwork: true, shortcut: false, apk: true, airplay: false } });
  mock.snap().receiver = { ...mock.snap().receiver };
  delete mock.snap().receiver.airplay;
  page = await openMockApp(mock, { path: '/mirror', ua: 'iphone', reset: false });
  await page.see('AirPlay is turned off on Living Room TV.');
});

test('mirror on iPhone: who may use AirPlay, and a TV without it', async () => {
  const open = async (airplay) => {
    mock.reset();
    mock.snap().receiver.airplay = { enabled: true, reachable: true, name: 'Living Room TV', available: true, ...airplay };
    page = await openMockApp(mock, { path: '/tvs', ua: 'iphone', reset: false });
    await page.see('Allowed for this phone');
    await page.go('/mirror');
  };
  await open({ access: 'password' });
  await page.see('Type the AirPlay password the TV owner chose.');
  await page.close();
  await open({ access: 'anyone' });
  await page.see('Stop Mirroring');
  assert.ok(!page.text().includes('If the TV shows a code') && !page.text().includes('AirPlay password'));
  await page.close();
  await open({ available: false, enabled: false, reachable: false });
  await page.see('AirPlay is not installed on Living Room TV.');
});

test('mirror on Android and in a desktop browser', async () => {
  page = await openMockApp(mock, { path: '/mirror', ua: 'android' });
  await page.see('Mirroring from Android needs the Couchloom Cast app');
  await page.see('Your device asks for permission.');
  assert.ok(page.control('Get the Android app'));
  await page.close();
  page = await openMockApp(mock, { path: '/mirror', ua: 'desktop' });
  await page.see('This browser cannot mirror its screen to the TV.');
  await page.click('Close');
  await page.at('/more');
});
