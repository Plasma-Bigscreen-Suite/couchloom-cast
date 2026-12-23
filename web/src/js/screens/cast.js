// P05 dashboard, P07 browser sender, P08 preview, P23 player override, the result screen that
// covers P18 (ready in Stremio) and a paired phone's own pending ask, and P22 offline recovery.
import { h, btn, link, linkBtn, appbar, iconBtn, toggle } from '../ui/dom.js';
import { icon, mark } from '../ui/icons.js';
import { roomSelector, connectionBanner, nowCard, sheet, confirmDialog, openRoomSheet, previewArt, statusCard, mediaRow, emptyState, rememberTv } from '../ui/components.js';
import { normalizeUrl, extractUrls, displayUrl } from '../core/urls.js';
import { errorMessage } from '../core/api.js';
import { clock, safeArt, relativeDay, mediaKind } from '../core/format.js';
import { TERMINAL } from '../core/commands.js';
import { handoffNotice } from './setup.js';

// ---------------------------------------------------------------- P05
export function homeScreen(ctx) {
  rememberTv(ctx.state.info);
  const recent = h('section', { class: 'stack', 'aria-labelledby': 'recent-h', hidden: true });
  loadRecent(ctx, recent);

  const photosTile = h('button', { class: 'tile', type: 'button', 'aria-haspopup': 'dialog', onclick: (e) => sourcePicker(ctx, e.currentTarget) }, icon('photos', { size: 30 }), 'Photos');
  return h('div', { class: 'screen' },
    h('header', { class: 'appbar' },
      h('h1', { class: 'brand', id: 'screen-title', tabindex: '-1' }, mark({ size: 30 }), h('span', { text: 'Couchloom Cast' })),
      link('/help', { class: 'icon-btn', 'aria-label': 'Help' }, icon('help', { size: 26 }))),
    roomSelector(ctx),
    connectionBanner(ctx),
    nowCard(ctx),
    h('section', { class: 'stack loose', 'aria-labelledby': 'send-h' },
      h('h2', { class: 'eyebrow', id: 'send-h', text: 'Send to TV' }),
      h('div', { class: 'tiles' },
        link('/cast', { class: 'tile' }, icon('link', { size: 30 }), 'Link'),
        photosTile,
        link('/file', { class: 'tile' }, icon('file', { size: 30 }), 'File'))),
    recent);
}

async function loadRecent(ctx, el) {
  let all = null;
  try { const r = await ctx.api.get('/api/v1/history'); all = (r && (r.items || r.history)) || []; } catch { return; }
  let shown = null;
  ctx.watch((s) => {
    if (!s.snap) return;
    const np = s.snap.now_playing;
    const items = all.filter((it) => !np || !np.media || it.title !== np.media.title).slice(0, 2);
    const key = items.map((i) => i.history_id).join();
    if (key === shown) return;
    shown = key;
    el.textContent = '';
    el.hidden = !items.length;
    if (items.length) drawRecent(ctx, el, items);
  });
}

function drawRecent(ctx, el, items) {
  el.classList.add('loose');
  el.append(
    h('div', { class: 'section-head' }, h('h2', { class: 'h-m', id: 'recent-h', text: 'Recent casts' }), link('/history', { class: 'text-btn', 'aria-label': 'View all recent casts' }, 'View all')),
    h('ul', { class: 'list' }, items.map((it) => h('li', null,
      mediaRow({ title: it.title, artwork: it.artwork }, {
        sub: [it.player, h('span', { class: 'dot-sep', text: relativeDay(it.at) })],
        trail: iconBtn('replay', `Replay ${it.title}`, () => replayHistory(ctx, it)),
      })))));
}

export async function replayHistory(ctx, it) {
  ctx.setPending({ history_id: it.history_id, title: it.title, at: Date.now() });
  ctx.state.preview = null;
  ctx.nav('/preview');
}

function sourcePicker(ctx, opener) {
  const canImmich = ctx.can('private_albums');
  const s = sheet({ title: 'Show photos', opener, body: [
    h('ul', { class: 'panel-list' },
      h('li', null, link('/file?kind=media', { class: 'panel-row', onclick: () => s.close() },
        h('span', { class: 'lead mint' }, icon('phone')),
        h('span', { class: 'main' }, h('strong', { text: 'From this phone' }), h('span', { text: 'Pick photos or a video. The TV keeps a temporary copy.' })),
        h('span', { class: 'trail' }, icon('chevronRight', { cls: 'flip-rtl' })))),
      h('li', null, canImmich
        ? link('/photos', { class: 'panel-row', onclick: () => s.close() },
          h('span', { class: 'lead mint' }, icon('album')),
          h('span', { class: 'main' }, h('strong', { text: 'Immich albums' }), h('span', { text: 'Display only. Nothing is uploaded or changed.' })),
          h('span', { class: 'trail' }, icon('chevronRight', { cls: 'flip-rtl' })))
        : h('div', { class: 'panel-row static' },
          h('span', { class: 'lead' }, icon('album')),
          h('span', { class: 'main' }, h('strong', { text: 'Immich albums' }), h('span', { text: 'Not allowed for this phone. The TV owner can allow private albums under Phone permissions.' }))))),
  ] });
}

// ---------------------------------------------------------------- P07
export function castScreen(ctx) {
  const pend = ctx.state.pending;
  const input = h('input', { id: 'link', type: 'url', inputmode: 'url', autocomplete: 'off', autocapitalize: 'off', spellcheck: false, placeholder: 'https://', value: (pend && pend.url) || '', 'aria-describedby': 'link-err' });
  const clearBtn = iconBtn('close', 'Clear link', () => { input.value = ''; syncClear(); input.focus(); });
  const err = h('p', { class: 'field-error', id: 'link-err', role: 'alert', hidden: true });
  function syncClear() { clearBtn.hidden = !input.value; err.hidden = true; }
  input.addEventListener('input', syncClear);
  syncClear();

  const choices = ctx.state.handoffChoices;
  const choiceList = choices && choices.length > 1 ? h('fieldset', { class: 'panel stack', style: { border: 0 } },
    h('legend', { class: 'h-s', text: 'Your share had several links. Which one?' , style: { marginBottom: '8px' } }),
    choices.map((u, i) => h('label', { class: 'panel-row', style: { minHeight: '52px' } },
      h('input', { type: 'radio', name: 'choice', value: u, checked: i === 0, onchange: () => { input.value = u; syncClear(); } }),
      h('span', { class: 'main' }, h('strong', { class: 'ellipsis', text: displayUrl(u, 40) })))))
    : null;
  if (choiceList && !input.value) { input.value = choices[0]; syncClear(); }

  function preview() {
    const v = input.value.trim();
    const url = normalizeUrl(v) || extractUrls(v)[0] || null;
    if (!url) { err.hidden = false; err.textContent = v ? 'That is not a web link. Links start with https://' : 'Paste or type a link first.'; input.focus(); return; }
    ctx.state.handoffChoices = null;
    ctx.state.preview = null;
    ctx.setPending({ url, action: pend && pend.url === url ? pend.action : null, at: Date.now() });
    ctx.nav('/preview');
  }

  async function paste() {
    try {
      if (!navigator.clipboard || !navigator.clipboard.readText) throw new Error('unsupported');
      const text = await navigator.clipboard.readText();
      const url = normalizeUrl(text) || extractUrls(text)[0];
      if (!url) { err.hidden = false; err.textContent = 'The clipboard has no web link. Type or paste one into the field.'; input.focus(); return; }
      input.value = url; syncClear();
      ctx.announce('Link pasted');
    } catch {
      err.hidden = false;
      err.textContent = 'This browser did not allow reading the clipboard. Touch and hold the Link field, then choose Paste.';
      input.focus();
    }
  }

  const form = h('form', { class: 'stack', novalidate: true, onsubmit: (e) => { e.preventDefault(); preview(); } },
    h('div', { class: 'field' }, h('label', { for: 'link', text: 'Link' }),
      h('div', { class: 'input-wrap' }, icon('link', { cls: 'lead' }), input, clearBtn), err),
    btn('Preview on phone', { type: 'submit', ico: 'arrowRight', attrs: { class: 'btn primary flip-icon' } }));

  return h('div', { class: 'screen' },
    h('div', { class: 'brand compact', style: { paddingInlineStart: 0, minHeight: '40px' } }, mark({ size: 28 }), h('span', { text: 'Couchloom Cast' })),
    roomSelector(ctx),
    handoffNotice(ctx), // a shared link that was too long or had no link in it
    h('div', { class: 'stack loose' },
      h('div', { class: 'row' }, h('h1', { class: 'h-l grow', id: 'screen-title', tabindex: '-1', text: 'Send a link' }),
        iconBtn('close', 'Close', () => ctx.back('/'))),
      h('p', { class: 'body', text: 'Paste a video, song, movie or public stream. You’ll see where it will open before you cast.' })),
    choiceList,
    form,
    ctx.state.platform.clipboardRead || true ? h('button', { class: 'text-btn center', type: 'button', onclick: paste }, icon('clipboard'), 'Paste from clipboard') : null,
    h('div', { class: 'panel note', style: { padding: '20px' } }, icon('shield', { size: 26 }),
      h('p', { text: 'Private websites may need a sign-in. Your browser cookies stay on this phone.' })));
}

// ---------------------------------------------------------------- P08
async function resolvePending(ctx) {
  const pend = ctx.state.pending;
  if (!pend) return null;
  const input = pend.history_id ? { kind: 'history', history_id: pend.history_id }
    : pend.transfer_id ? { kind: 'transfer', transfer_id: pend.transfer_id }
      : { kind: 'url', url: pend.url };
  const res = await ctx.api.post('/api/v1/resolve', { input });
  ctx.state.preview = { ...res, key: pendKey(pend), chosen: 0, player: null, remember: false, startOn: true };
  return ctx.state.preview;
}
const pendKey = (p) => p && (p.url || p.history_id || p.transfer_id);

export function previewScreen(ctx) {
  const pend = ctx.state.pending;
  const body = h('div', { class: 'stack', style: { flex: '1 1 auto', display: 'flex', flexDirection: 'column' } });
  const screen = h('div', { class: 'screen' },
    appbar({ title: 'Preview', close: () => { ctx.back(ctx.isGuest() ? '/g' : '/'); } }),
    connectionBanner(ctx),
    body);
  if (!pend) { body.append(emptyState({ ico: 'link', title: 'Nothing to preview', text: 'Send a link first.', action: linkBtn('Send a link', '/cast', { kind: 'primary', ico: 'link' }) })); return screen; }

  const cached = ctx.state.preview && ctx.state.preview.key === pendKey(pend) ? ctx.state.preview : null;
  if (cached) renderPreview(ctx, body, cached);
  else {
    body.append(h('div', { class: 'skeleton preview-art', style: { aspectRatio: '16/9', borderRadius: '18px' }, 'aria-hidden': 'true' }),
      h('p', { class: 'body', role: 'status', text: `Checking the link with ${ctx.tvName()}…` }));
    resolvePending(ctx).then((pv) => { body.textContent = ''; renderPreview(ctx, body, pv); })
      .catch((e) => {
        if (e.code === 'network' || e.code === 'timeout') { ctx.nav('/offline', { replace: true }); return; }
        if (e.code === 'unauthorized') { ctx.nav('/setup', { replace: true }); return; }
        body.textContent = '';
        body.append(problemView(ctx, { code: e.code, message: errorMessage(e) }));
      });
  }
  return screen;
}

function problemView(ctx, problem) {
  const msgs = {
    sign_in_required: 'This page needs a sign-in, which the TV does not have. Your phone’s sign-in is never shared.',
    drm: 'This is protected content. The TV cannot play it from a link.',
    unsupported_media: 'The TV cannot play this kind of media.',
    expired: 'This link has expired.',
    invalid_url: 'That link does not work.',
    blocked_address: 'The TV does not open addresses on your private network from links.',
    no_match: 'No match was found.',
    provider_unavailable: 'The service for this link is not connected on the TV.',
    player_missing: 'The app for this link is not installed on the TV.',
  };
  const alts = (problem.alternatives || []).map((a) => typeof a === 'string' ? a : a.label || a.id);
  return h('div', { class: 'stack' },
    h('div', { class: 'halo warn' }, icon('info', { size: 40 })),
    h('h2', { class: 'h-m center', text: 'This can’t be cast' }),
    h('p', { class: 'body center', role: 'alert', text: problem.message || msgs[problem.code] || 'The TV could not use this link.' }),
    problem.message && msgs[problem.code] ? h('p', { class: 'sub center', text: msgs[problem.code] }) : null,
    alts.length ? h('ul', { class: 'panel-list' }, alts.map((a) => h('li', null, h('div', { class: 'panel-row static' }, h('span', { class: 'lead' }, icon('info')), h('span', { class: 'main' }, h('strong', { text: a })))))) : null,
    h('div', { class: 'bottom-actions' },
      ['drm', 'sign_in_required', 'unsupported_media'].includes(problem.code) && !ctx.isGuest() ? linkBtn('How to mirror instead', '/mirror', { kind: 'secondary', ico: 'mirror' }) : null,
      linkBtn('Try another link', ctx.isGuest() ? '/g' : '/cast', { kind: 'primary', ico: 'link' })));
}

function renderPreview(ctx, body, pv) {
  if (pv.problem) { body.append(problemView(ctx, pv.problem)); return; }
  const cands = pv.candidates || [];
  if (!cands.length) { body.append(problemView(ctx, { code: 'no_match' })); return; }
  if (pv.ambiguous && pv.chosen == null) pv.chosen = 0;
  const c = cands[pv.chosen] || cands[0];
  const m = c.media || {};
  const players = c.players || [];
  const player = players.find((p) => p.id === pv.player) || players.find((p) => p.default) || players[0] || null;
  const pend = ctx.state.pending || {};
  const actions = c.actions || [];

  if (pv.ambiguous && cands.length > 1) {
    body.append(h('fieldset', { class: 'stack', style: { border: 0, padding: 0, margin: 0 } },
      h('legend', { class: 'h-s', style: { marginBottom: '10px' }, text: 'Which one did you mean?' }),
      h('div', { class: 'stack-sm', role: 'radiogroup', 'aria-label': 'Matches' }, cands.map((cand, i) => h('button', {
        class: 'choice', type: 'button', role: 'radio', 'aria-checked': String(i === pv.chosen),
        onclick: () => { pv.chosen = i; pv.player = null; body.textContent = ''; renderPreview(ctx, body, pv); },
      }, h('span', { class: 'thumb' }, safeArt(cand.media.artwork) ? h('img', { src: safeArt(cand.media.artwork), alt: '' }) : icon('playCircle')),
      h('span', { class: 'main' }, h('strong', { text: cand.media.title }), h('span', { text: [cand.media.subtitle, cand.media.source].filter(Boolean).join(' · ') })),
      h('span', { class: 'radio' }, i === pv.chosen ? icon('check', { size: 16 }) : null))))));
  }

  const startOn = c.start_time != null && pv.startOn;
  const startSwitch = c.start_time != null ? toggle({
    id: 'start-at', lead: 'history',
    label: `Start at ${clock(c.start_time)}`,
    desc: c.start_time_source === 'link' ? 'Time included in the link' : c.start_time_source === 'saved' ? 'Your saved progress' : 'Suggested start time',
    checked: startOn,
    onChange: (v) => { pv.startOn = v; },
  }) : null;

  const tvRow = h('button', { class: 'panel-row', type: 'button', 'aria-haspopup': 'dialog', onclick: (e) => openRoomSheet(ctx, e.currentTarget) },
    h('span', { class: 'lead' }, icon('tv')),
    h('span', { class: 'main' }, h('strong', { text: ctx.tvName() }), h('span', { text: 'Cast to' })),
    h('span', { class: 'trail' }, icon('chevronRight', { cls: 'flip-rtl' })));
  const playerRow = player ? (players.length > 1
    ? link('/open-with', { class: 'panel-row' },
      h('span', { class: 'lead' }, icon('playCircle')),
      h('span', { class: 'main' }, h('strong', { text: player.name }), h('span', { text: player.verified === false ? 'Opens the page · playback not confirmed' : 'Open with' })),
      h('span', { class: 'trail' }, icon('chevronRight', { cls: 'flip-rtl' })))
    : h('div', { class: 'panel-row static' }, h('span', { class: 'lead' }, icon('playCircle')),
      h('span', { class: 'main' }, h('strong', { text: player.name }), h('span', { text: player.verified === false ? 'Opens the page · playback not confirmed' : 'Open with' }))))
    : null;

  const notes = (c.notes || []).map((n) => h('p', { class: 'info-line' }, icon('info'), h('span', { text: typeof n === 'string' ? n : n.message })));

  const wantQueueFirst = pend.action === 'queue';
  const primaryAction = wantQueueFirst && actions.includes('queue') ? 'queue' : actions.includes('play_now') ? 'play_now' : actions.includes('ask') ? 'ask' : actions.includes('queue') ? 'queue' : null;
  const label = { play_now: 'Play now', ask: 'Ask to play now', queue: 'Add to queue' };
  const ico = { play_now: 'play', ask: 'hand', queue: 'queue' };
  const order = [primaryAction, ...['play_now', 'ask', 'queue'].filter((a) => a !== primaryAction && actions.includes(a))]
    .filter(Boolean).filter((a, i, arr) => !(a === 'ask' && arr.includes('play_now')));
  const buttons = order.map((a, i) => btn(label[a], { kind: i === 0 ? 'primary' : 'secondary', ico: ico[a], onClick: (e) => submit(ctx, pv, c, a, player, e.currentTarget) }));
  const why = !actions.includes('play_now') && actions.includes('ask') ? h('p', { class: 'meta center', text: `${ctx.tvName()} asks someone at the TV before interrupting.` })
    : !actions.length ? h('p', { class: 'meta center', text: 'Your phone is not allowed to send to this TV right now.' }) : null;

  body.append(
    previewArt(m),
    h('div', { class: 'stack-sm' },
      h('h2', { class: 'h-l', text: m.title || displayUrl(pend.url || '') }),
      h('p', { class: 'body' }, m.source || '', m.subtitle ? h('span', { class: 'dot-sep', text: m.subtitle }) : null)),
    h('ul', { class: 'panel-list loose', 'aria-label': 'Cast details' }, h('li', null, tvRow), playerRow ? h('li', null, playerRow) : null, startSwitch ? h('li', null, startSwitch) : null),
    ...notes,
    h('div', { class: 'bottom-actions' }, ...buttons, why));
}

async function submit(ctx, pv, cand, action, player, button) {
  const tvId = ctx.tvId();
  if (!tvId) { ctx.toast('The TV is not connected yet.', { tone: 'warn' }); return; }
  const all = button.parentElement.querySelectorAll('button');
  all.forEach((b) => { b.disabled = true; });
  const labelEl = button.querySelector('span');
  const before = labelEl.textContent;
  labelEl.textContent = `Sending to ${ctx.tvName()}…`;
  const body = {
    tv_id: tvId,
    preview_id: pv.preview_id,
    candidate: pv.candidates.indexOf(cand),
    action,
    player: player ? player.id : null,
    start_time: cand.start_time != null && pv.startOn ? cand.start_time : null,
    remember_player: !!pv.remember,
    private: !!(ctx.state.snap && ctx.state.snap.you && ctx.state.snap.you.private_session),
  };
  const cmd = ctx.commands.create(body, {
    title: cand.media.title, subtitle: cand.media.subtitle, source: cand.media.source, artwork: cand.media.artwork,
    type: cand.media.type, duration: cand.media.duration, tvName: ctx.tvName(), player: player ? player.name : null, start_time: body.start_time,
  });
  try {
    const c = await ctx.commands.submit(ctx.api, cmd.command_id);
    if (c.state === 'uncertain' || c.state === 'not_received') { ctx.nav(`/offline?cmd=${encodeURIComponent(cmd.command_id)}`, { replace: true }); return; }
    ctx.setPending(null);
    afterSubmit(ctx, c);
  } catch (e) {
    all.forEach((b) => { b.disabled = false; });
    labelEl.textContent = before;
    if (e.code === 'stale' || e.code === 'expired' || e.code === 'not_found') { ctx.state.preview = null; ctx.toast('The preview expired. Checking the link again.', { tone: 'warn' }); ctx.router.rerender(); return; }
    ctx.toast(errorMessage(e), { tone: 'warn' });
  }
}

export function afterSubmit(ctx, c) {
  const tv = c.summary.tvName || ctx.tvName();
  const guest = ctx.isGuest();
  switch (c.status) {
    case 'queued': ctx.toast(`Added to the queue on ${tv}`); ctx.nav(guest ? `/g/request/${c.command_id}` : '/queue', { replace: true }); break;
    case 'opening': case 'playing': ctx.toast(`Opening on ${tv}`); ctx.nav(guest ? `/g/request/${c.command_id}` : '/', { replace: true }); break;
    default: ctx.nav(guest ? `/g/request/${c.command_id}` : `/sent/${c.command_id}`, { replace: true });
  }
}

// ---------------------------------------------------------------- P23
export function openWithScreen(ctx) {
  const pv = ctx.state.preview;
  if (!pv || !pv.candidates) { queueMicrotask(() => ctx.nav('/preview', { replace: true })); return h('div', { class: 'screen' }); }
  const c = pv.candidates[pv.chosen || 0];
  const m = c.media;
  const players = c.players || [];
  let selected = pv.player || (players.find((p) => p.default) || players[0] || {}).id;
  let remember = !!pv.remember;
  const group = h('div', { class: 'stack', role: 'radiogroup', 'aria-labelledby': 'avail-h' });
  const useBtn = btn('', { ico: 'check', onClick: () => { pv.player = selected; pv.remember = remember; ctx.back('/preview'); } });
  const typeName = { youtube_video: 'YouTube', youtube_playlist: 'YouTube', youtube_live: 'YouTube', movie: 'movies', series: 'series', episode: 'episodes', music_track: 'music', music_album: 'music', music_playlist: 'music', music_search: 'music', stream: 'streams', webpage: 'web pages', file: 'files' }[m.type] || 'this kind of link';
  function draw() {
    group.textContent = '';
    for (const p of players) {
      const on = p.id === selected;
      group.append(h('button', { class: 'choice', type: 'button', role: 'radio', 'aria-checked': String(on), onclick: () => { selected = p.id; draw(); } },
        h('span', { class: 'lead' }, icon(p.verified === false ? 'globe' : 'playCircle')),
        h('span', { class: 'main' }, h('strong', { text: p.name }),
          h('span', { text: p.default ? 'Current default' : p.verified === false ? (p.note || 'Opens the page; playback is not confirmed') : (p.note || 'Installed on this TV') })),
        h('span', { class: 'radio' }, on ? icon('check', { size: 16 }) : null)));
    }
    const sp = players.find((p) => p.id === selected);
    useBtn.querySelector('span').textContent = sp ? `Use ${sp.name}` : 'Use this app';
  }
  draw();
  const rememberRow = ctx.isDevice() ? h('div', { class: 'panel flush' }, toggle({
    id: 'always', lead: 'pin', label: 'Always use this app', desc: `For ${typeName} on ${ctx.tvName()}`, checked: remember,
    onChange: (v) => { remember = v; },
  })) : null;
  return h('div', { class: 'screen' },
    appbar({ title: 'Open with', back: () => ctx.back('/preview') }),
    mediaRow(m, { sub: [m.source || '', h('span', { class: 'dot-sep', text: ctx.tvName() })], trail: h('span', { class: 'icon-btn', 'aria-hidden': 'true' }, icon('link')) }),
    h('h2', { class: 'eyebrow loose', id: 'avail-h', text: 'Available on this TV' }),
    group,
    rememberRow,
    h('p', { class: 'info-line' }, icon('info'), h('span', { text: 'Only compatible apps installed on this TV are shown. Without the switch, your choice applies to this cast only.' })),
    h('div', { class: 'bottom-actions' }, useBtn));
}

// ---------------------------------------------------------------- result (P18 and own asks)
export function sentScreen(ctx) {
  const id = ctx.params.id;
  const c = ctx.commands.get(id);
  if (!c) { queueMicrotask(() => ctx.nav('/', { replace: true })); return h('div', { class: 'screen' }); }
  const wrap = h('div', { class: 'screen' });
  let last = null;
  ctx.watch(() => {
    const cur = ctx.commands.get(id);
    const key = `${cur.status}|${cur.state}`;
    if (key === last) return;
    last = key;
    wrap.textContent = '';
    wrap.append(...resultView(ctx, cur));
  });
  if (!c.status && c.state !== 'not_received') ctx.commands.reconcile(ctx.api, id);
  return wrap;
}

function resultView(ctx, c) {
  const s = c.summary || {};
  const film = mediaKind(s.type) === 'film';
  const tv = s.tvName || ctx.tvName();
  const title = c.status === 'ready' && film ? (s.type === 'episode' ? 'Episode details' : s.type === 'series' ? 'Series details' : 'Movie details') : 'Your cast';
  const out = [appbar({ title, close: () => ctx.nav('/', { replace: true }) })];
  if (film) {
    out.push(h('div', { class: 'poster' }, safeArt(s.artwork) ? h('img', { src: safeArt(s.artwork), alt: '' }) : icon('playCircle', { size: 40 })),
      h('div', { class: 'stack-sm center' }, h('h2', { class: 'h-l', text: s.title || '' }), h('p', { class: 'body', text: s.subtitle || '' })));
  } else {
    out.push(previewArt({ artwork: s.artwork, duration: s.duration }),
      h('div', { class: 'stack-sm' }, h('h2', { class: 'h-l', text: s.title || '' }), h('p', { class: 'body' }, s.source || '', h('span', { class: 'dot-sep', text: tv }))));
  }
  out.push(statusCard(c.status, { tvName: tv, player: (c.detail && c.detail.player) || s.player }));
  if (c.detail && c.detail.message) out.push(h('p', { class: 'info-line' }, icon('info'), h('span', { text: c.detail.message })));
  const acts = h('div', { class: 'bottom-actions' });
  if (c.status === 'awaiting_approval') {
    acts.append(
      btn('Add to queue instead', { ico: 'queue', onClick: (e) => changeToQueue(ctx, c, e.currentTarget) }),
      h('button', { class: 'text-btn center plain', type: 'button', onclick: (e) => cancelRequest(ctx, c, e.currentTarget) }, icon('close'), 'Cancel request'));
  } else if (c.status === 'ready') {
    acts.append(linkBtn('Open remote', '/remote', { ico: 'remote' }));
    if (film) acts.append(h('button', { class: 'text-btn center', type: 'button', onclick: () => { ctx.nav('/preview'); } }, icon('search'), 'Choose another match'));
  } else if (c.status === 'playing' || c.status === 'opening' || c.status === 'paused') {
    acts.append(linkBtn('Open remote', '/remote', { ico: 'remote' }), linkBtn('Done', '/', { kind: 'secondary' }));
  } else if (c.status === 'queued') {
    acts.append(linkBtn('See the queue', '/queue', { ico: 'queue' }), linkBtn('Done', '/', { kind: 'secondary' }));
  } else if (TERMINAL.has(c.status)) {
    acts.append(linkBtn('Send something else', '/cast', { ico: 'link' }), linkBtn('Done', '/', { kind: 'secondary' }));
  } else {
    acts.append(h('p', { class: 'body center', role: 'status', text: `Checking with ${tv}…` }));
  }
  out.push(acts);
  return out;
}

export async function changeToQueue(ctx, c, b) {
  b.disabled = true;
  try {
    const r = await ctx.api.post(`/api/v1/commands/${encodeURIComponent(c.command_id)}/queue`, {});
    ctx.commands.applyStatus({ ...r, command_id: c.command_id });
  } catch (e) {
    // Exactly one of approve, decline, cancel, expire and to-queue wins: show what did.
    await ctx.commands.reconcile(ctx.api, c.command_id);
    if (e.code !== 'conflict') ctx.toast(errorMessage(e), { tone: 'warn' });
  }
}

export async function cancelRequest(ctx, c, b) {
  b.disabled = true;
  try {
    const r = await ctx.api.post(`/api/v1/commands/${encodeURIComponent(c.command_id)}/cancel`, {});
    ctx.commands.applyStatus({ ...r, command_id: c.command_id, status: (r && r.status) || 'canceled' });
  } catch (e) {
    await ctx.commands.reconcile(ctx.api, c.command_id);
    if (e.code !== 'conflict') ctx.toast(errorMessage(e), { tone: 'warn' });
  }
}

// ---------------------------------------------------------------- P22
export function offlineScreen(ctx) {
  const cmdId = ctx.query.get('cmd');
  const tv = ctx.tvName();
  const pend = ctx.state.pending;
  const cmd = cmdId ? ctx.commands.get(cmdId) : null;
  const s = cmd ? cmd.summary : (ctx.state.preview && ctx.state.preview.candidates && ctx.state.preview.candidates[0] && ctx.state.preview.candidates[0].media) || null;
  const pendingTitle = (s && s.title) || (pend && (pend.title || (pend.url && displayUrl(pend.url)))) || null;
  const startT = cmd ? cmd.summary.start_time : (ctx.state.preview && ctx.state.preview.candidates && ctx.state.preview.candidates[0] && ctx.state.preview.candidates[0].start_time);
  const stateText = cmd ? (cmd.state === 'not_received' ? 'Not received' : 'Unconfirmed') : 'Not sent';
  const status = h('p', { class: 'sub center', role: 'status', 'aria-live': 'polite' });
  const tryBtn = btn('Try again', { ico: 'refresh', onClick: retry });

  async function retry() {
    tryBtn.disabled = true;
    status.textContent = `Connecting to ${tv}…`;
    let info = null;
    try { info = await ctx.api.get('/api/v1/info', { timeout: 8000 }); } catch { /* still offline */ }
    if (!info) { status.textContent = `${tv} is still not answering.`; tryBtn.disabled = false; return; }
    ctx.reconnect();
    if (!cmd) { status.textContent = ''; ctx.state.preview = null; ctx.nav(pend ? '/preview' : '/', { replace: true }); return; }
    const c = await ctx.commands.reconcile(ctx.api, cmd.command_id);
    if (c.state === 'sent') { ctx.nav(`/sent/${cmd.command_id}`, { replace: true }); return; }
    if (c.state === 'not_received') {
      const ok = await confirmDialog({ title: `Send to ${tv} again?`, body: `${c.summary.title || 'Your cast'} did not reach the TV. Nothing is playing because of it. Send it now?`, ok: 'Send again' });
      if (!ok) { status.textContent = 'Not sent. You can try later or choose another TV.'; tryBtn.disabled = false; return; }
      try {
        const r = await ctx.commands.resend(ctx.api, c.command_id, { confirmed: true, currentTvId: info.tv_id });
        ctx.setPending(null);
        afterSubmit(ctx, r);
      } catch (e) {
        status.textContent = e.code === 'target_changed' ? 'This address now belongs to a different TV. Nothing was sent. Preview again to choose.' : errorMessage(e);
        tryBtn.disabled = false;
      }
      return;
    }
    status.textContent = `Still cannot confirm with ${tv}.`;
    tryBtn.disabled = false;
  }

  return h('div', { class: 'screen' },
    appbar({ title: 'Connection lost', close: () => ctx.nav('/', { replace: true }) }),
    h('div', { class: 'halo warn', style: { marginTop: '44px' } }, icon('wifiOff', { size: 40 })),
    h('h2', { class: 'h-m center', text: `${tv} is offline` }),
    h('p', { class: 'body center', text: 'Check that your TV is on and connected to the same Wi-Fi network as this phone.' }),
    pendingTitle ? h('div', { class: 'panel', style: { padding: '12px 16px' } }, mediaRow({ title: pendingTitle, artwork: s && s.artwork }, {
      sub: [stateText, startT != null ? h('span', { class: 'dot-sep', text: `Start at ${clock(startT)}` }) : null],
      trail: h('span', { class: 'icon-btn', 'aria-hidden': 'true' }, icon('clock')),
    })) : null,
    pendingTitle ? h('p', { class: 'info-line' }, icon('info'), h('span', { text: cmd ? 'We’ll check whether the TV got it before sending anything again.' : 'Reconnect to review your cast. We’ll wait for you to press Play.' })) : null,
    status,
    h('div', { class: 'bottom-actions' }, tryBtn,
      h('button', { class: 'btn secondary', type: 'button', 'aria-haspopup': 'dialog', onclick: (e) => openRoomSheet(ctx, e.currentTarget) }, icon('tv'), h('span', { text: 'Choose another TV' }))));
}
