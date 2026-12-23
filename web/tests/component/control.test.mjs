// P09 remote, P17 now playing and P10 shared queue (screens/control.js): the app in happy-dom
// against the mock receiver over HTTP and WebSocket on loopback.
import { test, before, after, afterEach } from 'node:test';
import assert from 'node:assert/strict';
import { startMock, openMockApp, calls } from '../support/mock-app.mjs';
import { tick } from '../support/dom.mjs';

let mock;
let page;
before(async () => { mock = await startMock(); });
after(async () => { await mock.close(); });
afterEach(async () => { if (page) await page.close(); page = null; });

const posted = (path) => mock.requestLog.filter((r) => r.method === 'POST' && r.path === path);
const lastToast = () => page.toasts().at(-1);
/** Change what is playing on the TV and tell the phones. */
function setNow(patch) {
  const np = patch === null ? null : { ...mock.snap().now_playing, ...patch };
  mock.snap().now_playing = np;
  mock.bump('now_playing', np);
}
async function live() {
  await page.wait(() => page.$('button.room') && page.$('button.room').dataset.conn === 'live', { message: 'live stream' });
}
async function menu(name) {
  const b = await page.wait(() => page.dialog() && page.control(name, page.dialog()), { message: `menu item ${name}` });
  b.click();
  await tick();
}
async function confirm(label) {
  const ok = await page.wait(() => [...page.document.querySelectorAll('dialog[role=alertdialog] button')].find((b) => b.textContent === label), { message: `confirm ${label}` });
  ok.click();
  await tick();
}

test('remote: direction keys, back and home go to the receiver, with a short vibration', async () => {
  const buzz = [];
  page = await openMockApp(mock, { path: '/remote', beforeBoot: (w) => { Object.defineProperty(w.navigator, 'vibrate', { value: (ms) => buzz.push(ms), configurable: true }); } });
  await live();
  for (const k of ['Up', 'Left', 'OK', 'Right', 'Down', 'Back', 'Home']) await page.click(k);
  await page.wait(() => posted('/api/v1/remote').length === 7, { message: '7 key presses' });
  assert.equal(buzz.length, 7);
  assert.equal(page.$('.dpad').getAttribute('aria-label'), 'Direction pad');
  assert.ok(page.$$('.dpad button').every((b) => b.getAttribute('aria-disabled') === 'false'));
  assert.equal(page.$('p.info-line').hidden, true);
  mock.scenario().fail = { 'POST /api/v1/remote': { status: 503, code: 'unavailable', once: true } };
  await page.click('OK');
  await page.wait(() => lastToast() === 'The TV cannot do this right now.', { message: 'error toast' });
  assert.equal(page.$('#toast-region .toast').getAttribute('role'), 'alert');
});

test('remote: without remote permission the keys explain why and send nothing', async () => {
  page = await openMockApp(mock, { path: '/remote' });
  await live();
  mock.bump('permissions', { permissions: { remote: false, wake: false } });
  await page.wait(() => page.$('.dpad button').getAttribute('aria-disabled') === 'true', { message: 'keys disabled' });
  await page.see('Direction keys need remote permission.');
  await page.click('Up');
  assert.equal(lastToast(), 'The TV owner has not allowed remote control from this phone.');
  assert.equal(posted('/api/v1/remote').length, 0);
});

test('remote: the mini player, transport and absolute volume follow the TV', async () => {
  page = await openMockApp(mock, { path: '/remote' });
  await live();
  const mini = await page.wait(() => page.$('a[href="/now"]'));
  assert.equal(mini.getAttribute('aria-label'), 'Alpine Light, 12:14 of 45:07. Open now playing');
  assert.equal(mini.querySelector('.sub').textContent, '12:14 / 45:07');
  assert.equal(page.control('Back 10 seconds').disabled, false);
  await page.click('Back 10 seconds');
  await page.wait(() => page.$('a[href="/now"] .sub').textContent === '12:04 / 45:07', { message: 'seek_by -10' });
  await page.click('Forward 10 seconds');
  await page.wait(() => page.$('a[href="/now"] .sub').textContent === '12:14 / 45:07', { message: 'seek_by 10' });
  await page.click('Pause');
  await page.find('Play');
  assert.equal(mock.snap().now_playing.status, 'paused');
  const range = page.$('.volume input[type=range]');
  assert.equal(range.value, '36');
  assert.equal(range.getAttribute('aria-label'), 'Volume on Living Room TV');
  range.value = '50';
  range.dispatchEvent(new page.window.Event('input'));
  assert.equal(page.$('.volume output').textContent, '50');
  assert.equal(range.getAttribute('aria-valuetext'), '50 percent');
  // The app sends one volume_set after the person stops moving the slider.
  await page.wait(() => mock.snap().now_playing.volume.level === 0.5, { message: 'volume_set 0.5' });
  await page.click('Mute');
  await page.wait(() => page.control('Unmute'), { message: 'muted' });
  assert.equal(page.$('.volume input[type=range]').getAttribute('aria-valuetext'), '50 percent, muted');
  await page.click('Unmute');
  await page.find('Mute');
});

test('remote: relative and fixed volume, live and private items, nothing playing', async () => {
  page = await openMockApp(mock, { path: '/remote' });
  await live();
  setNow({ volume: { mode: 'relative', level: null, muted: false, target: 'Living Room speaker' } });
  await page.find('Volume up');
  assert.equal(page.$('.volume .sub').textContent, 'Living Room speaker');
  await page.click('Volume up');
  await page.click('Volume down');
  await page.wait(() => posted('/api/v1/control').length === 2);
  setNow({ volume: { mode: 'relative', level: null, muted: false, target: null } });
  await page.wait(() => page.$('.volume .sub') && page.$('.volume .sub').textContent === 'Volume');
  setNow({ volume: { mode: 'none' }, live: true, capabilities: ['pause'] });
  await page.see('Volume is set on the TV or speaker itself.');
  assert.equal(page.$('a[href="/now"] .sub').textContent, 'Live');
  assert.equal(page.control('Back 10 seconds').disabled, true, 'no seeking in a live stream');
  setNow({ private: true });
  await page.wait(() => !page.$('a[href="/now"]'), { message: 'private hides the mini player' });
  setNow(null);
  await page.see('Volume appears when something is playing.');
  assert.equal(page.control('Play').disabled, true);
});

test('remote menu: stop after confirming, mute, captions and power', async () => {
  page = await openMockApp(mock, { path: '/remote' });
  await live();
  setNow({ capabilities: ['play', 'pause', 'stop', 'captions'] });
  await page.synced(mock.snap().revision);
  await page.click('More remote actions');
  await menu('Stop playback');
  await page.see('This stops Alpine Light on Living Room TV.');
  await confirm('Cancel');
  assert.equal(posted('/api/v1/control').length, 0);
  await page.click('More remote actions');
  await menu('Stop playback');
  await confirm('Stop');
  await page.wait(() => posted('/api/v1/control').length === 1, { message: 'stop' });
  await page.click('More remote actions');
  await menu('Mute');
  await page.wait(() => mock.snap().now_playing.volume.muted === true, { message: 'muted from the menu' });
  await page.synced(mock.snap().revision);
  await page.click('More remote actions');
  assert.ok(page.dialog().textContent.includes('Unmute'));
  await menu('Unmute');
  await page.wait(() => mock.snap().now_playing.volume.muted === false);
  await page.synced(mock.snap().revision);
  await page.click('More remote actions');
  await menu('Captions');
  await page.wait(() => posted('/api/v1/control').length === 4);
  await page.click('More remote actions');
  await menu('TV power');
  await page.see('Turn off Living Room TV?');
  await confirm('Cancel');
  // With nothing playing the menu's stop names no title and mute is off.
  setNow(null);
  await page.see('Volume appears when something is playing.');
  await page.click('More remote actions');
  const items = [...page.dialog().querySelectorAll('button')].filter((b) => b.textContent);
  assert.deepEqual(items.map((b) => [b.textContent, b.disabled]), [['Stop playback', true], ['Mute', true], ['Captions', true], ['TV power', false]]);
});

test('keyboard: only while the TV asks for text; sends what was typed', async () => {
  page = await openMockApp(mock, { path: '/remote' });
  await live();
  const kb = page.control(/^Keyboard/);
  assert.equal(kb.getAttribute('aria-disabled'), 'true');
  assert.equal(kb.getAttribute('aria-label'), 'Keyboard (only when the TV asks for text)');
  kb.click();
  assert.equal(lastToast(), 'Typing works when a search or text box is selected on the TV.');
  mock.snap().text_input = { focused: true, authorized: true, label: 'Search YouTube' };
  mock.bump('text_input', mock.snap().text_input);
  await page.wait(() => kb.getAttribute('aria-label') === 'Keyboard: type into Search YouTube');
  kb.click();
  await page.see('Type on Living Room TV');
  const input = page.$('#tv-text');
  assert.equal(page.document.activeElement, input);
  assert.equal(page.$('label[for=tv-text]').textContent, 'Search YouTube');
  mock.scenario().fail = { 'POST /api/v1/remote/text': { status: 409, code: 'conflict', once: true } };
  input.value = 'alpine light';
  await page.click('Send text');
  await page.wait(() => lastToast() === 'The TV changed while you were sending. Check and try again.');
  assert.ok(page.dialog(), 'the sheet stays open after an error');
  await page.click('Send text');
  await page.wait(() => !page.dialog(), { message: 'sheet closes after sending' });
  assert.equal(posted('/api/v1/remote/text').length, 2);
  // A text field without a label.
  mock.snap().text_input = { focused: true, authorized: true, label: null };
  mock.bump('text_input', mock.snap().text_input);
  await page.wait(() => kb.getAttribute('aria-label') === 'Keyboard: type into the TV');
  kb.click();
  await page.see('Type on Living Room TV');
  assert.equal(page.$('label[for=tv-text]').textContent, 'Text');
});

test('power: turn off after confirming, wake when allowed, and explain when not possible', async () => {
  page = await openMockApp(mock, { path: '/remote' });
  await live();
  await page.click('TV power');
  await page.see('Whatever is playing stops for everyone watching.');
  await confirm('Turn off');
  await page.wait(() => lastToast() === 'Turning the TV off');
  await page.wait(() => mock.snap().receiver.cec.tv_power === 'standby');
  await page.synced(mock.snap().revision);
  await page.click('TV power');
  await page.wait(() => lastToast() === 'Waking the TV');
  assert.equal(posted('/api/v1/remote/power').length, 2);
  mock.scenario().fail = { 'POST /api/v1/remote/power': { status: 503, code: 'unavailable' } };
  await page.wait(() => mock.snap().receiver.cec.tv_power === 'on');
  await page.synced(mock.snap().revision);
  await page.click('TV power');
  await confirm('Turn off');
  await page.wait(() => lastToast() === 'The TV cannot do this right now.');
  mock.snap().receiver.cec.tv_power = 'standby';
  mock.bump('receiver', mock.snap().receiver);
  await page.synced(mock.snap().revision);
  await page.click('TV power');
  await page.wait(() => page.toasts().filter((t) => t === 'The TV cannot do this right now.').length === 2);
  mock.bump('permissions', { permissions: { remote: true, wake: false } });
  await page.synced(mock.snap().revision);
  await page.click('TV power');
  assert.equal(lastToast(), 'The TV owner has not allowed this phone to wake the TV.');
  mock.snap().receiver.cec = { connected: false, tv_power: 'unknown' };
  mock.bump('receiver', mock.snap().receiver);
  await page.synced(mock.snap().revision);
  await page.click('TV power');
  assert.equal(lastToast(), 'The TV is not reachable over HDMI-CEC, so power cannot be switched from here.');
});

test('now playing: video with a seek bar, transport and sound target', async () => {
  page = await openMockApp(mock, { path: '/now' });
  await page.see('Alpine Light');
  assert.equal(page.$('h1 small').textContent, 'Living Room TV · VacuumTube');
  assert.equal(page.$('h2').textContent, 'Alpine Light');
  assert.equal(page.$('.row.loose p.body').textContent, 'Nature documentary · 2025');
  const seek = page.$('.seek input[type=range]');
  assert.equal(seek.max, '2707');
  assert.equal(seek.value, '734');
  assert.equal(seek.getAttribute('aria-valuetext'), '12 minutes 14 seconds of 45 minutes 7 seconds');
  seek.value = '1000';
  seek.dispatchEvent(new page.window.Event('input'));
  assert.equal(page.$('.seek .times span').textContent, '16:40');
  seek.dispatchEvent(new page.window.Event('change'));
  await page.wait(() => mock.snap().now_playing.position === 1000, { message: 'seek to 1000' });
  await page.see('Sound plays on Living Room TV');
  await page.see('Sent by Alex');
  assert.equal(page.control('Shuffle'), null, 'no shuffle without the capability');
  // Focus stays on the control the person used when the screen redraws.
  const queue = page.control('Open queue');
  queue.focus();
  setNow({ position: 900 });
  await page.wait(() => page.$('.seek input[type=range]').value === '900', { message: 'redraw' });
  assert.equal(queue.isConnected, false);
  assert.equal(page.document.activeElement.getAttribute('aria-label'), 'Open queue');
  await page.click('Pause');
  await page.find('Play');
  await page.click('Close');
  await page.at('/');
});

test('now playing: music with every transport option and a moving position', async () => {
  page = await openMockApp(mock, { path: '/now', scenario: { fixture: 'music' } });
  await page.see('Violet Hour');
  assert.ok(page.$('.music-bg'));
  assert.equal(page.$('.music-art img').getAttribute('alt'), 'Artwork for Violet Hour');
  for (const name of ['Shuffle', 'Previous', 'Next', 'Repeat']) await page.click(name);
  await page.wait(() => posted('/api/v1/control').length === 4, { message: 'four transport controls' });
  const seek = page.$('.seek input[type=range]');
  const before = Number(seek.value);
  // The position follows the clock while playing (rate 1).
  await page.wait(() => Number(page.$('.seek input[type=range]').value) > before || Number(page.$('.seek input[type=range]').value) === 227, { timeout: 3000, message: 'position moves' });
  // Dragging holds the position still.
  const r = page.$('.seek input[type=range]');
  r.dispatchEvent(new page.window.Event('input'));
  setNow({ media: { ...mock.snap().now_playing.media, artwork: null, subtitle: null } });
  await page.wait(() => page.$('.music-art svg'), { message: 'music placeholder' });
  assert.equal(page.$('.row.loose p.body').textContent, 'Music Assistant');
});

test('now playing: statuses, live, nothing and private', async () => {
  page = await openMockApp(mock, { path: '/now' });
  await page.see('Alpine Light');
  setNow({ status: 'ready', media: { title: 'The Crossing', artwork: null }, player: { name: 'Stremio TV' }, sender: null, volume: { mode: 'none' } });
  await page.see('Ready in Stremio TV, not playing yet');
  assert.ok(page.$('.preview-art svg'), 'video placeholder');
  setNow({ status: 'ready', player: null });
  await page.see('Ready in the app, not playing yet');
  assert.equal(page.$('h1 small').textContent, 'Living Room TV · ');
  setNow({ status: 'opening' });
  await page.see('Opening…');
  setNow({ status: 'buffering', live: true, duration: null });
  await page.wait(() => page.$('p.pill[role=status]') && page.$('p.pill[role=status]').textContent === 'buffering');
  await page.see('Live');
  assert.equal(page.$('.seek'), null);
  setNow({ status: 'paused', live: false, duration: null });
  await page.wait(() => !page.$('p.pill'));
  assert.equal(page.$('.seek'), null, 'no seek bar without a duration');
  setNow({ private: true });
  await page.see('Someone is watching privately on the TV.');
  setNow(null);
  await page.see('Nothing is playing on Living Room TV');
  await page.click('Send a link');
  await page.at('/cast');
});

test('queue: items, people, the menu and moves', async () => {
  page = await openMockApp(mock, { path: '/queue' });
  await page.see('Up next');
  await page.wait(() => page.$$('.q-row').length === 3);
  assert.equal(page.$('h1 small').textContent, 'Living Room TV · 3 people');
  assert.equal(page.$('.section-head .sub').textContent, '3 items');
  const titles = () => page.$$('.q-row strong').map((s) => s.textContent);
  assert.deepEqual(titles(), ['Violet Hour', 'Coast by Rail', 'Into the blue']);
  assert.equal(page.$$('.q-row .ellipsis')[1].textContent, 'CouchsideMaya');
  assert.equal(page.$$('.q-row .dur')[0].textContent, '3:47');
  // Who is in the queue: senders and whoever sent what is playing.
  await page.click('Who is in the queue');
  const people = [...page.dialog().querySelectorAll('.panel-row')].map((r) => r.textContent);
  assert.deepEqual(people, ['MayaPaired phone', 'JulesGuest', 'AlexPaired phone']);
  page.dialog().querySelector('button[aria-label=Close]').click();
  // Move down from the menu.
  await page.click('Options for Violet Hour');
  const up = page.control('Move up', page.dialog());
  assert.equal(up.disabled, true, 'the first item cannot move up');
  page.control('Move down', page.dialog()).click();
  await page.wait(() => titles()[1] === 'Violet Hour', { message: 'moved down' });
  await page.wait(() => page.announced() === 'Violet Hour moved to position 2');
  // Move up from the menu.
  await page.click('Options for Violet Hour');
  page.control('Move up', page.dialog()).click();
  await page.wait(() => titles()[0] === 'Violet Hour', { message: 'moved up' });
  // Keyboard: arrows on the handle.
  const handle = () => page.$('.q-row[data-id="i-violet"] [data-role=handle]');
  handle().focus();
  handle().dispatchEvent(new page.window.KeyboardEvent('keydown', { key: 'ArrowUp', bubbles: true }));
  handle().dispatchEvent(new page.window.KeyboardEvent('keydown', { key: 'ArrowDown', bubbles: true }));
  await page.wait(() => titles()[1] === 'Violet Hour', { message: 'arrow down' });
  await page.wait(() => page.document.activeElement === handle(), { message: 'focus follows the moved item' });
  const last = page.$('.q-row[data-id="i-blue"] [data-role=handle]');
  last.dispatchEvent(new page.window.KeyboardEvent('keydown', { key: 'ArrowDown', bubbles: true }));
  await tick();
  assert.equal(titles()[2], 'Into the blue', 'the last item cannot move further down');
  handle().dispatchEvent(new page.window.KeyboardEvent('keydown', { key: 'ArrowUp', bubbles: true }));
  await page.wait(() => titles()[0] === 'Violet Hour', { message: 'arrow up' });
});

test('queue: dragging the handle moves an item by whole rows', async () => {
  page = await openMockApp(mock, { path: '/queue' });
  await page.wait(() => page.$$('.q-row').length === 3);
  const titles = () => page.$$('.q-row strong').map((s) => s.textContent);
  const pe = (type, o) => new page.window.PointerEvent(type, { bubbles: true, pointerId: 1, ...o });
  let handle = page.$('.q-row[data-id="i-violet"] [data-role=handle]');
  const row = handle.closest('.q-row');
  handle.dispatchEvent(pe('pointermove', { clientY: 50 }));
  handle.dispatchEvent(pe('pointerup', { clientY: 50 }));
  handle.dispatchEvent(pe('pointerdown', { button: 2, clientY: 10 }));
  assert.equal(row.classList.contains('dragging'), false, 'only the main button drags');
  handle.dispatchEvent(pe('pointerdown', { button: 0, clientY: 10 }));
  assert.ok(row.classList.contains('dragging'));
  handle.dispatchEvent(pe('pointermove', { clientY: 30 }));
  assert.equal(row.style.transform, 'translateY(20px)');
  handle.dispatchEvent(pe('pointercancel', {}));
  assert.equal(row.classList.contains('dragging'), false);
  assert.equal(row.style.transform, '');
  // A short drag snaps back without a request.
  handle.dispatchEvent(pe('pointerdown', { button: 0, clientY: 10 }));
  handle.dispatchEvent(pe('pointerup', { clientY: 20 }));
  assert.equal(calls(mock, /queue\/move/).length, 0);
  // Two rows down (rows count as 76 px when the layout reports no height).
  handle.dispatchEvent(pe('pointerdown', { button: 0, clientY: 10 }));
  handle.dispatchEvent(pe('pointermove', { clientY: 400 }));
  handle.dispatchEvent(pe('pointerup', { clientY: 400 }));
  await page.wait(() => titles()[2] === 'Violet Hour', { message: 'dragged to the end' });
  await page.wait(() => calls(mock, /queue\/move/).length === 1, { message: 'one move request' });
  handle = page.$('.q-row[data-id="i-violet"] [data-role=handle]');
  assert.ok(handle);
});

test('queue: a stale revision shows the latest order; other move errors are reported', async () => {
  page = await openMockApp(mock, { path: '/queue' });
  await page.wait(() => page.$$('.q-row').length === 3);
  const titles = () => page.$$('.q-row strong').map((s) => s.textContent);
  // Someone else reordered the queue; this phone has not heard yet.
  const r = await fetch(`${mock.url}/__mock/queue-changed-elsewhere`, { method: 'POST' });
  assert.equal(r.status, 200);
  await page.click('Options for Violet Hour');
  page.control('Move down', page.dialog()).click();
  await page.wait(() => lastToast() === 'The queue changed on the TV. This is the latest order.', { message: 'stale toast' });
  await page.wait(() => titles().join() === 'Into the blue,Coast by Rail,Violet Hour', { message: 'latest order' });
  // Now in step again: a refused move is reported plainly.
  mock.scenario().fail = { 'POST /api/v1/queue/move': { status: 403, code: 'forbidden', once: true } };
  await page.click('Options for Into the blue');
  page.control('Move down', page.dialog()).click();
  await page.wait(() => lastToast() === 'The TV does not allow this from your phone.');
  assert.equal(titles()[0], 'Into the blue', 'the order goes back');
});

test('queue: remove after confirming, retry, and items this phone cannot change', async () => {
  page = await openMockApp(mock, { path: '/queue' });
  await page.wait(() => page.$$('.q-row').length === 3);
  await page.click('Options for Coast by Rail');
  page.control('Remove from queue', page.dialog()).click();
  await page.see('It leaves the queue on Living Room TV for everyone.');
  await confirm('Cancel');
  assert.equal(calls(mock, /^DELETE/).length, 0);
  await page.click('Options for Coast by Rail');
  page.control('Remove from queue', page.dialog()).click();
  await confirm('Remove');
  await page.wait(() => page.$$('.q-row').length === 2, { message: 'removed' });
  await page.wait(() => page.announced() === 'Coast by Rail removed');
  mock.scenario().fail = { 'DELETE /api/v1/queue/i-blue': { status: 404, code: 'not_found', once: true } };
  await page.click('Options for Into the blue');
  page.control('Remove from queue', page.dialog()).click();
  await confirm('Remove');
  await page.wait(() => lastToast() === 'That is no longer on the TV.');
  // A failed item can be tried again; one this phone did not add has no actions.
  const q = mock.snap().queue;
  q.items = [
    { ...q.items[0], status: 'failed', can: ['retry', 'remove'] },
    { ...q.items[1], can: [], sender: null, player: null, media: { ...q.items[1].media, live: true, artwork: null } },
    { item_id: 'i-private', private: true },
  ];
  mock.bump('queue', q);
  await page.see('Someone queued this privately');
  assert.equal(page.$$('.q-row')[0].querySelector('.ellipsis:last-child').textContent.includes('failed'), true);
  assert.equal(page.$$('.q-row .dur')[1].textContent, 'Live');
  assert.equal(page.$$('.q-row')[1].querySelector('.ellipsis:not(strong)').textContent, 'Phone');
  await page.click('Options for Violet Hour');
  page.control('Try again', page.dialog()).click();
  // The mock has no retry route: the receiver answer is shown.
  await page.wait(() => calls(mock, /retry$/).length === 1);
  await page.wait(() => page.toasts().filter((t) => t === 'That is no longer on the TV.').length === 2);
  await page.click('Options for Into the blue');
  assert.ok(page.dialog().textContent.includes('Only the person who added this, or the TV owner, can change it.'));
  assert.ok([...page.dialog().querySelectorAll('.menu-list button')].every((b) => b.disabled));
});

test('queue: skip, clear after confirming, the paused banners and an empty queue', async () => {
  page = await openMockApp(mock, { path: '/queue' });
  await page.wait(() => page.$$('.q-row').length === 3);
  await page.click('Queue actions');
  page.control('Skip to next', page.dialog()).click();
  await page.wait(() => lastToast() === 'Skipped to the next item');
  mock.scenario().fail = { 'POST /api/v1/queue/skip': { status: 409, code: 'conflict', once: true } };
  await page.click('Queue actions');
  page.control('Skip to next', page.dialog()).click();
  await page.wait(() => lastToast() === 'The TV changed while you were sending. Check and try again.');
  await page.click('Queue actions');
  page.control('Clear queue', page.dialog()).click();
  await confirm('Cancel');
  mock.scenario().fail = { 'POST /api/v1/queue/clear': { status: 403, code: 'forbidden', once: true } };
  await page.click('Queue actions');
  page.control('Clear queue', page.dialog()).click();
  await confirm('Clear queue');
  await page.wait(() => lastToast() === 'The TV does not allow this from your phone.');
  await page.click('Queue actions');
  page.control('Clear queue', page.dialog()).click();
  await confirm('Clear queue');
  await page.wait(() => lastToast() === 'Queue cleared');
  await page.see('Nothing up next');
  assert.equal(page.$('.section-head .sub').textContent, '0 items');
  const q = mock.snap().queue;
  q.paused_reason = 'awaiting_person'; q.contributors = 1;
  mock.bump('queue', q);
  await page.see('The queue waits until someone picks a source on the TV.');
  assert.equal(page.$('h1 small').textContent, 'Living Room TV · 1 person');
  q.paused_reason = 'tv_in_use';
  mock.bump('queue', q);
  await page.see('The queue waits: something else is playing on the TV.');
  q.paused_reason = 'stopped';
  mock.bump('queue', q);
  await page.see('The queue is paused. Skip to the next item to go on.');
  q.paused_reason = 'player_missing'; q.contributors = 0;
  mock.bump('queue', q);
  await page.see('The queue is paused: the player for the next item is not available.');
  assert.equal(page.$('h1 small').textContent, 'Living Room TV');
  // A queue event with no data and a snapshot without a queue both read as empty.
  mock.bump('queue', null);
  await page.wait(() => !page.text().includes('The queue is paused'));
  await page.see('Nothing up next');
  await page.click('Who is in the queue');
  assert.deepEqual([...page.dialog().querySelectorAll('.panel-row')].map((r) => r.textContent), ['AlexPaired phone']);
});
