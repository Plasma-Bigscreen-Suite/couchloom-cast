// P16 guest browser and P24 guest request. Guests get one TV until the invite ends: they may
// preview, queue, ask to play now and manage their own pending items. No remote, wake, albums,
// history, settings or other rooms are shown.
import { h, btn, linkBtn, iconBtn } from '../ui/dom.js';
import { icon, mark } from '../ui/icons.js';
import { statusCard, previewArt } from '../ui/components.js';
import { normalizeUrl, extractUrls } from '../core/urls.js';
import { errorMessage } from '../core/api.js';
import { clock, safeArt, timeOfDay } from '../core/format.js';
import { TERMINAL } from '../core/commands.js';
import { changeToQueue, cancelRequest } from './cast.js';

function guestHeader() {
  return h('header', { class: 'appbar' },
    h('div', { class: 'brand' }, mark({ size: 30 }), h('span', { text: 'Couchloom Cast' })),
    h('span', { class: 'guest-chip' }, icon('user', { size: 18 }), 'Guest'));
}

function expired(ctx) {
  const e = ctx.state.guestExpires;
  return e && Date.parse(e) <= Date.now();
}

export function guestScreen(ctx) {
  const s = ctx.state.session;
  const joined = s && s.role === 'guest';
  const invite = ctx.state.invite;
  const tv = ctx.tvName();
  const screen = h('div', { class: 'screen' }, guestHeader());

  if (!joined && !invite) {
    screen.append(
      h('h1', { class: 'h-l', id: 'screen-title', tabindex: '-1', text: ctx.startOpts && ctx.startOpts.handoffError ? 'This guest code does not work' : 'Scan the guest code' }),
      h('p', { class: 'body', text: 'Ask someone at the TV to open Guest access, then scan the code with your Camera app. Guest codes end after a while, so an old one may no longer work.' }),
      h('div', { class: 'spacer' }),
      h('p', { class: 'meta center', text: 'No app or account needed' }));
    return screen;
  }
  if (joined && expired(ctx)) {
    screen.append(h('h1', { class: 'h-l', id: 'screen-title', tabindex: '-1', text: 'Guest access has ended' }),
      h('p', { class: 'body', text: `Your guest access to ${tv} is over. Anything you queued stays in the queue unless the host removes it. Ask for a new code to share more.` }));
    return screen;
  }

  const ends = ctx.state.guestExpires ? ` Guest access ends at ${timeOfDay(ctx.state.guestExpires)}.` : '';
  const nameInput = h('input', { id: 'g-name', type: 'text', maxlength: '30', autocomplete: 'given-name', value: (s && s.name) || localStorage.getItem('couchloom.guestname') || '', readOnly: !!joined, 'aria-describedby': 'g-name-help' });
  const linkInput = h('input', { id: 'g-link', type: 'url', inputmode: 'url', autocomplete: 'off', autocapitalize: 'off', spellcheck: false, placeholder: 'https://', value: (ctx.state.pending && ctx.state.pending.url) || '' });
  const clearBtn = iconBtn('close', 'Clear link', () => { linkInput.value = ''; result.textContent = ''; current = null; sync(); linkInput.focus(); });
  const err = h('p', { class: 'field-error', role: 'alert', hidden: true });
  const result = h('div', { 'aria-live': 'polite' });
  const queueBtn = btn('Add to queue', { ico: 'queue', disabled: true, onClick: (e) => submit('queue', e.currentTarget) });
  const askBtn = btn('Ask to play now', { kind: 'secondary', ico: 'hand', disabled: true, onClick: (e) => submit('ask', e.currentTarget) });
  const previewBtn = btn('Preview', { kind: 'secondary', ico: 'arrowRight', onClick: () => preview() });
  let current = null; // { pv, cand }
  let lastUrl = null;

  function sync() {
    clearBtn.hidden = !linkInput.value;
    const ok = !!current;
    queueBtn.disabled = !ok || !current.cand.actions.includes('queue');
    askBtn.disabled = !ok || !(current.cand.actions.includes('ask') || current.cand.actions.includes('play_now'));
    queueBtn.hidden = ok && !current.cand.actions.includes('queue');
    askBtn.hidden = ok && !(current.cand.actions.includes('ask') || current.cand.actions.includes('play_now'));
    previewBtn.hidden = ok;
  }

  async function ensureJoined() {
    if (ctx.state.session && ctx.state.session.role === 'guest') return true;
    const name = nameInput.value.trim();
    if (!name) { err.hidden = false; err.textContent = 'Add your name so the TV can show who is asking.'; nameInput.focus(); return false; }
    try {
      const r = await ctx.api.post('/api/v1/guest/join', { invite: ctx.state.invite, name }, { noSession: true });
      try { localStorage.setItem('couchloom.guestname', name); } catch { /* */ }
      ctx.state.invite = null;
      ctx.state.guestExpires = r.expires_at || null;
      await ctx.refreshSession();
      nameInput.readOnly = true;
      return true;
    } catch (e) {
      err.hidden = false;
      err.textContent = e.code === 'expired' || e.code === 'not_found' || e.code === 'unauthorized' ? 'This guest code has ended. Ask for a new one at the TV.' : errorMessage(e);
      return false;
    }
  }

  async function preview() {
    err.hidden = true;
    const v = linkInput.value.trim();
    const url = normalizeUrl(v) || extractUrls(v)[0];
    if (!url) { err.hidden = false; err.textContent = v ? 'That is not a web link. Links start with https://' : 'Paste a link to share.'; linkInput.focus(); return; }
    if (url === lastUrl && current) return;
    if (!(await ensureJoined())) return;
    lastUrl = url;
    result.textContent = '';
    result.append(h('div', { class: 'skeleton', style: { height: '76px' }, 'aria-hidden': 'true' }), h('span', { class: 'visually-hidden', text: 'Checking the link' }));
    try {
      const pv = await ctx.api.post('/api/v1/resolve', { input: { kind: 'url', url } });
      result.textContent = '';
      if (pv.problem || !pv.candidates || !pv.candidates.length) {
        current = null;
        result.append(h('div', { class: 'panel warn-tint note', role: 'alert' }, icon('info'), h('p', { text: (pv.problem && pv.problem.message) || 'The TV cannot play this link.' })));
      } else {
        const cand = pv.candidates[0];
        current = { pv, cand };
        const m = cand.media;
        result.append(h('div', { class: 'media-row' },
          h('span', { class: 'thumb', style: { width: '64px', height: '64px' } }, safeArt(m.artwork) ? h('img', { src: safeArt(m.artwork), alt: '' }) : icon('playCircle')),
          h('span', { class: 'main' }, h('strong', { class: 'ellipsis', text: m.title }), h('span', null, m.source || '', m.duration ? h('span', { class: 'dot-sep', text: clock(m.duration) }) : null)),
          h('span', { class: 'mint' }, icon('checkCircle', { label: 'Ready to send' }))));
        if (cand.start_time != null) result.append(h('p', { class: 'meta', text: `Starts at ${clock(cand.start_time)} (time in the link)` }));
      }
    } catch (e) {
      current = null;
      result.textContent = '';
      result.append(h('p', { class: 'field-error', role: 'alert', text: errorMessage(e) }));
    }
    sync();
  }

  async function submit(action, button) {
    if (!current) return;
    const tvId = ctx.tvId();
    const cand = current.cand;
    const real = action === 'ask' && !cand.actions.includes('ask') && cand.actions.includes('play_now') ? 'play_now' : action;
    [queueBtn, askBtn].forEach((b) => { b.disabled = true; });
    const cmd = ctx.commands.create({ tv_id: tvId, preview_id: current.pv.preview_id, candidate: 0, action: real, player: null, start_time: cand.start_time != null ? cand.start_time : null, remember_player: false, private: false },
      { title: cand.media.title, artwork: cand.media.artwork, source: cand.media.source, duration: cand.media.duration, type: cand.media.type, tvName: ctx.tvName() });
    try {
      await ctx.commands.submit(ctx.api, cmd.command_id);
      ctx.setPending(null);
      ctx.nav(`/g/request/${cmd.command_id}`);
    } catch (e) {
      sync();
      ctx.toast(errorMessage(e), { tone: 'warn' });
    }
  }

  linkInput.addEventListener('input', () => { current = null; result.textContent = ''; err.hidden = true; sync(); });
  linkInput.addEventListener('paste', () => setTimeout(preview, 0));
  linkInput.addEventListener('keydown', (e) => { if (e.key === 'Enter') { e.preventDefault(); preview(); } });
  sync();
  if (joined && linkInput.value) queueMicrotask(preview);

  screen.append(
    h('div', { class: 'stack', style: { marginTop: '36px' } },
      h('h1', { class: 'h-xl', id: 'screen-title', tabindex: '-1', text: tv }),
      h('p', { class: 'body', text: `Join the queue or ask to play something now.${ends}` })),
    h('div', { class: 'field loose' }, h('label', { for: 'g-name', text: 'Your name' }),
      h('div', { class: 'input-wrap' }, icon('user', { cls: 'lead' }), nameInput),
      h('p', { class: 'field-help', id: 'g-name-help', hidden: !!joined, text: 'Shown on the TV next to what you share.' })),
    h('div', { class: 'field' }, h('label', { for: 'g-link', text: 'Link to share' }),
      h('div', { class: 'input-wrap' }, icon('link', { cls: 'lead' }), linkInput, clearBtn), err),
    result,
    h('div', { class: 'bottom-actions' }, previewBtn, queueBtn, askBtn, h('p', { class: 'meta center', text: 'No app or account needed' })));
  return screen;
}

// ---------------------------------------------------------------- P24
export function guestRequestScreen(ctx) {
  const id = ctx.params.id;
  const wrap = h('div', { class: 'screen' });
  if (!ctx.commands.get(id)) { queueMicrotask(() => ctx.nav('/g', { replace: true })); return wrap; }
  let last = null;
  ctx.watch(() => {
    const c = ctx.commands.get(id);
    const key = `${c.status}|${c.state}|${expired(ctx)}`;
    if (key === last) return;
    last = key;
    const hadFocus = wrap.contains(document.activeElement);
    wrap.textContent = '';
    wrap.append(...requestView(ctx, c));
    if (hadFocus) { const f = wrap.querySelector('button, a'); if (f) f.focus(); }
  });
  if (!ctx.commands.get(id).status) ctx.commands.reconcile(ctx.api, id);
  return wrap;
}

function requestView(ctx, c) {
  const s = c.summary || {};
  const tv = s.tvName || ctx.tvName();
  const me = (ctx.state.session && ctx.state.session.name) || 'You';
  let status = c.status;
  if (status === 'awaiting_approval' && expired(ctx)) status = 'expired';
  const approved = status === 'opening' || status === 'playing' || status === 'ready' || status === 'paused';
  const out = [
    guestHeader(),
    previewArt({ artwork: s.artwork, duration: s.duration }),
    h('div', { class: 'stack-sm' }, h('h1', { class: 'h-l', id: 'screen-title', tabindex: '-1', text: s.title || 'Your request' }),
      h('p', { class: 'body' }, me, h('span', { class: 'dot-sep', text: tv }))),
    approved
      ? h('div', { class: 'panel status-card', role: 'status', 'aria-live': 'polite' }, h('span', { class: 'lead' }, icon('checkCircle')),
        h('div', null, h('strong', { text: 'Approved' }), h('p', { text: status === 'ready' ? `Ready on ${tv}.` : `Playing on ${tv} now.` })))
      : statusCard(status, { tvName: tv }),
  ];
  const acts = h('div', { class: 'bottom-actions' });
  if (status === 'awaiting_approval') {
    acts.append(btn('Add to queue instead', { ico: 'queue', onClick: (e) => changeToQueue(ctx, c, e.currentTarget) }),
      h('button', { class: 'text-btn center plain', type: 'button', onclick: (e) => cancelRequest(ctx, c, e.currentTarget) }, icon('close'), 'Cancel request'));
  } else if (status === 'queued') {
    if (c.item_id) acts.append(h('button', { class: 'btn secondary', type: 'button', onclick: async (e) => {
      const b = e.currentTarget; // gone from the event once it has been dispatched
      b.disabled = true;
      try { await ctx.api.del(`/api/v1/queue/${encodeURIComponent(c.item_id)}`); ctx.commands.update(c.command_id, { status: 'canceled' }); } catch (err) { ctx.toast(errorMessage(err), { tone: 'warn' }); b.disabled = false; }
    } }, icon('trash'), h('span', { text: 'Remove from queue' })));
    acts.append(linkBtn('Share another link', '/g', { kind: 'primary', ico: 'link' }));
  } else if (TERMINAL.has(status) || approved) {
    acts.append(linkBtn('Share another link', '/g', { kind: 'primary', ico: 'link' }));
  } else {
    acts.append(h('p', { class: 'body center', role: 'status', text: `Sending to ${tv}…` }));
  }
  out.push(acts);
  return out;
}
