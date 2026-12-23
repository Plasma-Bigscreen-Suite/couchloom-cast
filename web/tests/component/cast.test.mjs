// Sending (screens/cast.js): P07 the sender, P08 preview, P23 open with, the result screen and
// P22 offline recovery, plus the home screen's photo source picker and recent casts. The app runs
// in happy-dom against the mock receiver over HTTP and WebSocket on loopback.
import { test, before, after, afterEach } from 'node:test';
import assert from 'node:assert/strict';
import { startMock, openMockApp, calls } from '../support/mock-app.mjs';

let mock;
let page;
before(async () => { mock = await startMock(); });
after(async () => { await mock.close(); });
afterEach(async () => { if (page) await page.close(); page = null; });

const posts = (path) => mock.requestLog.filter((r) => r.method === 'POST' && r.path === path).map((r) => r.body);
const pending = (o) => ({ 'couchloom.pending.v1': JSON.stringify({ at: 1, ...o }) });

async function previewOf(url, opts = {}) {
  page = await openMockApp(mock, { path: '/cast', ...opts });
  await page.fill('#link', url);
  await page.click('Preview on phone');
  await page.at('/preview');
}

test('sender: typing, clearing, refusing what is not a link and finding the link in shared text', async () => {
  page = await openMockApp(mock, { path: '/cast' });
  await page.see('Send a link');
  const input = page.$('#link');
  const clear = page.control('Clear link');
  assert.equal(clear.hidden, true);
  await page.click('Preview on phone');
  assert.equal(page.$('#link-err').textContent, 'Paste or type a link first.');
  await page.fill(input, 'not a link');
  assert.equal(clear.hidden, false);
  assert.equal(page.$('#link-err').hidden, true, 'typing hides the error');
  page.$('form').dispatchEvent(new page.window.Event('submit', { cancelable: true }));
  assert.equal(page.$('#link-err').textContent, 'That is not a web link. Links start with https://');
  await page.click('Clear link');
  assert.equal(input.value, '');
  assert.equal(page.document.activeElement, input);
  await page.fill(input, 'Watch this https://youtu.be/COASTBYRAIL?t=90 tonight!');
  await page.click('Preview on phone');
  await page.at('/preview');
  await page.see('Coast by Rail');
  assert.deepEqual(posts('/api/v1/resolve').at(-1), { input: { kind: 'url', url: 'https://youtu.be/COASTBYRAIL?t=90' } });
  assert.equal(JSON.parse(page.window.sessionStorage.getItem('couchloom.pending.v1')).url, 'https://youtu.be/COASTBYRAIL?t=90');
  await page.click('Close');
  await page.at('/cast');
  assert.equal(page.$('#link').value, 'https://youtu.be/COASTBYRAIL?t=90', 'the waiting link stays in the field');
  await page.click('Close');
  await page.at('/');
});

test('sender: a share with several links asks which one', async () => {
  const text = encodeURIComponent('Two: https://youtu.be/ALPINELIGHT and https://youtu.be/COASTBYRAIL');
  page = await openMockApp(mock, { path: `/cast#u=${text}` });
  await page.see('Your share had several links. Which one?');
  const radios = page.$$('input[type=radio]');
  assert.deepEqual(radios.map((r) => r.checked), [true, false]);
  assert.equal(page.$('#link').value, 'https://youtu.be/ALPINELIGHT');
  radios[1].checked = true;
  radios[1].dispatchEvent(new page.window.Event('change'));
  assert.equal(page.$('#link').value, 'https://youtu.be/COASTBYRAIL');
  await page.click('Preview on phone');
  await page.see('Coast by Rail');
  await page.go('/cast');
  await page.see('Send a link');
  assert.equal(page.$('fieldset'), null, 'the choice is used once');
});

test('sender: paste from the clipboard, a clipboard without a link, and a browser that refuses', async () => {
  let clip = 'Look https://youtu.be/ALPINELIGHT?t=734';
  page = await openMockApp(mock, { path: '/cast', clipboard: { readText: async () => clip } });
  await page.click('Paste from clipboard');
  await page.wait(() => page.$('#link').value === 'https://youtu.be/ALPINELIGHT?t=734');
  await page.wait(() => page.announced() === 'Link pasted');
  clip = 'nothing here';
  await page.click('Paste from clipboard');
  await page.wait(() => page.$('#link-err').textContent === 'The clipboard has no web link. Type or paste one into the field.');
  await page.close();
  page = await openMockApp(mock, { path: '/cast', clipboard: { readText: async () => { throw new Error('NotAllowedError'); } } });
  await page.click('Paste from clipboard');
  await page.wait(() => page.$('#link-err').textContent === 'This browser did not allow reading the clipboard. Touch and hold the Link field, then choose Paste.');
  await page.close();
  page = await openMockApp(mock, { path: '/cast', clipboard: {} });
  await page.click('Paste from clipboard');
  await page.wait(() => !page.$('#link-err').hidden);
  assert.match(page.$('#link-err').textContent, /did not allow reading the clipboard/);
});

test('preview: details, the start-time switch, the TV row and Play now', async () => {
  await previewOf('https://youtu.be/ALPINELIGHT?t=734');
  await page.see('Alpine Light');
  assert.equal(page.$('.preview-art .badge').textContent, '45:07');
  assert.equal(page.$('h2.h-l').textContent, 'Alpine Light');
  assert.equal(page.$('p.body').textContent, 'YouTubeNature documentary');
  const rows = page.$$('ul[aria-label="Cast details"] > li').map((li) => li.textContent);
  assert.deepEqual(rows, ['Living Room TVCast to', 'VacuumTubeOpen with', 'Start at 12:14Time included in the link']);
  assert.deepEqual(page.$$('.bottom-actions button').map((b) => b.textContent), ['Play now', 'Add to queue']);
  // The TV row opens the TV chooser.
  await page.click(page.$('ul[aria-label="Cast details"] button.panel-row'));
  assert.equal(page.dialog().querySelector('h2').textContent, 'Choose a TV');
  page.dialog().remove();
  const sw = page.$('#start-at');
  sw.checked = false; sw.dispatchEvent(new page.window.Event('change'));
  await page.click('Play now');
  await page.at('/');
  await page.wait(() => page.toasts().includes('Opening on Living Room TV'));
  const body = posts('/api/v1/commands').at(-1);
  assert.equal(body.action, 'play_now');
  assert.equal(body.start_time, null, 'start time switched off');
  assert.equal(body.player, 'vacuumtube');
  assert.equal(body.tv_id, '5a1e7c1e-0000-4000-8000-00000000c457');
  assert.equal(body.private, false);
  assert.equal(body.remember_player, false);
  assert.equal(page.window.sessionStorage.getItem('couchloom.pending.v1'), null, 'the waiting link is used up');
});

test('preview: Add to queue goes to the queue with the start time kept', async () => {
  await previewOf('https://youtu.be/ALPINELIGHT?t=734');
  await page.click('Add to queue');
  await page.at('/queue');
  await page.wait(() => page.toasts().includes('Added to the queue on Living Room TV'));
  assert.equal(posts('/api/v1/commands').at(-1).start_time, 734);
});

test('preview: an ambiguous title lets you pick the match; a film is ready on the TV', async () => {
  await previewOf('https://example.com/the-crossing');
  await page.see('Which one did you mean?');
  const choices = page.$$('button.choice');
  assert.deepEqual(choices.map((c) => c.getAttribute('aria-checked')), ['true', 'false']);
  assert.equal(choices[1].textContent, 'The Crossing1961 · Mystery · Stremio TV');
  await page.click(choices[1]);
  assert.deepEqual(page.$$('button.choice').map((c) => c.getAttribute('aria-checked')), ['false', 'true']);
  assert.equal(page.$('.preview-art .badge').textContent, '1:34:00');
  // One player: shown as a plain row, not a link.
  assert.equal(page.$('ul[aria-label="Cast details"] .panel-row.static').textContent, 'Stremio TVOpen with');
  await page.click('Play now');
  await page.at(/^\/sent\//);
  assert.equal(posts('/api/v1/commands').at(-1).candidate, 1);
  await page.see('Movie details');
  await page.see('Ready in Stremio TV');
  assert.ok(page.$('.poster img'));
  assert.equal(page.control('Open remote').getAttribute('href'), '/remote');
  await page.click('Choose another match');
  await page.at('/preview');
  await page.see('Nothing to preview');
  assert.equal(page.control('Send a link').getAttribute('href'), '/cast');
});

test('preview: music notes, ask-only phones, queue-only phones and a phone that may not send', async () => {
  await previewOf('https://music.example/violet', { scenario: { interrupt: 'ask' } });
  await page.see('Plays on Living Room speaker through Music Assistant.');
  assert.deepEqual(page.$$('.bottom-actions button').map((b) => b.textContent), ['Ask to play now', 'Add to queue']);
  await page.see('Living Room TV asks someone at the TV before interrupting.');
  await page.close();
  await previewOf('https://youtu.be/ALPINELIGHT', { scenario: { interrupt: 'queue_only' } });
  await page.find('Add to queue');
  assert.deepEqual(page.$$('.bottom-actions button').map((b) => b.textContent), ['Add to queue']);
  await page.close();
  const media = { type: 'webpage', title: null, source: null, subtitle: null, artwork: null, duration: null, live: true };
  const resolve = { preview_id: 'pv-x', ambiguous: false, problem: null, candidates: [{ media, start_time: 90, start_time_source: 'saved', players: [], actions: [], notes: [{ message: 'Opens as a web page.' }] }] };
  await previewOf('https://news.example/live', { scenario: { resolve } });
  await page.see('Your phone is not allowed to send to this TV right now.');
  assert.equal(page.$('h2.h-l').textContent, 'news.example/live', 'no title: the link stands in');
  assert.equal(page.$('.preview-art .badge').textContent, 'Live');
  await page.see('Opens as a web page.');
  await page.see('Your saved progress');
  assert.equal(page.$$('.bottom-actions button').length, 0);
  await page.close();
  resolve.candidates[0].start_time_source = null;
  await previewOf('https://news.example/live', { scenario: { resolve } });
  await page.see('Suggested start time');
});

test('preview: problems the receiver reports, with alternatives and the mirror hint', async () => {
  await previewOf('https://members.example/signin');
  await page.see('This can’t be cast');
  await page.see('This page needs a sign-in');
  await page.see('This page needs a sign-in, which the TV does not have.');
  assert.deepEqual(page.$$('.panel-list .panel-row strong').map((s) => s.textContent), ['mirror']);
  assert.equal(page.control('How to mirror instead').getAttribute('href'), '/mirror');
  assert.equal(page.control('Try another link').getAttribute('href'), '/cast');
  await page.close();
  const resolve = { preview_id: null, candidates: [], problem: { code: 'drm', alternatives: [{ label: 'Rent it in Stremio TV' }, { id: 'airplay' }] } };
  await previewOf('https://films.example/protected', { scenario: { resolve } });
  await page.see('This is protected content. The TV cannot play it from a link.');
  assert.deepEqual(page.$$('.panel-list .panel-row strong').map((s) => s.textContent), ['Rent it in Stremio TV', 'airplay']);
  await page.close();
  await previewOf('https://films.example/x', { scenario: { resolve: { candidates: [], problem: { code: 'something_new' } } } });
  await page.see('The TV could not use this link.');
  assert.equal(page.control('How to mirror instead'), null);
});

test('preview: errors while checking the link', async () => {
  await previewOf('https://youtu.be/ALPINELIGHT', { scenario: { fail: { 'POST /api/v1/resolve': { status: 400, code: 'invalid_request', message: 'That link is too long for the TV.' } } } });
  await page.see('That link is too long for the TV.');
  await page.close();
  page = await openMockApp(mock, { path: '/cast', scenario: { fail: { 'POST /api/v1/resolve': { status: 401, code: 'unauthorized' } } } });
  await page.fill('#link', 'https://youtu.be/ALPINELIGHT');
  await page.click('Preview on phone');
  await page.at('/setup');
  await page.close();
  page = await openMockApp(mock, { path: '/cast' });
  await page.fill('#link', 'https://youtu.be/ALPINELIGHT?t=734');
  page.fetch.fail = (e) => e.path === '/api/v1/resolve';
  await page.click('Preview on phone');
  await page.at('/offline');
  await page.see('Living Room TV is offline');
  await page.see('Not sent');
  await page.see('Reconnect to review your cast. We’ll wait for you to press Play.');
  assert.equal(page.$('.media-row strong').textContent, 'youtu.be/ALPINELIGHT?t=734');
  // Try again: still unreachable, then back.
  page.fetch.fail = (e) => e.path === '/api/v1/info';
  await page.click('Try again');
  await page.see('Living Room TV is still not answering.');
  assert.equal(page.control('Try again').disabled, false);
  page.fetch.fail = null;
  await page.click('Try again');
  await page.at('/preview');
  await page.see('Alpine Light');
});

test('open with: choose another app, remember it, and send with it', async () => {
  await previewOf('https://youtu.be/COASTBYRAIL');
  await page.see('Coast by Rail');
  await page.click(page.$('a.panel-row[href="/open-with"]'));
  await page.at('/open-with');
  const choices = () => page.$$('button.choice');
  assert.deepEqual(choices().map((c) => [c.textContent, c.getAttribute('aria-checked')]), [['VacuumTubeCurrent default', 'true'], ['Web browserOpen the YouTube page', 'false']]);
  assert.equal(page.control('Use VacuumTube').textContent, 'Use VacuumTube');
  await page.see('For YouTube on Living Room TV');
  await page.click(choices()[1]);
  assert.equal(choices()[1].getAttribute('aria-checked'), 'true');
  const always = page.$('#always');
  always.checked = true; always.dispatchEvent(new page.window.Event('change'));
  await page.click('Use Web browser');
  await page.at('/preview');
  assert.equal(calls(mock, /^POST \/api\/v1\/resolve$/).length, 1, 'the preview is kept, not resolved again');
  assert.equal(page.$('a.panel-row[href="/open-with"]').textContent, 'Web browserOpens the page · playback not confirmed');
  await page.click('Play now');
  await page.at('/');
  const body = posts('/api/v1/commands').at(-1);
  assert.equal(body.player, 'browser');
  assert.equal(body.remember_player, true);
});

test('open with: without a preview it goes back to the preview; other player lists', async () => {
  page = await openMockApp(mock, { path: '/open-with' });
  await page.at('/preview');
  await page.close();
  const cand = (type, players) => ({ media: { type, title: 'X', source: 'Web' }, start_time: null, players, actions: ['play_now'], notes: [] });
  const resolve = { preview_id: 'pv-w', candidates: [cand('webpage', [{ id: 'a', name: 'Reader', note: 'Text only' }, { id: 'b', name: 'Page', verified: false }])] };
  await previewOf('https://example.org/a', { scenario: { resolve } });
  await page.click(await page.find(/^ReaderOpen with$/));
  await page.at('/open-with');
  assert.deepEqual(page.$$('button.choice').map((c) => c.textContent), ['ReaderText only', 'PageOpens the page; playback is not confirmed']);
  await page.see('For web pages on Living Room TV');
  await page.close();
  resolve.candidates = [cand('podcast', [{ id: 'a', name: 'Reader' }, { id: 'c', name: 'Other' }])];
  await previewOf('https://example.org/b', { scenario: { resolve } });
  await page.click(await page.find(/^ReaderOpen with$/));
  await page.see('For this kind of link on Living Room TV');
  assert.deepEqual(page.$$('button.choice').map((c) => c.textContent), ['ReaderInstalled on this TV', 'OtherInstalled on this TV']);
  await page.close();
  resolve.candidates = [cand('stream', [])];
  resolve.candidates[0].players = [{ id: 'a', name: 'A' }, { id: 'b', name: 'B' }];
  await previewOf('https://example.org/c', { scenario: { resolve } });
  await page.click(await page.find(/^AOpen with$/));
  await page.at('/open-with');
  await page.see('For streams on Living Room TV');
  await page.close();
  resolve.candidates = [cand('music_search', [{ id: 'couchside', name: 'Couchside' }, { id: 'b', name: 'B' }])];
  await previewOf('https://example.org/e', { scenario: { resolve } });
  await page.click(await page.find(/^CouchsideOpen with$/));
  await page.at('/open-with');
  await page.see('For music on Living Room TV');
  await page.close();
  resolve.candidates = [cand('stream', [])];
  await previewOf('https://example.org/d', { scenario: { resolve } });
  await page.find('Play now');
  assert.equal(page.$('a[href="/open-with"]'), null, 'no player to choose');
  await page.go('/open-with');
  await page.find('Use this app');
  assert.equal(page.$$('button.choice').length, 0);
});

test('send: refusals and an expired preview', async () => {
  await previewOf('https://youtu.be/ALPINELIGHT');
  mock.scenario().fail = { 'POST /api/v1/commands': { status: 403, code: 'forbidden', once: true } };
  await page.click('Play now');
  await page.wait(() => page.toasts().includes('The TV does not allow this from your phone.'));
  assert.deepEqual(page.$$('.bottom-actions button').map((b) => [b.textContent, b.disabled]), [['Play now', false], ['Add to queue', false]]);
  mock.scenario().fail = { 'POST /api/v1/commands': { status: 404, code: 'not_found', once: true } };
  await page.click('Play now');
  await page.wait(() => page.toasts().includes('The preview expired. Checking the link again.'));
  await page.wait(() => calls(mock, /^POST \/api\/v1\/resolve$/).length === 2, { message: 'a second resolve' });
  await page.find('Play now');
});

test('send: without a TV id nothing is sent', async () => {
  page = await openMockApp(mock, {
    path: '/preview', session: pending({ url: 'https://youtu.be/ALPINELIGHT' }),
    scenario: { fail: { 'GET /api/v1/info': { status: 503, code: 'unavailable' } } },
    beforeBoot: (w) => { w.WebSocket.throwOnOpen = true; },
  });
  await page.click('Play now');
  await page.wait(() => page.toasts().includes('The TV is not connected yet.'));
  assert.equal(posts('/api/v1/commands').length, 0);
});

test('result screen: waiting for approval, then queued instead; cancel; a lost race', async () => {
  await previewOf('https://youtu.be/ALPINELIGHT', { scenario: { interrupt: 'ask' } });
  await page.click('Ask to play now');
  await page.at(/^\/sent\//);
  await page.see('Waiting for approval');
  assert.equal(page.$('.preview-art .badge').textContent, '45:07');
  await page.click('Add to queue instead');
  await page.see('In the queue');
  assert.equal(page.control('See the queue').getAttribute('href'), '/queue');
  await page.close();

  await previewOf('https://youtu.be/ALPINELIGHT', { scenario: { interrupt: 'ask' } });
  await page.click('Ask to play now');
  await page.see('Waiting for approval');
  await page.click('Cancel request');
  await page.see('You canceled this request.');
  assert.equal(page.control('Send something else').getAttribute('href'), '/cast');
  await page.close();

  // Someone at the TV approves first: the phone's change loses and shows what won, quietly.
  await previewOf('https://youtu.be/ALPINELIGHT', { scenario: { interrupt: 'ask' } });
  await page.click('Ask to play now');
  await page.see('Waiting for approval');
  const id = page.path.split('/').pop();
  // The phone has not heard about the approval yet.
  for (const s of page.WS.open) s.ws.pause();
  await fetch(`${mock.url}/__mock/decide`, { method: 'POST', body: JSON.stringify({ command_id: id, status: 'playing' }) });
  await page.click('Add to queue instead');
  await page.see('Playback confirmed in VacuumTube.');
  assert.deepEqual(calls(mock, new RegExp(`^(POST|GET) /api/v1/commands/${id}`)), [`POST /api/v1/commands/${id}/queue`, `GET /api/v1/commands/${id}`]);
  assert.equal(page.toasts().length, 0, 'a conflict is not an error to show');
  assert.equal(page.control('Done').getAttribute('href'), '/');
});

test('result screen: errors from change and cancel are shown; a failed cast explains itself', async () => {
  await previewOf('https://youtu.be/ALPINELIGHT', { scenario: { interrupt: 'ask' } });
  await page.click('Ask to play now');
  await page.see('Waiting for approval');
  const id = page.path.split('/').pop();
  mock.scenario().fail = { [`POST /api/v1/commands/${id}/queue`]: { status: 503, code: 'unavailable', once: true } };
  await page.click('Add to queue instead');
  await page.wait(() => page.toasts().includes('The TV cannot do this right now.'));
  mock.scenario().fail = { [`POST /api/v1/commands/${id}/cancel`]: { status: 429, code: 'rate_limited', once: true } };
  await page.click('Cancel request');
  await page.wait(() => page.toasts().includes('Too many tries. Wait a minute and try again.'));
  mock.bump('command', { command_id: id, status: 'failed', detail: { message: 'VacuumTube is not installed.' } });
  await page.see('The TV could not play this. Current playback was left alone.');
  await page.see('VacuumTube is not installed.');
});

test('result screen: unknown id goes home; a reload checks the status and waits for it', async () => {
  page = await openMockApp(mock, { path: '/sent/00000000-0000-4000-8000-000000000000' });
  await page.at('/');
  await page.close();
  const command = { command_id: '11111111-1111-4111-8111-111111111111', body: { tv_id: 'x', command_id: '11111111-1111-4111-8111-111111111111' }, summary: { title: 'Alpine Light', source: 'YouTube', tvName: 'Living Room TV' }, created: 1, state: 'sending', status: null, attempts: 1 };
  page = await openMockApp(mock, {
    path: `/sent/${command.command_id}`,
    session: { 'couchloom.commands.v1': JSON.stringify([command]) },
    scenario: { fail: { [`GET /api/v1/commands/${command.command_id}`]: { delay: 300 } } },
  });
  await page.see('Checking with Living Room TV…');
  await page.see('Sending to Living Room TV.');
  // The receiver never heard of it: still nothing to show but the wait.
  await page.wait(() => calls(mock, /^GET \/api\/v1\/commands\/1111/).length === 1);
  await page.close();
  const playing = { ...command, state: 'sent', status: 'playing', summary: { ...command.summary, type: 'episode', artwork: '/api/v1/art/alpine-light.jpg' } };
  page = await openMockApp(mock, { path: `/sent/${command.command_id}`, session: { 'couchloom.commands.v1': JSON.stringify([playing]) } });
  await page.see('Playing on Living Room TV');
  assert.equal(page.$('h1').textContent, 'Your cast');
  assert.ok(page.$('.poster img'));
  assert.equal(calls(mock, /^GET \/api\/v1\/commands\//).length, 0, 'a known status is not asked again');
  await page.close();
  const ready = { ...playing, status: 'ready', summary: { ...playing.summary, type: 'series', artwork: null } };
  page = await openMockApp(mock, { path: `/sent/${command.command_id}`, session: { 'couchloom.commands.v1': JSON.stringify([ready]) } });
  await page.see('Series details');
  assert.ok(page.$('.poster svg'));
  await page.click('Close');
  await page.at('/');
  await page.close();
  const episode = { ...ready, summary: { ...ready.summary, type: 'episode' } };
  page = await openMockApp(mock, { path: `/sent/${command.command_id}`, session: { 'couchloom.commands.v1': JSON.stringify([episode]) } });
  await page.see('Episode details');
});

test('offline recovery: a cast that never arrived is resent only after you confirm', async () => {
  await previewOf('https://youtu.be/ALPINELIGHT?t=734');
  mock.scenario().commandFailure = 'lost';
  await page.click('Play now');
  await page.at('/offline');
  await page.see('Not received');
  await page.see('Start at 12:14');
  await page.see('We’ll check whether the TV got it before sending anything again.');
  await page.click('Try again');
  await page.find('Send again');
  assert.equal(page.dialog().querySelector('h2').textContent, 'Send to Living Room TV again?');
  await page.click('Cancel', page.dialog());
  await page.see('Not sent. You can try later or choose another TV.');
  assert.equal(posts('/api/v1/commands').length, 1);
  await page.click('Try again');
  await page.click(await page.find('Send again'));
  await page.at('/');
  await page.wait(() => page.toasts().includes('Opening on Living Room TV'));
  const sent = posts('/api/v1/commands');
  assert.equal(sent.length, 2);
  assert.equal(sent[1].command_id, sent[0].command_id, 'the same command id');
});

test('offline recovery: another TV at this address, a refused resend, a cast that did arrive', async () => {
  await previewOf('https://youtu.be/ALPINELIGHT');
  mock.scenario().commandFailure = 'lost';
  await page.click('Play now');
  await page.at('/offline');
  mock.scenario().infoPatch = { tv_id: '99999999-0000-4000-8000-000000000000' };
  await page.click('Try again');
  await page.click(await page.find('Send again'));
  await page.see('This address now belongs to a different TV. Nothing was sent. Preview again to choose.');
  mock.scenario().infoPatch = null;
  mock.scenario().fail = { 'POST /api/v1/commands': { status: 403, code: 'forbidden', once: true } };
  await page.click('Try again');
  await page.click(await page.find('Send again'));
  await page.see('The TV does not allow this from your phone.');
  await page.click('Choose another TV');
  assert.equal(page.dialog().querySelector('h2').textContent, 'Choose a TV');
  page.dialog().remove();
  await page.close();

  await previewOf('https://youtu.be/ALPINELIGHT');
  page.fetch.fail = (e) => e.path.startsWith('/api/v1/commands');
  await page.click('Play now');
  await page.at('/offline');
  await page.see('Unconfirmed');
  // Still no answer about the cast.
  await page.click('Try again');
  await page.see('Still cannot confirm with Living Room TV.');
  // The TV did get it (sent by another tab with the same id): show its result.
  const id = new URLSearchParams(page.window.location.search).get('cmd');
  page.fetch.fail = null;
  const body = JSON.parse(page.window.sessionStorage.getItem('couchloom.commands.v1')).find((c) => c.command_id === id).body;
  const cookie = page.jar.header();
  const session = await (await fetch(`${mock.url}/api/v1/session`, { headers: { cookie } })).json();
  await fetch(`${mock.url}/api/v1/commands`, { method: 'POST', headers: { cookie, origin: mock.url, 'x-couchloom-csrf': session.csrf }, body: JSON.stringify(body) });
  await page.click('Try again');
  await page.at(`/sent/${id}`);
  await page.click('Close');
  await page.at('/');
});

test('offline screen opened during a preview shows that preview', async () => {
  await previewOf('https://youtu.be/ALPINELIGHT?t=734');
  await page.see('Alpine Light');
  await page.go('/offline');
  await page.see('Living Room TV is offline');
  assert.equal(page.$('.media-row strong').textContent, 'Alpine Light');
  await page.see('Start at 12:14');
  await page.click('Close');
  await page.at('/');
});

test('home: photo sources by permission, recent casts with replay, and history unavailable', async () => {
  page = await openMockApp(mock, { path: '/' });
  await page.see('Recent casts');
  await page.click('Photos');
  await page.see('Display only. Nothing is uploaded or changed.');
  await page.click(page.dialog().querySelector('a[href="/photos"]'));
  await page.at('/photos');
  assert.equal(page.dialog(), null);
  await page.go('/');
  await page.click('Photos');
  await page.click(page.dialog().querySelector('a[href="/file?kind=media"]'));
  await page.at('/file');
  await page.close();
  page = await openMockApp(mock, { path: '/', scenario: { permissions: { private_albums: false } } });
  await page.see('Recent casts');
  await page.click('Photos');
  await page.see('Not allowed for this phone. The TV owner can allow private albums under Phone permissions.');
  assert.equal(page.dialog().querySelector('a[href="/photos"]'), null);
  page.dialog().remove();
  await page.click('Replay Violet Hour');
  await page.at('/preview');
  await page.see('Violet Hour');
  assert.deepEqual(posts('/api/v1/resolve').at(-1), { input: { kind: 'history', history_id: 'h3' } });
  await page.close();
  page = await openMockApp(mock, { path: '/', scenario: { historyEnabled: false } });
  await page.see('Send to TV');
  await page.wait(() => calls(mock, /^GET \/api\/v1\/history$/).length === 1);
  assert.equal(page.$('section[aria-labelledby=recent-h]').hidden, true);
});
