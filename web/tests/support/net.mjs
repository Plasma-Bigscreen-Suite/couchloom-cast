// The browser's network for tests: fetch and WebSocket for the page origin, forwarded to an
// upstream on loopback (the mock or the real receiver) with the Host and Origin a browser on that
// origin would send, and a cookie jar that keeps what the upstream sets (HttpOnly included, as a
// browser does; the page script never reads it).
import http from 'node:http';
import WebSocket from 'ws';

export class CookieJar {
  constructor() { this.cookies = new Map(); }
  header() { return [...this.cookies].map(([k, v]) => `${k}=${v}`).join('; '); }
  take(setCookie) {
    for (const c of [].concat(setCookie || [])) {
      const [pair, ...attrs] = c.split(';').map((x) => x.trim());
      const eq = pair.indexOf('=');
      const name = pair.slice(0, eq);
      const value = pair.slice(eq + 1);
      const gone = attrs.some((a) => /^max-age=0$/i.test(a)) || value === '';
      if (gone) this.cookies.delete(name); else this.cookies.set(name, value);
      this.attrs = { ...(this.attrs || {}), [name]: attrs.map((a) => a.toLowerCase()) };
    }
  }
}

/** One HTTP exchange with the upstream. */
export function rawRequest(upstream, { method = 'GET', path, headers = {}, body = null, signal } = {}) {
  return new Promise((resolve, reject) => {
    const h = { ...headers };
    if (body != null) h['content-length'] = String(body.length);
    const req = http.request({ host: upstream.host, port: upstream.port, method, path, headers: h, agent: false }, (res) => {
      const chunks = [];
      res.on('data', (c) => chunks.push(c));
      res.on('end', () => resolve({ status: res.statusCode, statusText: res.statusMessage, headers: res.headers, body: Buffer.concat(chunks) }));
      res.on('error', reject);
    });
    req.on('error', reject);
    if (signal) {
      const onAbort = () => { req.destroy(); reject(signal.reason || new DOMException('Aborted', 'AbortError')); };
      if (signal.aborted) { onAbort(); return; }
      signal.addEventListener('abort', onAbort, { once: true });
      req.on('close', () => signal.removeEventListener('abort', onAbort));
    }
    if (body != null) req.write(body);
    req.end();
  });
}

/**
 * A fetch for the page at `origin`. Every request goes to `upstream` ({ host, port }).
 * `log` collects { method, path, status, csrf, origin } per request.
 */
export function pageFetch({ origin, upstream, jar, log = [], hostHeader = new URL(origin).host }) {
  const f = async (input, opts = {}) => {
    const url = new URL(String(input), origin);
    if (url.origin !== origin) throw new TypeError('cross-origin request in a test page');
    const method = (opts.method || 'GET').toUpperCase();
    const headers = { host: hostHeader };
    for (const [k, v] of Object.entries(opts.headers || {})) headers[k.toLowerCase()] = v;
    if (method !== 'GET' && method !== 'HEAD') headers.origin = origin;
    const cookie = jar.header();
    if (cookie) headers.cookie = cookie;
    let body = null;
    if (opts.body != null) body = typeof opts.body === 'string' ? Buffer.from(opts.body) : Buffer.from(await opts.body.arrayBuffer());
    const entry = { method, path: url.pathname + url.search, status: 0, csrf: !!headers['x-couchloom-csrf'], origin: headers.origin || null, bytes: body ? body.length : 0 };
    log.push(entry);
    if (f.fail && f.fail(entry)) { entry.status = -1; throw new TypeError('Failed to fetch'); }
    let res;
    try {
      res = await rawRequest(upstream, { method, path: entry.path, headers, body, signal: opts.signal });
    } catch (e) {
      entry.status = -1;
      if (opts.signal && opts.signal.aborted) throw opts.signal.reason;
      throw new TypeError(`Failed to fetch: ${e.message}`);
    }
    entry.status = res.status;
    jar.take(res.headers['set-cookie']);
    const text = res.body.toString('utf8');
    return {
      ok: res.status >= 200 && res.status < 300, status: res.status, statusText: res.statusText || '', type: 'basic', url: url.href,
      headers: new Headers(Object.entries(res.headers).filter(([k]) => k !== 'set-cookie').map(([k, v]) => [k, String(v)])),
      text: async () => text,
      json: async () => JSON.parse(text),
    };
  };
  /** Optional: return true for an entry to make that request fail like a dropped network. */
  f.fail = null;
  return f;
}

/** A WebSocket class for the page: the app's events socket, bridged to the upstream. */
export function pageWebSocket({ origin, upstream, jar, hostHeader = new URL(origin).host }) {
  const open = new Set();
  class PageWebSocket {
    constructor(url) {
      const u = new URL(url);
      const expected = origin.replace(/^http/, 'ws');
      if (u.origin !== expected) throw new Error(`unexpected socket origin ${u.origin}`);
      if (PageWebSocket.throwOnOpen) throw new Error('refused');
      this.url = url;
      this.onmessage = null; this.onclose = null; this.onerror = null; this.onopen = null;
      this.closed = false;
      if (PageWebSocket.refuse) {
        // The page is closing: answer like a receiver that signed this browser out.
        this.ws = { close() {}, terminate() {} };
        setTimeout(() => this._closed(4401), 0);
        return;
      }
      this.ws = new WebSocket(`ws://${upstream.host}:${upstream.port}${u.pathname}`, { headers: { Host: hostHeader, Origin: origin, Cookie: jar.header() } });
      this.ws.on('open', () => this.onopen && this.onopen({}));
      this.revision = null; // of the last message the page has handled
      this.ws.on('message', (d) => {
        const text = d.toString();
        if (!this.closed && this.onmessage) this.onmessage({ data: text });
        try { this.revision = JSON.parse(text).revision; } catch { /* not JSON */ }
      });
      this.ws.on('error', () => this.onerror && this.onerror({}));
      this.ws.on('close', (code) => this._closed(code));
      open.add(this);
    }
    _closed(code) {
      if (this.closed) return;
      this.closed = true;
      open.delete(this);
      if (this.onclose) this.onclose({ code });
    }
    close(code = 1000) {
      try { this.ws.close(code); } catch { this.ws.terminate(); }
    }
    /** Drop the connection as a lost network would (close code 1006). */
    drop() { this.ws.terminate(); }
    /** Close from the page side with a given code, as if the server sent it. */
    serverClose(code) { this.ws.terminate(); this._closed(code); }
  }
  PageWebSocket.open = open;
  PageWebSocket.refuse = false;
  PageWebSocket.throwOnOpen = false;
  return PageWebSocket;
}
