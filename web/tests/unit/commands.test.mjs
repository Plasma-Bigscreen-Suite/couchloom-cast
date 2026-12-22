import { test } from 'node:test';
import assert from 'node:assert/strict';
import { CommandStore, newCommandId, describeStatus } from '../../src/js/core/commands.js';
import { ApiError } from '../../src/js/core/api.js';

const TV = '4f1c9a62-0d5e-4b8e-9a3c-7e2b1d6f0a91';
const OTHER_TV = '00000000-0000-4000-8000-000000000001';

function memStorage() {
  const m = new Map();
  return { getItem: (k) => (m.has(k) ? m.get(k) : null), setItem: (k, v) => m.set(k, String(v)), map: m };
}

/** Fake API: scripted answers per call, records every request. */
function fakeApi(script) {
  const calls = [];
  const next = (method, path, body) => {
    calls.push({ method, path, body });
    const step = script.shift();
    if (!step) throw new Error(`unexpected ${method} ${path}`);
    if (step instanceof Error) throw step;
    return step;
  };
  return { calls, post: async (p, b) => next('POST', p, b), get: async (p) => next('GET', p) };
}

const body = { tv_id: TV, preview_id: 'pv-1', candidate: 0, action: 'play_now', player: null, start_time: 734, remember_player: false, private: false };

test('newCommandId is a v4 UUID with and without randomUUID', () => {
  assert.match(newCommandId(), /^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/);
  const fallback = newCommandId({ getRandomValues: (b) => b.fill(0xab) });
  assert.match(fallback, /^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/);
});

test('create needs a target TV and stamps a stable command_id into the body', () => {
  const st = new CommandStore();
  assert.throws(() => st.create({ action: 'queue' }), /target TV/);
  const c = st.create(body, { title: 'Alpine Light' });
  assert.equal(c.body.command_id, c.command_id);
  assert.equal(c.body.tv_id, TV);
  assert.equal(c.state, 'new');
});

test('submit success records the receiver status', async () => {
  const st = new CommandStore();
  const c = st.create(body);
  const api = fakeApi([{ ok: true, command_id: c.command_id, status: 'opening' }]);
  await st.submit(api, c.command_id);
  assert.equal(st.get(c.command_id).state, 'sent');
  assert.equal(st.get(c.command_id).status, 'opening');
  assert.equal(api.calls[0].body.command_id, c.command_id);
});

test('network drop: reconcile with GET /commands/{id}, never a second POST', async () => {
  const st = new CommandStore();
  const c = st.create(body);
  const api = fakeApi([new ApiError('network', 'down'), { command_id: c.command_id, status: 'playing' }]);
  await st.submit(api, c.command_id);
  assert.deepEqual(api.calls.map((x) => `${x.method} ${x.path}`), ['POST /api/v1/commands', `GET /api/v1/commands/${c.command_id}`]);
  assert.equal(st.get(c.command_id).status, 'playing');
});

test('reconcile: 404 means not received; still unreachable stays uncertain', async () => {
  const st = new CommandStore();
  const a = st.create(body);
  await st.submit(fakeApi([new ApiError('timeout', 't'), new ApiError('not_found', 'nf', 404)]), a.command_id);
  assert.equal(st.get(a.command_id).state, 'not_received');
  const b = st.create(body);
  await st.submit(fakeApi([new ApiError('internal', 'x', 502), new ApiError('network', 'down')]), b.command_id);
  assert.equal(st.get(b.command_id).state, 'uncertain');
  assert.deepEqual(st.unsettled().map((x) => x.command_id).sort(), [a.command_id, b.command_id].sort());
});

test('a definite rejection is not uncertain and is not reconciled', async () => {
  const st = new CommandStore();
  const c = st.create(body);
  const api = fakeApi([new ApiError('forbidden', 'no', 403)]);
  await assert.rejects(st.submit(api, c.command_id), { code: 'forbidden' });
  assert.equal(api.calls.length, 1);
  assert.equal(st.get(c.command_id).status, 'failed');
});

test('resend: needs confirmation, not_received and the same TV; reuses the command_id', async () => {
  const st = new CommandStore();
  const c = st.create(body);
  await st.submit(fakeApi([new ApiError('network', 'down'), new ApiError('not_found', 'nf', 404)]), c.command_id);
  await assert.rejects(st.resend(fakeApi([]), c.command_id, { confirmed: false, currentTvId: TV }), /confirmation/);
  await assert.rejects(st.resend(fakeApi([]), c.command_id, { confirmed: true, currentTvId: OTHER_TV }), { code: 'target_changed' });
  await assert.rejects(st.resend(fakeApi([]), c.command_id, { confirmed: true, currentTvId: null }), { code: 'target_changed' });
  const api = fakeApi([{ command_id: c.command_id, status: 'queued' }]);
  await st.resend(api, c.command_id, { confirmed: true, currentTvId: TV });
  assert.equal(api.calls[0].body.command_id, c.command_id);
  assert.equal(st.get(c.command_id).attempts, 2);
  await assert.rejects(st.resend(fakeApi([]), c.command_id, { confirmed: true, currentTvId: TV }), /never received/);
});

test('uncertain commands are not resendable until reconciled', async () => {
  const st = new CommandStore();
  const c = st.create(body);
  await st.submit(fakeApi([new ApiError('network', 'down'), new ApiError('network', 'down')]), c.command_id);
  await assert.rejects(st.resend(fakeApi([]), c.command_id, { confirmed: true, currentTvId: TV }), /never received/);
});

test('persists to storage, keeps the newest 20 and survives corrupt data', () => {
  const storage = memStorage();
  let t = 0;
  const st = new CommandStore({ storage, now: () => ++t });
  const ids = Array.from({ length: 25 }, () => st.create(body).command_id);
  const again = new CommandStore({ storage });
  assert.equal(again.all().length, 20);
  assert.equal(again.all()[0].command_id, ids[24]);
  storage.setItem('couchloom.commands.v1', '{nope');
  assert.equal(new CommandStore({ storage }).all().length, 0);
});

test('applyStatus ignores unknown ids and command events update known ones', () => {
  const st = new CommandStore();
  const c = st.create(body);
  const seen = [];
  st.subscribe((x) => seen.push(x.status));
  assert.equal(st.applyStatus({ command_id: 'other', status: 'playing' }), null);
  st.applyStatus({ command_id: c.command_id, status: 'awaiting_approval', detail: null });
  st.applyStatus({ command_id: c.command_id, status: 'declined' });
  assert.deepEqual(seen, ['awaiting_approval', 'declined']);
});

test('describeStatus covers every status in plain words', () => {
  for (const s of ['queued', 'awaiting_approval', 'opening', 'ready', 'playing', 'paused', 'ended', 'declined', 'expired', 'canceled', 'failed']) {
    const d = describeStatus(s, { tvName: 'Living Room TV', player: 'Stremio TV' });
    assert.ok(d.title && d.text, s);
  }
  assert.equal(describeStatus('ready', { tvName: 'Living Room TV', player: 'Stremio TV' }).title, 'Ready in Stremio TV');
});
