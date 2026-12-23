// P21 More, P11 cast history, P12 your TVs (with default players), P19 screen mirroring.
import { h, btn, link, linkBtn, appbar, iconBtn, toggle } from '../ui/dom.js';
import { icon } from '../ui/icons.js';
import { sheet, confirmDialog, knownTvs, forgetTv, connLabel, emptyState, mediaRow } from '../ui/components.js';
import { errorMessage } from '../core/api.js';
import { dayLabel, timeOfDay } from '../core/format.js';
import { replayHistory } from './cast.js';

const row = (href, ico, title, sub) => h('li', null, link(href, { class: 'panel-row' },
  h('span', { class: 'lead' }, icon(ico)),
  h('span', { class: 'main' }, h('strong', { text: title }), sub ? h('span', { text: sub }) : null),
  h('span', { class: 'trail' }, icon('chevronRight', { cls: 'flip-rtl' }))));

async function setPrivate(ctx, v, input) {
  try {
    await ctx.api.put('/api/v1/session/private', { private: v });
    if (ctx.state.snap && ctx.state.snap.you) ctx.state.snap.you.private_session = v;
    ctx.announce(v ? 'Private session on. New casts stay out of history.' : 'Private session off.');
  } catch (e) {
    input.checked = !v;
    ctx.toast(errorMessage(e), { tone: 'warn' });
  }
}

// ---------------------------------------------------------------- P21
export function moreScreen(ctx) {
  const others = knownTvs().filter((t) => t.origin !== location.origin).length;
  const priv = !!(ctx.state.snap && ctx.state.snap.you && ctx.state.snap.you.private_session);
  const p = ctx.state.platform;
  return h('div', { class: 'screen' },
    appbar({ title: 'More', big: true, actions: [link('/tvs', { class: 'icon-btn', 'aria-label': 'TV settings' }, icon('gear', { size: 26 }))] }),
    h('ul', { class: 'panel-list' },
      row('/tvs', 'tv', 'Your TVs', others ? `${ctx.tvName()} and ${others} more` : ctx.tvName()),
      ctx.can('history') ? row('/history', 'history', 'Cast history') : null,
      row('/mirror', 'mirror', 'Mirror screen')),
    h('section', { class: 'stack loose', 'aria-labelledby': 'priv-h' },
      h('h2', { class: 'eyebrow muted', id: 'priv-h', text: 'Privacy & controls' }),
      h('div', { class: 'panel-list' },
        toggle({ id: 'private', lead: 'eyeOff', label: 'Private session', desc: 'Keep new casts out of history', checked: priv, onChange: (v, el) => setPrivate(ctx, v, el) })),
      h('p', { class: 'info-line' }, icon('info'), h('span', { text: 'Lock-screen media controls and finding TVs on your network need the Android app. In a browser, open this page to control the TV.' }))),
    h('section', { class: 'stack loose', 'aria-labelledby': 'help-h' },
      h('h2', { class: 'eyebrow muted', id: 'help-h', text: 'Help' }),
      h('ul', { class: 'panel-list' },
        row('/setup/iphone', 'book', 'Phone setup & shortcuts', p.ios ? 'Share sheet Shortcut and Home Screen' : null),
        row('/help', 'help', 'How it works'))),
    h('div', { class: 'loose' }, btn('Sign out of this TV', { kind: 'secondary', ico: 'signOut', onClick: async () => {
      if (!(await confirmDialog({ title: `Sign out of ${ctx.tvName()}?`, body: 'This browser stops controlling the TV. You can pair again with a new code.', ok: 'Sign out', danger: true }))) return;
      await ctx.signOut();
      ctx.nav('/setup', { replace: true });
    } })));
}

// ---------------------------------------------------------------- P11
export function historyScreen(ctx) {
  const listEl = h('div', { class: 'stack' }, h('div', { class: 'skeleton', style: { height: '220px' }, 'aria-hidden': 'true' }));
  const clearBtn = h('button', { class: 'text-btn', type: 'button', disabled: true, onclick: clearAll }, 'Clear all');
  const priv = !!(ctx.state.snap && ctx.state.snap.you && ctx.state.snap.you.private_session);
  let items = [];

  async function load() {
    try {
      const r = await ctx.api.get('/api/v1/history');
      if (r && r.enabled === false) {
        listEl.textContent = '';
        listEl.append(emptyState({ ico: 'history', title: 'History is off', text: 'The TV owner can turn on cast history in TV preferences. It stays off unless they do.' }));
        return;
      }
      items = ((r && (r.items || r.history)) || []).filter((it) => !it.private);
      draw();
    } catch (e) {
      listEl.textContent = '';
      listEl.append(emptyState({ ico: 'history', title: e.code === 'forbidden' || e.code === 'unavailable' ? 'History is off' : 'History is not available', text: e.code === 'forbidden' || e.code === 'unavailable' ? 'The TV owner can turn on cast history in TV preferences. It stays off unless they do.' : errorMessage(e) }));
    }
  }
  function draw() {
    listEl.textContent = '';
    clearBtn.disabled = !items.length;
    if (!items.length) { listEl.append(emptyState({ ico: 'history', title: 'No casts yet', text: 'Casts you send appear here, unless you use a private session.' })); return; }
    const groups = new Map();
    for (const it of items) { const k = dayLabel(it.at); if (!groups.has(k)) groups.set(k, []); groups.get(k).push(it); }
    for (const [label, arr] of groups) {
      const hid = `day-${label.replace(/\W+/g, '-')}`;
      listEl.append(h('section', { class: 'stack loose', 'aria-labelledby': hid },
        h('h2', { class: 'eyebrow', id: hid, text: label }),
        h('ul', { class: 'list history-list' }, arr.map((it) => h('li', null, mediaRow({ title: it.title, artwork: it.artwork }, {
          sub: [it.player || '', h('span', { class: 'dot-sep', text: timeOfDay(it.at) })],
          onMain: (e) => options(it, e.currentTarget),
          mainLabel: `${it.title}, ${it.player || ''} ${timeOfDay(it.at)}. Options`,
          trail: iconBtn('replay', `Replay ${it.title}`, () => replayHistory(ctx, it)),
        }))))));
    }
  }
  function options(it, opener) {
    const s = sheet({ title: it.title, opener, body: [h('ul', { class: 'menu-list' },
      h('li', null, h('button', { type: 'button', onclick: () => { s.close(); replayHistory(ctx, it); } }, icon('replay'), 'Replay (opens a preview first)')),
      h('li', null, h('button', { type: 'button', class: 'danger', onclick: async () => {
        s.close();
        try { await ctx.api.del(`/api/v1/history/${encodeURIComponent(it.history_id)}`); items = items.filter((x) => x !== it); draw(); ctx.announce(`${it.title} removed from history`); } catch (e) { ctx.toast(errorMessage(e), { tone: 'warn' }); }
      } }, icon('trash'), 'Remove from history')))] });
  }
  async function clearAll() {
    if (!(await confirmDialog({ title: 'Clear all history?', body: `Every cast in history on ${ctx.tvName()} that you can see is removed. This cannot be undone.`, ok: 'Clear all', danger: true }))) return;
    try { await ctx.api.del('/api/v1/history'); items = []; draw(); ctx.toast('History cleared'); } catch (e) { ctx.toast(errorMessage(e), { tone: 'warn' }); }
  }
  load();
  return h('div', { class: 'screen' },
    appbar({ title: 'Cast history', back: () => ctx.back('/more'), actions: [clearBtn] }),
    h('div', { class: 'panel flush' }, toggle({ id: 'private-h', lead: 'eyeOff', label: 'Private session', desc: 'New casts won’t appear in history.', checked: priv, onChange: (v, el) => setPrivate(ctx, v, el) })),
    listEl,
    h('p', { class: 'info-line loose' }, icon('info'), h('span', { text: 'Tap a title for options. Replay opens a preview before sending it to the TV.' })));
}

// ---------------------------------------------------------------- P12
export function tvsScreen(ctx) {
  const others = knownTvs().filter((t) => t.origin !== location.origin);
  const tv = ctx.tvName();
  const status = h('span');
  const wakeSub = h('span');
  const wakeTrail = h('span', { class: 'trail' });
  ctx.watch((s) => {
    status.textContent = `${connLabel(s.conn)} · This address`;
    const cec = s.snap && s.snap.receiver && s.snap.receiver.cec;
    const allowed = ctx.can('wake');
    wakeSub.textContent = !s.snap ? 'Checking…' : !cec || !cec.connected ? 'HDMI-CEC is not connected on this TV' : allowed ? 'Allowed for this phone' : 'Ask the TV owner to allow it';
    wakeTrail.replaceChildren(allowed && cec && cec.connected ? icon('checkCircle', { label: 'Allowed' }) : icon('lock', { label: 'Not allowed' }));
  });
  const othersList = others.map((t) => h('li', null, h('a', { class: 'panel-row', href: `${t.origin}/` },
    h('span', { class: 'lead' }, icon('tv')),
    h('span', { class: 'main' }, h('strong', { text: t.name }), h('span', { text: 'Opens its own page' })),
    h('span', { class: 'trail' }, icon('chevronRight', { cls: 'flip-rtl' })))));
  const forget = others.length ? h('button', { type: 'button', class: 'text-btn center', onclick: async () => {
    const ok = await confirmDialog({ title: 'Forget other TVs?', body: 'This phone stops listing them here. Their pairings stay on each TV until you remove them there.', ok: 'Forget', danger: true });
    if (!ok) return;
    for (const t of others) forgetTv(t.origin);
    ctx.router.rerender();
  } }, h('span', { text: 'Forget other TVs on this phone' })) : null;
  return h('div', { class: 'screen' },
    appbar({ title: 'Your TVs', back: () => ctx.back('/more'), actions: [link('/connect', { class: 'icon-btn', 'aria-label': 'Pair another TV' }, icon('plus', { size: 26 }))] }),
    h('section', { class: 'stack', 'aria-labelledby': 'paired-h' },
      h('h2', { class: 'eyebrow', id: 'paired-h', text: 'Paired TVs' }),
      h('ul', { class: 'panel-list' },
        h('li', null, h('div', { class: 'panel-row selected static', 'aria-current': 'true' },
          h('span', { class: 'lead mint' }, icon('tv')), h('span', { class: 'main' }, h('strong', { text: tv }), status), h('span', { class: 'trail mint' }, icon('checkCircle', { label: 'Current TV' })))),
        othersList)),
    h('section', { class: 'stack loose', 'aria-labelledby': 'this-h' },
      h('h2', { class: 'eyebrow muted', id: 'this-h', text: tv }),
      h('ul', { class: 'panel-list' },
        row('/tvs/players', 'playCircle', 'Default players', 'Which app opens each kind of link'),
        h('li', null, h('div', { class: 'panel-row static' }, h('span', { class: 'lead' }, icon('power')),
          h('span', { class: 'main' }, h('strong', { text: 'Wake TV when casting' }), wakeSub), wakeTrail)),
        h('li', null, h('div', { class: 'panel-row static' }, h('span', { class: 'lead' }, icon('star')),
          h('span', { class: 'main' }, h('strong', { text: 'Preferred for shortcuts' }),
            h('span', { text: 'Set in the Cast to Couchloom Shortcut' })))))),
    forget,
    h('div', { class: 'bottom-actions' }, linkBtn('Pair another TV', '/connect', { kind: 'secondary', ico: 'plus' })));
}

/** GET /api/v1/players → installed players with `default` from `defaults[type]`. */
export function normalizePlayers(r, type) {
  const defaults = (r && r.defaults) || {};
  return ((r && r.players) || [])
    .filter((p) => p.installed !== false && (!p.media_types || p.media_types.includes(type)))
    .map((p) => ({ ...p, default: p.default ?? (defaults[type] === p.id || (p.default_for || []).includes(type)) }));
}

export function playersScreen(ctx) {
  const TYPES = [['youtube_video', 'YouTube videos'], ['movie', 'Movies and series'], ['music_track', 'Music'], ['stream', 'Streams and video links'], ['webpage', 'Web pages']];
  const list = h('ul', { class: 'panel-list' });
  for (const [type, label] of TYPES) {
    const sub = h('span', { text: 'Checking…' });
    const li = h('li', null, h('button', { class: 'panel-row', type: 'button', 'aria-haspopup': 'dialog' },
      h('span', { class: 'lead' }, icon('playCircle')), h('span', { class: 'main' }, h('strong', { text: label }), sub), h('span', { class: 'trail' }, icon('chevronRight', { cls: 'flip-rtl' }))));
    list.append(li);
    ctx.api.get(`/api/v1/players?type=${encodeURIComponent(type)}`).then((r) => {
      const players = normalizePlayers(r, type);
      const d = players.find((p) => p.default);
      sub.textContent = d ? d.name : players.length === 1 ? players[0].name : players.length ? 'Ask each time' : 'No compatible app on this TV';
      li.firstChild.addEventListener('click', (e) => choose(type, label, players, e.currentTarget, sub));
    }).catch((e) => { sub.textContent = errorMessage(e); });
  }
  function choose(type, label, players, opener, sub) {
    const s = sheet({ title: label, opener, body: [
      players.length ? h('ul', { class: 'menu-list' }, players.map((p) => h('li', null, h('button', { type: 'button', onclick: async () => {
        s.close();
        try { await ctx.api.put('/api/v1/players/default', { type, player: p.id }); sub.textContent = p.name; ctx.toast(`${p.name} opens ${label.toLowerCase()}`); } catch (e) { ctx.toast(errorMessage(e), { tone: 'warn' }); }
      } }, icon(p.default ? 'checkCircle' : 'playCircle'), `${p.name}${p.verified === false ? ' (opens the page only)' : ''}`)))) : h('p', { class: 'body', text: 'No installed app on this TV can open this. Ask the TV owner to install one.' }),
      h('p', { class: 'sub', text: 'Only installed, compatible apps are listed. Changing the default may need the TV owner’s permission.' }),
    ] });
  }
  return h('div', { class: 'screen' }, appbar({ title: 'Default players', back: () => ctx.back('/tvs') }), list);
}

// ---------------------------------------------------------------- P19
export function mirrorScreen(ctx) {
  const p = ctx.state.platform;
  const snapAir = ctx.state.snap && ctx.state.snap.receiver && ctx.state.snap.receiver.airplay;
  const air = snapAir || (ctx.state.info && ctx.state.info.airplay) || null;
  const tv = ctx.tvName();
  const airOk = air && air.enabled && air.reachable;
  const name = (air && air.name) || tv;
  const items = (list) => h('div', { class: 'panel-list' }, list.map(([ico, t, s]) => h('div', { class: 'panel-row static' }, h('span', { class: 'lead' }, icon(ico)), h('span', { class: 'main' }, h('strong', { text: t }), h('span', { text: s })))));

  const body = [];
  if (p.ios) {
    if (airOk) {
      body.push(h('h2', { class: 'eyebrow loose', text: 'On this iPhone' }),
        h('ol', { class: 'steps panel', style: { paddingInlineStart: '40px', fontSize: 'var(--fs-body)' } },
          h('li', null, 'Open ', h('strong', { text: 'Control Center' }), ' (swipe down from the top-right corner).'),
          h('li', null, 'Tap ', h('strong', { text: 'Screen Mirroring' }), ' and choose ', h('strong', { text: name }), '.'),
          air.access === 'anyone' ? null : h('li', null, air.access === 'password' ? 'Type the AirPlay password the TV owner chose.' : 'If the TV shows a code, type it on your iPhone.'),
          h('li', null, 'To stop, open Control Center again and tap ', h('strong', { text: 'Stop Mirroring' }), '.')),
        h('p', { class: 'sub', text: `For sound only, use the AirPlay button in the music app and choose ${name}.` }),
        h('p', { class: 'sub', text: 'AirPlay in the YouTube app sends its video. Netflix and other protected apps cannot send theirs.' }));
    } else {
      body.push(h('div', { class: 'panel warn-tint note' }, icon('info'), h('p', { text: air && air.available === false ? `AirPlay is not installed on ${tv}.` : air && air.enabled ? `AirPlay on ${tv} is turned on but not reachable right now. Check that the TV is on, then try again.` : `AirPlay is turned off on ${tv}. The TV owner can turn it on under Settings › Connections › AirPlay.` })));
    }
  } else if (p.android) {
    body.push(h('div', { class: 'panel note' }, icon('phone'), h('p', { text: 'Mirroring from Android needs the Couchloom Cast app: Android asks for your permission every time, and you can stop at any moment.' })),
      linkBtn('Get the Android app', '/setup', { kind: 'secondary', ico: 'download' }));
  } else {
    body.push(h('div', { class: 'panel note' }, icon('info'), h('p', { text: 'This browser cannot mirror its screen to the TV. Use the Android app, or AirPlay from an iPhone, iPad or Mac.' })));
  }
  return h('div', { class: 'screen' },
    appbar({ title: 'Mirror screen', close: () => ctx.back('/more') }),
    h('div', { class: 'halo', style: { marginTop: '24px' } }, icon('mirror', { size: 40 })),
    h('h2', { class: 'h-m center', text: `Mirror to ${tv}` }),
    h('p', { class: 'body center', text: 'Your phone screen will be visible to everyone watching the TV.' }),
    items([
      ['bellOff', 'Hide private notifications', p.ios ? 'Turn on a Focus or Do Not Disturb first.' : 'Turn on Do Not Disturb first.'],
      ['devices', 'Choose what to share', p.ios ? 'iPhone mirrors the whole screen.' : 'Your device asks for permission.'],
      ['stopCircle', 'Stop at any time', p.ios ? 'Use Control Center or the TV’s Stop mirroring.' : 'Use the phone or TV controls.'],
    ]),
    ...body,
    h('p', { class: 'sub center', text: 'Some apps block screen sharing or audio. Protected videos stay protected.' }),
    p.ios ? h('p', { class: 'meta center', text: 'Mirroring cannot start from Safari; iPhone starts it from Control Center. A link sent with the Shortcut opens in the right TV app instead and keeps full quality.' }) : null);
}
