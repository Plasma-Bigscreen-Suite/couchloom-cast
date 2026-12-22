// P13 Immich picker (display only), P14 photo controls, P15 local file transfer.
import { h, btn, link, linkBtn, appbar, iconBtn, toggle } from '../ui/dom.js';
import { icon } from '../ui/icons.js';
import { sheet, confirmDialog, roomSelector, emptyState, connectionBanner } from '../ui/components.js';
import { errorMessage } from '../core/api.js';
import { clock, safeArt, bytes } from '../core/format.js';
import { afterSubmit } from './cast.js';

// ---------------------------------------------------------------- album list
export function albumsScreen(ctx) {
  const list = h('div', { class: 'stack' }, h('div', { class: 'skeleton', style: { height: '200px' }, 'aria-hidden': 'true' }));
  ctx.api.get('/api/v1/immich/albums').then((r) => {
    const albums = (r && r.albums) || [];
    list.textContent = '';
    if (!albums.length) { list.append(emptyState({ ico: 'album', title: 'No albums to show', text: 'The TV owner chooses which Immich albums phones can show.' })); return; }
    list.append(h('ul', { class: 'panel-list' }, albums.map((a) => h('li', null, link(`/photos/${encodeURIComponent(a.id)}`, { class: 'panel-row' },
      h('span', { class: 'thumb' }, safeArt(a.thumb) ? h('img', { src: safeArt(a.thumb), alt: '' }) : icon('album')),
      h('span', { class: 'main' }, h('strong', { text: a.title }), h('span', { text: `${a.count} item${a.count === 1 ? '' : 's'}` })),
      h('span', { class: 'trail' }, icon('chevronRight', { cls: 'flip-rtl' })))))));
  }).catch((e) => {
    list.textContent = '';
    list.append(emptyState({ ico: 'lock', title: e.code === 'forbidden' ? 'Albums are not allowed for this phone' : 'Immich is not available', text: e.code === 'forbidden' ? 'The TV owner can allow private albums under Phone permissions.' : errorMessage(e) }));
  });
  return h('div', { class: 'screen' }, appbar({ title: 'Immich albums', sub: 'Display only', back: () => ctx.back('/') }), list);
}

// ---------------------------------------------------------------- P13
export function pickerScreen(ctx) {
  const albumId = ctx.params.album;
  const grid = h('div', { class: 'grid3', role: 'group', 'aria-label': 'Photos' });
  const titleEl = h('h1', { class: 'title', id: 'screen-title', tabindex: '-1' }, 'Album', h('small', { text: 'Immich' }));
  const selAll = h('button', { class: 'text-btn', type: 'button' }, 'Select all');
  const action = btn('Select photos', { ico: 'tv', disabled: true });
  const target = h('p', { class: 'meta center' });
  const liveWrap = h('div');
  let album = null, items = [], selected = new Set(), lastTapped = 0, live = false;

  ctx.watch(() => { target.textContent = `On ${ctx.tvName()}`; });

  function update() {
    const n = selected.size;
    const all = items.length > 0 && n === items.length;
    selAll.textContent = all ? 'Select none' : 'Select all';
    selAll.setAttribute('aria-label', all ? 'Select none' : `Select all ${items.length}`);
    const vids = items.filter((i) => selected.has(i.asset_id) && i.kind === 'video').length;
    const noun = vids === n ? (n === 1 ? 'video' : 'videos') : vids ? (n === 1 ? 'item' : 'items') : (n === 1 ? 'photo' : 'photos');
    action.querySelector('span').textContent = n === 0 ? 'Select photos' : all ? `Show all ${n} as slideshow` : `Show ${n} ${noun} on TV`;
    action.disabled = n === 0;
    if (!all && live) live = false;
    liveWrap.textContent = '';
    liveWrap.append(toggle({
      id: 'live-album', lead: 'nearby', label: 'Live album',
      desc: all ? 'Show new items as they arrive' : 'Select the whole album to follow it',
      checked: live, disabled: !all,
      onChange: async (v, el) => {
        if (v && !(await confirmDialog({ title: 'Follow the whole album?', body: `New items added to ${album.title} in Immich will appear on ${ctx.tvName()} while this slideshow runs. The current photo stays put.`, ok: 'Follow album' }))) { el.checked = false; return; }
        live = v;
      },
    }));
    if (all && lastTapped > 0) liveWrap.append(h('p', { class: 'meta', text: `Starts at photo ${lastTapped + 1}` }));
    grid.querySelectorAll('.ph').forEach((b) => b.setAttribute('aria-pressed', String(selected.has(b.dataset.id))));
  }

  selAll.addEventListener('click', () => {
    if (selected.size === items.length) selected.clear(); else items.forEach((i) => selected.add(i.asset_id));
    update();
    ctx.announce(selected.size ? `All ${items.length} selected` : 'Selection cleared');
  });

  action.addEventListener('click', () => send(ctx, { album, items, selected, live, lastTapped }, action));

  ctx.api.get(`/api/v1/immich/albums/${encodeURIComponent(albumId)}`).then((r) => {
    album = r.album; items = r.items || [];
    titleEl.firstChild.textContent = album.title;
    titleEl.querySelector('small').textContent = `Immich · ${album.count} item${album.count === 1 ? '' : 's'}`;
    grid.textContent = '';
    items.forEach((it, i) => {
      const label = `${it.kind === 'video' ? 'Video' : 'Photo'} ${i + 1} of ${items.length}${it.location ? `, ${it.location}` : ''}${it.kind === 'video' && it.duration ? `, ${clock(it.duration)}` : ''}`;
      const b = h('button', { class: 'ph', type: 'button', 'data-id': it.asset_id, 'aria-pressed': 'false', 'aria-label': label },
        safeArt(it.thumb) ? h('img', { src: safeArt(it.thumb), alt: '', loading: 'lazy' }) : icon('album'),
        h('span', { class: 'check', 'aria-hidden': 'true' }, icon('check', { size: 16, stroke: 3 })),
        it.kind === 'video' ? h('span', { class: 'badge' }, icon('play', { size: 12 }), clock(it.duration)) : null);
      b.addEventListener('click', () => {
        if (selected.has(it.asset_id)) selected.delete(it.asset_id); else selected.add(it.asset_id);
        lastTapped = i;
        update();
      });
      grid.append(b);
    });
    update();
  }).catch((e) => {
    grid.replaceWith(emptyState({ ico: 'lock', title: 'This album is not available', text: errorMessage(e) }));
  });

  return h('div', { class: 'screen' },
    h('header', { class: 'appbar' }, iconBtn('arrowLeft', 'Back', () => ctx.back('/photos'), { cls: 'flip-rtl' }), titleEl,
      iconBtn('dots', 'Album actions', (e) => {
        if (!album) return;
        const s = sheet({ title: album.title, opener: e.currentTarget, body: [h('ul', { class: 'menu-list' },
          h('li', null, h('button', { type: 'button', onclick: () => { s.close(); items.forEach((i) => selected.add(i.asset_id)); update(); send(ctx, { album, items, selected, live, lastTapped: 0 }, action); } }, icon('playCircle'), `Slideshow of the whole album (${items.length})`)))] });
      })),
    connectionBanner(ctx),
    h('div', { class: 'section-head' }, h('span', { class: 'pill' }, icon('eye', { size: 18 }), 'Display only'), selAll),
    grid,
    liveWrap,
    h('hr', { style: { border: 0, borderTop: '1px solid var(--line)', margin: '16px 0 0' } }),
    h('p', { class: 'info-line' }, icon('shield'), h('span', { text: 'Only the items you choose appear on TV. Your originals stay in Immich.' })),
    h('div', { class: 'bottom-actions' }, action, target));
}

async function send(ctx, { album, items, selected, live, lastTapped }, button) {
  const all = selected.size === items.length;
  const ids = items.filter((i) => selected.has(i.asset_id)).map((i) => i.asset_id);
  if (!ids.length) return;
  button.disabled = true;
  const tvId = ctx.tvId();
  try {
    const pv = await ctx.api.post('/api/v1/resolve', { input: { kind: 'immich', album_id: all ? album.id : undefined, asset_ids: ids, start_index: all ? lastTapped : 0, live: all && live } });
    if (pv.problem) { ctx.toast(pv.problem.message || 'The TV cannot show these.', { tone: 'warn' }); button.disabled = false; return; }
    const c0 = pv.candidates[0];
    const action = c0.actions.includes('play_now') ? 'play_now' : c0.actions.includes('ask') ? 'ask' : 'queue';
    const cmd = ctx.commands.create({ tv_id: tvId, preview_id: pv.preview_id, candidate: 0, action, player: null, start_time: null, remember_player: false, private: false },
      { title: c0.media.title, artwork: c0.media.artwork, source: 'Immich', type: c0.media.type, tvName: ctx.tvName() });
    const c = await ctx.commands.submit(ctx.api, cmd.command_id);
    if (c.state === 'uncertain') { ctx.nav(`/offline?cmd=${cmd.command_id}`); return; }
    if (c.status === 'playing' || c.status === 'opening') { ctx.nav('/photos/now', { replace: false }); return; }
    afterSubmit(ctx, c);
  } catch (e) {
    button.disabled = false;
    ctx.toast(errorMessage(e), { tone: 'warn' });
  }
}

// ---------------------------------------------------------------- P14
export function photoControlsScreen(ctx) {
  const wrap = h('div', { class: 'screen' });
  let lastKey = null;
  ctx.watch((s) => {
    const ph = s.snap && s.snap.photos;
    const key = ph ? JSON.stringify([ph.index, ph.playing, ph.options, ph.items.length, ph.album && ph.album.id]) : 'none';
    if (key === lastKey) return;
    lastKey = key;
    const focusLabel = document.activeElement && wrap.contains(document.activeElement) ? document.activeElement.getAttribute('aria-label') : null;
    wrap.textContent = '';
    wrap.append(...renderPhotos(ctx, ph));
    if (focusLabel) { const el = wrap.querySelector(`[aria-label="${CSS.escape(focusLabel)}"]`); if (el) el.focus(); }
  });
  return wrap;
}

async function photoCtl(ctx, action, extra = {}) {
  try { await ctx.api.post('/api/v1/photos/control', { action, ...extra }); } catch (e) { ctx.toast(errorMessage(e), { tone: 'warn' }); }
}

function renderPhotos(ctx, ph) {
  const tv = ctx.tvName();
  if (!ph) return [appbar({ title: 'Photos', close: () => ctx.back('/') }), emptyState({ ico: 'photos', title: `No photos on ${tv}`, text: 'Choose photos to show them on the TV.', action: linkBtn('Choose photos', '/photos', { ico: 'photos' }) })];
  const items = ph.items || [];
  const i = Math.max(0, Math.min(items.length - 1, ph.index || 0));
  const cur = items[i] || {};
  const o = ph.options || {};
  const rtl = document.documentElement.dir === 'rtl';
  const main = h('div', { class: 'art photo-main' },
    safeArt(cur.thumb) ? h('img', { src: safeArt(cur.thumb), alt: cur.location ? `Photo at ${cur.location}` : `Photo ${i + 1}` }) : icon('photos', { size: 40 }),
    h('span', { class: 'badge num', 'aria-hidden': 'true', text: `${i + 1} of ${items.length}` }));
  let x0 = null;
  main.addEventListener('pointerdown', (e) => { x0 = e.clientX; });
  main.addEventListener('pointerup', (e) => {
    if (x0 == null) return;
    const dx = e.clientX - x0; x0 = null;
    if (Math.abs(dx) < 50) return;
    const forward = rtl ? dx > 0 : dx < 0;
    photoCtl(ctx, forward ? 'next' : 'previous');
  });
  const strip = h('div', { class: 'strip', role: 'list', 'aria-label': 'Photos in this slideshow' }, items.map((it, k) => h('button', {
    type: 'button', role: 'listitem', 'aria-current': String(k === i), 'aria-label': `Show ${it.kind === 'video' ? 'video' : 'photo'} ${k + 1}${it.location ? `, ${it.location}` : ''}`,
    onclick: () => photoCtl(ctx, 'goto', { index: k }),
  }, safeArt(it.thumb) ? h('img', { src: safeArt(it.thumb), alt: '' }) : icon('photos'))));
  queueMicrotask(() => { const c = strip.querySelector('[aria-current="true"]'); if (c && c.scrollIntoView) c.scrollIntoView({ inline: 'center', block: 'nearest' }); });
  const summary = `Slideshow · ${o.duration || 8} seconds · ${o.transition === 'none' ? 'No transition' : o.transition === 'slide' ? 'Slide' : 'Crossfade'}${o.live ? ' · Live' : ''}`;
  return [
    h('header', { class: 'appbar' }, iconBtn('chevronDown', 'Close', () => ctx.back('/')),
      h('h1', { class: 'title', id: 'screen-title', tabindex: '-1' }, (ph.album && ph.album.title) || 'Photos', h('small', { text: `${tv} · Immich` })),
      iconBtn('sliders', 'Slideshow options', (e) => optionsSheet(ctx, ph, e.currentTarget))),
    main,
    h('div', { class: 'stack-sm' },
      h('h2', { class: 'h-m', 'aria-live': 'polite', text: cur.location || `${cur.kind === 'video' ? 'Video' : 'Photo'} ${i + 1} of ${items.length}` }),
      h('p', { class: 'sub', text: 'Swipe to change the photo on TV' })),
    strip,
    h('div', { class: 'transport' },
      h('button', { class: 'round sm', type: 'button', 'aria-label': 'Previous photo', onclick: () => photoCtl(ctx, 'previous') }, icon('prev', { cls: 'flip-rtl' })),
      h('button', { class: 'round mint lg', type: 'button', 'aria-label': ph.playing ? 'Pause slideshow' : 'Play slideshow', onclick: () => photoCtl(ctx, ph.playing ? 'pause' : 'play') }, icon(ph.playing ? 'pause' : 'play', { size: 30 })),
      h('button', { class: 'round sm', type: 'button', 'aria-label': 'Next photo', onclick: () => photoCtl(ctx, 'next') }, icon('next', { cls: 'flip-rtl' }))),
    h('button', { class: 'text-btn center', style: { fontWeight: '400' }, type: 'button', 'aria-haspopup': 'dialog', onclick: (e) => optionsSheet(ctx, ph, e.currentTarget) }, summary),
  ];
}

function optionsSheet(ctx, ph, opener) {
  const o = { duration: 8, transition: 'crossfade', loop: true, fit: 'fit', live: false, ...(ph.options || {}) };
  const sel = (id, label, value, opts) => h('div', { class: 'field' }, h('label', { for: id, text: label }),
    h('div', { class: 'input-wrap' }, h('select', { id, style: { flex: '1 1 auto', height: '54px', background: 'transparent', border: 0, color: 'var(--text)' }, onchange: (e) => { o[id] = id === 'duration' ? Number(e.target.value) : e.target.value; } },
      opts.map(([v, t]) => h('option', { value: String(v), selected: String(v) === String(value), text: t })))));
  const isWholeAlbum = ph.album && ph.items && ph.album.count === ph.items.length;
  const s = sheet({ title: 'Slideshow options', opener, body: [
    sel('duration', 'Photo duration', o.duration, [[3, '3 seconds'], [5, '5 seconds'], [8, '8 seconds'], [10, '10 seconds'], [15, '15 seconds'], [30, '30 seconds']]),
    sel('transition', 'Transition', o.transition, [['crossfade', 'Crossfade'], ['slide', 'Slide'], ['none', 'None']]),
    sel('fit', 'Fit', o.fit, [['fit', 'Show the whole photo'], ['fill', 'Fill the screen']]),
    h('div', { class: 'panel-list' },
      toggle({ id: 'opt-loop', label: 'Loop', desc: 'Start again after the last photo', checked: o.loop, onChange: (v) => { o.loop = v; } }),
      toggle({ id: 'opt-live', label: 'Live album', desc: isWholeAlbum ? 'Show new items as they arrive' : 'Only for a whole album', checked: o.live, disabled: !isWholeAlbum, onChange: async (v, el) => {
        if (v && !(await confirmDialog({ title: 'Follow the whole album?', body: 'New items added in Immich appear on the TV. The current photo stays put.', ok: 'Follow album' }))) { el.checked = false; return; }
        o.live = v;
      } })),
    btn('Apply', { onClick: async () => { s.close(); await photoCtl(ctx, 'options', { options: o }); ctx.announce('Slideshow options updated'); } }),
  ] });
}

// ---------------------------------------------------------------- P15
const DEFAULT_CHUNK = 1024 * 1024;
const MAX_CHUNK = 8 * 1024 * 1024;
const MIN_CHUNK = 64 * 1024;

export function fileScreen(ctx) {
  const mediaOnly = ctx.query.get('kind') === 'media';
  const input = h('input', { type: 'file', id: 'file-input', 'aria-label': 'Choose a file to send', class: 'visually-hidden', accept: mediaOnly ? 'image/*,video/*' : 'image/*,video/*,audio/*', tabindex: '-1' });
  const body = h('div', { class: 'stack', style: { display: 'flex', flexDirection: 'column', flex: '1 1 auto' } });
  let objectUrl = null;
  let job = null; // { transfer_id, ctrl, canceled }
  ctx.onCleanup(() => {
    if (objectUrl) URL.revokeObjectURL(objectUrl);
    if (job && !job.done) cancel(true);
  });

  function pickView() {
    body.textContent = '';
    body.append(
      h('div', { class: 'panel center stack', style: { padding: '36px 20px' } },
        h('div', { class: 'halo', style: { width: '88px', height: '88px' } }, icon('file', { size: 34 })),
        h('p', { class: 'h-s', text: mediaOnly ? 'Choose photos or a video from this phone' : 'Choose a photo, video or song from this phone' }),
        h('p', { class: 'sub', text: 'The TV keeps a temporary copy while it plays. Nothing is saved to Immich.' })),
      h('div', { class: 'bottom-actions' }, btn('Choose file', { ico: 'plus', onClick: () => input.click() })));
  }

  input.addEventListener('change', () => { const f = input.files && input.files[0]; if (f) chosenView(f); });

  function kindOf(f) { return f.type.startsWith('video/') ? 'Video' : f.type.startsWith('image/') ? 'Photo' : f.type.startsWith('audio/') ? 'Audio' : 'File'; }

  function previewOf(f) {
    if (objectUrl) URL.revokeObjectURL(objectUrl);
    objectUrl = URL.createObjectURL(f);
    const box = h('div', { class: 'art preview-art', style: { aspectRatio: '16/10' } });
    if (f.type.startsWith('image/')) box.append(h('img', { src: objectUrl, alt: '' }));
    else if (f.type.startsWith('video/')) {
      const v = h('video', { src: objectUrl, muted: true, playsInline: true, preload: 'metadata', style: { width: '100%', height: '100%', objectFit: 'cover' }, 'aria-hidden': 'true' });
      v.addEventListener('loadedmetadata', () => { if (isFinite(v.duration)) box.append(h('span', { class: 'badge', style: { position: 'absolute', insetInlineEnd: '12px', bottom: '12px' } }, icon('play', { size: 14 }), clock(v.duration))); try { v.currentTime = Math.min(1, v.duration / 2); } catch { /* */ } });
      box.append(v);
    } else box.append(h('div', { style: { display: 'grid', placeItems: 'center', height: '100%' } }, icon('music', { size: 48 })));
    return box;
  }

  function chosenView(f) {
    body.textContent = '';
    const send = btn('Send to TV', { ico: 'tv', onClick: () => upload(f) });
    body.append(previewOf(f),
      h('div', { class: 'stack-sm' }, h('h2', { class: 'h-m', text: f.name }), h('p', { class: 'body' }, kindOf(f), h('span', { class: 'dot-sep', text: bytes(f.size) }))),
      h('p', { class: 'info-line' }, icon('lock'), h('span', { text: 'The TV keeps a temporary copy for playback. Nothing is saved to Immich.' })),
      h('div', { class: 'bottom-actions' }, send, btn('Choose another', { kind: 'secondary', onClick: () => input.click() })));
  }

  async function upload(f) {
    body.textContent = '';
    const pct = h('span', { class: 'mint num', text: '0%' });
    const bar = h('i', { style: { width: '0%' } });
    const label = h('span', { text: 'Sending to TV' });
    const progress = h('div', { class: 'progress big', role: 'progressbar', 'aria-labelledby': 'xfer-l', 'aria-valuemin': '0', 'aria-valuemax': '100', 'aria-valuenow': '0' }, bar);
    const msg = h('p', { class: 'field-error', role: 'alert', hidden: true });
    const cancelBtn = btn('Cancel transfer', { kind: 'secondary', ico: 'close', onClick: () => cancel(false) });
    body.append(previewOf(f),
      h('div', { class: 'stack-sm' }, h('h2', { class: 'h-m', text: f.name }), h('p', { class: 'body' }, kindOf(f), h('span', { class: 'dot-sep', text: bytes(f.size) }))),
      h('div', { class: 'stack-sm loose' }, h('div', { class: 'section-head', id: 'xfer-l' }, h('strong', null, label), pct), progress),
      msg,
      h('p', { class: 'info-line' }, icon('lock'), h('span', { text: 'The TV keeps a temporary copy for playback. Nothing is saved to Immich.' })),
      h('div', { class: 'bottom-actions' }, cancelBtn));
    const set = (p) => { const v = Math.floor(p); pct.textContent = `${v}%`; bar.style.width = `${v}%`; progress.setAttribute('aria-valuenow', String(v)); };
    let lastAnnounced = 0;
    const fail = (text, retry = true) => {
      msg.hidden = false; msg.textContent = text;
      cancelBtn.replaceWith(h('div', { class: 'actions' }, retry ? btn('Try again', { ico: 'refresh', onClick: () => upload(f) }) : null, btn('Choose another file', { kind: 'secondary', onClick: () => input.click() })));
    };
    job = { ctrl: new AbortController(), transfer_id: null, done: false };
    const my = job;
    try {
      const t = await ctx.api.post('/api/v1/transfers', { name: f.name.slice(0, 200), size: f.size, mime: f.type || 'application/octet-stream' });
      my.transfer_id = t.transfer_id;
      const chunk = Math.max(MIN_CHUNK, Math.min(MAX_CHUNK, t.chunk || DEFAULT_CHUNK));
      for (let off = 0; off < f.size; off += chunk) {
        if (my.ctrl.signal.aborted) return;
        let blob;
        try { blob = f.slice(off, Math.min(f.size, off + chunk)); await blob.arrayBuffer(); } catch {
          await removeTransfer(ctx, my.transfer_id); my.done = true;
          fail('The file is no longer available on this phone. Choose it again.', false); return;
        }
        let tries = 0;
        for (;;) {
          try {
            await ctx.api.request('PUT', `/api/v1/transfers/${encodeURIComponent(my.transfer_id)}?offset=${off}`, { rawBody: blob, headers: { 'Content-Type': 'application/octet-stream' }, signal: my.ctrl.signal, timeout: 60000 });
            break;
          } catch (e) {
            if (e.code === 'aborted') return;
            if (e.uncertain && tries < 3) { tries += 1; await new Promise((r) => setTimeout(r, 800 * tries)); continue; }
            throw e;
          }
        }
        const p = ((off + blob.size) / f.size) * 100;
        set(p);
        if (p - lastAnnounced >= 25) { lastAnnounced = p; ctx.announce(`${Math.floor(p)} percent sent`); }
      }
      label.textContent = 'Checking the file on the TV';
      pct.textContent = '';
      const ready = await waitReady(ctx, my.transfer_id, my.ctrl.signal);
      if (ready === 'aborted') return; // canceled while the TV checked it; cancel() removed it
      if (ready === 'failed') { my.done = true; fail('The TV could not play this file. Nothing was kept.', false); return; }
      my.done = true;
      ctx.state.preview = null;
      ctx.setPending({ transfer_id: my.transfer_id, title: f.name, at: Date.now() });
      ctx.nav('/preview', { replace: true });
    } catch (e) {
      if (e.code === 'aborted') return;
      if (my.transfer_id) await removeTransfer(ctx, my.transfer_id);
      my.done = true;
      fail(e.code === 'too_large' ? 'The TV does not have enough free space for this file. Nothing was kept.' : `${errorMessage(e)} Nothing was kept on the TV.`, e.code !== 'too_large');
    }
  }

  async function cancel(silent) {
    if (!job) return;
    const j = job;
    j.ctrl.abort();
    j.done = true;
    if (j.transfer_id) await removeTransfer(ctx, j.transfer_id);
    if (!silent) { ctx.toast('Transfer canceled. The TV removed its copy.'); pickView(); }
  }

  pickView();
  return h('div', { class: 'screen' },
    appbar({ title: 'Send a file', back: () => ctx.back('/') }),
    roomSelector(ctx),
    input,
    body);
}

async function removeTransfer(ctx, id) {
  try { await ctx.api.del(`/api/v1/transfers/${encodeURIComponent(id)}`); } catch { /* the receiver also expires it */ }
}

function waitReady(ctx, id, signal) {
  return new Promise((resolve) => {
    let done = false;
    const finish = (v) => { if (done) return; done = true; unsub(); clearTimeout(t); resolve(v); };
    const check = (s) => {
      const tr = ((s.snap && s.snap.transfers) || []).find((x) => x.transfer_id === id);
      if (tr && tr.state === 'ready') finish('ready');
      if (tr && (tr.state === 'failed' || tr.state === 'canceled')) finish('failed');
    };
    const unsub = ctx.subscribe(check);
    check(ctx.state);
    // Without an event, let resolve decide; it reports a problem if the file is not ready.
    const t = setTimeout(() => finish('unknown'), 10000);
    signal.addEventListener('abort', () => finish('aborted'), { once: true });
  });
}
