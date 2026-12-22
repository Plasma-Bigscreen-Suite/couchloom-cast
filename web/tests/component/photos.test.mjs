// P13 Immich picker, P14 photo controls and P15 file transfer, in happy-dom against the mock
// receiver over HTTP and WebSocket on loopback.
import { test, before, after, afterEach } from 'node:test';
import assert from 'node:assert/strict';
import { startMock, openMockApp, calls } from '../support/mock-app.mjs';
import { tick } from '../support/dom.mjs';

let mock;
let page;
before(async () => { mock = await startMock(); });
after(async () => { await mock.close(); });
afterEach(async () => { if (page) await page.close(); page = null; });

const bodies = (re) => mock.requestLog.filter((r) => re.test(`${r.method} ${r.path}`));
const ALBUM = '/photos/al-italian-summer';

// ---------------------------------------------------------------- albums

test('albums: the owner-chosen albums are listed with a link to each', async () => {
  page = await openMockApp(mock, { path: '/photos' });
  await page.see('Italian summer');
  const row = page.$('a.panel-row');
  assert.equal(row.getAttribute('href'), ALBUM);
  assert.equal(row.textContent, 'Italian summer9 items');
  assert.equal(page.$('h1').textContent, 'Immich albumsDisplay only');
  await page.click('Back');
  await page.at('/');
});

test('albums: refused for this phone, or Immich unavailable', async () => {
  page = await openMockApp(mock, { path: '/photos', scenario: { fail: { 'GET /api/v1/immich/albums': { status: 403, code: 'forbidden' } } } });
  await page.see('Albums are not allowed for this phone');
  await page.see('The TV owner can allow private albums under Phone permissions.');
  await page.close();
  page = await openMockApp(mock, { path: '/photos', scenario: { fail: { 'GET /api/v1/immich/albums': { status: 503, code: 'unavailable' } } } });
  await page.see('Immich is not available');
  await page.see('The TV cannot do this right now.');
});

// ---------------------------------------------------------------- picker

test('picker: tap to select, select all, live album with confirmation, then show on TV', async () => {
  page = await openMockApp(mock, { path: ALBUM });
  await page.wait(() => page.$$('.ph').length === 9, { message: 'nine items' });
  assert.equal(page.$('h1').textContent, 'Italian summerImmich · 9 items');
  const ph = page.$$('.ph');
  assert.equal(ph[0].getAttribute('aria-label'), 'Photo 1 of 9, Vernazza');
  assert.equal(ph[5].getAttribute('aria-label'), 'Video 6 of 9, Monterosso, 0:24');
  assert.ok(ph[5].querySelector('.badge'));
  const action = page.$('.bottom-actions .btn.primary');
  assert.equal(action.disabled, true);
  assert.equal(action.textContent, 'Select photos');
  assert.equal(page.$('.bottom-actions .meta').textContent, 'On Living Room TV');
  ph[5].click(); await tick();
  assert.equal(action.textContent, 'Show 1 video on TV');
  ph[0].click(); await tick();
  assert.equal(action.textContent, 'Show 2 items on TV');
  assert.equal(ph[0].getAttribute('aria-pressed'), 'true');
  ph[5].click(); await tick();
  assert.equal(action.textContent, 'Show 1 photo on TV');
  ph[1].click(); await tick();
  assert.equal(action.textContent, 'Show 2 photos on TV');
  ph[6].click(); ph[5].click(); await tick();
  assert.equal(action.textContent, 'Show 4 items on TV');
  ph[5].click(); ph[6].click(); await tick();
  const two = () => page.$$('.ph').filter((b) => b.getAttribute('aria-pressed') === 'true').length;
  assert.equal(two(), 2);
  // The live switch needs the whole album.
  assert.equal(page.$('#live-album').disabled, true);
  assert.equal(page.text(page.$('#live-album-d')), 'Select the whole album to follow it');
  ph[1].click(); ph[0].click(); await tick();
  const selAll = page.control('Select all 9');
  selAll.click(); await tick();
  await page.wait(() => page.announced() === 'All 9 selected');
  assert.equal(action.textContent, 'Show all 9 as slideshow');
  assert.equal(page.control('Select none').textContent, 'Select none');
  assert.equal(page.$('#live-album').disabled, false);
  // A cancelled confirmation leaves the switch off.
  const live = page.$('#live-album');
  live.checked = true; live.dispatchEvent(new page.window.Event('change'));
  await page.see('Follow the whole album?');
  assert.match(page.dialog().textContent, /New items added to Italian summer in Immich will appear on Living Room TV/);
  page.control('Cancel', page.dialog()).click();
  await page.wait(() => !page.dialog());
  assert.equal(page.$('#live-album').checked, false);
  // Deselecting and selecting again: the last tapped photo is where the slideshow starts.
  page.$$('.ph')[3].click(); await tick();
  page.$$('.ph')[3].click(); await tick();
  assert.equal(page.$('#live-album').parentElement.parentElement.parentElement.querySelector('.meta').textContent, 'Starts at photo 4');
  const live2 = page.$('#live-album');
  live2.checked = true; live2.dispatchEvent(new page.window.Event('change'));
  await page.click('Follow album');
  await page.wait(() => !page.dialog());
  // Select none clears the selection.
  page.control('Select none').click(); await tick();
  await page.wait(() => page.announced() === 'Selection cleared');
  assert.equal(action.disabled, true);
  page.control('Select all 9').click(); await tick();
  // Turning live on then deselecting one turns it off again.
  const live3 = page.$('#live-album');
  live3.checked = true; live3.dispatchEvent(new page.window.Event('change'));
  await page.click('Follow album');
  await page.wait(() => !page.dialog());
  page.$$('.ph')[8].click(); await tick();
  page.$$('.ph')[8].click(); await tick();
  assert.equal(page.$('#live-album').checked, false, 'live needs a fresh confirmation');
  live3.checked = true;
  const l4 = page.$('#live-album'); l4.checked = true; l4.dispatchEvent(new page.window.Event('change'));
  await page.click('Follow album');
  await page.wait(() => !page.dialog());
  action.click();
  await page.at('/photos/now');
  const [resolve] = bodies(/^POST \/api\/v1\/resolve$/);
  assert.ok(resolve);
  const cmds = calls(mock, /^POST \/api\/v1\/commands$/);
  assert.equal(cmds.length, 1);
});

test('picker: the album menu starts a slideshow of the whole album; nothing before it loads', async () => {
  page = await openMockApp(mock, { path: ALBUM, scenario: { fail: { 'GET /api/v1/immich/albums/al-italian-summer': { delay: 300, once: true } } } });
  const dots = await page.find('Album actions');
  dots.click(); await tick();
  assert.equal(page.dialog(), null, 'no menu before the album is known');
  await page.wait(() => page.$$('.ph').length === 9);
  dots.click(); await tick();
  await page.click('Slideshow of the whole album (9)');
  await page.at('/photos/now');
  assert.equal(calls(mock, /^POST \/api\/v1\/commands$/).length, 1);
});

/** Pick the first photo and press the action button. */
async function sendOne() {
  await page.wait(() => page.$$('.ph').length === 9);
  page.$$('.ph')[0].click(); await tick();
  page.$('.bottom-actions .btn.primary').click(); await tick();
}

test('picker: a queued result goes to the queue; a problem or an error is a toast', async () => {
  const queued = { preview_id: 'pv-q', ambiguous: false, problem: null, candidates: [{ media: { type: 'immich_assets', title: '1 photo', source: 'Immich', artwork: null }, players: [{ id: 'immich_viewer', name: 'Immich' }], actions: ['queue'] }] };
  page = await openMockApp(mock, { path: ALBUM, scenario: { resolve: queued } });
  await sendOne();
  await page.at('/queue');
  await page.see('Added to the queue on Living Room TV');
  const cmd = mock.requestLog.find((r) => r.method === 'POST' && r.path === '/api/v1/commands');
  assert.ok(cmd);
  await page.close();

  page = await openMockApp(mock, { path: ALBUM, scenario: { resolve: { preview_id: null, candidates: [], problem: { code: 'unsupported_media', message: 'The TV cannot show videos from this album.' } } } });
  await sendOne();
  await page.see('The TV cannot show videos from this album.');
  assert.equal(page.$('.bottom-actions .btn.primary').disabled, false);
  await page.close();

  page = await openMockApp(mock, { path: ALBUM, scenario: { resolve: { preview_id: null, candidates: [], problem: { code: 'x' } } } });
  await sendOne();
  await page.see('The TV cannot show these.');
  await page.close();

  page = await openMockApp(mock, { path: ALBUM, scenario: { fail: { 'POST /api/v1/resolve': { status: 409, code: 'conflict' } } } });
  await sendOne();
  await page.see('The TV changed while you were sending. Check and try again.');
  assert.equal(page.$('.bottom-actions .btn.primary').disabled, false);
});

test('picker: an ask-only phone asks; an unknown outcome goes to the offline screen', async () => {
  const ask = { preview_id: 'pv-ask', ambiguous: false, problem: null, candidates: [{ media: { type: 'immich_assets', title: '1 photo', source: 'Immich' }, players: [], actions: ['ask', 'queue'] }] };
  page = await openMockApp(mock, { path: ALBUM, scenario: { resolve: ask } });
  await sendOne();
  await page.at(/^\/sent\//);
  await page.see('Waiting for approval');
  await page.close();

  page = await openMockApp(mock, { path: ALBUM });
  await page.wait(() => page.$$('.ph').length === 9);
  page.fetch.fail = (e) => e.path.startsWith('/api/v1/commands');
  await sendOne();
  await page.at('/offline');
  await page.see('Unconfirmed');
});

test('picker: an album that cannot be opened says why', async () => {
  page = await openMockApp(mock, { path: ALBUM, scenario: { fail: { 'GET /api/v1/immich/albums/al-italian-summer': { status: 404, code: 'not_found' } } } });
  await page.see('This album is not available');
  await page.see('That is no longer on the TV.');
  assert.equal(page.$('.grid3'), null);
  await page.click('Back');
  await page.at('/photos');
});

// ---------------------------------------------------------------- photo controls

test('photo controls: nothing showing offers to choose photos', async () => {
  page = await openMockApp(mock, { path: '/photos/now' });
  await page.see('No photos on Living Room TV');
  await page.click('Choose photos');
  await page.at('/photos');
});

test('photo controls: transport, strip, swipe (also right to left) and focus kept across updates', async () => {
  page = await openMockApp(mock, { path: '/photos/now', scenario: { fixture: 'photos' } });
  await page.see('Italian summerLiving Room TV · Immich');
  assert.equal(page.$('h2.h-m').textContent, 'Riomaggiore');
  assert.equal(page.$('.photo-main .badge').textContent, '4 of 9');
  assert.equal(page.$('.photo-main img').getAttribute('alt'), 'Photo at Riomaggiore');
  assert.equal(page.$('.strip [aria-current="true"]').getAttribute('aria-label'), 'Show photo 4, Riomaggiore');
  assert.equal(page.control(/^Slideshow · /).textContent, 'Slideshow · 8 seconds · Crossfade');
  const next = page.control('Next photo');
  next.focus();
  next.click();
  await page.wait(() => page.$('.photo-main .badge').textContent === '5 of 9', { message: 'next' });
  assert.equal(page.document.activeElement.getAttribute('aria-label'), 'Next photo', 'focus stays on the same control');
  await page.click('Previous photo');
  await page.wait(() => page.$('.photo-main .badge').textContent === '4 of 9');
  await page.click('Show video 6, Monterosso');
  await page.wait(() => page.$('.photo-main .badge').textContent === '6 of 9');
  await page.click('Pause slideshow');
  await page.find('Play slideshow');
  await page.click('Play slideshow');
  await page.find('Pause slideshow');
  // Swipe left goes forward; a short drag does nothing.
  const swipe = async (from, to) => {
    const main = page.$('.photo-main');
    main.dispatchEvent(new page.window.PointerEvent('pointerdown', { clientX: from, bubbles: true }));
    main.dispatchEvent(new page.window.PointerEvent('pointerup', { clientX: to, bubbles: true }));
    await tick();
  };
  page.$('.photo-main').dispatchEvent(new page.window.PointerEvent('pointerup', { clientX: 5, bubbles: true }));
  await swipe(200, 180);
  await swipe(300, 100);
  await page.wait(() => page.$('.photo-main .badge').textContent === '7 of 9', { message: 'swipe forward' });
  const controls = bodies(/^POST \/api\/v1\/photos\/control$/).length;
  assert.equal(controls, 6, 'next, previous, goto, pause, play, swipe');
  // Right to left: a swipe to the right goes forward.
  page.document.documentElement.dir = 'rtl';
  mock.snap().photos.index = 2;
  mock.bump('photos', mock.snap().photos);
  await page.wait(() => page.$('.photo-main .badge').textContent === '3 of 9');
  await swipe(100, 300);
  await page.wait(() => page.$('.photo-main .badge').textContent === '4 of 9', { message: 'rtl swipe' });
  await swipe(300, 100);
  await page.wait(() => page.$('.photo-main .badge').textContent === '3 of 9', { message: 'rtl back' });
});

test('photo controls: a video without a place, a picture without artwork, and a refused control', async () => {
  page = await openMockApp(mock, { path: '/photos/now', scenario: { fixture: 'photos' } });
  await page.see('Riomaggiore');
  const ph = mock.snap().photos;
  ph.items = [{ asset_id: 'v1', kind: 'video', duration: 24 }, { asset_id: 'p2', kind: 'photo' }];
  ph.index = 0; ph.album = null; ph.playing = false; ph.options = { duration: 5, transition: 'slide', live: true };
  mock.bump('photos', ph);
  await page.wait(() => page.$('h2.h-m').textContent === 'Video 1 of 2');
  assert.equal(page.$('h1').textContent, 'PhotosLiving Room TV · Immich');
  assert.equal(page.$('.photo-main img'), null, 'no artwork, an icon instead');
  assert.equal(page.control(/^Slideshow · /).textContent, 'Slideshow · 5 seconds · Slide · Live');
  ph.options = { transition: 'none' }; ph.index = 7;
  mock.bump('photos', ph);
  await page.wait(() => page.$('h2.h-m').textContent === 'Photo 2 of 2', { message: 'index clamped' });
  assert.equal(page.$('.photo-main img'), null);
  assert.equal(page.control(/^Slideshow · /).textContent, 'Slideshow · 8 seconds · No transition');
  mock.scenario().fail = { 'POST /api/v1/photos/control': { status: 501, code: 'unsupported' } };
  await page.click('Next photo');
  await page.see('The current player does not support this.');
  await page.click('Close');
  await page.at('/');
});

test('photo controls: options are applied in one request; live needs the whole album and a confirmation', async () => {
  page = await openMockApp(mock, { path: '/photos/now', scenario: { fixture: 'photos' } });
  await page.see('Riomaggiore');
  await page.click('Slideshow options');
  const dlg = page.dialog();
  const pick = (id, v) => { const s = dlg.querySelector(`#${id}`); s.value = v; s.dispatchEvent(new page.window.Event('change')); };
  pick('duration', '15');
  pick('transition', 'slide');
  pick('fit', 'fill');
  const loop = dlg.querySelector('#opt-loop');
  loop.checked = false; loop.dispatchEvent(new page.window.Event('change'));
  const live = dlg.querySelector('#opt-live');
  assert.equal(live.disabled, false, 'the whole album is showing');
  live.checked = true; live.dispatchEvent(new page.window.Event('change'));
  await page.wait(() => page.$$('dialog').length === 2);
  page.control('Cancel', page.$$('dialog')[1]).click();
  await page.wait(() => page.$$('dialog').length === 1);
  assert.equal(live.checked, false);
  live.checked = true; live.dispatchEvent(new page.window.Event('change'));
  await page.wait(() => page.$$('dialog').length === 2);
  page.control('Follow album', page.$$('dialog')[1]).click();
  await page.wait(() => page.$$('dialog').length === 1);
  page.control('Apply', dlg).click();
  await page.wait(() => page.announced() === 'Slideshow options updated');
  await page.wait(() => page.control(/^Slideshow · /).textContent === 'Slideshow · 15 seconds · Slide · Live');
  assert.deepEqual(mock.snap().photos.options, { duration: 15, transition: 'slide', loop: false, fit: 'fill', live: true });
  // Turning live off needs no confirmation; a partial slideshow cannot go live.
  page.control(/^Slideshow · /).click(); await tick();
  const d2 = page.dialog();
  const live2 = d2.querySelector('#opt-live');
  live2.checked = false; live2.dispatchEvent(new page.window.Event('change'));
  await tick();
  assert.equal(page.$$('dialog').length, 1);
  page.control('Close', d2).click();
  const ph = mock.snap().photos;
  ph.items = ph.items.slice(0, 3); ph.options = null;
  mock.bump('photos', ph);
  await page.wait(() => page.$('.photo-main .badge').textContent === '4 of 3' || page.$('.photo-main .badge').textContent === '3 of 3');
  await page.click('Slideshow options');
  assert.equal(page.dialog().querySelector('#opt-live').disabled, true);
  assert.equal(page.text(page.dialog().querySelector('#opt-live-d')), 'Only for a whole album');
});

// ---------------------------------------------------------------- file transfer

function choose(file) {
  const input = page.$('#file-input');
  Object.defineProperty(input, 'files', { value: [file], configurable: true });
  input.dispatchEvent(new page.window.Event('change'));
  return tick();
}
const bigVideo = () => new File([new Uint8Array(300 * 1024).fill(7)], 'Into the blue.mp4', { type: 'video/mp4' });

test('file: choose a video, send it in chunks, wait for the TV, then preview', async () => {
  page = await openMockApp(mock, { path: '/file?kind=media' });
  await page.see('Choose photos or a video from this phone');
  assert.equal(page.$('#file-input').getAttribute('accept'), 'image/*,video/*');
  let clicked = 0;
  page.$('#file-input').addEventListener('click', () => { clicked += 1; });
  await page.click('Choose file');
  assert.equal(clicked, 1);
  // An empty pick changes nothing.
  Object.defineProperty(page.$('#file-input'), 'files', { value: [], configurable: true });
  page.$('#file-input').dispatchEvent(new page.window.Event('change'));
  await choose(bigVideo());
  await page.see('Into the blue.mp4');
  await page.see('Video');
  await page.see('300 KB');
  const video = page.$('video');
  assert.match(video.getAttribute('src'), /^blob:/);
  video.dispatchEvent(new page.window.Event('loadedmetadata'));
  await page.click('Choose another');
  assert.equal(clicked, 2);
  await page.click('Send to TV');
  await page.at('/preview');
  await page.see('Into the blue.mp4');
  const puts = mock.requestLog.filter((r) => r.method === 'PUT');
  assert.deepEqual(puts.map((r) => r.path.replace(/t-\w+/, 't-x')), ['/api/v1/transfers/t-x?offset=0', '/api/v1/transfers/t-x?offset=262144']);
  assert.ok(page.window.document.getElementById('announcer'));
  const pending = JSON.parse(page.window.sessionStorage.getItem('couchloom.pending.v1'));
  assert.match(pending.transfer_id, /^t-/);
  assert.equal(pending.title, 'Into the blue.mp4');
});

test('file: a photo, a song and another file show the right preview', async () => {
  page = await openMockApp(mock, { path: '/file' });
  await page.see('Choose a photo, video or song from this phone');
  assert.equal(page.$('#file-input').getAttribute('accept'), 'image/*,video/*,audio/*');
  await choose(new File(['x'], 'beach.jpg', { type: 'image/jpeg' }));
  await page.see('Photo');
  assert.ok(page.$('.preview-art img'));
  await choose(new File(['x'], 'song.mp3', { type: 'audio/mpeg' }));
  await page.see('Audio');
  assert.equal(page.$('.preview-art img'), null);
  await choose(new File(['x'], 'notes.pdf', { type: 'application/pdf' }));
  await page.see('notes.pdf');
  assert.equal(page.$('.stack-sm p.body').firstChild.textContent, 'File');
  await page.click('Back');
  await page.at('/');
});

test('file: one dropped chunk is retried; a refused chunk ends the transfer and removes it', async () => {
  page = await openMockApp(mock, { path: '/file' });
  await page.see('Choose a photo');
  let dropped = 0;
  page.fetch.fail = (e) => e.method === 'PUT' && dropped++ === 0;
  await choose(new File([new Uint8Array(1000)], 'clip.mp4', { type: 'video/mp4' }));
  await page.click('Send to TV');
  await page.at('/preview', { timeout: 10000 });
  assert.equal(mock.requestLog.filter((r) => r.method === 'PUT').length, 1, 'the dropped attempt never reached the TV');
  await page.close();

  page = await openMockApp(mock, { path: '/file' });
  await page.see('Choose a photo');
  // The TV disagrees about the offset: a definite refusal, not retried.
  page.fetch.fail = (e) => { if (e.method === 'PUT') mock.snap().transfers.at(-1).received = 5; return false; };
  await choose(new File([new Uint8Array(1000)], 'clip.mp4', { type: 'video/mp4' }));
  await page.click('Send to TV');
  await page.see('The TV changed while you were sending. Check and try again. Nothing was kept on the TV.');
  assert.equal(mock.requestLog.filter((r) => r.method === 'DELETE' && r.path.startsWith('/api/v1/transfers/')).length, 1);
  page.fetch.fail = null;
  await page.click('Try again');
  await page.at('/preview');
});

test('file: no room on the TV, an unreadable file and a TV that rejects the file', async () => {
  page = await openMockApp(mock, { path: '/file', scenario: { fail: { 'POST /api/v1/transfers': { status: 413, code: 'too_large', once: true } } } });
  await page.see('Choose a photo');
  await choose(new File(['x'], 'huge.mp4', { type: 'video/mp4' }));
  await page.click('Send to TV');
  await page.see('The TV does not have enough free space for this file. Nothing was kept.');
  assert.equal(page.control('Try again'), null, 'no retry for a full TV');
  let clicked = 0;
  page.$('#file-input').addEventListener('click', () => { clicked += 1; });
  await page.click('Choose another file');
  assert.equal(clicked, 1);

  class GoneFile extends File { slice() { return { size: 0, arrayBuffer: async () => { throw new Error('NotReadableError'); } }; } }
  await choose(new GoneFile(['abc'], 'gone.jpg', { type: 'image/jpeg' }));
  await page.click('Send to TV');
  await page.see('The file is no longer available on this phone. Choose it again.');
  assert.equal(page.control('Try again'), null);
  assert.equal(mock.requestLog.filter((r) => r.method === 'DELETE').length, 1, 'the half-made transfer is removed');

  // The TV checks the file and refuses it.
  page.fetch.fail = (e) => { if (e.method === 'PUT') mock.snap().transfers.at(-1).size = 1e9; return false; };
  await choose(new File(['abc'], 'bad.mp4', { type: 'video/mp4' }));
  await page.click('Send to TV');
  await page.see('Checking the file on the TV');
  const t = mock.snap().transfers.at(-1);
  mock.bump('transfer', { ...t, state: 'failed' });
  await page.see('The TV could not play this file. Nothing was kept.');
  assert.equal(page.path, '/file');
});

test('file: cancel while sending or while the TV checks; leaving the screen cancels too', async () => {
  page = await openMockApp(mock, { path: '/file', scenario: { slowUpload: 400 } });
  await page.see('Choose a photo');
  await choose(new File(['abc'], 'clip.mp4', { type: 'video/mp4' }));
  await page.click('Send to TV');
  await page.wait(() => mock.requestLog.some((r) => r.method === 'PUT'));
  await page.click('Cancel transfer');
  await page.see('Transfer canceled. The TV removed its copy.');
  await page.see('Choose a photo, video or song from this phone');
  assert.equal(mock.requestLog.filter((r) => r.method === 'DELETE').length, 1);
  await page.close();

  page = await openMockApp(mock, { path: '/file' });
  await page.see('Choose a photo');
  page.fetch.fail = (e) => { if (e.method === 'PUT') mock.snap().transfers.at(-1).size = 1e9; return false; };
  await choose(new File(['abc'], 'clip.mp4', { type: 'video/mp4' }));
  await page.click('Send to TV');
  await page.see('Checking the file on the TV');
  await page.click('Cancel transfer');
  await page.see('Transfer canceled. The TV removed its copy.');
  await tick(5);
  assert.equal(page.path, '/file', 'a canceled transfer is not previewed');
  assert.equal(page.window.sessionStorage.getItem('couchloom.pending.v1'), null);
  await page.close();

  page = await openMockApp(mock, { path: '/file', scenario: { slowUpload: 400 } });
  await page.see('Choose a photo');
  await choose(new File(['abc'], 'clip.mp4', { type: 'video/mp4' }));
  await page.click('Send to TV');
  await page.wait(() => mock.requestLog.some((r) => r.method === 'PUT'));
  await page.go('/more');
  await page.wait(() => mock.requestLog.some((r) => r.method === 'DELETE' && r.path.startsWith('/api/v1/transfers/')), { message: 'removed on leave' });
  assert.deepEqual(page.toasts(), [], 'leaving cancels quietly');
});
