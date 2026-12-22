// UI building blocks (ui/dom.js, ui/icons.js, ui/components.js) in a happy-dom page, with an
// in-memory screen context. No network.
import { test, beforeEach, afterEach, mock } from 'node:test';
import assert from 'node:assert/strict';
import { installDom, uninstallDom, tick } from '../support/dom.mjs';
import { fakeCtx } from '../support/fake-ctx.mjs';
import { h, clear, replace, link, btn, linkBtn, iconBtn, toggle, art, thumb, appbar, nextId } from '../../src/js/ui/dom.js';
import { icon, mark, ICON_NAMES } from '../../src/js/ui/icons.js';
import {
  knownTvs, rememberTv, forgetTv, connLabel, roomSelector, openRoomSheet, sheet, confirmDialog, nowCard,
  statusWord, control, statusCard, connectionBanner, mediaRow, previewArt, emptyState,
} from '../../src/js/ui/components.js';
import { ApiError } from '../../src/js/core/api.js';

const NP = {
  item_id: 'i-alpine', status: 'playing', media: { title: 'Alpine Light', artwork: '/api/v1/art/alpine-light.jpg' },
  player: { name: 'VacuumTube' }, sender: { name: 'Alex' }, position: 734, position_at: new Date().toISOString(), duration: 2707, rate: 1,
  capabilities: ['play', 'pause'],
};
const snap = (extra = {}) => ({ tv: { id: 'tv-1', name: 'Living Room TV' }, now_playing: null, ...extra });

let win;
beforeEach(() => { win = installDom({ url: 'https://cast.home.example/' }); });
afterEach(async () => { mock.timers.reset(); await uninstallDom(); });

test('h sets classes, text, styles, listeners, dataset, properties and attributes', () => {
  let clicked = 0;
  const el = h('button', { class: 'btn', text: 'Go', style: { width: '10px' }, onclick: () => { clicked += 1; }, dataset: { id: '7' }, disabled: true, 'aria-label': 'Go now', hidden: false, title: null, list: 'x', autofocus: true });
  assert.equal(el.className, 'btn');
  assert.equal(el.textContent, 'Go');
  assert.equal(el.style.width, '10px');
  assert.equal(el.dataset.id, '7');
  assert.equal(el.disabled, true);
  assert.equal(el.getAttribute('aria-label'), 'Go now');
  assert.equal(el.hasAttribute('hidden'), false);
  assert.equal(el.hasAttribute('title'), false);
  assert.equal(el.getAttribute('list'), 'x', 'list is always an attribute');
  el.disabled = false; el.click();
  assert.equal(clicked, 1);
  const p = h('p', null, 'a', 1, null, false, true, [h('b', { text: 'x' }), ['y']], '<i>not html</i>');
  assert.equal(p.innerHTML, 'a1<b>x</b>y&lt;i&gt;not html&lt;/i&gt;');
  assert.equal(h('input', { required: true }).getAttribute('required'), '');
});

test('clear, replace, link, buttons, toggle, art, thumb and appbar', () => {
  const box = h('div', null, h('span'), h('span'));
  assert.equal(clear(box).children.length, 0);
  replace(box, 'one', h('i'));
  assert.equal(box.innerHTML, 'one<i></i>');
  const a = link('/queue', { class: 'x' }, 'Queue');
  assert.equal(a.getAttribute('href'), '/queue');
  assert.ok(a.hasAttribute('data-nav'));
  const b = btn('Play', { ico: 'play', kind: 'secondary', disabled: true, attrs: { 'aria-haspopup': 'dialog' } });
  assert.equal(b.className, 'btn secondary');
  assert.equal(b.type, 'button');
  assert.ok(b.querySelector('svg'));
  assert.equal(b.getAttribute('aria-haspopup'), 'dialog');
  assert.equal(btn('Plain').querySelector('svg'), null);
  const lb = linkBtn('Help', '/help', { ico: 'help' });
  assert.equal(lb.className, 'btn primary');
  assert.ok(lb.querySelector('svg'));
  assert.equal(linkBtn('Help', '/help').querySelector('svg'), null);
  const ib = iconBtn('close', 'Close', null, { cls: 'mint', attrs: { id: 'x' } });
  assert.equal(ib.getAttribute('aria-label'), 'Close');
  assert.equal(ib.id, 'x');

  const seen = [];
  const t = toggle({ id: 'loop', label: 'Loop', desc: 'Start again', checked: true, onChange: (v) => seen.push(v), lead: 'repeat' });
  const input = t.querySelector('input');
  assert.equal(input.getAttribute('role'), 'switch');
  assert.equal(input.getAttribute('aria-describedby'), 'loop-d');
  assert.equal(t.querySelector('#loop-d').textContent, 'Start again');
  assert.ok(t.querySelector('.lead svg'));
  input.checked = false; input.dispatchEvent(new win.Event('change'));
  assert.deepEqual(seen, [false]);
  const bare = toggle({ id: 'b', label: 'B' });
  assert.equal(bare.querySelector('input').hasAttribute('aria-describedby'), false);
  assert.equal(bare.querySelector('.lead'), null);
  bare.querySelector('input').dispatchEvent(new win.Event('change'));

  const pic = art('/api/v1/art/a.jpg', { cls: 'hero', alt: 'Room' });
  assert.equal(pic.className, 'art hero');
  const img = pic.querySelector('img');
  assert.equal(img.getAttribute('referrerpolicy'), 'no-referrer');
  img.dispatchEvent(new win.Event('error'));
  assert.equal(pic.querySelector('img'), null, 'a broken picture becomes the placeholder icon');
  assert.ok(pic.querySelector('svg'));
  assert.equal(art(null).className, 'art placeholder ');
  assert.ok(thumb('/api/v1/art/a.jpg').querySelector('img'));
  assert.ok(thumb(null).querySelector('svg'));

  const back = appbar({ title: 'Queue', sub: '3 people', back: () => {}, actions: [h('i')], big: true });
  assert.equal(back.querySelector('h1').className, 'title big');
  assert.equal(back.querySelector('small').textContent, '3 people');
  assert.equal(back.querySelector('button').getAttribute('aria-label'), 'Back');
  assert.equal(appbar({ title: 'X', close: () => {} }).querySelector('button').getAttribute('aria-label'), 'Close');
  const brand = appbar({ title: h('div', { class: 'brand' }), brand: true });
  assert.equal(brand.querySelector('h1'), null);
  assert.equal(brand.querySelector('button'), null);
  assert.notEqual(nextId(), nextId());
  assert.match(nextId('row'), /^row-\d+$/);
});

test('icons are decorative unless labelled; unknown names fall back; the mark is the logo', () => {
  const i = icon('play', { size: 16, cls: 'x', stroke: 3 });
  assert.equal(i.getAttribute('aria-hidden'), 'true');
  assert.equal(i.getAttribute('width'), '16');
  assert.equal(i.getAttribute('stroke-width'), '3');
  assert.equal(i.getAttribute('class'), 'ico x');
  const l = icon('lock', { label: 'Not "allowed" <here> & now' });
  assert.equal(l.getAttribute('role'), 'img');
  assert.equal(l.getAttribute('aria-label'), 'Not "allowed" <here> & now');
  assert.equal(icon('no-such-icon').innerHTML, icon('info').innerHTML);
  assert.ok(ICON_NAMES.length > 70);
  for (const n of ICON_NAMES) assert.ok(icon(n).querySelector('path, rect, circle'), n);
  const m = mark({ size: 48 });
  assert.equal(m.getAttribute('height'), '42');
  assert.equal(mark().getAttribute('width'), '30');
});

test('known TVs: remember, list, forget, and survive bad or unavailable storage', () => {
  assert.deepEqual(knownTvs(), []);
  rememberTv(null);
  rememberTv({});
  assert.deepEqual(knownTvs(), []);
  localStorage.setItem('couchloom.tvs.v1', JSON.stringify([{ origin: 'https://bedroom.home.example', name: 'Bedroom TV' }, { origin: 'x' }, null]));
  rememberTv({ name: 'Living Room TV', tv_id: 'tv-1' });
  rememberTv({ name: 'Living Room TV' });
  assert.deepEqual(knownTvs(), [
    { origin: 'https://cast.home.example', name: 'Living Room TV', tv_id: null },
    { origin: 'https://bedroom.home.example', name: 'Bedroom TV' },
  ]);
  forgetTv('https://bedroom.home.example');
  assert.deepEqual(knownTvs().map((t) => t.name), ['Living Room TV']);
  localStorage.setItem('couchloom.tvs.v1', '{not json');
  assert.deepEqual(knownTvs(), []);
  const broken = { getItem: () => '[]', setItem: () => { throw new Error('QuotaExceededError'); } };
  const real = globalThis.localStorage;
  globalThis.localStorage = broken;
  try {
    assert.doesNotThrow(() => rememberTv({ name: 'Living Room TV' }));
    assert.doesNotThrow(() => forgetTv('https://cast.home.example'));
  } finally { globalThis.localStorage = real; }
});

test('connLabel names every connection state', () => {
  assert.equal(connLabel('live'), 'Connected');
  assert.equal(connLabel('offline'), 'Offline, reconnecting');
  assert.equal(connLabel('unauthorized'), 'Signed out');
  assert.equal(connLabel('connecting'), 'Connecting');
});

test('room selector follows the connection and opens the TV sheet with the other TVs', async () => {
  localStorage.setItem('couchloom.tvs.v1', JSON.stringify([{ origin: 'https://bedroom.home.example', name: 'Bedroom TV' }]));
  const ctx = fakeCtx({ snap: snap(), conn: 'connecting' });
  const b = roomSelector(ctx);
  document.body.append(b);
  assert.equal(b.dataset.conn, 'connecting');
  ctx.set({ conn: 'offline' });
  assert.equal(b.dataset.conn, 'offline');
  ctx.set({ conn: 'live' });
  assert.equal(b.getAttribute('aria-label'), 'Living Room TV, Connected. Change TV');
  b.click();
  const dlg = document.querySelector('dialog.sheet');
  assert.ok(dlg.open);
  assert.equal(dlg.querySelector('h2').textContent, 'Choose a TV');
  const rows = [...dlg.querySelectorAll('.panel-row')].map((r) => r.textContent);
  assert.deepEqual(rows, ['Living Room TVConnected · This address', 'Bedroom TVOpens bedroom.home.example']);
  assert.equal(dlg.querySelector('a.panel-row').getAttribute('href'), 'https://bedroom.home.example/');
  dlg.querySelector('.panel-row.selected').click();
  assert.equal(document.querySelector('dialog'), null, 'choosing this TV closes the sheet');
  assert.equal(document.activeElement, b, 'focus goes back to the opener');
  openRoomSheet(ctx, b);
  document.querySelector('dialog a[href="/connect"]').click();
  assert.equal(document.querySelector('dialog'), null, 'Pair another TV closes the sheet');
});

test('sheet: close button, Escape, backdrop click, closing twice and a removed opener', () => {
  const opener = h('button', { text: 'open' });
  document.body.append(opener);
  const closed = [];
  const s = sheet({ title: 'Options', body: h('p', { text: 'Body' }), opener, onClose: (v) => closed.push(v) });
  assert.equal(s.dialog.getAttribute('aria-labelledby'), s.dialog.querySelector('h2').id);
  s.dialog.querySelector('button[aria-label=Close]').click();
  s.close('again');
  assert.deepEqual(closed, [undefined], 'closes once');
  const esc = sheet({ title: 'Esc', body: [], opener, labelledBy: 'custom' });
  assert.equal(esc.dialog.getAttribute('aria-labelledby'), 'custom');
  const cancel = new win.Event('cancel', { cancelable: true });
  esc.dialog.dispatchEvent(cancel);
  assert.equal(cancel.defaultPrevented, true);
  assert.equal(esc.dialog.isConnected, false);
  const bd = sheet({ title: 'Backdrop', body: [h('p', { class: 'inside' })], opener });
  bd.dialog.querySelector('.inside').click();
  assert.equal(bd.dialog.isConnected, true, 'a click inside keeps it open');
  bd.dialog.dispatchEvent(new win.MouseEvent('click', { bubbles: true }));
  assert.equal(bd.dialog.isConnected, false, 'a click on the backdrop closes it');
  opener.remove();
  const gone = sheet({ title: 'No opener', body: [], opener });
  gone.dialog.close = () => { throw new Error('not open'); };
  assert.doesNotThrow(() => gone.close());
  assert.equal(gone.dialog.isConnected, false);
});

test('confirmDialog resolves true on OK and false on cancel, with alertdialog role', async () => {
  const yes = confirmDialog({ title: 'Stop playback?', body: 'This stops it.', ok: 'Stop', danger: true });
  let dlg = document.querySelector('dialog');
  assert.equal(dlg.getAttribute('role'), 'alertdialog');
  assert.equal(dlg.querySelector('.btn.danger').textContent, 'Stop');
  dlg.querySelector('.btn.danger').click();
  assert.equal(await yes, true);
  const no = confirmDialog({ title: 'Clear?' });
  dlg = document.querySelector('dialog');
  assert.equal(dlg.querySelector('p.body'), null, 'no body text');
  assert.equal(dlg.querySelector('.btn.primary').textContent, 'Confirm');
  dlg.querySelector('.btn.secondary').click();
  assert.equal(await no, false);
});

test('nowCard: loading, nothing playing, private, playing with a moving bar, live, paused', async () => {
  mock.timers.enable({ apis: ['setInterval'] });
  const ctx = fakeCtx({ snap: null });
  const card = nowCard(ctx);
  assert.ok(card.querySelector('.skeleton'));
  assert.equal(card.querySelector('.skeleton').style.height, '206px');
  assert.equal(nowCard(fakeCtx({ snap: null }), { compact: true }).querySelector('.skeleton').style.height, '190px');
  ctx.set({ snap: snap() });
  assert.equal(card.textContent, 'Nothing is playing on Living Room TVSend a link, photos or a file and it shows up here.');
  ctx.set({ snap: snap({ now_playing: { private: true } }) });
  assert.equal(card.textContent, 'Private session on the TVSomeone is watching privately.');
  const np = { ...NP, position_at: new Date(Date.now()).toISOString() };
  ctx.set({ snap: snap({ now_playing: np }) });
  const a = card.querySelector('a.now-card');
  assert.equal(a.getAttribute('href'), '/now');
  assert.equal(a.getAttribute('aria-label'), 'Now playing: Alpine Light, VacuumTube, sent by Alex. Open controls');
  assert.equal(card.querySelector('.bg img').getAttribute('src'), '/api/v1/art/alpine-light.jpg');
  assert.equal(card.querySelector('.badge').textContent, 'Now playing');
  const bar = card.querySelector('.progress i');
  const w0 = parseFloat(bar.style.width);
  assert.ok(Math.abs(w0 - (734 / 2707) * 100) < 0.5, `starts near 27%, got ${w0}`);
  np.position_at = new Date(Date.now() - 600000).toISOString();
  mock.timers.tick(1000);
  assert.ok(parseFloat(bar.style.width) > w0 + 20, 'the bar follows the playing position');
  assert.equal(card.querySelector('button.play').getAttribute('aria-label'), 'Pause');
  ctx.set({ snap: snap({ now_playing: { ...NP, live: true, status: 'paused', media: {}, player: null, sender: null, capabilities: [] } }) });
  assert.equal(card.querySelector('.meta').textContent, 'Live');
  assert.equal(card.querySelector('button.play'), null, 'no play button without the capability');
  assert.equal(card.querySelector('a').getAttribute('aria-label'), 'Now playing: Untitled, . Open controls');
  assert.equal(card.querySelector('.bg img'), null);
  ctx.set({ snap: snap({ now_playing: { ...NP, status: 'opening', duration: 0, position: null, capabilities: ['play'] } }) });
  assert.equal(card.querySelector('.progress').getAttribute('aria-valuemax'), '0');
  assert.equal(card.querySelector('.progress i').style.width, '0%');
  card.querySelector('button.play').click();
  assert.equal(ctx.calls[0].body.action, 'play');
  ctx.cleanup();
});

test('statusWord, statusCard, connection banner, media rows, preview art and empty state', async () => {
  assert.deepEqual(['playing', 'paused', 'opening', 'ready', 'queued', 'awaiting_approval', 'ended'].map(statusWord),
    ['Now playing', 'Paused', 'Opening', 'Ready on TV', 'Queued', 'Waiting', 'On the TV']);
  const warn = statusCard('declined', { tvName: 'Living Room TV' });
  assert.equal(warn.dataset.tone, 'warn');
  assert.equal(warn.getAttribute('role'), 'status');
  assert.equal(warn.querySelector('strong').textContent, 'Declined');
  assert.equal(statusCard('queued', { live: false }).getAttribute('role'), null);
  assert.ok(statusCard(null).querySelector('svg'));
  assert.ok(statusCard('awaiting_approval').querySelector('svg'));

  const ctx = fakeCtx({ snap: snap(), conn: 'live' });
  const banner = connectionBanner(ctx);
  assert.equal(banner.hidden, true);
  ctx.set({ conn: 'offline' });
  assert.equal(banner.hidden, false);
  assert.equal(banner.querySelector('span').textContent, 'Living Room TV is not answering. Reconnecting…');
  banner.querySelector('button').click();
  assert.equal(ctx.reconnects, 1);
  ctx.set({ conn: 'live' });
  assert.equal(banner.hidden, true);

  let opened = 0;
  const r = mediaRow({ title: 'Violet Hour', artwork: '/api/v1/art/violet-hour.jpg' }, { sub: 'Couchside', onMain: () => { opened += 1; }, mainLabel: 'Violet Hour. Options', trail: h('i') });
  r.querySelector('button.main').click();
  assert.equal(opened, 1);
  assert.equal(r.querySelector('button.main').getAttribute('aria-label'), 'Violet Hour. Options');
  assert.ok(r.querySelector('.thumb img'));
  const plain = mediaRow({}, { ph: 'music' });
  assert.equal(plain.querySelector('strong').textContent, 'Untitled');
  assert.equal(plain.querySelector('button'), null);
  assert.equal(plain.querySelectorAll('.ellipsis').length, 1, 'no sub line');
  assert.equal(mediaRow({ title: 'x' }, { onMain: () => {} }).querySelector('button').hasAttribute('aria-label'), false);

  assert.equal(previewArt({ live: true }).querySelector('.badge').textContent, 'Live');
  assert.equal(previewArt({ duration: 227 }).querySelector('.badge').textContent, '3:47');
  assert.equal(previewArt({}).querySelector('.badge'), null);
  const e = emptyState({ title: 'Nothing here', action: h('a', { text: 'Go' }) });
  assert.equal(e.textContent, 'Nothing hereGo');
  assert.equal(emptyState({ ico: 'queue', title: 'T', text: 'More' }).querySelector('.sub').textContent, 'More');
});

test('control posts the action for the current item, does nothing without one and reports errors', async () => {
  const idle = fakeCtx({ snap: snap() });
  await control(idle, 'pause');
  assert.equal(idle.calls.length, 0);
  const ctx = fakeCtx({ snap: snap({ now_playing: NP }) });
  await control(ctx, 'volume_set', 0.5);
  assert.equal(ctx.calls[0].path, '/api/v1/control');
  assert.equal(ctx.calls[0].body.item_id, 'i-alpine');
  assert.equal(ctx.calls[0].body.value, 0.5);
  assert.match(ctx.calls[0].body.command_id, /^[0-9a-f-]{36}$/);
  const failing = fakeCtx({ snap: snap({ now_playing: NP }) }, { api: { POST: new ApiError('unsupported') } });
  await control(failing, 'captions');
  await tick();
  assert.deepEqual(failing.toasts, [{ message: 'The current player does not support this.', tone: 'warn' }]);
});
