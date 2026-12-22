// Boots the real web app (web/src/js/app.js with its router and screens) in a happy-dom page whose
// fetch and WebSocket reach an upstream on loopback. Each boot evaluates app.js afresh.
import { installDom, uninstallDom, waitFor, tick } from './dom.mjs';
import { CookieJar, pageFetch, pageWebSocket } from './net.mjs';

const APP = new URL('../../src/js/app.js', import.meta.url).href;
let boots = 0;

/**
 * @param {object} o
 * @param {string} o.origin       the page origin (the browser's view)
 * @param {{host:string,port:number}} o.upstream
 * @param {string} [o.path]       path, query and fragment to open
 * @param {CookieJar} [o.jar]     share to keep a sign-in across page loads
 */
export async function openApp({ origin, upstream, path = '/', jar = new CookieJar(), hostHeader, serviceWorker, beforeBoot, ...dom } = {}) {
  const window = installDom({ url: origin + path, ...dom });
  const log = [];
  const fetch = pageFetch({ origin, upstream, jar, log, hostHeader });
  const WS = pageWebSocket({ origin, upstream, jar, hostHeader });
  window.fetch = fetch;
  window.WebSocket = WS;
  if (serviceWorker) Object.defineProperty(window.navigator, 'serviceWorker', { value: serviceWorker, configurable: true });
  if (beforeBoot) beforeBoot(window);
  const errors = [];
  const origError = console.error;
  console.error = (...a) => { errors.push(a.map(String).join(' ')); };
  await import(`${APP}?boot=${++boots}`);
  const { document } = window;

  const page = {
    window, document, jar, log, fetch, WS, errors,
    $: (sel, root = document) => root.querySelector(sel),
    $$: (sel, root = document) => [...root.querySelectorAll(sel)],
    get path() { return window.location.pathname + window.location.search; },
    main: () => document.getElementById('main'),
    text: (root = document.getElementById('main')) => (root ? root.textContent.replace(/\s+/g, ' ').trim() : ''),
    toasts: () => [...document.querySelectorAll('#toast-region .toast')].map((t) => t.textContent),
    announced: () => document.getElementById('announcer').textContent,
    dialog: () => document.querySelector('dialog.sheet'),
    /** Wait for text to appear on the page (main, dialogs and toasts). */
    async see(text, opts = {}) {
      return waitFor(() => (document.body.textContent.replace(/\s+/g, ' ').includes(text) ? true : null), { message: `"${text}" on ${page.path}`, ...opts });
    },
    async at(path, opts = {}) {
      return waitFor(() => (typeof path === 'string' ? window.location.pathname === path : path.test(window.location.pathname)) || null, { message: `path ${path} (now ${window.location.pathname})`, ...opts });
    },
    wait: (fn, opts) => waitFor(fn, opts),
    /** Wait until the page has handled the events stream up to `revision`. */
    synced: (revision) => waitFor(() => [...WS.open].some((s) => s.revision >= revision), { message: `stream at revision ${revision}` }),
    /** The button or link whose accessible name or text matches. */
    control(name, root = document) {
      const match = (el) => {
        const label = el.getAttribute('aria-label') || el.textContent.replace(/\s+/g, ' ').trim();
        return typeof name === 'string' ? label === name : name.test(label);
      };
      return [...root.querySelectorAll('button, a, input, select')].find(match) || null;
    },
    /** Wait for a control by name, optionally inside `root` (a dialog, a section). */
    async find(name, root) { return waitFor(() => page.control(name, root || document), { message: `control ${name} on ${page.path}` }); },
    async click(name, root) {
      const el = typeof name === 'string' || name instanceof RegExp ? await page.find(name, root) : name;
      el.click();
      await tick();
      return el;
    },
    async fill(el, value) {
      const input = typeof el === 'string' ? await waitFor(() => document.querySelector(el), { message: `field ${el} on ${page.path}` }) : el;
      input.value = value;
      input.dispatchEvent(new window.Event('input', { bubbles: true }));
      await tick();
      return input;
    },
    /** In-app navigation as a person following a link. */
    async go(path) {
      const a = document.createElement('a');
      a.href = path; a.setAttribute('data-nav', '');
      document.body.append(a); a.click(); a.remove();
      await tick();
    },
    async back() {
      window.history.back();
      await waitFor(() => true);
      await tick(3);
    },
    async close() {
      // Leave the current screen so its timers and polls are cleaned up, then end the stream.
      for (const d of document.querySelectorAll('dialog')) d.remove();
      try {
        window.history.pushState({ idx: 999 }, '', '/help');
        window.dispatchEvent(new window.PopStateEvent('popstate', { state: { idx: 999 } }));
      } catch { /* the page may already be gone */ }
      WS.refuse = true;
      WS.throwOnOpen = false;
      for (const s of [...WS.open]) s.serverClose(4401);
      await tick();
      console.error = origError;
      await uninstallDom();
    },
  };
  return page;
}

export { waitFor, tick };
