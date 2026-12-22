// Outgoing casts. Each submission gets a client-made command_id that never changes across
// retries, so the receiver's deduplication returns the first outcome instead of acting twice.
// An uncertain submission (network drop, timeout, 5xx) is reconciled with
// GET /api/v1/commands/{id} before anything is sent again, and a resend after a reconnect needs
// the person's confirmation and a fresh check that the target TV is still the same one.

export const TERMINAL = new Set(['ended', 'declined', 'expired', 'canceled', 'failed']);
export const STATUSES = ['queued', 'awaiting_approval', 'opening', 'ready', 'playing', 'paused',
  'ended', 'declined', 'expired', 'canceled', 'failed'];
const STORE_KEY = 'couchloom.commands.v1';
const MAX_KEEP = 20;

export function newCommandId(cryptoImpl = globalThis.crypto) {
  if (cryptoImpl && typeof cryptoImpl.randomUUID === 'function') return cryptoImpl.randomUUID();
  const b = new Uint8Array(16);
  cryptoImpl.getRandomValues(b);
  b[6] = (b[6] & 0x0f) | 0x40; b[8] = (b[8] & 0x3f) | 0x80;
  const h = [...b].map((x) => x.toString(16).padStart(2, '0')).join('');
  return `${h.slice(0, 8)}-${h.slice(8, 12)}-${h.slice(12, 16)}-${h.slice(16, 20)}-${h.slice(20)}`;
}

/**
 * Local record of this tab's casts. Persisted in sessionStorage (per tab, cleared with it) so a
 * reload or reconnect can reconcile. Holds the typed request and a display summary, never a
 * credential or a raw shared link beyond what the person typed.
 */
export class CommandStore {
  constructor({ storage = null, now = () => Date.now(), cryptoImpl = globalThis.crypto } = {}) {
    this.storage = storage;
    this.now = now;
    this.crypto = cryptoImpl;
    this.items = new Map();
    this.listeners = new Set();
    this._load();
  }

  _load() {
    if (!this.storage) return;
    try {
      const arr = JSON.parse(this.storage.getItem(STORE_KEY) || '[]');
      for (const c of arr) if (c && c.command_id && c.body) this.items.set(c.command_id, c);
    } catch { /* ignore corrupt state */ }
  }

  _save() {
    if (!this.storage) return;
    const arr = [...this.items.values()].sort((a, b) => b.created - a.created).slice(0, MAX_KEEP);
    try { this.storage.setItem(STORE_KEY, JSON.stringify(arr)); } catch { /* storage full or denied */ }
  }

  _emit(c) { for (const l of this.listeners) l(c); }
  subscribe(fn) { this.listeners.add(fn); return () => this.listeners.delete(fn); }

  /** Create a command record. `body` is the POST /commands body without command_id. */
  create(body, summary = {}) {
    if (!body || !body.tv_id) throw new Error('A command needs a target TV');
    const command_id = newCommandId(this.crypto);
    const c = {
      command_id,
      body: { ...body, command_id },
      summary,
      created: this.now(),
      state: 'new',          // new | sending | sent | uncertain | not_received
      status: null,          // receiver status once known
      detail: null,
      item_id: null,
      request_id: null,
      attempts: 0,
    };
    this.items.set(command_id, c);
    this._save();
    this._emit(c);
    return c;
  }

  get(id) { return this.items.get(id) || null; }
  all() { return [...this.items.values()].sort((a, b) => b.created - a.created); }
  /** Commands whose outcome this tab does not know. */
  unsettled() { return this.all().filter((c) => c.state === 'sending' || c.state === 'uncertain' || c.state === 'not_received'); }

  update(id, patch) {
    const c = this.items.get(id);
    if (!c) return null;
    Object.assign(c, patch);
    this._save();
    this._emit(c);
    return c;
  }

  /** Apply a `command` event or a GET /commands/{id} result. */
  applyStatus(result) {
    if (!result || !result.command_id) return null;
    const c = this.items.get(result.command_id);
    if (!c) return null;
    return this.update(c.command_id, {
      state: 'sent',
      status: result.status || c.status,
      detail: result.detail !== undefined ? result.detail : c.detail,
      item_id: result.item_id !== undefined ? result.item_id : c.item_id,
      request_id: result.request_id !== undefined ? result.request_id : c.request_id,
    });
  }

  /**
   * Submit. The same command_id is reused on every attempt. Network-level failures leave the
   * command `uncertain`; it is then reconciled rather than blindly re-posted.
   */
  async submit(api, id) {
    const c = this.items.get(id);
    if (!c) throw new Error('Unknown command');
    this.update(id, { state: 'sending', attempts: c.attempts + 1 });
    try {
      const res = await api.post('/api/v1/commands', c.body);
      return this.applyStatus({ ...res, command_id: id });
    } catch (e) {
      if (e && e.uncertain) {
        this.update(id, { state: 'uncertain' });
        return this.reconcile(api, id);
      }
      this.update(id, { state: 'sent', status: 'failed', detail: { code: e.code, message: e.message } });
      throw e;
    }
  }

  /** Ask the receiver what happened. 404 means it never arrived. */
  async reconcile(api, id) {
    const c = this.items.get(id);
    if (!c) return null;
    try {
      const res = await api.get(`/api/v1/commands/${encodeURIComponent(id)}`);
      return this.applyStatus({ ...res, command_id: id });
    } catch (e) {
      if (e && e.code === 'not_found') return this.update(id, { state: 'not_received' });
      // Still unreachable: stay uncertain. Never resend from here.
      return this.update(id, { state: 'uncertain' });
    }
  }

  /**
   * Resend after a reconnect. Only when the receiver confirmed it never got the command, the
   * person confirmed, and the TV this tab is talking to is still the command's target.
   */
  async resend(api, id, { confirmed, currentTvId }) {
    const c = this.items.get(id);
    if (!c) throw new Error('Unknown command');
    if (!confirmed) throw new Error('Resending needs confirmation');
    if (c.state !== 'not_received') throw new Error('Only a command the TV never received can be resent');
    if (!currentTvId || currentTvId !== c.body.tv_id) {
      const err = new Error('The TV changed since this was prepared');
      err.code = 'target_changed';
      throw err;
    }
    return this.submit(api, id);
  }

  forget(id) { this.items.delete(id); this._save(); }
}

/** Plain-language status for the person who sent it. */
export function describeStatus(status, { tvName = 'the TV', player = null } = {}) {
  switch (status) {
    case 'queued': return { tone: 'ok', title: 'In the queue', text: `Added to the queue on ${tvName}.` };
    case 'awaiting_approval': return { tone: 'ok', title: 'Waiting for approval', text: 'Someone at the TV can play this now, queue it or decline.' };
    case 'opening': return { tone: 'ok', title: `Opening on ${tvName}`, text: player ? `Waiting for ${player} to start.` : 'Waiting for the player to start.' };
    case 'ready': return { tone: 'ok', title: player ? `Ready in ${player}` : 'Ready on the TV', text: `Finish on ${tvName} to start playback.` };
    case 'playing': return { tone: 'ok', title: `Playing on ${tvName}`, text: player ? `Playback confirmed in ${player}.` : 'Playback confirmed.' };
    case 'paused': return { tone: 'neutral', title: 'Paused', text: `Paused on ${tvName}.` };
    case 'ended': return { tone: 'neutral', title: 'Finished', text: 'This has finished playing.' };
    case 'declined': return { tone: 'warn', title: 'Declined', text: 'The TV declined this request. Current playback was left alone.' };
    case 'expired': return { tone: 'warn', title: 'Request expired', text: 'Nobody answered on the TV in time. Nothing changed.' };
    case 'canceled': return { tone: 'neutral', title: 'Canceled', text: 'You canceled this request.' };
    case 'failed': return { tone: 'warn', title: 'Could not play', text: 'The TV could not play this. Current playback was left alone.' };
    default: return { tone: 'neutral', title: 'Sending', text: `Sending to ${tvName}.` };
  }
}
