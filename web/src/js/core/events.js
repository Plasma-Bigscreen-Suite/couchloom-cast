// Live state from GET /api/v1/events (WebSocket on the same origin). The first message is a
// snapshot; events follow with strictly increasing revisions per session_id. A gap, a new
// session_id or a reconnect means: drop local assumptions and take a fresh snapshot.

export const CLOSE_UNAUTHORIZED = 4401;

export function applyEvent(snap, msg) {
  if (!snap) return snap;
  const raw = msg.data === undefined ? null : msg.data;
  const d = raw || {};
  const s = { ...snap, revision: msg.revision };
  switch (msg.event) {
    // Whole-field replacements; the data may be null (nothing playing, no photos, no mirror).
    case 'now_playing': s.now_playing = raw; break;
    case 'queue': s.queue = raw || { items: [], contributors: 0, paused_reason: null }; break;
    case 'request': {
      const list = (snap.requests || []).filter((r) => r.request_id !== d.request_id);
      s.requests = d.request && d.state === 'pending' ? [...list, d.request] : list;
      break;
    }
    case 'photos': s.photos = raw; break;
    case 'mirror': s.mirror = raw; break;
    case 'transfer': s.transfers = upsert(snap.transfers || [], d, 'transfer_id'); break;
    case 'receiver': s.receiver = { ...(snap.receiver || {}), ...d }; break;
    case 'text_input': s.text_input = raw; break;
    case 'settings': break;
    case 'permissions': s.you = { ...(snap.you || {}), permissions: d.permissions || d }; break;
    case 'tv': s.tv = { ...(snap.tv || {}), ...d }; break;
    default: break; // `command` and `revoked` are handled by the stream owner
  }
  return s;
}

function upsert(list, item, key) {
  if (!item || !item[key]) return list;
  if (item.removed) return list.filter((x) => x[key] !== item[key]);
  const i = list.findIndex((x) => x[key] === item[key]);
  if (i < 0) return [...list, item];
  const out = list.slice(); out[i] = { ...list[i], ...item }; return out;
}

/**
 * @param {object} o
 * @param {string} o.url              wss://origin/api/v1/events
 * @param {Function} o.WebSocketImpl
 * @param {(snap)=>void} o.onSnapshot
 * @param {(evt, snap)=>void} o.onEvent
 * @param {(status)=>void} o.onStatus  'connecting' | 'live' | 'offline' | 'unauthorized'
 */
export class EventStream {
  constructor({ url, WebSocketImpl, onSnapshot, onEvent, onStatus, setTimer = setTimeout, clearTimer = clearTimeout, random = Math.random }) {
    Object.assign(this, { url, WebSocketImpl, onSnapshot, onEvent, onStatus, setTimer, clearTimer, random });
    this.ws = null;
    this.snapshot = null;
    this.sessionId = null;
    this.revision = null;
    this.attempt = 0;
    this.timer = null;
    this.stopped = true;
    this.status = 'offline';
  }

  _set(status) { if (this.status !== status) { this.status = status; this.onStatus && this.onStatus(status); } }

  start() { this.stopped = false; this._open(); }
  stop() { this.stopped = true; this.clearTimer(this.timer); this.timer = null; if (this.ws) { try { this.ws.close(1000); } catch { /* */ } } this.ws = null; this._set('offline'); }

  /** Reconnect now (network came back, page became visible, person pressed Try again). */
  retryNow() {
    if (this.stopped) return;
    this.clearTimer(this.timer); this.timer = null;
    this.attempt = 0;
    if (this.ws) { const w = this.ws; this.ws = null; try { w.close(1000); } catch { /* */ } }
    this._open();
  }

  _open() {
    this._set('connecting');
    let ws;
    try { ws = new this.WebSocketImpl(this.url); } catch { this._scheduleReconnect(); return; }
    this.ws = ws;
    this.awaitingSnapshot = true;
    ws.onmessage = (m) => { if (this.ws === ws) this._message(m.data); };
    ws.onclose = (ev) => {
      if (this.ws !== ws) return;
      this.ws = null;
      if (ev && (ev.code === CLOSE_UNAUTHORIZED || ev.code === 1008)) { this.stopped = true; this._set('unauthorized'); return; }
      this._scheduleReconnect();
    };
    ws.onerror = () => { /* onclose follows */ };
  }

  _resync() {
    // A gap or a new session: close and reopen, which yields a fresh snapshot.
    if (this.ws) { const w = this.ws; this.ws = null; try { w.close(4000); } catch { /* */ } }
    this._open();
  }

  _message(data) {
    let msg;
    try { msg = typeof data === 'string' ? JSON.parse(data) : data; } catch { return; }
    if (!msg || typeof msg !== 'object') return;
    if (msg.type === 'snapshot') {
      this.snapshot = msg;
      this.sessionId = msg.session_id;
      this.revision = msg.revision;
      this.awaitingSnapshot = false;
      this.attempt = 0;
      this._set('live');
      this.onSnapshot && this.onSnapshot(msg);
      return;
    }
    if (msg.type !== 'event') { this.onEvent && this.onEvent(msg, this.snapshot); return; }
    if (this.awaitingSnapshot) return;
    if (msg.session_id && msg.session_id !== this.sessionId) { this._resync(); return; }
    if (typeof msg.revision !== 'number' || msg.revision <= this.revision) return; // duplicate or old
    if (msg.revision !== this.revision + 1) { this._resync(); return; }
    this.revision = msg.revision;
    if (msg.event === 'revoked') { this.stopped = true; this._set('unauthorized'); this.onEvent && this.onEvent(msg, this.snapshot); return; }
    this.snapshot = applyEvent(this.snapshot, msg);
    this.onEvent && this.onEvent(msg, this.snapshot);
  }

  _scheduleReconnect() {
    if (this.stopped) { this._set('offline'); return; }
    this._set('offline');
    const base = Math.min(30000, 1000 * 2 ** Math.min(this.attempt, 5));
    const delay = Math.round(base * (0.75 + this.random() * 0.5));
    this.attempt += 1;
    this.clearTimer(this.timer);
    this.timer = this.setTimer(() => { this.timer = null; if (!this.stopped) this._open(); }, delay);
  }
}
