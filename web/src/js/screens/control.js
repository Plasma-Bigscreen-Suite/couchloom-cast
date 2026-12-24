// P09 remote, P17 now playing (music and video), P10 shared queue.
import { h, btn, link, linkBtn, appbar, iconBtn } from '../ui/dom.js';
import { icon } from '../ui/icons.js';
import { roomSelector, connectionBanner, nowCard, sheet, confirmDialog, control, emptyState } from '../ui/components.js';
import { errorMessage } from '../core/api.js';
import { clock, livePosition, safeArt, mediaKind, spokenDuration, firstName } from '../core/format.js';

// Why the queue does not go on (CONTRACT section 6). Any other reason: the player.
const PAUSED = {
  awaiting_person: 'The queue waits until someone picks a source on the TV.',
  stopped: 'The queue is paused. Skip to the next item to go on.',
  tv_in_use: 'The queue waits: something else is playing on the TV.',
};

const np = (ctx) => (ctx.state.snap && ctx.state.snap.now_playing) || null;
const caps = (ctx) => new Set((np(ctx) && np(ctx).capabilities) || []);

// ---------------------------------------------------------------- P09
export function remoteScreen(ctx) {
  const mini = h('div');
  const transport = h('div', { class: 'transport' });
  const volume = h('div', { class: 'panel volume', style: { marginTop: '24px' } });
  const dpadNote = h('p', { class: 'info-line', hidden: true });
  const allowed = () => ctx.can('remote');

  async function key(k) {
    if (!allowed()) { ctx.toast('The TV owner has not allowed remote control from this phone.', { tone: 'warn' }); return; }
    if (navigator.vibrate) navigator.vibrate(8);
    try { await ctx.api.post('/api/v1/remote', { key: k }); } catch (e) { ctx.toast(errorMessage(e), { tone: 'warn' }); }
  }
  const dk = (k, cls, label, ico) => h('button', { class: cls, type: 'button', 'aria-label': label, onclick: () => key(k) }, ico ? icon(ico, { size: 30, stroke: 2.2 }) : 'OK');
  const dpad = h('div', { class: 'dpad', role: 'group', 'aria-label': 'Direction pad' },
    dk('up', 'up', 'Up', 'chevronUp'), dk('left', 'left flip-none', 'Left', 'chevronLeft'), dk('ok', 'ok', 'OK', null),
    dk('right', 'right', 'Right', 'chevronRight'), dk('down', 'down', 'Down', 'chevronDown'));
  dpad.querySelector('.ok').setAttribute('aria-label', 'OK');

  const kbBtn = iconBtn('keyboard', 'Keyboard', () => keyboard(ctx), { cls: 'filled round sm' });
  const powerBtn = iconBtn('power', 'TV power', () => power(ctx), { cls: 'filled round sm' });
  const side = (a, b) => h('div', { class: 'remote-side' }, a, b);

  ctx.watch(() => {
    const cur = np(ctx);
    mini.textContent = '';
    if (cur && !cur.private) {
      const m = cur.media || {};
      mini.append(link('/now', { class: 'panel', style: { display: 'flex', alignItems: 'center', gap: '14px', padding: '12px 16px', textDecoration: 'none', color: 'var(--text)' }, 'aria-label': `${m.title}, ${clock(livePosition(cur))} of ${clock(cur.duration)}. Open now playing` },
        h('span', { class: 'thumb' }, safeArt(m.artwork) ? h('img', { src: safeArt(m.artwork), alt: '' }) : icon('playCircle')),
        h('span', { class: 'grow', style: { flex: '1 1 auto', minWidth: 0 } }, h('strong', { class: 'h-s ellipsis', style: { display: 'block' }, text: m.title || '' }),
          h('span', { class: 'sub num', text: cur.live ? 'Live' : `${clock(livePosition(cur))} / ${clock(cur.duration)}` })),
        icon('chevronRight', { cls: 'flip-rtl' })));
    }
    const c = caps(ctx);
    const playing = cur && cur.status === 'playing';
    transport.textContent = '';
    const canSeek = c.has('seek') && cur && !cur.live;
    transport.append(
      h('button', { class: 'round', type: 'button', 'aria-label': 'Back 10 seconds', disabled: !canSeek, onclick: () => control(ctx, 'seek_by', -10) }, icon('back10', { size: 26 })),
      h('button', { class: 'round mint lg', type: 'button', 'aria-label': playing ? 'Pause' : 'Play', disabled: !cur || !c.has(playing ? 'pause' : 'play'), onclick: () => control(ctx, playing ? 'pause' : 'play') }, icon(playing ? 'pause' : 'play', { size: 30 })),
      h('button', { class: 'round', type: 'button', 'aria-label': 'Forward 10 seconds', disabled: !canSeek, onclick: () => control(ctx, 'seek_by', 10) }, icon('fwd10', { size: 26 })));
    renderVolume(ctx, volume, cur);
    dpadNote.hidden = allowed();
    dpadNote.textContent = '';
    if (!allowed()) dpadNote.append(icon('lock'), h('span', { text: 'Direction keys need remote permission. The TV owner can allow it under Phone permissions.' }));
    dpad.querySelectorAll('button').forEach((b) => b.setAttribute('aria-disabled', String(!allowed())));
    const ti = textInput(ctx.state.snap);
    kbBtn.setAttribute('aria-disabled', String(!(ti && ti.active)));
    kbBtn.setAttribute('aria-label', ti && ti.active ? `Keyboard: type into ${ti.label || 'the TV'}` : 'Keyboard (only when the TV asks for text)');
  });

  return h('div', { class: 'screen' },
    appbar({ title: 'Remote', big: true, actions: [iconBtn('dots', 'More remote actions', (e) => remoteMenu(ctx, e.currentTarget))] }),
    roomSelector(ctx),
    connectionBanner(ctx),
    mini,
    h('div', { class: 'dpad-wrap' },
      side(iconBtn('undo', 'Back', () => key('back'), { cls: 'filled round sm flip-rtl' }), kbBtn),
      dpad,
      side(iconBtn('home', 'Home', () => key('home'), { cls: 'filled round sm' }), powerBtn)),
    dpadNote,
    transport,
    volume);
}

function renderVolume(ctx, el, cur) {
  el.textContent = '';
  const v = cur && cur.volume;
  if (!v || v.mode === 'none') {
    el.append(icon('volume'), h('span', { class: 'sub', text: v ? 'Volume is set on the TV or speaker itself.' : 'Volume appears when something is playing.' }));
    return;
  }
  const muted = !!v.muted;
  const muteBtn = iconBtn(muted ? 'mute' : 'volume', muted ? 'Unmute' : 'Mute', () => control(ctx, muted ? 'unmute' : 'mute'));
  if (v.mode === 'absolute') {
    const val = Math.round((v.level || 0) * 100);
    const out = h('output', { class: 'num', style: { minWidth: '2.2em', textAlign: 'end', fontWeight: 600 }, text: String(val) });
    const r = h('input', { type: 'range', min: '0', max: '100', step: '1', value: String(val), 'aria-label': `Volume on ${v.target || 'the TV'}`, 'aria-valuetext': `${val} percent${muted ? ', muted' : ''}` });
    r.style.setProperty('--fill', `${val}%`);
    let t = null;
    r.addEventListener('input', () => {
      out.textContent = r.value; r.style.setProperty('--fill', `${r.value}%`);
      r.setAttribute('aria-valuetext', `${r.value} percent`);
      clearTimeout(t); t = setTimeout(() => control(ctx, 'volume_set', Number(r.value) / 100), 200);
    });
    el.append(muteBtn, r, out);
  } else {
    el.append(muteBtn,
      h('span', { class: 'sub grow', style: { flex: '1 1 auto' }, text: v.target || 'Volume' }),
      iconBtn('minus', 'Volume down', () => control(ctx, 'volume_down'), { cls: 'filled' }),
      iconBtn('plus', 'Volume up', () => control(ctx, 'volume_up'), { cls: 'filled' }));
  }
}

function remoteMenu(ctx, opener) {
  const cur = np(ctx);
  const c = caps(ctx);
  const v = cur && cur.volume;
  const s = sheet({ title: 'Remote', opener, body: [h('ul', { class: 'menu-list' },
    h('li', null, h('button', { type: 'button', disabled: !c.has('stop'), onclick: async () => { s.close(); if (await confirmDialog({ title: 'Stop playback?', body: `This stops ${cur ? cur.media.title : 'playback'} on ${ctx.tvName()}.`, ok: 'Stop', danger: true })) control(ctx, 'stop'); } }, icon('stop'), 'Stop playback')),
    h('li', null, h('button', { type: 'button', disabled: !v || v.mode === 'none', onclick: () => { s.close(); control(ctx, v && v.muted ? 'unmute' : 'mute'); } }, icon(v && v.muted ? 'volume' : 'mute'), v && v.muted ? 'Unmute' : 'Mute')),
    h('li', null, h('button', { type: 'button', disabled: !c.has('captions'), onclick: () => { s.close(); control(ctx, 'captions'); } }, icon('captions'), 'Captions')),
    h('li', null, h('button', { type: 'button', onclick: () => { s.close(); power(ctx); } }, icon('power'), 'TV power')))] });
}

/** Typing is offered only while a text field has focus on the TV and this phone may type
 * (snapshot key and event `text_input {focused, authorized, label}`, CONTRACT section 10). */
export function textInput(snap) {
  const t = snap && snap.text_input;
  if (!t) return null;
  return { active: !!(t.focused && t.authorized), label: t.label || null };
}

async function keyboard(ctx) {
  const ti = textInput(ctx.state.snap);
  if (!ti || !ti.active) { ctx.toast('Typing works when a search or text box is selected on the TV.', { tone: 'warn' }); return; }
  const input = h('input', { id: 'tv-text', type: 'text', autocomplete: 'off', maxlength: '200' });
  const s = sheet({ title: `Type on ${ctx.tvName()}`, body: [
    h('div', { class: 'field' }, h('label', { for: 'tv-text', text: ti.label || 'Text' }), h('div', { class: 'input-wrap' }, input)),
    btn('Send text', { ico: 'arrowRight', onClick: async () => {
      try { await ctx.api.post('/api/v1/remote/text', { text: input.value }); s.close(); } catch (e) { ctx.toast(errorMessage(e), { tone: 'warn' }); }
    } }),
  ] });
  input.focus();
}

async function power(ctx) {
  const cec = ctx.state.snap && ctx.state.snap.receiver && ctx.state.snap.receiver.cec;
  if (!cec || !cec.connected) { ctx.toast('The TV is not reachable over HDMI-CEC, so power cannot be switched from here.', { tone: 'warn' }); return; }
  if (cec.tv_power === 'on') {
    const ok = await confirmDialog({ title: `Turn off ${ctx.tvName()}?`, body: 'Whatever is playing stops for everyone watching.', ok: 'Turn off', danger: true });
    if (!ok) return;
    try { await ctx.api.post('/api/v1/remote/power', { on: false }); ctx.toast('Turning the TV off'); } catch (e) { ctx.toast(errorMessage(e), { tone: 'warn' }); }
  } else {
    if (!ctx.can('wake')) { ctx.toast('The TV owner has not allowed this phone to wake the TV.', { tone: 'warn' }); return; }
    try { await ctx.api.post('/api/v1/remote/power', { on: true }); ctx.toast('Waking the TV'); } catch (e) { ctx.toast(errorMessage(e), { tone: 'warn' }); }
  }
}

// ---------------------------------------------------------------- P17
export function nowScreen(ctx) {
  const wrap = h('div', { class: 'screen' });
  let timer = null;
  let lastKey = null;
  ctx.onCleanup(() => clearInterval(timer));
  ctx.watch(() => {
    const cur = np(ctx);
    // Any change redraws: a title, player or duration can arrive later for the same item.
    const key = cur ? JSON.stringify(cur) : 'none';
    if (key === lastKey) return;
    lastKey = key;
    const active = document.activeElement && wrap.contains(document.activeElement) ? document.activeElement.getAttribute('aria-label') : null;
    wrap.textContent = '';
    clearInterval(timer);
    wrap.append(...renderNow(ctx, cur, (t) => { timer = t; }));
    if (active) { const el = wrap.querySelector(`[aria-label="${CSS.escape(active)}"]`); if (el) el.focus(); }
  });
  return wrap;
}

function renderNow(ctx, cur, setTimer) {
  const tv = ctx.tvName();
  const head = (sub) => h('header', { class: 'appbar' },
    iconBtn('chevronDown', 'Close', () => ctx.back('/')),
    h('h1', { class: 'title', id: 'screen-title', tabindex: '-1' }, 'Now playing', h('small', { text: sub })),
    link('/queue', { class: 'icon-btn', 'aria-label': 'Queue' }, icon('dotsH')));
  if (!cur) return [head(tv), emptyState({ ico: 'playCircle', title: `Nothing is playing on ${tv}`, text: 'Send something and its controls appear here.', action: linkBtn('Send a link', '/cast', { ico: 'link' }) })];
  if (cur.private) return [head(tv), emptyState({ ico: 'eyeOff', title: 'Private session', text: 'Someone is watching privately on the TV.' })];
  const m = cur.media || {};
  const music = mediaKind(m.type) === 'music';
  const c = new Set(cur.capabilities || []);
  const playing = cur.status === 'playing';
  const pos = livePosition(cur);
  const out = [];
  if (music) out.push(h('div', { class: 'music-bg', 'aria-hidden': 'true' }));
  out.push(head(`${tv} · ${cur.player ? cur.player.name : ''}`));
  out.push(music
    ? h('div', { class: 'music-art' }, safeArt(m.artwork) ? h('img', { src: safeArt(m.artwork), alt: `Artwork for ${m.title}` }) : icon('music', { size: 48 }))
    : h('div', { class: 'art preview-art' }, safeArt(m.artwork) ? h('img', { src: safeArt(m.artwork), alt: '' }) : icon('playCircle', { size: 40 })));
  out.push(h('div', { class: 'row loose' },
    h('div', { class: 'grow' }, h('h2', { class: 'h-l', text: m.title || '' }), h('p', { class: 'body', style: { marginTop: '6px' }, text: m.subtitle || m.source || '' })),
    link('/queue', { class: 'round sm', 'aria-label': 'Open queue', style: { color: 'var(--text)' } }, icon('queue'))));
  if (cur.status !== 'playing' && cur.status !== 'paused') {
    out.push(h('p', { class: 'pill', role: 'status' }, cur.status === 'ready' ? `Ready in ${cur.player ? cur.player.name : 'the app'}, not playing yet` : cur.status === 'opening' ? 'Opening…' : cur.status));
  }
  if (cur.live) out.push(h('p', { class: 'pill', text: 'Live' }));
  else if (cur.duration) {
    const r = h('input', { type: 'range', min: '0', max: String(Math.round(cur.duration)), step: '1', value: String(Math.round(pos)), disabled: !c.has('seek'), 'aria-label': 'Position', 'aria-valuetext': `${spokenDuration(pos)} of ${spokenDuration(cur.duration)}` });
    const el = h('span', { class: 'num', text: clock(pos) });
    const fill = () => r.style.setProperty('--fill', `${(Number(r.value) / cur.duration) * 100}%`);
    fill();
    let dragging = false;
    r.addEventListener('input', () => { dragging = true; el.textContent = clock(Number(r.value)); fill(); });
    r.addEventListener('change', () => { dragging = false; control(ctx, 'seek', Number(r.value)); });
    if (playing && cur.rate) setTimer(setInterval(() => { if (!dragging) { const p = livePosition(cur); r.value = String(Math.round(p)); el.textContent = clock(p); fill(); } }, 1000));
    out.push(h('div', { class: 'seek stack-sm' }, r, h('div', { class: 'times' }, el, h('span', { class: 'num', text: clock(cur.duration) }))));
  }
  const opt = (cap, ico, label, action) => c.has(cap) ? h('button', { class: 'icon-btn', type: 'button', 'aria-label': label, onclick: () => control(ctx, action) }, icon(ico, { size: 26 })) : h('span', { style: { width: '48px' }, 'aria-hidden': 'true' });
  out.push(h('div', { class: 'transport spread' },
    opt('shuffle', 'shuffle', 'Shuffle', 'shuffle'),
    opt('previous', 'prev', 'Previous', 'previous'),
    h('button', { class: 'round mint lg', type: 'button', 'aria-label': playing ? 'Pause' : 'Play', disabled: !c.has(playing ? 'pause' : 'play'), onclick: () => control(ctx, playing ? 'pause' : 'play') }, icon(playing ? 'pause' : 'play', { size: 32 })),
    opt('next', 'next', 'Next', 'next'),
    opt('repeat', 'repeat', 'Repeat', 'repeat')));
  const vol = h('div', { class: 'volume', style: { padding: '8px 0' } });
  renderVolume(ctx, vol, cur);
  out.push(vol);
  if (cur.volume && cur.volume.target) out.push(h('p', { class: 'meta center', text: `Sound plays on ${cur.volume.target}` }));
  if (cur.sender) out.push(h('p', { class: 'meta center', text: `Sent by ${cur.sender.name}` }));
  return out;
}

// ---------------------------------------------------------------- P10
export function queueScreen(ctx) {
  const list = h('ol', { class: 'list sep-list', 'aria-labelledby': 'upnext-h' });
  const count = h('span', { class: 'sub' });
  const notice = h('div');
  const sub = h('small');
  const pendingMoves = new Set();
  let localOrder = null; // optimistic order while a move is in flight

  function items() {
    const q = (ctx.state.snap && ctx.state.snap.queue) || { items: [] };
    let arr = (q.items || []).slice();
    if (localOrder && arr.some((x) => x.private)) localOrder = null;
    if (localOrder) arr = localOrder.map((id) => arr.find((x) => x.item_id === id)).filter(Boolean);
    return arr;
  }

  async function move(item, newIndex) {
    const arr = items();
    const from = arr.findIndex((x) => x.item_id === item.item_id);
    if (from < 0 || newIndex === from || newIndex < 0 || newIndex >= arr.length) return;
    const rest = arr.filter((x) => x.item_id !== item.item_id);
    const before = rest[newIndex] ? rest[newIndex].item_id : null;
    rest.splice(newIndex, 0, item);
    localOrder = rest.map((x) => x.item_id);
    pendingMoves.add(item.item_id);
    draw(item.item_id);
    try {
      await ctx.api.post('/api/v1/queue/move', { item_id: item.item_id, before, base_revision: ctx.state.snap.revision });
      ctx.announce(`${item.media.title} moved to position ${newIndex + 1}`);
    } catch (e) {
      if (e.code === 'stale_revision') {
        // 409 stale_revision carries the latest queue and its revision at the top level.
        const q = e.body && e.body.queue;
        const rev = e.body && (e.body.revision ?? (q && q.revision));
        if (q && ctx.state.snap) ctx.state.snap = { ...ctx.state.snap, queue: q, ...(typeof rev === 'number' && rev > ctx.state.snap.revision ? { revision: rev } : {}) };
        ctx.toast('The queue changed on the TV. This is the latest order.', { tone: 'warn' });
      } else ctx.toast(errorMessage(e), { tone: 'warn' });
    } finally {
      pendingMoves.delete(item.item_id);
      localOrder = null;
      draw(item.item_id);
    }
  }

  async function remove(item) {
    const ok = await confirmDialog({ title: `Remove ${item.media.title}?`, body: `It leaves the queue on ${ctx.tvName()} for everyone.`, ok: 'Remove', danger: true });
    if (!ok) return;
    try { await ctx.api.del(`/api/v1/queue/${encodeURIComponent(item.item_id)}`); ctx.announce(`${item.media.title} removed`); } catch (e) { ctx.toast(errorMessage(e), { tone: 'warn' }); }
  }
  async function retry(item) {
    try { await ctx.api.post(`/api/v1/queue/${encodeURIComponent(item.item_id)}/retry`, {}); } catch (e) { ctx.toast(errorMessage(e), { tone: 'warn' }); }
  }

  function itemMenu(item, i, n, opener) {
    const can = new Set(item.can || []);
    const s = sheet({ title: item.media.title, opener, body: [h('ul', { class: 'menu-list' },
      h('li', null, h('button', { type: 'button', disabled: !can.has('move') || i === 0, onclick: () => { s.close(); move(item, i - 1); } }, icon('up'), 'Move up')),
      h('li', null, h('button', { type: 'button', disabled: !can.has('move') || i === n - 1, onclick: () => { s.close(); move(item, i + 1); } }, icon('down'), 'Move down')),
      can.has('retry') ? h('li', null, h('button', { type: 'button', onclick: () => { s.close(); retry(item); } }, icon('refresh'), 'Try again')) : null,
      h('li', null, h('button', { type: 'button', class: 'danger', disabled: !can.has('remove'), onclick: () => { s.close(); remove(item); } }, icon('trash'), 'Remove from queue'))),
    !can.size ? h('p', { class: 'sub', text: 'Only the person who added this, or the TV owner, can change it.' }) : null] });
  }

  function draw(focusId) {
    const arr = items();
    const focusedRole = document.activeElement && document.activeElement.dataset ? document.activeElement.dataset.role : null;
    list.textContent = '';
    count.textContent = `${arr.length} item${arr.length === 1 ? '' : 's'}`;
    if (!arr.length) {
      list.append(h('li', null, emptyState({ ico: 'queue', title: 'Nothing up next', text: 'Add a link and it plays after the current item.' })));
      return;
    }
    arr.forEach((item, i) => {
      if (item.private) {
        list.append(h('li', { class: 'q-row' }, h('span', { class: 'handle', 'aria-hidden': 'true' }), h('span', { class: 'thumb' }, icon('eyeOff')),
          h('span', { class: 'main' }, h('strong', { text: 'Private item' }), h('span', { text: 'Someone queued this privately' }))));
        return;
      }
      const m = item.media || {};
      const can = new Set(item.can || []);
      const handle = h('button', { class: 'handle', type: 'button', 'data-role': 'handle', 'aria-label': `Reorder ${m.title}, position ${i + 1} of ${arr.length}. Use arrow keys`, disabled: !can.has('move') }, icon('grip', { size: 20 }));
      const row = h('li', { class: `q-row${pendingMoves.has(item.item_id) ? ' pending' : ''}`, 'data-id': item.item_id, 'aria-busy': pendingMoves.has(item.item_id) ? 'true' : null },
        handle,
        h('span', { class: 'thumb' }, safeArt(m.artwork) ? h('img', { src: safeArt(m.artwork), alt: '' }) : icon('playCircle')),
        h('span', { class: 'main' }, h('strong', { class: 'ellipsis', text: m.title || 'Untitled' }),
          h('span', { class: 'ellipsis' }, item.player ? item.player.name : (m.source || ''), item.sender ? h('span', { class: 'dot-sep', text: firstName(item.sender.name) }) : null,
            pendingMoves.has(item.item_id) ? h('span', { class: 'dot-sep', text: 'Moving…' }) : null,
            item.status && item.status !== 'queued' ? h('span', { class: 'dot-sep', text: item.status }) : null)),
        h('span', { class: 'dur num', text: m.live ? 'Live' : m.duration ? clock(m.duration) : '' }),
        h('button', { class: 'icon-btn', type: 'button', 'data-role': 'menu', 'aria-label': `Options for ${m.title}`, 'aria-haspopup': 'dialog', onclick: (e) => itemMenu(item, i, arr.length, e.currentTarget) }, icon('dots')));
      handle.addEventListener('keydown', (e) => {
        if (e.key === 'ArrowUp' && i > 0) { e.preventDefault(); move(item, i - 1); }
        if (e.key === 'ArrowDown' && i < arr.length - 1) { e.preventDefault(); move(item, i + 1); }
      });
      if (can.has('move')) enableDrag(handle, row, list, (to) => move(item, to));
      list.append(row);
    });
    if (focusId) {
      const el = list.querySelector(`[data-id="${CSS.escape(focusId)}"] [data-role="${focusedRole || 'handle'}"]`);
      if (el) el.focus();
    }
  }

  ctx.watch((s) => {
    const q = (s.snap && s.snap.queue) || {};
    const n = q.contributors || 0;
    sub.textContent = `${ctx.tvName()}${n ? ` · ${n} ${n === 1 ? 'person' : 'people'}` : ''}`;
    notice.textContent = '';
    if (q.paused_reason) notice.append(h('div', { class: 'banner', role: 'status' }, icon('info'), h('span', { class: 'grow', text: PAUSED[q.paused_reason] || 'The queue is paused: the player for the next item is not available.' })));
    if (!pendingMoves.size) draw();
  });

  const head = h('header', { class: 'appbar' },
    h('h1', { class: 'title big', id: 'screen-title', tabindex: '-1' }, 'Shared queue', sub),
    iconBtn('users', 'Who is in the queue', (e) => contributors(ctx, e.currentTarget)),
    ctx.isDevice() ? iconBtn('dots', 'Queue actions', (e) => queueMenu(ctx, e.currentTarget)) : null);
  return h('div', { class: 'screen' },
    head,
    connectionBanner(ctx),
    nowCard(ctx, { compact: true }),
    notice,
    h('div', { class: 'section-head loose' }, h('h2', { class: 'h-m', id: 'upnext-h', text: 'Up next' }), count),
    list,
    h('div', { class: 'bottom-actions' }, linkBtn('Add a link', '/cast', { kind: 'secondary', ico: 'queue' })));
}

function enableDrag(handle, row, list, onDrop) {
  let startY = 0, dy = 0, h0 = 0, active = false, rows = [], from = 0;
  handle.addEventListener('pointerdown', (e) => {
    if (e.button !== 0) return;
    active = true; startY = e.clientY; dy = 0;
    rows = [...list.children]; from = rows.indexOf(row); h0 = row.getBoundingClientRect().height;
    handle.setPointerCapture(e.pointerId);
    row.classList.add('dragging');
  });
  handle.addEventListener('pointermove', (e) => {
    if (!active) return;
    dy = e.clientY - startY;
    row.style.transform = `translateY(${dy}px)`;
  });
  const end = () => {
    if (!active) return;
    active = false;
    row.classList.remove('dragging');
    row.style.transform = '';
    const steps = Math.round(dy / (h0 || 76));
    const to = Math.max(0, Math.min(rows.length - 1, from + steps));
    if (to !== from) onDrop(to);
  };
  handle.addEventListener('pointerup', end);
  handle.addEventListener('pointercancel', () => { active = false; row.classList.remove('dragging'); row.style.transform = ''; });
}

function contributors(ctx, opener) {
  const q = (ctx.state.snap && ctx.state.snap.queue) || { items: [] };
  const names = new Map();
  for (const it of q.items || []) if (it.sender) names.set(it.sender.id || it.sender.name, it.sender);
  const cur = np(ctx);
  if (cur && cur.sender) names.set(cur.sender.id || cur.sender.name, cur.sender);
  sheet({ title: 'In this queue', opener, body: [
    h('ul', { class: 'panel-list' }, [...names.values()].map((s) => h('li', null, h('div', { class: 'panel-row static' },
      h('span', { class: 'lead' }, icon('user')), h('span', { class: 'main' }, h('strong', { text: firstName(s.name) }), h('span', { text: s.role === 'guest' ? 'Guest' : 'Paired phone' })))))),
    h('p', { class: 'sub', text: 'Guests can change only what they added.' }),
  ] });
}

function queueMenu(ctx, opener) {
  const s = sheet({ title: 'Queue', opener, body: [h('ul', { class: 'menu-list' },
    h('li', null, h('button', { type: 'button', onclick: async () => { s.close(); try { await ctx.api.post('/api/v1/queue/skip', {}); ctx.toast('Skipped to the next item'); } catch (e) { ctx.toast(errorMessage(e), { tone: 'warn' }); } } }, icon('skip'), 'Skip to next')),
    h('li', null, h('button', { type: 'button', class: 'danger', onclick: async () => {
      s.close();
      if (!(await confirmDialog({ title: 'Clear the queue?', body: `Everything up next on ${ctx.tvName()} is removed for everyone. What is playing now keeps playing.`, ok: 'Clear queue', danger: true }))) return;
      try { await ctx.api.post('/api/v1/queue/clear', {}); ctx.toast('Queue cleared'); } catch (e) { ctx.toast(errorMessage(e), { tone: 'warn' }); }
    } }, icon('trash'), 'Clear queue')))] });
}
