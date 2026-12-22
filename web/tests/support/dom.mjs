// A happy-dom window installed as the page globals the web app reads (window, document, location,
// history, navigator, storage). One window at a time.
import { Window } from 'happy-dom';

export const UA = {
  iphone: 'Mozilla/5.0 (iPhone; CPU iPhone OS 18_2 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/18.2 Mobile/15E148 Safari/604.1',
  android: 'Mozilla/5.0 (Linux; Android 15; Pixel 8) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Mobile Safari/537.36',
  desktop: 'Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36',
};

const NAMES = ['window', 'document', 'location', 'history', 'navigator', 'localStorage', 'sessionStorage',
  'requestAnimationFrame', 'cancelAnimationFrame', 'CSS', 'Node', 'matchMedia'];

let installed = false;

/**
 * @param {object} o
 * @param {string} o.url            the page address
 * @param {string} [o.ua]           a key of UA or a user agent string
 * @param {boolean} [o.standalone]  emulate the installed Home Screen app
 * @param {object} [o.local]        localStorage entries
 * @param {object} [o.session]      sessionStorage entries
 * @param {object} [o.clipboard]    navigator.clipboard replacement
 */
export function installDom({ url = 'https://cast.home.example/', ua = 'iphone', standalone = false, local = {}, session = {}, clipboard, html } = {}) {
  if (installed) uninstallDom();
  const window = new Window({
    url,
    width: 390,
    height: 844,
    settings: {
      navigator: { userAgent: UA[ua] || ua, maxTouchPoints: ua === 'desktop' ? 0 : 5 },
      navigation: { disableMainFrameNavigation: true, disableChildFrameNavigation: true, disableChildPageNavigation: true },
      disableJavaScriptFileLoading: true,
      disableCSSFileLoading: true,
      handleDisabledFileLoadingAsSuccess: true,
    },
  });
  const { document } = window;
  document.write(html || '<!DOCTYPE html><html lang="en"><head><title>Couchloom Cast</title></head><body>'
    + '<div id="app"><main id="main" tabindex="-1"></main><nav id="tabbar" class="tabbar" aria-label="Main" hidden></nav></div>'
    + '<div id="announcer" role="status"></div><div id="toast-region"></div></body></html>');
  for (const [k, v] of Object.entries(local)) window.localStorage.setItem(k, v);
  for (const [k, v] of Object.entries(session)) window.sessionStorage.setItem(k, v);
  window.matchMedia = (q) => ({ matches: standalone && q === '(display-mode: standalone)', media: q, addEventListener() {}, removeEventListener() {} });
  if (clipboard !== undefined) Object.defineProperty(window.navigator, 'clipboard', { value: clipboard, configurable: true });
  // Reloading would fetch the page again; record it instead.
  window.reloads = 0;
  Object.defineProperty(window.location, 'reload', { value: () => { window.reloads += 1; }, configurable: true });

  installed = true;
  for (const n of NAMES) {
    const value = n === 'window' ? window : typeof window[n] === 'function' && n !== 'Node' ? window[n].bind(window) : window[n];
    Object.defineProperty(globalThis, n, { value, configurable: true, writable: true });
  }
  return window;
}

/**
 * Stop the page's own timers. The globals keep pointing at this (now unused) page until the next
 * installDom, so a late callback of a page that was left (a slow answer arriving) writes into a
 * detached document, as it would in a browser, instead of failing a later test.
 */
export function uninstallDom() {
  if (!installed) return;
  const w = globalThis.window;
  installed = false;
  return w && w.happyDOM ? w.happyDOM.abort() : undefined;
}

/** Wait until fn() returns a truthy value (checked on every macrotask turn). */
export async function waitFor(fn, { timeout = 8000, message = 'condition' } = {}) {
  const end = Date.now() + timeout;
  for (;;) {
    let v;
    try { v = fn(); } catch { v = null; }
    if (v) return v;
    if (Date.now() > end) throw new Error(`Timed out waiting for ${message}`);
    await new Promise((r) => setTimeout(r, 10));
  }
}

/** Let pending promise callbacks and zero-delay timers run. */
export const tick = (n = 2) => new Promise((r) => { let i = 0; const step = () => (++i >= n ? r() : setTimeout(step, 0)); setTimeout(step, 0); });
