// History-API router. Real URLs, the browser's own back and forward, no hash routing (the
// fragment is reserved for hand-off payloads and is stripped on arrival).
import { h } from './ui/dom.js';

export function createRouter({ routes, ctx, main, onTabs }) {
  let current = null; // { route, params, cleanup: [] }
  let idx = (history.state && history.state.idx) || 0;
  let startOpts = {};

  function match(pathname) {
    const path = pathname.replace(/\/+$/, '') || '/';
    for (const r of routes) {
      const m = r.pattern.exec(path);
      if (m) return { route: r, params: m.groups || {} };
    }
    return { route: routes.find((r) => r.id === 'notfound'), params: {} };
  }

  function guard(route) {
    const s = ctx.state.session;
    const role = s ? s.role : null;
    if (route.auth === 'device' && role !== 'device') {
      if (role === 'guest') return '/g';
      return '/setup';
    }
    if (route.auth === 'signed' && role !== 'device' && role !== 'guest') return '/setup';
    if (route.id === 'home' && role === 'guest') return '/g';
    if (route.id === 'home' && role !== 'device') return '/setup';
    return null;
  }

  function render(replaceFocus = true) {
    const { route, params } = match(location.pathname);
    const redirect = guard(route);
    if (redirect && redirect !== location.pathname) { nav(redirect, { replace: true }); return; }
    if (current) for (const fn of current.cleanup) { try { fn(); } catch { /* */ } }
    const cleanup = [];
    const screenCtx = Object.create(ctx);
    screenCtx.params = params;
    screenCtx.query = new URLSearchParams(location.search);
    screenCtx.startOpts = startOpts; startOpts = {};
    screenCtx.onCleanup = (fn) => cleanup.push(fn);
    // watch(fn): run now and on every state change while this screen is shown.
    // A screen that was left before its data arrived does not subscribe any more.
    screenCtx.watch = (fn) => { if (current.cleanup !== cleanup) return; fn(ctx.state); cleanup.push(ctx.subscribe(fn)); };
    current = { route, params, cleanup };
    let node;
    try { node = route.screen(screenCtx); } catch (e) {
      console.error(e);
      node = h('div', { class: 'screen' }, h('h1', { class: 'h-l', tabindex: '-1', id: 'screen-title' }, 'Something went wrong'),
        h('p', { class: 'body', text: 'This screen could not be shown. Go back and try again.' }));
    }
    main.textContent = '';
    main.append(node);
    document.title = route.title ? `${typeof route.title === 'function' ? route.title(ctx) : route.title} · Couchloom Cast` : 'Couchloom Cast';
    onTabs(route.tab || null);
    window.scrollTo(0, 0);
    if (replaceFocus) {
      const t = main.querySelector('h1[tabindex="-1"], #screen-title') || main;
      requestAnimationFrame(() => t.focus({ preventScroll: true }));
    }
  }

  function nav(path, { replace = false } = {}) {
    if (path === location.pathname + location.search && !replace) { render(); return; }
    if (replace) history.replaceState({ idx }, '', path);
    else { idx += 1; history.pushState({ idx }, '', path); }
    render();
  }

  /** In-app back: use real history when there is an entry from this app, else go up. */
  function back(fallback = '/') {
    if (idx > 0 && history.state && history.state.idx === idx) history.back();
    else nav(fallback, { replace: true });
  }

  window.addEventListener('popstate', (e) => {
    idx = (e.state && e.state.idx) || 0;
    render();
  });

  document.addEventListener('click', (e) => {
    const a = e.target.closest && e.target.closest('a[data-nav]');
    if (!a || e.defaultPrevented || e.button !== 0 || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) return;
    const url = new URL(a.href, location.href);
    if (url.origin !== location.origin) return;
    e.preventDefault();
    nav(url.pathname + url.search);
  });

  return {
    nav, back,
    start(opts) {
      startOpts = opts || {};
      if (opts && opts.replacePath) history.replaceState({ idx }, '', opts.replacePath);
      else history.replaceState({ idx }, '', location.pathname + location.search);
      render(false);
    },
    rerender: () => render(false),
  };
}
