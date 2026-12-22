// router.js in a happy-dom page with in-memory routes and state: guards, cleanup, titles, focus
// and a screen whose data arrives after it was left.
import { test, beforeEach, afterEach } from 'node:test';
import assert from 'node:assert/strict';
import { installDom, uninstallDom } from '../support/dom.mjs';
import { createRouter } from '../../src/js/router.js';

let listeners;
let ctx;
let tabs;
beforeEach(() => {
  installDom({ url: 'https://cast.home.example/' });
  listeners = new Set();
  tabs = [];
  ctx = {
    state: { session: { role: 'device' }, n: 0 },
    subscribe(fn) { listeners.add(fn); return () => listeners.delete(fn); },
    set(patch) { Object.assign(ctx.state, patch); for (const l of [...listeners]) l(ctx.state); },
  };
});
afterEach(() => uninstallDom());

const r = (path, id, screen, extra = {}) => ({ pattern: new RegExp(`^${path}$`), id, screen, ...extra });
const text = (t) => () => { const d = document.createElement('div'); d.textContent = t; return d; };

function start(routes, path = '/') {
  history.replaceState(null, '', path);
  const router = createRouter({ routes, ctx, main: document.getElementById('main'), onTabs: (t) => tabs.push(t) });
  router.start({});
  return router;
}

test('a screen left before its data arrived does not watch the state any more', async () => {
  const seen = [];
  let later;
  const slow = (sctx) => {
    later = () => sctx.watch((s) => seen.push(s.n));
    return text('Home')();
  };
  const router = start([r('/', 'home', slow, { title: 'Home', tab: 'home' }), r('/queue', 'queue', text('Queue'), { title: () => 'Shared queue' }), { pattern: /^$/, id: 'notfound', screen: text('Not found') }]);
  assert.equal(document.title, 'Home · Couchloom Cast');
  router.nav('/queue');
  assert.equal(document.title, 'Shared queue · Couchloom Cast');
  assert.deepEqual(tabs, ['home', null]);
  later(); // the home screen's request finishes now
  ctx.set({ n: 1 });
  assert.deepEqual(seen, [], 'nothing runs for the screen that is gone');
  assert.equal(listeners.size, 0, 'and nothing is left subscribed');
});

test('watch runs now and on changes while shown; cleanups run on leaving, even if one throws', () => {
  const seen = [];
  let cleaned = 0;
  const live = (sctx) => {
    sctx.watch((s) => seen.push(s.n));
    sctx.onCleanup(() => { throw new Error('cleanup failed'); });
    sctx.onCleanup(() => { cleaned += 1; });
    return text(`Live ${sctx.query.get('x')}`)();
  };
  const router = start([r('/', 'home', live), r('/other', 'other', text('Other')), { pattern: /^$/, id: 'notfound', screen: text('Not found') }], '/?x=1');
  assert.equal(document.getElementById('main').textContent, 'Live 1');
  assert.equal(document.title, 'Couchloom Cast', 'no title on the route');
  ctx.set({ n: 2 });
  router.nav('/other');
  ctx.set({ n: 3 });
  assert.deepEqual(seen, [0, 2]);
  assert.equal(cleaned, 1);
  router.rerender();
  assert.equal(document.getElementById('main').textContent, 'Other');
});

test('guards send people without a pairing to setup and guests to the guest page', () => {
  const routes = [
    r('/', 'home', text('Home')), r('/setup', 'setup', text('Setup')), r('/g', 'guest', text('Guest')),
    r('/remote', 'remote', text('Remote'), { auth: 'device' }), r('/preview', 'preview', text('Preview'), { auth: 'signed' }),
    { pattern: /^$/, id: 'notfound', screen: text('Not found') },
  ];
  ctx.state.session = null;
  const router = start(routes, '/remote');
  assert.equal(location.pathname, '/setup');
  router.nav('/preview');
  assert.equal(location.pathname, '/setup');
  router.nav('/');
  assert.equal(location.pathname, '/setup');
  ctx.state.session = { role: 'guest' };
  router.nav('/remote');
  assert.equal(location.pathname, '/g');
  router.nav('/');
  assert.equal(location.pathname, '/g');
  router.nav('/preview');
  assert.equal(location.pathname, '/preview');
  assert.equal(document.getElementById('main').textContent, 'Preview');
});
