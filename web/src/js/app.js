// Couchloom Cast web app entry point.
// Order matters: the hand-off fragment is captured and removed from the address bar before the
// app issues any request. No imported module makes a request while it loads.
import { captureHandoff } from './core/fragment.js';
import { createApi } from './core/api.js';
import { CommandStore } from './core/commands.js';
import { EventStream } from './core/events.js';
import { detectPlatform } from './core/platform.js';
import { createRouter } from './router.js';
import { routes } from './routes.js';
import { h } from './ui/dom.js';
import { icon } from './ui/icons.js';

const handoff = captureHandoff(window.location, window.history);

const PENDING_KEY = 'couchloom.pending.v1';

const listeners = new Set();
const state = {
  info: null,
  infoError: null,
  session: undefined,      // undefined: unknown yet, null: not signed in, object: GET /session
  snap: null,
  conn: 'idle',            // idle | connecting | live | offline | unauthorized
  platform: detectPlatform(),
  pairOffer: null,         // from a /pair fragment, memory only
  invite: null,            // from a /g fragment, memory only
  pending: readPending(),  // a link waiting for pairing or a reconnect
  preview: null,           // last POST /resolve result plus local choices
  handoffChoices: null,
  guestExpires: null,
};

function readPending() {
  try { return JSON.parse(sessionStorage.getItem(PENDING_KEY) || 'null'); } catch { return null; }
}

const api = createApi({ fetch: window.fetch.bind(window) });
const commands = new CommandStore({ storage: window.sessionStorage });

let stream = null;
let reconcileOnLive = false;

function notify() { for (const l of [...listeners]) { try { l(state); } catch (e) { console.error(e); } } }

const ctx = {
  state, api, commands,
  set(patch) { Object.assign(state, patch); notify(); },
  subscribe(fn) { listeners.add(fn); return () => listeners.delete(fn); },
  setPending(p) {
    state.pending = p;
    try { if (p) sessionStorage.setItem(PENDING_KEY, JSON.stringify(p)); else sessionStorage.removeItem(PENDING_KEY); } catch { /* */ }
    notify();
  },
  role() { return state.session ? state.session.role : null; },
  isDevice() { return !!state.session && state.session.role === 'device'; },
  isGuest() { return !!state.session && state.session.role === 'guest'; },
  can(perm) {
    const p = (state.snap && state.snap.you && state.snap.you.permissions) || (state.session && state.session.permissions) || {};
    return !!p[perm];
  },
  tvName() { return (state.snap && state.snap.tv && state.snap.tv.name) || (state.info && state.info.name) || 'TV'; },
  tvId() { return (state.snap && state.snap.tv && state.snap.tv.id) || (state.info && state.info.tv_id) || null; },
  async refreshSession() {
    let s = null;
    try { s = await api.loadSession(true); } catch (e) { s = state.session || null; if (e.code !== 'network') throw e; }
    state.session = s;
    if (s && s.role === 'guest' && s.expires_at) state.guestExpires = s.expires_at;
    notify();
    if (s && s.role !== 'none') startEvents(); else stopEvents();
    return s;
  },
  startEvents: () => startEvents(),
  reconnect() { if (stream) stream.retryNow(); else startEvents(); },
  async signOut() {
    try { await api.del('/api/v1/session'); } catch { /* the cookie is gone either way on the receiver side */ }
    api.forget(); stopEvents();
    state.session = null; state.snap = null; notify();
  },
  toast, announce,
};

function startEvents() {
  if (stream) return;
  const proto = location.protocol === 'https:' ? 'wss:' : 'ws:';
  stream = new EventStream({
    url: `${proto}//${location.host}/api/v1/events`,
    WebSocketImpl: window.WebSocket,
    onSnapshot(snap) {
      state.snap = snap;
      if (snap.you && snap.you.expires_at) state.guestExpires = snap.you.expires_at;
      notify();
      if (reconcileOnLive) { reconcileOnLive = false; reconcileUnsettled(); }
    },
    onEvent(msg, snap) {
      if (msg.type === 'event' && msg.event === 'command') commands.applyStatus(msg.data);
      if (msg.type === 'event' && msg.event === 'revoked') { state.session = null; api.forget(); }
      if (snap) state.snap = snap;
      notify();
    },
    onStatus(s) {
      const was = state.conn;
      state.conn = s;
      if (s === 'offline' && was === 'live') { reconcileOnLive = true; announce(`Lost connection to ${ctx.tvName()}. Reconnecting.`); }
      // A reconnect passes through 'connecting', so remember the loss rather than the last state.
      if (s === 'live' && reconcileOnLive) announce(`Connected to ${ctx.tvName()}.`);
      if (s === 'unauthorized') { stream = null; state.session = null; api.forget(); }
      notify();
    },
  });
  stream.start();
}

function stopEvents() { if (stream) { stream.stop(); stream = null; } state.conn = 'idle'; }

async function reconcileUnsettled() {
  for (const c of commands.unsettled()) {
    if (c.state === 'sending' || c.state === 'uncertain') await commands.reconcile(api, c.command_id);
  }
  notify();
}

window.addEventListener('online', () => ctx.reconnect());
document.addEventListener('visibilitychange', () => {
  if (document.visibilityState === 'visible' && state.session && state.conn !== 'live') ctx.reconnect();
});
commands.subscribe(() => notify());

// ---------- toasts and announcements ----------
function toast(message, { tone = 'ok', ms = 3600 } = {}) {
  const region = document.getElementById('toast-region');
  const t = h('div', { class: `toast${tone === 'warn' ? ' warn' : ''}`, role: tone === 'warn' ? 'alert' : 'status' }, message);
  region.append(t);
  setTimeout(() => t.remove(), ms);
}
function announce(message) {
  const a = document.getElementById('announcer');
  a.textContent = '';
  setTimeout(() => { a.textContent = message; }, 30);
}

// ---------- tab bar ----------
const TABS = [
  { id: 'home', href: '/', label: 'Home', ico: 'home' },
  { id: 'remote', href: '/remote', label: 'Remote', ico: 'remote' },
  { id: 'queue', href: '/queue', label: 'Queue', ico: 'queue' },
  { id: 'more', href: '/more', label: 'More', ico: 'more' },
];
function renderTabs(active) {
  const bar = document.getElementById('tabbar');
  bar.textContent = '';
  for (const t of TABS) {
    bar.append(h('a', { href: t.href, 'data-nav': '', 'aria-current': t.id === active ? 'page' : null },
      h('span', { class: 'ico' }, icon(t.ico)), h('span', { text: t.label })));
  }
}

// ---------- boot ----------
async function boot() {
  const secure = location.protocol === 'https:' || location.hostname === 'localhost' || location.hostname === '127.0.0.1';
  if ('serviceWorker' in navigator && secure) navigator.serviceWorker.register('/sw.js', { scope: '/' }).catch(() => {});
  const router = createRouter({
    routes, ctx,
    main: document.getElementById('main'),
    onTabs(active) {
      const bar = document.getElementById('tabbar');
      if (active) { renderTabs(active); bar.hidden = false; document.body.classList.add('has-tabs'); }
      else { bar.hidden = true; document.body.classList.remove('has-tabs'); }
    },
  });
  ctx.nav = router.nav;
  ctx.back = router.back;
  ctx.router = router;

  const [info, session] = await Promise.all([
    api.get('/api/v1/info').catch((e) => { state.infoError = e; return null; }),
    api.loadSession().catch((e) => (e.code === 'network' ? undefined : null)),
  ]);
  state.info = info;
  state.session = session === undefined ? null : session;
  if (state.session && state.session.role === 'guest' && state.session.expires_at) state.guestExpires = state.session.expires_at;
  if (state.session) startEvents();

  // Route the hand-off.
  if (handoff.kind === 'pair') {
    if (handoff.offer) state.pairOffer = handoff.offer;
    const p = state.platform;
    const target = handoff.error ? '/pair' : (p.ios ? '/setup/iphone' : p.android ? '/setup' : '/pair');
    router.start({ replacePath: state.session && state.session.role === 'device' && !handoff.offer ? '/' : target, handoffError: handoff.error });
    return;
  }
  if (handoff.kind === 'guest') {
    state.invite = handoff.invite;
    router.start({ replacePath: '/g', handoffError: handoff.error });
    return;
  }
  if (handoff.kind === 'cast') {
    if (handoff.url) ctx.setPending({ url: handoff.url, action: handoff.action || null, at: Date.now() });
    state.handoffChoices = handoff.choices || null;
    const signedIn = state.session && (state.session.role === 'device' || state.session.role === 'guest');
    if (!signedIn) { router.start({ replacePath: '/setup', handoffError: handoff.error }); return; }
    if (state.session.role === 'guest') { router.start({ replacePath: '/g', handoffError: handoff.error }); return; }
    router.start({ replacePath: handoff.url ? '/preview' : '/cast', handoffError: handoff.error });
    return;
  }
  router.start({});
}

boot();
