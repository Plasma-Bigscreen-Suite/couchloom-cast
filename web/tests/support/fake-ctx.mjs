// An in-memory screen context for unit tests of UI modules and screens: the same surface the
// router hands a screen (state, watch, onCleanup, api, commands, nav ...), with no I/O.
import { CommandStore } from '../../src/js/core/commands.js';

export function fakeCtx(state = {}, { api = {} } = {}) {
  const listeners = new Set();
  const cleanups = [];
  const st = { info: null, session: null, snap: null, conn: 'live', platform: { ios: false, android: false, standalone: false, pairPlatform: 'web' }, pending: null, preview: null, ...state };
  const calls = [];
  const respond = async (method, path, body, opts) => {
    calls.push({ method, path, body, opts });
    const r = api[`${method} ${path}`] ?? api[method] ?? { ok: true };
    if (r instanceof Error) throw r;
    return typeof r === 'function' ? r(body, opts) : r;
  };
  const ctx = {
    state: st,
    calls,
    toasts: [],
    announcements: [],
    navs: [],
    backs: [],
    reconnects: 0,
    params: {},
    query: new URLSearchParams(),
    startOpts: {},
    commands: new CommandStore({ now: () => Date.parse('2026-12-21T20:42:00Z') }),
    api: {
      get: (p, o) => respond('GET', p, undefined, o),
      post: (p, b, o) => respond('POST', p, b, o),
      put: (p, b, o) => respond('PUT', p, b, o),
      del: (p, o) => respond('DELETE', p, undefined, o),
      request: (m, p, o) => respond(m, p, o && o.rawBody, o),
    },
    tvName: () => (st.snap && st.snap.tv && st.snap.tv.name) || (st.info && st.info.name) || 'TV',
    tvId: () => (st.snap && st.snap.tv && st.snap.tv.id) || (st.info && st.info.tv_id) || null,
    can: (perm) => !!(((st.snap && st.snap.you && st.snap.you.permissions) || (st.session && st.session.permissions) || {})[perm]),
    isDevice: () => !!st.session && st.session.role === 'device',
    isGuest: () => !!st.session && st.session.role === 'guest',
    watch(fn) { fn(st); listeners.add(fn); cleanups.push(() => listeners.delete(fn)); },
    subscribe(fn) { listeners.add(fn); return () => listeners.delete(fn); },
    onCleanup(fn) { cleanups.push(fn); },
    set(patch) { Object.assign(st, patch); for (const l of [...listeners]) l(st); },
    setPending(p) { st.pending = p; },
    toast(message, o = {}) { ctx.toasts.push({ message, tone: o.tone || 'ok' }); },
    announce(m) { ctx.announcements.push(m); },
    nav(path, o = {}) { ctx.navs.push({ path, replace: !!o.replace }); },
    back(fallback) { ctx.backs.push(fallback); },
    reconnect() { ctx.reconnects += 1; },
    refreshSession: async () => st.session,
    signOut: async () => { st.session = null; },
    router: { rerenders: 0, rerender() { this.rerenders += 1; } },
    cleanup() { for (const fn of cleanups.splice(0)) fn(); },
  };
  return ctx;
}
