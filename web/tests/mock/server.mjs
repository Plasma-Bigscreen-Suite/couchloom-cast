// A small stand-in for couchloom-castd's browser upstream, for browser tests and screenshots.
// It serves web/src like the receiver does (single-page fallback, security headers) and answers
// /api/v1 from the shared fixtures in protocol/fixtures. Test-only: binds to 127.0.0.1, holds
// sample data only, and has a /__mock control endpoint that the real receiver does not have.
//
//   node tests/mock/server.mjs [--port 8790]
//
// Differences from the real receiver, on purpose: plain http on localhost, so the session cookie
// is named couchloom-mock and is not Secure (a __Host- cookie needs https). Everything else that
// the web app relies on is enforced: exact Origin, CSRF header, roles, revisions, deduplication.

import http from 'node:http';
import fs from 'node:fs';
import path from 'node:path';
import crypto from 'node:crypto';
import { fileURLToPath } from 'node:url';
import { WebSocketServer } from 'ws';

const here = path.dirname(fileURLToPath(import.meta.url));
const WEB = path.resolve(here, '../../src');
const ROOT = path.resolve(here, '../../..');
const FIXTURES = path.join(ROOT, 'protocol/fixtures');
const ARTWORK = path.join(ROOT, 'design/Artwork');
const CSRF_HEADER = 'x-couchloom-csrf';
const COOKIE = 'couchloom-mock';

const TYPES = { '.html': 'text/html; charset=utf-8', '.js': 'text/javascript; charset=utf-8', '.css': 'text/css; charset=utf-8', '.svg': 'image/svg+xml', '.png': 'image/png', '.jpg': 'image/jpeg', '.webmanifest': 'application/manifest+json', '.json': 'application/json' };
const SECURITY_HEADERS = {
  'Content-Security-Policy': "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' blob: data:; media-src 'self' blob:; connect-src 'self'; manifest-src 'self'; worker-src 'self'; object-src 'none'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'",
  'Referrer-Policy': 'no-referrer',
  'X-Content-Type-Options': 'nosniff',
  'Permissions-Policy': 'camera=(), microphone=(), geolocation=()',
  'Cross-Origin-Opener-Policy': 'same-origin',
};

function loadFixture(name) {
  const raw = fs.readFileSync(path.join(FIXTURES, `${name}.json`), 'utf8').replace(/"fixture:([\w.-]+)"/g, '"/api/v1/art/$1"');
  return JSON.parse(raw);
}

const DEVICE_YOU = { role: 'device', id: 'd-alex', name: 'Alex', permissions: { interrupt: 'play_now', wake: true, remote: true, private_albums: true, history: true }, private_session: false };
const OWNER_ONLY = ['pairing', 'guest', 'surface', 'match', 'recovery', 'devices', 'settings', 'history', '_comment'];

export function createMock({ port = 0, log = false } = {}) {
  const sessions = new Map();   // token -> session
  const commands = new Map();   // command_id -> { body, result }
  const pairings = new Map();
  const transfers = new Map();
  const previews = new Map();
  const sockets = new Set();
  const requestLog = [];
  let snap, history, scenario;

  function reset(opts = {}) {
    scenario = {
      fixture: 'household', interrupt: 'play_now', pairDecision: 'pending', pairDelay: 600,
      info: { artwork: true, shortcut: false, apk: true, airplay: true }, commandFailure: null, guestJoin: true,
      historyEnabled: true, textInput: false, ...opts,
    };
    snap = loadFixture(scenario.fixture);
    history = (snap.history || loadFixture('household').history || []).map((h) => ({ ...h }));
    for (const k of OWNER_ONLY) delete snap[k];
    snap.text_input = { focused: !!scenario.textInput, authorized: true, label: null };
    commands.clear(); pairings.clear(); transfers.clear(); previews.clear();
    requestLog.length = 0;
    for (const ws of sockets) ws.close(4000);
  }
  reset();

  const origin = () => `http://127.0.0.1:${server.address().port}`;

  function newSession(role, extra = {}) {
    const token = crypto.randomBytes(24).toString('base64url');
    const s = { token, role, csrf: crypto.randomBytes(16).toString('base64url'), private_session: false, ...extra };
    sessions.set(token, s);
    return s;
  }
  // Two hours from the scenario's clock (the screenshot clock gives 22:42 UTC), or a fixed value.
  const guestExpiry = () => scenario.guestExpires || new Date((scenario.clockNow ?? Date.now()) + 2 * 3600000).toISOString().replace(/\.\d+Z$/, 'Z');
  function cookieHeader(s) { return `${COOKIE}=${s.token}; Path=/; HttpOnly; SameSite=Strict`; }
  function sessionOf(req) {
    const m = /(?:^|;\s*)couchloom-mock=([^;]+)/.exec(req.headers.cookie || '');
    return m ? sessions.get(m[1]) || null : null;
  }
  function youFor(s) {
    if (!s) return null;
    if (s.role === 'guest') return { role: 'guest', id: s.guest_id, name: s.name, permissions: {}, private_session: false, expires_at: s.expires_at };
    return { ...DEVICE_YOU, name: s.name || DEVICE_YOU.name, permissions: { ...DEVICE_YOU.permissions, interrupt: scenario.interrupt, history: scenario.historyEnabled, ...(scenario.permissions || {}) }, private_session: s.private_session };
  }
  function viewFor(s) {
    const v = JSON.parse(JSON.stringify(snap));
    v.you = youFor(s);
    if (s.role === 'guest') {
      v.queue.items = v.queue.items.map((it) => ({ ...it, command_id: null, can: it.sender && it.sender.id === s.guest_id ? ['remove'] : [], sender: { id: it.sender.id === s.guest_id ? it.sender.id : null, name: it.sender.name.split(' ')[0], role: it.sender.role } }));
      if (v.now_playing) { v.now_playing.capabilities = []; v.now_playing.volume = { mode: 'none', level: null, muted: null, target: null }; }
      v.photos = null; v.transfers = []; delete v.text_input;
    }
    return v;
  }
  function bump(event, data) {
    snap.revision += 1;
    const msg = { type: 'event', revision: snap.revision, event, data };
    for (const ws of sockets) {
      let d = data;
      if (event === 'queue' && ws.session.role === 'guest') d = viewFor(ws.session).queue;
      if (event === 'command' && ws.session.role !== 'device' && commands.get(data.command_id)?.session !== ws.session.token) {
        // Other people's command events are not shown to guests; send a no-op to keep revisions contiguous.
        ws.send(JSON.stringify({ ...msg, event: 'noop', data: {} })); continue;
      }
      ws.send(JSON.stringify({ ...msg, data: d }));
    }
  }

  function send(res, status, body, headers = {}) {
    res.writeHead(status, { 'Content-Type': 'application/json', 'Cache-Control': 'no-store', ...SECURITY_HEADERS, ...headers });
    res.end(body === undefined ? '' : JSON.stringify(body));
  }
  // Like the receiver: extra fields (stale_revision's queue and revision) sit next to `error`.
  const err = (res, status, code, message, extra = {}) => send(res, status, { ok: false, error: { code, message }, ...extra });

  async function readBody(req, limit = 64 * 1024) {
    const chunks = []; let n = 0;
    for await (const c of req) { n += c.length; if (n > limit) throw Object.assign(new Error('too large'), { status: 413 }); chunks.push(c); }
    return Buffer.concat(chunks);
  }

  function serveStatic(req, res, pathname) {
    let file = path.join(WEB, decodeURIComponent(pathname));
    if (!file.startsWith(WEB)) return err(res, 400, 'invalid_request', 'bad path');
    if (pathname === '/' || !path.extname(pathname)) file = path.join(WEB, 'index.html'); // single-page fallback
    fs.readFile(file, (e, data) => {
      if (e) { res.writeHead(404, { 'Content-Type': 'text/plain' }); res.end('Not found'); return; }
      const headers = { 'Content-Type': TYPES[path.extname(file)] || 'application/octet-stream', 'Cache-Control': 'no-cache', ...SECURITY_HEADERS };
      if (pathname === '/sw.js') headers['Service-Worker-Allowed'] = '/';
      res.writeHead(200, headers); res.end(data);
    });
  }

  function resolveUrl(url, s) {
    let u; try { u = new URL(url); } catch { return { preview_id: null, candidates: [], ambiguous: false, problem: { code: 'invalid_url', message: 'That link does not work.', alternatives: [] } }; }
    const t = u.searchParams.get('t') || u.searchParams.get('start');
    const start = t ? parseTime(t) : null;
    const actions = s.role === 'guest' ? ['ask', 'queue'] : scenario.interrupt === 'ask' ? ['ask', 'queue'] : scenario.interrupt === 'queue_only' ? ['queue'] : ['play_now', 'queue'];
    const yt = [{ id: 'vacuumtube', name: 'VacuumTube', verified: true, default: true }, { id: 'browser', name: 'Web browser', verified: false, default: false, note: 'Open the YouTube page' }];
    const art = (n) => `/api/v1/art/${n}`;
    if (/signin|members/.test(url)) return { preview_id: null, candidates: [], ambiguous: false, problem: { code: 'sign_in_required', message: 'This page needs a sign-in', detail: 'The TV can’t open it without your account.', alternatives: ['mirror'] } };
    if (/crossing/i.test(url)) {
      const film = (y, g, f) => ({ media: { type: 'movie', ref: { imdb_id: `tt900000${y === 1961 ? 1 : 2}` }, title: 'The Crossing', subtitle: `${y} · ${g}`, source: 'Stremio TV', artwork: art(f), duration: y === 1961 ? 5640 : 6480, live: false }, start_time: null, start_time_source: null, players: [{ id: 'stremio', name: 'Stremio TV', verified: true, default: true }], actions, notes: [] });
      return { preview_id: 'pv-crossing', candidates: [film(2023, 'Drama', 'the-crossing-2023.jpg'), film(1961, 'Mystery', 'the-crossing-1961.jpg')], ambiguous: true, problem: null };
    }
    if (/music|violet/i.test(url)) return { preview_id: 'pv-violet', candidates: [{ media: { type: 'music_track', ref: { provider: 'fixture', item_id: 'violet-hour' }, title: 'Violet Hour', subtitle: 'June Vale · Afterglow', source: 'YouTube Music', artwork: art('violet-hour.jpg'), duration: 227, live: false }, start_time: null, start_time_source: null, players: [{ id: 'couchside', name: 'Couchside', verified: true, default: true }], actions, notes: ['Plays on Living Room speaker through Music Assistant.'] }], ambiguous: false, problem: null };
    if (/coast/i.test(url)) return { preview_id: 'pv-coast', candidates: [{ media: { type: 'youtube_video', ref: { video_id: 'COASTBYRAIL' }, title: 'Coast by Rail', subtitle: null, source: 'YouTube', artwork: art('italian-summer-01.jpg'), duration: 1112, live: false }, start_time: start, start_time_source: start != null ? 'link' : null, players: yt, actions, notes: [] }], ambiguous: false, problem: null };
    return { preview_id: 'pv-alpine', candidates: [{ media: { type: 'youtube_video', ref: { video_id: 'ALPINELIGHT' }, title: 'Alpine Light', subtitle: 'Nature documentary', source: 'YouTube', artwork: art('alpine-light.jpg'), duration: 2707, live: false }, start_time: start, start_time_source: start != null ? 'link' : null, players: yt, actions, notes: [] }], ambiguous: false, problem: null };
  }

  function statusFor(body, cand) {
    if (body.action === 'queue') return 'queued';
    if (body.action === 'ask') return 'awaiting_approval';
    if (cand && cand.media.type === 'movie') return 'ready';
    return 'opening';
  }

  async function api(req, res, url) {
    const p = url.pathname;
    const s = sessionOf(req);
    const method = req.method;
    const logEntry = { method, path: p + url.search, t: Date.now() };
    requestLog.push(logEntry);
    // Tests can make one route answer with an error (scenario.fail['POST /api/v1/remote']).
    const forced = scenario.fail && scenario.fail[`${method} ${p}`];
    if (forced) {
      if (forced.once) delete scenario.fail[`${method} ${p}`];
      if (forced.drop) { req.socket.destroy(); return; }
      if (forced.delay) await new Promise((r) => setTimeout(r, forced.delay));
      if (forced.status) return err(res, forced.status, forced.code, forced.message || forced.code, forced.extra || {});
    }
    // Exact origin match for every state-changing request, CSRF once signed in.
    if (method !== 'GET' && method !== 'HEAD') {
      if (req.headers.origin && req.headers.origin !== origin()) return err(res, 403, 'forbidden', 'origin mismatch');
      if (s && req.headers[CSRF_HEADER] !== s.csrf) return err(res, 403, 'forbidden', 'Missing or wrong CSRF token; reload the page');
    }
    let body = {};
    if (method === 'POST' || (method === 'PUT' && !p.startsWith('/api/v1/transfers/'))) {
      try { const b = await readBody(req); body = b.length ? JSON.parse(b.toString('utf8')) : {}; } catch (e) { return err(res, e.status || 400, e.status ? 'too_large' : 'invalid_request', 'bad body'); }
      logEntry.body = body;
    }
    const need = (role) => {
      if (!s) { err(res, 401, 'unauthorized', 'sign in'); return false; }
      if (role === 'device' && s.role !== 'device') { err(res, 403, 'forbidden', 'paired phones only'); return false; }
      return true;
    };
    let m;

    if (p === '/api/v1/info' && method === 'GET') {
      const i = scenario.info;
      return send(res, 200, {
        protocol: 1, tv_id: snap.tv.id, name: snap.tv.name, version: snap.tv.version, pairing: 'available', browser_origin: origin(),
        pin: 'p1nFixtureOnly0000000000000000000000000000w',
        artwork: i.artwork ? '/api/v1/art/alpine-light.jpg' : null,
        shortcut_url: i.shortcut ? 'https://www.icloud.com/shortcuts/00000000000000000000000000000000' : null,
        android_apk: i.apk ? { version: '0.1.0 (1)', size: 18874368, sha256: 'b1946ac92492d2347c6235b4d2611184a8f2f1a3c0c9d8a7f6e5d4c3b2a19087', signer_sha256: '3f2a9c0d1e8b7a6f5e4d3c2b1a09f8e7d6c5b4a3928170f6e5d4c3b2a1908f7e', url: '/downloads/couchloom-cast-0.1.0.apk', min_android: '10', package: 'org.couchloom.cast' } : null,
        airplay: i.airplay ? { enabled: true, reachable: true, name: snap.tv.name } : { enabled: false, reachable: false, name: null },
        ...(scenario.infoPatch || {}),
      });
    }
    if (p === '/api/v1/session') {
      if (method === 'GET') {
        if (!s) return err(res, 401, 'unauthorized', 'not signed in');
        const you = youFor(s);
        return send(res, 200, { role: s.role, name: you.name, permissions: you.permissions, private_session: s.private_session, csrf: s.csrf, ...(s.role === 'guest' ? { guest_id: s.guest_id, expires_at: s.expires_at } : { device_id: 'd-alex' }) });
      }
      if (method === 'DELETE') { if (s) sessions.delete(s.token); return send(res, 200, { ok: true }, { 'Set-Cookie': `${COOKIE}=; Path=/; Max-Age=0; HttpOnly; SameSite=Strict` }); }
    }
    if (p === '/api/v1/session/private' && method === 'PUT') { if (!need('device')) return; s.private_session = !!body.private; return send(res, 200, { private: s.private_session }); }

    if (p === '/api/v1/pair/start' && method === 'POST') {
      if (!body.device_name || !body.client_nonce || (!!body.code === !!body.offer)) return err(res, 400, 'invalid_request', 'bad pairing request');
      if (body.code && body.code.replace('-', '').length !== 8) return err(res, 400, 'invalid_request', 'That code is not right');
      const id = `pr-${crypto.randomBytes(6).toString('hex')}`;
      const expires = new Date((scenario.clockNow ?? Date.now()) + 272000).toISOString().replace(/\.\d+Z$/, 'Z');
      pairings.set(id, { state: 'pending', device_name: body.device_name, created: Date.now() });
      return send(res, 200, { pairing_id: id, confirm_code: '7KQ4-MXD2', expires_at: expires });
    }
    if ((m = /^\/api\/v1\/pair\/([\w-]+)(\/cancel)?$/.exec(p))) {
      const pr = pairings.get(m[1]);
      if (!pr) return err(res, 404, 'not_found', 'no such pairing');
      if (m[2] && method === 'POST') { pr.state = 'canceled'; return send(res, 200, { state: 'canceled' }); }
      // Long poll: answer when the scenario decides.
      const deadline = Date.now() + 25000;
      while (pr.state === 'pending' && Date.now() < deadline) {
        if (scenario.pairDecision !== 'pending' && Date.now() - pr.created >= scenario.pairDelay) pr.state = scenario.pairDecision === 'approve' ? 'approved' : scenario.pairDecision;
        else await new Promise((r) => setTimeout(r, 100));
        if (req.destroyed) return;
      }
      if (pr.state === 'approved' && !pr.issued) {
        pr.issued = true;
        const ns = newSession('device', { name: pr.device_name });
        return send(res, 200, { state: 'approved', device_id: 'd-new' }, { 'Set-Cookie': cookieHeader(ns) });
      }
      return send(res, 200, { state: pr.state });
    }
    if (p === '/api/v1/guest/join' && method === 'POST') {
      if (!scenario.guestJoin || !body.invite) return err(res, 410, 'expired', 'invite ended');
      const ns = newSession('guest', { guest_id: 'g-jules', name: String(body.name || '').slice(0, 64), expires_at: guestExpiry() });
      return send(res, 200, { guest_id: ns.guest_id, expires_at: ns.expires_at }, { 'Set-Cookie': cookieHeader(ns) });
    }
    if (p === '/api/v1/state' && method === 'GET') { if (!need()) return; return send(res, 200, viewFor(s)); }

    if (p === '/api/v1/resolve' && method === 'POST') {
      if (!need()) return;
      const inp = body.input || {};
      let r;
      if (scenario.resolve) r = scenario.resolve; // a test's own answer
      else if (inp.kind === 'url') r = resolveUrl(inp.url, s);
      else if (inp.kind === 'history') {
        const h = history.find((x) => x.history_id === inp.history_id);
        r = h ? resolveUrl(`https://youtu.be/${/violet/i.test(h.title) ? 'music' : 'x'}`, s) : { preview_id: null, candidates: [], ambiguous: false, problem: { code: 'expired', message: 'That item is gone' } };
      } else if (inp.kind === 'transfer') {
        const t = transfers.get(inp.transfer_id);
        if (!t || t.state !== 'ready') r = { preview_id: null, candidates: [], ambiguous: false, problem: { code: 'expired', message: 'The file is not on the TV any more.' } };
        else r = { preview_id: `pv-${inp.transfer_id}`, candidates: [{ media: { type: 'file', ref: { transfer_id: inp.transfer_id }, title: t.name, subtitle: null, source: 'Phone', artwork: null, duration: 24, live: false }, start_time: null, start_time_source: null, players: [{ id: 'direct', name: 'Video player', verified: true, default: true }], actions: ['play_now', 'queue'], notes: [] }], ambiguous: false, problem: null };
      } else if (inp.kind === 'immich') {
        const n = (inp.asset_ids || []).length;
        r = { preview_id: 'pv-photos', candidates: [{ media: { type: inp.album_id ? 'immich_album' : 'immich_assets', ref: { album_id: inp.album_id || null, asset_ids: inp.asset_ids, start_index: inp.start_index || 0 }, title: inp.album_id ? 'Italian summer' : `${n} photo${n === 1 ? '' : 's'}`, subtitle: null, source: 'Immich', artwork: '/api/v1/art/italian-summer-04.jpg', duration: null, live: false }, start_time: null, start_time_source: null, players: [{ id: 'immich_viewer', name: 'Immich', verified: true, default: true }], actions: ['play_now', 'queue'], notes: [] }], ambiguous: false, problem: null };
      } else return err(res, 400, 'invalid_request', 'unknown input');
      if (r.preview_id) previews.set(r.preview_id, r);
      return send(res, 200, r);
    }

    if (p === '/api/v1/commands' && method === 'POST') {
      if (!need()) return;
      const prior = commands.get(body.command_id);
      if (prior) {
        if (JSON.stringify(prior.body) !== JSON.stringify(body)) return err(res, 409, 'conflict', 'different body for this command_id');
        return send(res, 200, prior.result);
      }
      if (body.tv_id !== snap.tv.id) return err(res, 409, 'conflict', 'wrong TV');
      const pv = previews.get(body.preview_id);
      const cand = pv && pv.candidates[body.candidate || 0];
      if (!cand) return err(res, 404, 'not_found', 'preview expired');
      if (!cand.actions.includes(body.action)) return err(res, 403, 'forbidden', 'not allowed');
      const failure = scenario.commandFailure; scenario.commandFailure = null;
      const status = statusFor(body, cand);
      const result = { command_id: body.command_id, status, item_id: status === 'queued' ? `i-${body.command_id.slice(0, 8)}` : null, request_id: status === 'awaiting_approval' ? `r-${body.command_id.slice(0, 8)}` : null, revision: snap.revision + 1 };
      if (failure !== 'lost') {
        commands.set(body.command_id, { body, result, cand, session: s.token });
        if (status === 'queued') {
          snap.queue.items.push({ item_id: result.item_id, command_id: body.command_id, status: 'queued', added_at: new Date().toISOString(), can: ['move', 'remove'], media: cand.media, player: { id: cand.players[0].id, name: cand.players[0].name }, sender: { id: s.role === 'guest' ? s.guest_id : 'd-alex', name: s.name || 'Alex', role: s.role } });
          bump('queue', snap.queue);
        } else bump('command', { command_id: body.command_id, status });
        if (status === 'opening') setTimeout(() => { result.status = 'playing'; bump('command', { command_id: body.command_id, status: 'playing' }); }, 400);
      }
      if (failure) { req.socket.destroy(); return; } // the phone never hears back
      return send(res, 200, result);
    }
    if ((m = /^\/api\/v1\/commands\/([\w-]+)(\/cancel|\/queue)?$/.exec(p))) {
      if (!need()) return;
      const c = commands.get(m[1]);
      if (!c) return err(res, 404, 'not_found', 'unknown command');
      if (!m[2]) return send(res, 200, c.result);
      if (c.result.status !== 'awaiting_approval') return err(res, 409, 'conflict', `already ${c.result.status}`);
      c.result.status = m[2] === '/cancel' ? 'canceled' : 'queued';
      if (c.result.status === 'queued') { c.result.item_id = `i-${m[1].slice(0, 8)}`; }
      bump('command', { command_id: m[1], status: c.result.status, item_id: c.result.item_id });
      return send(res, 200, c.result);
    }

    if (p === '/api/v1/queue/move' && method === 'POST') {
      if (!need()) return;
      if (body.base_revision !== snap.revision) return err(res, 409, 'stale_revision', 'The queue changed; here is the latest', { queue: { ...viewFor(s).queue, revision: snap.revision }, revision: snap.revision });
      const items = snap.queue.items;
      const i = items.findIndex((x) => x.item_id === body.item_id);
      if (i < 0) return err(res, 404, 'not_found', 'no such item');
      const [it] = items.splice(i, 1);
      const j = body.before ? items.findIndex((x) => x.item_id === body.before) : items.length;
      items.splice(j < 0 ? items.length : j, 0, it);
      bump('queue', snap.queue);
      return send(res, 200, { queue: viewFor(s).queue, revision: snap.revision });
    }
    if ((m = /^\/api\/v1\/queue\/([\w-]+)$/.exec(p)) && method === 'DELETE') {
      if (!need()) return;
      snap.queue.items = snap.queue.items.filter((x) => x.item_id !== m[1]);
      bump('queue', snap.queue);
      return send(res, 200, { ok: true });
    }
    if (p === '/api/v1/queue/clear' && method === 'POST') { if (!need('device')) return; snap.queue.items = []; bump('queue', snap.queue); return send(res, 200, { ok: true }); }
    if (p === '/api/v1/queue/skip' && method === 'POST') { if (!need('device')) return; return send(res, 200, { ok: true }); }

    if (p === '/api/v1/control' && method === 'POST') {
      if (!need('device')) return;
      const np = snap.now_playing;
      if (!np || body.item_id !== np.item_id) return err(res, 409, 'conflict', 'not the current item');
      if (body.action === 'pause') np.status = 'paused';
      else if (body.action === 'play') np.status = 'playing';
      else if (body.action === 'volume_set') np.volume.level = Number(body.value);
      else if (body.action === 'mute' || body.action === 'unmute') np.volume.muted = body.action === 'mute';
      else if (body.action === 'seek') np.position = Number(body.value);
      else if (body.action === 'seek_by') np.position = Math.max(0, np.position + Number(body.value));
      bump('now_playing', np);
      return send(res, 200, { ok: true });
    }
    if (p === '/api/v1/remote' && method === 'POST') { if (!need('device')) return; return send(res, 200, { ok: true }); }
    if (p === '/api/v1/remote/text' && method === 'POST') { if (!need('device')) return; return snap.text_input && snap.text_input.focused ? send(res, 200, { ok: true }) : err(res, 409, 'conflict', 'no text field'); }
    if (p === '/api/v1/remote/power' && method === 'POST') { if (!need('device')) return; snap.receiver.cec.tv_power = body.on ? 'on' : 'standby'; bump('receiver', snap.receiver); return send(res, 200, { ok: true }); }
    if (p === '/api/v1/photos/control' && method === 'POST') {
      if (!need('device')) return;
      const ph = snap.photos; if (!ph) return err(res, 409, 'conflict', 'no photos');
      if (body.action === 'next') ph.index = Math.min(ph.items.length - 1, ph.index + 1);
      if (body.action === 'previous') ph.index = Math.max(0, ph.index - 1);
      if (body.action === 'goto') ph.index = body.index;
      if (body.action === 'play' || body.action === 'pause') ph.playing = body.action === 'play';
      if (body.action === 'options') ph.options = { ...ph.options, ...body.options };
      bump('photos', ph);
      return send(res, 200, { ok: true });
    }
    if (p === '/api/v1/immich/albums' && method === 'GET') { if (!need('device')) return; return send(res, 200, { albums: [{ id: 'al-italian-summer', title: 'Italian summer', count: 9 }] }); }
    if ((m = /^\/api\/v1\/immich\/albums\/([\w-]+)$/.exec(p)) && method === 'GET') {
      if (!need('device')) return;
      const ph = loadFixture('photos').photos;
      return send(res, 200, { album: ph.album, items: ph.items });
    }
    if (p === '/api/v1/transfers' && method === 'POST') {
      if (!need('device')) return;
      if (body.size > 200 * 1024 * 1024) return err(res, 413, 'too_large', 'not enough space on the TV');
      const id = `t-${crypto.randomBytes(5).toString('hex')}`;
      const t = { transfer_id: id, name: body.name, size: body.size, received: 0, state: 'receiving' };
      transfers.set(id, t);
      snap.transfers.push(t);
      return send(res, 200, { transfer_id: id, chunk: 256 * 1024 });
    }
    if ((m = /^\/api\/v1\/transfers\/([\w-]+)$/.exec(p))) {
      if (!need('device')) return;
      const t = transfers.get(m[1]);
      if (!t) return err(res, 404, 'not_found', 'no such transfer');
      if (method === 'DELETE') { transfers.delete(m[1]); snap.transfers = snap.transfers.filter((x) => x.transfer_id !== m[1]); bump('transfer', { ...t, state: 'canceled' }); return send(res, 200, { ok: true }); }
      if (method === 'PUT') {
        const off = Number(url.searchParams.get('offset'));
        if (off !== t.received) { await readBody(req, 16 * 1024 * 1024).catch(() => null); return err(res, 409, 'conflict', `expected offset ${t.received}`); }
        const b = await readBody(req, 16 * 1024 * 1024);
        if (scenario.slowUpload) await new Promise((r) => setTimeout(r, scenario.slowUpload));
        t.received += b.length;
        if (t.received >= t.size) { t.state = 'validating'; bump('transfer', { ...t }); setTimeout(() => { t.state = 'ready'; bump('transfer', { ...t }); }, 200); }
        return send(res, 200, { received: t.received });
      }
    }
    if (p === '/api/v1/history') {
      if (!need('device')) return;
      if (!scenario.historyEnabled) return err(res, 403, 'forbidden', 'history is off');
      if (method === 'GET') return send(res, 200, { enabled: true, items: history });
      if (method === 'DELETE') { history = []; return send(res, 200, { ok: true }); }
    }
    if ((m = /^\/api\/v1\/history\/([\w-]+)$/.exec(p)) && method === 'DELETE') { if (!need('device')) return; history = history.filter((x) => x.history_id !== m[1]); return send(res, 200, { ok: true }); }
    if (p === '/api/v1/players' && method === 'GET') {
      if (!need('device')) return;
      const type = url.searchParams.get('type');
      // Shape of protocol/fixtures/responses/players.json.
      const P = (id, name, media_types, verified = true) => ({ id, name, installed: true, reachable: true, media_types, verified, note: null, default_for: [] });
      const all = [P('vacuumtube', 'VacuumTube', ['youtube_video', 'youtube_playlist', 'youtube_live']), P('stremio', 'Stremio TV', ['movie', 'series', 'episode']), P('couchside', 'Couchside', ['music_track', 'music_album', 'music_playlist']), P('direct', 'Video player', ['file', 'stream', 'webpage']), P('immich_viewer', 'Immich', ['immich_assets', 'immich_album']), P('browser', 'Web browser', ['youtube_video', 'webpage'], false)];
      const defaults = { youtube_video: 'vacuumtube', movie: 'stremio', music_track: 'couchside', stream: 'direct', webpage: 'browser' };
      return send(res, 200, { players: type ? all.filter((x) => x.media_types.includes(type)) : all, defaults });
    }
    if (p === '/api/v1/players/default' && method === 'PUT') { if (!need('device')) return; return send(res, 200, { ok: true }); }
    if ((m = /^\/api\/v1\/art\/([\w.-]+\.(?:jpg|png))$/.exec(p)) && method === 'GET') {
      if (!s) return err(res, 401, 'unauthorized', 'sign in');
      const f = path.join(ARTWORK, m[1]);
      if (!fs.existsSync(f)) return err(res, 404, 'not_found', 'no art');
      res.writeHead(200, { 'Content-Type': m[1].endsWith('.png') ? 'image/png' : 'image/jpeg', 'Cache-Control': 'private, no-store' });
      fs.createReadStream(f).pipe(res);
      return;
    }
    return err(res, 404, 'not_found', `no route ${method} ${p}`);
  }

  // Info artwork is shown before pairing; allow it without a session in the mock as the receiver
  // would for the owner-chosen room picture.
  const publicArt = new Set(['/api/v1/art/alpine-light.jpg']);

  async function mock(req, res, url) {
    const b = await readBody(req).catch(() => Buffer.from('{}'));
    const body = b.length ? JSON.parse(b.toString('utf8')) : {};
    if (url.pathname === '/__mock/reset') { reset(body); return send(res, 200, { ok: true, scenario }); }
    if (url.pathname === '/__mock/scenario') { Object.assign(scenario, body); return send(res, 200, { ok: true, scenario }); }
    if (url.pathname === '/__mock/login') {
      const ns = newSession(body.role === 'guest' ? 'guest' : 'device', body.role === 'guest' ? { guest_id: 'g-jules', name: body.name || 'Jules', expires_at: guestExpiry() } : { name: body.name || 'Alex' });
      return send(res, 200, { ok: true }, { 'Set-Cookie': cookieHeader(ns) });
    }
    if (url.pathname === '/__mock/decide') {
      const c = commands.get(body.command_id) || [...commands.values()].find((x) => x.result.status === 'awaiting_approval');
      if (!c) return err(res, 404, 'not_found', 'nothing waiting');
      c.result.status = body.status; bump('command', { command_id: c.body.command_id, status: body.status });
      return send(res, 200, c.result);
    }
    if (url.pathname === '/__mock/log') return send(res, 200, { requests: requestLog });
    // Someone else changed the queue and this phone has not heard yet: revision moves, no event.
    if (url.pathname === '/__mock/queue-changed-elsewhere') { snap.revision += 1; snap.queue.items.reverse(); return send(res, 200, { ok: true, revision: snap.revision }); }
    if (url.pathname === '/__mock/disconnect') { for (const ws of sockets) ws.terminate(); return send(res, 200, { ok: true }); }
    return err(res, 404, 'not_found', 'mock');
  }

  const server = http.createServer(async (req, res) => {
    const url = new URL(req.url, 'http://127.0.0.1');
    if (log) console.log(req.method, url.pathname);
    try {
      if (url.pathname.startsWith('/__mock/')) return await mock(req, res, url);
      if (publicArt.has(url.pathname) && req.method === 'GET') {
        res.writeHead(200, { 'Content-Type': 'image/jpeg', 'Cache-Control': 'no-store' });
        fs.createReadStream(path.join(ARTWORK, path.basename(url.pathname))).pipe(res); return;
      }
      if (url.pathname.startsWith('/api/')) return await api(req, res, url);
      if (url.pathname.startsWith('/downloads/')) { res.writeHead(404, { 'Content-Type': 'text/plain' }); res.end('Sample: no APK in the mock'); return; }
      requestLog.push({ method: req.method, path: url.pathname + url.search, t: Date.now() });
      return serveStatic(req, res, url.pathname);
    } catch (e) {
      console.error(e);
      if (!res.headersSent) err(res, 500, 'internal', 'mock error');
    }
  });

  const wss = new WebSocketServer({ noServer: true });
  server.on('upgrade', (req, socket, head) => {
    const url = new URL(req.url, 'http://127.0.0.1');
    if (url.pathname !== '/api/v1/events' || (req.headers.origin && req.headers.origin !== origin())) { socket.destroy(); return; }
    const s = sessionOf(req);
    wss.handleUpgrade(req, socket, head, (ws) => {
      if (!s) { ws.close(4401, 'sign in'); return; }
      ws.session = s;
      sockets.add(ws);
      ws.on('close', () => sockets.delete(ws));
      ws.send(JSON.stringify(viewFor(s)));
    });
  });

  return new Promise((resolve) => server.listen(port, '127.0.0.1', () => resolve({
    server, url: origin(), reset, scenario: () => scenario, requestLog, snap: () => snap, bump, history: () => history, close: () => new Promise((r) => { for (const ws of sockets) ws.terminate(); server.close(r); }),
  })));
}

function parseTime(t) {
  if (/^\d+(\.\d+)?$/.test(t)) return Number(t);
  const m = /^(?:(\d+)h)?(?:(\d+)m)?(?:(\d+)s)?$/.exec(t);
  return m ? (Number(m[1] || 0) * 3600 + Number(m[2] || 0) * 60 + Number(m[3] || 0)) : null;
}

if (process.argv[1] === fileURLToPath(import.meta.url)) {
  const i = process.argv.indexOf('--port');
  const port = i > 0 ? Number(process.argv[i + 1]) : 8790;
  createMock({ port, log: process.argv.includes('--log') }).then((m) => console.log(`mock receiver on ${m.url}`));
}
