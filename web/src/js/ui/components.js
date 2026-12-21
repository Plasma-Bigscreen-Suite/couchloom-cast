// Pieces shared by several screens.
import { h, btn, link, art, iconBtn } from './dom.js';
import { icon } from './icons.js';
import { clock, livePosition, safeArt } from '../core/format.js';
import { describeStatus } from '../core/commands.js';

const KNOWN_KEY = 'couchloom.tvs.v1';

/** Other TVs this browser has opened. Names and addresses only. */
export function knownTvs() {
  try { return JSON.parse(localStorage.getItem(KNOWN_KEY) || '[]').filter((t) => t && t.origin && t.name); } catch { return []; }
}
export function rememberTv(info) {
  if (!info || !info.name) return;
  const origin = location.origin;
  const list = knownTvs().filter((t) => t.origin !== origin);
  list.unshift({ origin, name: info.name, tv_id: info.tv_id || null });
  try { localStorage.setItem(KNOWN_KEY, JSON.stringify(list.slice(0, 8))); } catch { /* */ }
}
export function forgetTv(origin) {
  try { localStorage.setItem(KNOWN_KEY, JSON.stringify(knownTvs().filter((t) => t.origin !== origin))); } catch { /* */ }
}

export function connLabel(conn) {
  return conn === 'live' ? 'Connected' : conn === 'offline' ? 'Offline, reconnecting' : conn === 'unauthorized' ? 'Signed out' : 'Connecting';
}

/** The connected-room selector (P05, P07, P09, P15). The chosen TV is always visible. */
export function roomSelector(ctx) {
  const name = h('strong');
  const st = h('span', { class: 'state' });
  const b = h('button', { class: 'room', type: 'button', 'aria-haspopup': 'dialog' },
    h('span', { class: 'tv-ico' }, icon('tv', { size: 28 })),
    h('span', { class: 'main' }, name, st),
    icon('chevronDown', { cls: 'chev' }));
  b.addEventListener('click', () => openRoomSheet(ctx, b));
  ctx.watch((s) => {
    name.textContent = ctx.tvName();
    st.textContent = connLabel(s.conn);
    b.dataset.conn = s.conn === 'live' ? 'live' : s.conn === 'offline' ? 'offline' : 'connecting';
    b.setAttribute('aria-label', `${ctx.tvName()}, ${connLabel(s.conn)}. Change TV`);
  });
  return b;
}

export function openRoomSheet(ctx, opener) {
  const others = knownTvs().filter((t) => t.origin !== location.origin);
  const list = h('ul', { class: 'panel-list' },
    h('li', null, h('button', { class: 'panel-row selected', type: 'button', 'aria-current': 'true', onclick: () => close() },
      h('span', { class: 'lead mint' }, icon('tv')),
      h('span', { class: 'main' }, h('strong', { text: ctx.tvName() }), h('span', { text: `${connLabel(ctx.state.conn)} · This address` })),
      h('span', { class: 'trail mint' }, icon('checkCircle')))),
    ...others.map((t) => h('li', null, h('a', { class: 'panel-row', href: `${t.origin}/` },
      h('span', { class: 'lead' }, icon('tv')),
      h('span', { class: 'main' }, h('strong', { text: t.name }), h('span', { text: `Opens ${new URL(t.origin).host}` })),
      h('span', { class: 'trail' }, icon('external'))))));
  const { close } = sheet({
    title: 'Choose a TV',
    opener,
    body: [
      list,
      h('p', { class: 'sub', text: 'Each TV has its own address. Switching opens that TV’s page, where this browser is signed in separately. Nothing is ever sent to another TV without you choosing it.' }),
      link('/connect', { class: 'btn secondary', onclick: () => close() }, icon('plus'), h('span', { text: 'Pair another TV' })),
    ],
  });
}

/** Modal bottom sheet built on <dialog>. Returns { close, dialog }. */
export function sheet({ title, body, opener = document.activeElement, onClose, labelledBy } = {}) {
  const id = `sheet-${Math.random().toString(36).slice(2, 8)}`;
  const dlg = h('dialog', { class: 'sheet', 'aria-labelledby': labelledBy || `${id}-t` },
    h('div', { class: 'dialog-body' },
      h('div', { class: 'grab', 'aria-hidden': 'true' }),
      h('div', { class: 'row' }, h('h2', { class: 'h-m grow', id: `${id}-t`, text: title }), iconBtn('close', 'Close', () => close())),
      ...[].concat(body)));
  let closed = false;
  function close(v) {
    if (closed) return; closed = true;
    try { dlg.close(); } catch { /* */ }
    dlg.remove();
    if (opener && opener.isConnected) opener.focus();
    onClose && onClose(v);
  }
  dlg.addEventListener('cancel', (e) => { e.preventDefault(); close(); });
  dlg.addEventListener('click', (e) => { if (e.target === dlg) close(); });
  document.body.append(dlg);
  dlg.showModal();
  return { close, dialog: dlg };
}

/** Confirmation with a clear default. Resolves true or false. */
export function confirmDialog({ title, body, ok = 'Confirm', cancel = 'Cancel', danger = false }) {
  return new Promise((resolve) => {
    let result = false;
    const okBtn = btn(ok, { kind: danger ? 'danger' : 'primary', onClick: () => { result = true; s.close(); } });
    const s = sheet({
      title,
      body: [
        body ? h('p', { class: 'body', text: body }) : null,
        h('div', { class: 'actions' }, okBtn, btn(cancel, { kind: 'secondary', onClick: () => s.close() })),
      ],
      onClose: () => resolve(result),
    });
    s.dialog.setAttribute('role', 'alertdialog');
  });
}

/** Now-playing hero card (P05, P10). */
export function nowCard(ctx, { href = '/now', compact = false } = {}) {
  const wrap = h('section', { 'aria-label': 'Now playing' });
  let timer = null;
  ctx.onCleanup(() => clearInterval(timer));
  ctx.watch((s) => {
    const np = s.snap && s.snap.now_playing;
    wrap.textContent = '';
    clearInterval(timer);
    if (!np) {
      if (s.snap) wrap.append(h('div', { class: 'panel', style: { textAlign: 'start' } },
        h('p', { class: 'h-s', text: `Nothing is playing on ${ctx.tvName()}` }),
        h('p', { class: 'sub', style: { marginTop: '6px' }, text: 'Send a link, photos or a file and it shows up here.' })));
      else wrap.append(h('div', { class: 'skeleton', style: { height: compact ? '190px' : '206px', borderRadius: '20px' }, 'aria-hidden': 'true' }));
      return;
    }
    if (np.private) {
      wrap.append(h('div', { class: 'panel' }, h('p', { class: 'h-s', text: 'Private session on the TV' }), h('p', { class: 'sub', text: 'Someone is watching privately.' })));
      return;
    }
    const m = np.media || {};
    const pos = livePosition(np);
    const pct = np.duration ? Math.max(0, Math.min(100, (pos / np.duration) * 100)) : 0;
    const bar = h('i', { style: { width: `${pct}%` } });
    const playing = np.status === 'playing';
    const canToggle = (np.capabilities || []).includes(playing ? 'pause' : 'play');
    const card = link(href, { class: `now-card${compact ? ' compact' : ''}`, 'aria-label': `Now playing: ${m.title || 'Untitled'}, ${np.player ? np.player.name : ''}${np.sender ? `, sent by ${np.sender.name}` : ''}. Open controls` },
      h('div', { class: 'bg', 'aria-hidden': 'true' }, safeArt(m.artwork) ? h('img', { src: safeArt(m.artwork), alt: '' }) : null),
      h('div', { class: 'scrim', 'aria-hidden': 'true' }),
      h('div', { class: 'content' },
        h('span', { class: 'badge mint', style: { alignSelf: 'flex-start' } }, icon('wave', { size: 16 }), statusWord(np.status)),
        h('p', { class: 'title', text: m.title || 'Untitled' }),
        h('p', { class: 'by' }, np.player ? np.player.name : '', np.sender ? h('span', { class: 'dot-sep', text: np.sender.name }) : null),
        np.live ? h('p', { class: 'meta', text: 'Live' }) : h('div', { class: 'progress', role: 'progressbar', 'aria-label': 'Position', 'aria-valuemin': '0', 'aria-valuemax': String(Math.round(np.duration || 0)), 'aria-valuenow': String(Math.round(pos || 0)), 'aria-valuetext': `${clock(pos)} of ${clock(np.duration)}` }, bar)));
    wrap.append(h('div', { style: { position: 'relative' } }, card,
      canToggle ? h('button', {
        class: 'round mint play', type: 'button', style: { position: 'absolute', insetInlineEnd: '18px', bottom: compact ? '30px' : '34px', width: '52px', height: '52px' },
        'aria-label': playing ? 'Pause' : 'Play',
        onclick: (e) => { e.preventDefault(); control(ctx, playing ? 'pause' : 'play'); },
      }, icon(playing ? 'pause' : 'play', { size: 26 })) : null));
    if (playing && np.rate) timer = setInterval(() => {
      const p = livePosition(np);
      if (np.duration) bar.style.width = `${Math.min(100, (p / np.duration) * 100)}%`;
    }, 1000);
  });
  return wrap;
}

export function statusWord(status) {
  return { playing: 'Now playing', paused: 'Paused', opening: 'Opening', ready: 'Ready on TV', queued: 'Queued', awaiting_approval: 'Waiting' }[status] || 'On the TV';
}

/** POST /control for the current item, with a stable command id. */
export async function control(ctx, action, value) {
  const np = ctx.state.snap && ctx.state.snap.now_playing;
  if (!np) return;
  try {
    await ctx.api.post('/api/v1/control', { command_id: crypto.randomUUID(), action, value, item_id: np.item_id });
  } catch (e) {
    const { errorMessage } = await import('../core/api.js');
    ctx.toast(errorMessage(e), { tone: 'warn' });
  }
}

export function statusCard(status, { tvName, player, live = true } = {}) {
  const d = describeStatus(status, { tvName, player });
  const ico = d.tone === 'warn' ? 'info' : status === 'awaiting_approval' || !status ? 'clock' : 'checkCircle';
  return h('div', { class: 'panel status-card', 'data-tone': d.tone, role: live ? 'status' : null, 'aria-live': live ? 'polite' : null },
    h('span', { class: 'lead' }, icon(ico)),
    h('div', null, h('strong', { text: d.title }), h('p', { text: d.text })));
}

/** Banner shown on screens when the connection drops. */
export function connectionBanner(ctx) {
  const b = h('div', { class: 'banner', role: 'status', hidden: true });
  ctx.watch((s) => {
    const off = s.conn === 'offline';
    b.hidden = !off;
    if (off) {
      b.textContent = '';
      b.append(icon('wifiOff'), h('span', { class: 'grow', text: `${ctx.tvName()} is not answering. Reconnecting…` }),
        h('button', { class: 'text-btn', type: 'button', onclick: () => ctx.reconnect() }, 'Retry'));
    }
  });
  return b;
}

export function mediaRow(m, { sub, trail = null, ph = 'tv', onMain = null, mainLabel } = {}) {
  const inner = [h('strong', { class: 'ellipsis', text: m.title || 'Untitled' }), sub ? h('span', { class: 'ellipsis' }, sub) : null];
  return h('div', { class: 'media-row' },
    h('span', { class: 'thumb' }, safeArt(m.artwork) ? h('img', { src: safeArt(m.artwork), alt: '' }) : icon(ph)),
    onMain
      ? h('button', { type: 'button', class: 'main', 'aria-haspopup': 'dialog', ...(mainLabel ? { 'aria-label': mainLabel } : {}), onclick: onMain }, ...inner)
      : h('span', { class: 'main' }, ...inner),
    trail);
}

export function previewArt(m) {
  const el = art(safeArt(m.artwork), { cls: 'preview-art', ph: 'playCircle' });
  if (m.live) el.append(h('span', { class: 'badge' }, 'Live'));
  else if (m.duration) el.append(h('span', { class: 'badge num', text: clock(m.duration) }));
  return el;
}

export function emptyState({ ico = 'info', title, text, action = null }) {
  return h('div', { class: 'panel center stack', style: { padding: '28px 20px' } },
    h('div', { class: 'halo', style: { width: '80px', height: '80px' } }, icon(ico, { size: 30 })),
    h('p', { class: 'h-s', text: title }),
    text ? h('p', { class: 'sub', text }) : null,
    action);
}
