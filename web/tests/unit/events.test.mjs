import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { applyEvent, EventStream } from '../../src/js/core/events.js';

const fixture = (name) => JSON.parse(readFileSync(new URL(`../../../protocol/fixtures/${name}.json`, import.meta.url), 'utf8'));

class FakeWS {
  static all = [];
  constructor(url) { this.url = url; this.closed = null; FakeWS.all.push(this); }
  close(code) { this.closed = code; }
  send() {}
  msg(o) { this.onmessage({ data: JSON.stringify(o) }); }
  drop(code = 1006) { this.onclose({ code }); }
}

function stream() {
  FakeWS.all = [];
  const log = { snaps: [], events: [], statuses: [], timers: [] };
  const s = new EventStream({
    url: 'wss://cast.home.example/api/v1/events', WebSocketImpl: FakeWS,
    onSnapshot: (x) => log.snaps.push(x), onEvent: (e) => log.events.push(e), onStatus: (x) => log.statuses.push(x),
    setTimer: (fn, ms) => { log.timers.push(ms); return { fn }; }, clearTimer: () => {}, random: () => 0.5,
  });
  s.start();
  return { s, log, ws: () => FakeWS.all[FakeWS.all.length - 1] };
}

const snap = (rev, session = 's1') => ({ type: 'snapshot', session_id: session, revision: rev, now_playing: { title: 'x' }, queue: { items: [] }, requests: [] });
const ev = (rev, event, data, session = 's1') => ({ type: 'event', session_id: session, revision: rev, event, data });

test('snapshot then contiguous events apply; duplicates and old revisions are ignored', () => {
  const { s, log, ws } = stream();
  ws().msg(snap(10));
  assert.equal(s.status, 'live');
  ws().msg(ev(11, 'now_playing', null));
  ws().msg(ev(11, 'now_playing', { title: 'dup' }));
  ws().msg(ev(9, 'now_playing', { title: 'old' }));
  assert.equal(s.snapshot.now_playing, null, 'null data replaces the field');
  assert.equal(s.revision, 11);
  assert.equal(log.events.length, 1);
});

test('a revision gap or a new session id triggers a fresh snapshot', () => {
  const { s, ws } = stream();
  ws().msg(snap(10));
  const first = ws();
  first.msg(ev(13, 'queue', { items: [] }));
  assert.equal(first.closed, 4000);
  assert.equal(FakeWS.all.length, 2);
  ws().msg(snap(20));
  const second = ws();
  second.msg(ev(21, 'queue', { items: [] }, 's2'));
  assert.equal(second.closed, 4000);
  assert.equal(FakeWS.all.length, 3);
  assert.equal(s.revision, 20);
});

test('events before the snapshot are dropped', () => {
  const { s, log, ws } = stream();
  ws().msg(ev(1, 'queue', { items: [{ item_id: 'q' }] }));
  assert.equal(log.events.length, 0);
  assert.equal(s.snapshot, null);
});

test('unauthorized close and revoked stop the stream; other drops back off with jitter', () => {
  const a = stream();
  a.ws().drop(4401);
  assert.equal(a.s.status, 'unauthorized');
  assert.equal(a.log.timers.length, 0);
  const b = stream();
  b.ws().msg(snap(1));
  b.ws().msg(ev(2, 'revoked', {}));
  assert.equal(b.s.status, 'unauthorized');
  const c = stream();
  c.ws().drop(1006);
  assert.equal(c.s.status, 'offline');
  assert.deepEqual(c.log.timers, [1000]);
  c.log.timers.length = 0;
  for (let i = 0; i < 7; i++) { c.s._open(); c.ws().drop(1006); }
  assert.equal(Math.max(...c.log.timers), 30000, 'capped at 30 s');
  c.s.retryNow();
  assert.equal(c.s.attempt, 0);
});

test('applyEvent: request list, transfer upsert and removal, receiver merge', () => {
  let s = { revision: 1, requests: [], transfers: [], receiver: { name: 'Living Room TV', version: '1' } };
  s = applyEvent(s, ev(2, 'request', { request_id: 'r1', state: 'pending', request: { request_id: 'r1', title: 'Coast by Rail' } }));
  assert.equal(s.requests.length, 1);
  s = applyEvent(s, ev(3, 'request', { request_id: 'r1', state: 'queued' }));
  assert.equal(s.requests.length, 0);
  s = applyEvent(s, ev(4, 'transfer', { transfer_id: 't1', received: 10 }));
  s = applyEvent(s, ev(5, 'transfer', { transfer_id: 't1', received: 20 }));
  assert.equal(s.transfers[0].received, 20);
  s = applyEvent(s, ev(6, 'transfer', { transfer_id: 't1', removed: true }));
  assert.equal(s.transfers.length, 0);
  s = applyEvent(s, ev(7, 'receiver', { version: '2' }));
  assert.deepEqual(s.receiver, { name: 'Living Room TV', version: '2' });
  s = applyEvent(s, ev(8, 'queue', null));
  assert.deepEqual(s.queue.items, []);
  assert.equal(s.revision, 8);
});

test('applyEvent works on the shared household fixture without losing fields', () => {
  const f = fixture('household');
  const next = applyEvent(f, ev(f.revision + 1, 'photos', null));
  assert.equal(next.photos, null);
  assert.deepEqual(next.queue, f.queue);
  assert.deepEqual(next.tv, f.tv);
});

test('applyEvent: text_input replaces the snapshot key (receiver fixture event)', () => {
  const evt = JSON.parse(readFileSync(new URL('../../../protocol/fixtures/responses/event-text-input.json', import.meta.url), 'utf8')).value;
  const s = applyEvent({ revision: evt.revision - 1, text_input: { focused: false, authorized: true, label: null } }, evt);
  assert.deepEqual(s.text_input, { focused: true, authorized: true, label: null });
});
