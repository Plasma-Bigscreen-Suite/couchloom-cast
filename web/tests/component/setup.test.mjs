// Setup and pairing (screens/setup.js): P01 landing with the Android app sheet, P03 iPhone setup,
// the Shortcut guide, P02 finding a TV, code entry, the pairing offer and P04 waiting for the TV,
// help and not found. The app runs in happy-dom against the mock receiver on loopback.
import { test, before, after, afterEach } from 'node:test';
import assert from 'node:assert/strict';
import { startMock, openMockApp, calls } from '../support/mock-app.mjs';
import { formatCode } from '../../src/js/screens/setup.js';

let mock;
let page;
before(async () => { mock = await startMock(); });
after(async () => { await mock.close(); });
afterEach(async () => { if (page) await page.close(); page = null; });

const TV = '5a1e7c1e-0000-4000-8000-00000000c457';
const OFFER = 'fixture-offer-not-a-secret';

test('landing: room picture, the Android app sheet with its checks, and the browser path', async () => {
  page = await openMockApp(mock, { role: 'none', path: '/setup', ua: 'iphone' });
  await page.see('Cast from your phone');
  assert.equal(page.$('.art.hero img').getAttribute('src'), '/api/v1/art/alpine-light.jpg');
  assert.equal(page.$('.art.hero .badge').textContent, 'Living Room TV');
  assert.equal(page.control('Open the app'), null, 'only Android gets the app link');
  assert.equal(page.control('Use this browser').getAttribute('href'), '/connect');
  await page.click('Download Android app');
  const dlg = page.dialog();
  assert.equal(dlg.querySelector('h2').textContent, 'Couchloom Cast for Android');
  const rows = [...dlg.querySelectorAll('.stack-sm')].map((r) => r.textContent);
  assert.deepEqual(rows.slice(0, 2), ['Version0.1.0 (1) · 18 MB', 'Works onAndroid 10 and newer, including GrapheneOS without Google Play']);
  assert.match(rows[2], /^Signing certificate \(SHA-256\)3F:2A:9C:0D:/);
  assert.match(rows[3], /^File checksum \(SHA-256\)B1:94:6A:C9:/);
  const dl = page.control('Download APK');
  assert.equal(dl.getAttribute('href'), '/downloads/couchloom-cast-0.1.0.apk');
  assert.ok(dl.hasAttribute('download'));
  page.window.addEventListener('click', (e) => e.preventDefault(), { once: true }); // no real download
  dl.dispatchEvent(new page.window.MouseEvent('click', { bubbles: true, cancelable: true }));
  await page.wait(() => !dlg.isConnected, { message: 'the sheet closes after the download starts' });
  await page.click('Set up an iPhone');
  await page.at('/setup/iphone');
});

test('landing on Android offers the installed app, and refuses a package name that is not one', async () => {
  page = await openMockApp(mock, { role: 'none', path: '/setup', ua: 'android' });
  const open = await page.find('Open the app');
  const origin = page.window.location.origin;
  assert.equal(open.getAttribute('href'), `intent://${page.window.location.host}/setup#Intent;scheme=https;package=org.couchloom.cast;S.browser_fallback_url=${encodeURIComponent(`${origin}/setup`)};end`);
  await page.close();
  page = await openMockApp(mock, { role: 'none', path: '/setup', ua: 'android', scenario: { infoPatch: { android_apk: { package: 'not a package', url: '/downloads/x.apk', version: '1' } } } });
  assert.equal((await page.find('Open the app')).getAttribute('href'), '/setup');
  // A minimal APK entry: only the version line, no size, platform or checksums.
  await page.click('Download Android app');
  const rows = [...page.dialog().querySelectorAll('.stack-sm')].map((r) => r.textContent);
  assert.deepEqual(rows, ['Version1']);
});

test('landing without an APK, without artwork, in the Home Screen app, with a pending link and an offer', async () => {
  page = await openMockApp(mock, {
    role: 'none', path: `/pair#v=1&tv=${TV}&o=${OFFER}`, ua: 'android', standalone: true,
    scenario: { info: { artwork: false, apk: false, shortcut: false, airplay: false } },
    session: { 'couchloom.pending.v1': JSON.stringify({ url: 'https://youtu.be/ALPINELIGHT', at: 1 }) },
  });
  await page.at('/setup');
  await page.see('This Home Screen app keeps its own sign-in, separate from Safari.');
  await page.see('Your shared link is waiting.');
  assert.ok(page.$('.art.hero.generated svg.mark'), 'the generated picture without artwork');
  assert.equal(page.control('Use this browser').getAttribute('href'), '/pair', 'an offer goes straight to pairing');
  await page.click('Download Android app');
  await page.see('This TV does not offer the Android app for download yet.');
  assert.equal(page.control('Use this browser', page.dialog()).getAttribute('href'), '/pair');
  page.dialog().remove();
  await page.close();
  page = await openMockApp(mock, { role: 'none', path: '/setup', scenario: { infoPatch: { android_apk: { url: 'https://elsewhere.example/app.apk' } } } });
  await page.click('Download Android app');
  await page.see('This TV does not offer the Android app for download yet.');
  assert.equal(page.control('Use this browser', page.dialog()).getAttribute('href'), '/connect');
});

test('iPhone setup with a published Shortcut, without one, and for a paired phone', async () => {
  page = await openMockApp(mock, { role: 'none', path: '/setup/iphone', scenario: { info: { artwork: true, apk: true, airplay: true, shortcut: true } } });
  const add = await page.find('Add Shortcut');
  assert.equal(add.getAttribute('href'), 'https://www.icloud.com/shortcuts/00000000000000000000000000000000');
  assert.equal(add.getAttribute('rel'), 'noopener');
  await page.see(`Confirm in Shortcuts, then enter ${page.window.location.host} as the TV address.`);
  await page.see('Pairs this browser with the TV. Works without the Shortcut.');
  assert.equal(page.control('Open web remote').getAttribute('href'), '/connect');
  await page.close();
  page = await openMockApp(mock, { role: 'device', path: '/setup/iphone' });
  await page.see('This TV has not published a signed Shortcut yet.');
  assert.equal(page.control('Open web remote').getAttribute('href'), '/remote');
  assert.ok(!page.text().includes('Pairs this browser with the TV.'));
  assert.equal(page.control('Use AirPlay or mirror').getAttribute('href'), '/mirror');
  await page.click('Build the Shortcut');
  await page.at('/setup/iphone/shortcut');
});

test('Shortcut guide: every action with this TV address, and copying the address', async () => {
  const copied = [];
  let allow = true;
  const clipboard = { writeText: async (t) => { if (!allow) throw new Error('NotAllowedError'); copied.push(t); }, readText: async () => '' };
  page = await openMockApp(mock, { role: 'none', path: '/setup/iphone/shortcut', clipboard });
  await page.see('Open the Shortcuts app, tap +, name it “Cast to Couchloom” and add these actions in order.');
  const origin = page.window.location.origin;
  const steps = page.$$('ol.steps li').map((li) => li.textContent);
  assert.equal(steps.length, 21);
  assert.equal(steps[1], `Text — type your TV address: ${origin}`);
  assert.equal(steps[9], 'Stop This Shortcut');
  assert.equal(page.$('code.kbd-origin').textContent, origin);
  await page.click('Copy address');
  await page.wait(() => page.toasts().includes('Address copied'));
  assert.deepEqual(copied, [origin]);
  allow = false;
  await page.click('Copy address');
  await page.wait(() => page.toasts().includes('Copy is not allowed here. Select the address and copy it.'));
  assert.equal(page.$('#toast-region .toast.warn').getAttribute('role'), 'alert');
  await page.click('Back');
  await page.at('/setup/iphone');
});

test('find a TV: this address, scanning, and typing another TV address', async () => {
  page = await openMockApp(mock, { role: 'none', path: '/connect' });
  await page.see('Ready to pair');
  assert.equal(page.$('a.panel-row.selected').getAttribute('href'), '/connect/code');
  await page.click('Check again');
  assert.equal(page.window.reloads, 1);
  await page.click('Scan the TV code');
  assert.equal(page.dialog().querySelector('h2').textContent, 'Scan the TV code');
  await page.see('Web pages cannot use the camera to pair, so the Camera app does the scanning.');
  page.dialog().remove();
  await page.click('Enter TV address');
  const input = page.$('#tv-addr');
  assert.equal(page.document.activeElement, input);
  const err = page.dialog().querySelector('.field-error');
  for (const bad of ['http://cast.example.net', 'https://user:pw@cast.example.net', 'localhost', 'https://exa mple']) {
    input.value = bad;
    await page.click('Open', page.dialog());
    assert.equal(err.hidden, false, bad);
    assert.equal(err.textContent, 'Enter an https address such as cast.example.net.');
  }
  input.value = '  cast.example.net/path ';
  page.control('Open', page.dialog()).click();
  assert.equal(page.window.location.href, 'https://cast.example.net/setup');
  assert.equal(page.dialog(), null);
});

test('find a TV when pairing is closed or the TV does not answer', async () => {
  page = await openMockApp(mock, { role: 'none', path: '/connect', scenario: { infoPatch: { pairing: 'closed' } } });
  await page.see('Pairing is closed. On the TV choose Pair a phone.');
  await page.click('Help');
  await page.at('/help');
  await page.see('Can this page find TVs on my network?');
  await page.click('Back');
  await page.at('/connect');
  await page.close();
  page = await openMockApp(mock, { role: 'none', path: '/connect', scenario: { fail: { 'GET /api/v1/info': { status: 502, code: 'internal' } } } });
  await page.see('The TV is not answering at this address.');
});

test('formatCode keeps only code characters and adds the dash', () => {
  assert.equal(formatCode('7kq4mxd2'), '7KQ4-MXD2');
  assert.equal(formatCode('7KQ'), '7KQ');
  assert.equal(formatCode('01IO-7kq4-mxd2-zz'), '7KQ4-MXD2', 'no 0, 1, I or O; at most 8');
  assert.equal(formatCode(null), '');
});

test('code entry: formats as you type, checks the length, and explains each refusal', async () => {
  page = await openMockApp(mock, { role: 'none', path: '/connect/code', ua: 'desktop', local: { 'couchloom.devname': 'Alex’s laptop' } });
  await page.see('Pairing with Living Room TV at');
  const code = page.$('#pair-code');
  assert.equal(page.$('#dev-name').value, 'Alex’s laptop');
  await page.fill(code, '7kq4m');
  assert.equal(code.value, '7KQ4-M');
  await page.click('Pair');
  const err = page.$('.field-error');
  assert.equal(err.textContent, 'The code has 8 letters and numbers, like 7KQ4-MXD2.');
  assert.equal(page.document.activeElement, code);
  const refusals = [
    [{ status: 429, code: 'rate_limited' }, 'Too many tries. Wait a minute, then show a new code on the TV.'],
    [{ status: 410, code: 'expired' }, 'That code has expired or was already used. Show a new code on the TV.'],
    [{ status: 404, code: 'not_found' }, 'That code has expired or was already used. Show a new code on the TV.'],
    [{ status: 403, code: 'forbidden' }, 'That code is not right for this TV. Check it and try again.'],
    [{ status: 400, code: 'invalid_request' }, 'That code is not right for this TV. Check it and try again.'],
    [{ status: 500, code: 'internal' }, 'Something went wrong on the TV.'],
  ];
  await page.fill(code, '7KQ4MXD2');
  for (const [fail, text] of refusals) {
    mock.scenario().fail = { 'POST /api/v1/pair/start': { ...fail, once: true } };
    await page.click('Pair');
    await page.wait(() => !err.hidden && err.textContent === text, { message: text });
    assert.equal(page.control('Pair').disabled, false);
  }
  await page.fill('#dev-name', '   ');
  await page.click('Pair');
  await page.at('/pair/wait');
  const start = mock.requestLog.filter((r) => r.path === '/api/v1/pair/start').length;
  assert.equal(start, 7);
  assert.equal(page.window.localStorage.getItem('couchloom.devname'), 'Web browser', 'an empty name falls back to the platform name');
  await page.see('Approve Web browser on Living Room TV. Make sure both screens show this code.');
  // Cancel from the close button: the receiver is told, and the phone goes back.
  await page.click('Close');
  await page.wait(() => page.toasts().includes('Pairing canceled'));
  assert.equal(calls(mock, /^POST \/api\/v1\/pair\/pr-[0-9a-f]+\/cancel$/).length, 1);
  await page.at('/connect/code');
});

test('pairing offer: missing, for another TV, for a changed identity, and approved with a link waiting', async () => {
  page = await openMockApp(mock, { role: 'none', path: '/pair', ua: 'desktop' });
  await page.see('Open Pair a phone on the TV and scan its code, or type the code instead.');
  assert.equal(page.control('Enter pairing code').getAttribute('href'), '/connect/code');
  await page.click('Close');
  await page.at('/setup');
  await page.close();

  page = await openMockApp(mock, { role: 'none', path: `/pair#v=1&tv=${TV.replace('c457', 'c458')}&o=${OFFER}`, ua: 'desktop' });
  await page.see('This code is for a different TV');
  await page.see('This address belongs to Living Room TV, but the code came from another TV');
  await page.click('Close');
  await page.at('/setup');
  await page.close();

  const otherPin = 'p1nSomeoneElse00000000000000000000000000000';
  page = await openMockApp(mock, { role: 'none', path: `/pair#v=1&tv=${TV.toUpperCase()}&pin=${otherPin}&o=${OFFER}`, ua: 'desktop' });
  await page.see('This code is for a different TV');
  await page.close();

  page = await openMockApp(mock, {
    role: 'none', path: `/pair#v=1&tv=${TV}&o=${OFFER}`, ua: 'desktop', scenario: { pairDecision: 'approve', pairDelay: 50 },
    session: { 'couchloom.pending.v1': JSON.stringify({ url: 'https://youtu.be/ALPINELIGHT', at: 1 }) },
  });
  await page.see('Your shared link is waiting.');
  await page.fill('#dev-name', 'Alex’s laptop');
  await page.click('Pair this browser');
  await page.at('/pair/wait');
  await page.at('/preview');
  await page.see('Alpine Light');
  await page.wait(() => page.announced() === 'Paired with Living Room TV');
  const known = JSON.parse(page.window.localStorage.getItem('couchloom.tvs.v1'));
  assert.deepEqual(known.map((t) => t.name), ['Living Room TV']);
});

test('pairing approved without a waiting link goes home; the countdown runs out', async () => {
  page = await openMockApp(mock, { role: 'none', path: '/connect/code', scenario: { pairDecision: 'approve', pairDelay: 500, clockNow: Date.now() - 300000 } });
  await page.fill('#pair-code', '7KQ4MXD2');
  await page.click('Pair');
  await page.at('/pair/wait');
  assert.equal(page.$('.num').textContent, '0:00', 'the code had already expired on the TV clock');
  await page.at('/');
  await page.see('Send to TV');
});

test('waiting: declined, expired, canceled on the TV, an unknown answer and a vanished pairing', async () => {
  const outcomes = [
    ['declined', 'Living Room TV declined this phone. Nothing was paired.'],
    ['expired', 'The code expired before it was approved. Show a new code on the TV.'],
    ['canceled', 'Pairing was canceled.'],
    ['superseded', 'Pairing did not finish.'],
  ];
  for (const [decision, text] of outcomes) {
    page = await openMockApp(mock, { role: 'none', path: '/connect/code', scenario: { pairDecision: decision, pairDelay: 20 } });
    await page.fill('#pair-code', '7KQ4MXD2');
    await page.click('Pair');
    await page.at('/pair/wait');
    await page.see(text);
    assert.equal(page.$('.code-box'), null, 'the code is taken away');
    assert.equal(page.control('Try again').getAttribute('href'), '/connect');
    await page.close();
  }
  page = await openMockApp(mock, { role: 'none', path: '/connect/code' });
  await page.fill('#pair-code', '7KQ4MXD2');
  // The receiver forgot the pairing (it restarted): its status answers 404.
  page.fetch.fail = (e) => {
    if (e.method === 'GET' && /^\/api\/v1\/pair\/pr-/.test(e.path)) mock.scenario().fail = { [`GET ${e.path}`]: { status: 404, code: 'not_found' } };
    return false;
  };
  await page.click('Pair');
  await page.at('/pair/wait');
  await page.see('The code expired before it was approved. Show a new code on the TV.');
  await page.close();
  page = await openMockApp(mock, { role: 'none', path: '/connect/code' });
  await page.fill('#pair-code', '7KQ4MXD2');
  await page.click('Pair');
  await page.at('/pair/wait');
  await page.see('7KQ4-MXD2');
  assert.equal(page.$('.code-box').getAttribute('aria-label'), 'Code 7 K Q 4 - M X D 2');
  assert.match(page.$('.num').textContent, /^4:3\d$/, 'about four and a half minutes left');
});

test('waiting: a dropped poll is retried; cancel works even when the receiver does not answer', async () => {
  page = await openMockApp(mock, { role: 'none', path: '/connect/code' });
  await page.fill('#pair-code', '7KQ4MXD2');
  let dropped = 0;
  page.fetch.fail = (e) => /^\/api\/v1\/pair\/pr-/.test(e.path) && e.method === 'GET' && dropped++ === 0;
  await page.click('Pair');
  await page.at('/pair/wait');
  await page.wait(() => calls(mock, /^GET \/api\/v1\/pair\/pr-/).length === 1, { message: 'the poll after the retry pause', timeout: 6000 });
  assert.equal(dropped >= 1, true);
  mock.scenario().fail = Object.fromEntries([[`POST ${calls(mock, /^GET \/api\/v1\/pair\/pr-/)[0].slice(4)}/cancel`, { status: 500, code: 'internal' }]]);
  await page.click('Cancel pairing');
  await page.wait(() => page.toasts().includes('Pairing canceled'));
  await page.at('/connect/code');
  // Without a pairing in progress the waiting screen sends you to find a TV.
  await page.go('/pair/wait');
  await page.at('/connect');
});

test('help answers the common questions', async () => {
  page = await openMockApp(mock, { role: 'none', path: '/help' });
  await page.see('Share from any app on iPhone');
  const qs = page.$$('details summary').map((s) => s.textContent);
  assert.equal(qs.length, 6);
  assert.equal(qs[0], 'Why do I pair this browser?');
  assert.equal(page.control('Phone setup & shortcuts').getAttribute('href'), '/setup/iphone');
  await page.click('Back');
  await page.at('/setup');
});
