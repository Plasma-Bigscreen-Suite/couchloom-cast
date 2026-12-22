// P05 home, the tab bar, the room selector, the now-playing card and recent casts, against the
// mock receiver over HTTP and WebSocket on loopback.
import { test, before, after, afterEach } from 'node:test';
import assert from 'node:assert/strict';
import { startMock, openMockApp, calls } from '../support/mock-app.mjs';

let mock;
let page;
before(async () => { mock = await startMock(); });
after(async () => { await mock.close(); });
afterEach(async () => { if (page) await page.close(); page = null; });

test('a paired phone opens home with the live snapshot and the tab bar', async () => {
  page = await openMockApp(mock, { path: '/' });
  await page.see('Alpine Light');
  assert.equal(page.path, '/');
  const tabs = page.$$('#tabbar a').map((a) => [a.textContent, a.getAttribute('aria-current')]);
  assert.deepEqual(tabs, [['Home', 'page'], ['Remote', null], ['Queue', null], ['More', null]]);
  assert.equal(page.$('#tabbar').hidden, false);
  assert.ok(page.document.body.classList.contains('has-tabs'));
  assert.equal(page.document.title, 'Home · Couchloom Cast');
  const room = page.$('button.room');
  await page.wait(() => room.dataset.conn === 'live');
  assert.equal(room.getAttribute('aria-label'), 'Living Room TV, Connected. Change TV');
  const card = page.$('a.now-card');
  assert.match(card.getAttribute('aria-label'), /^Now playing: Alpine Light, VacuumTube, sent by Alex\. Open controls$/);
  assert.equal(page.$('.now-card .progress').getAttribute('aria-valuetext'), '12:14 of 45:07');
  // Recent casts come from GET /history, without the item that is playing now.
  await page.see('Recent casts');
  const recent = page.$$('section[aria-labelledby=recent-h] li strong').map((s) => s.textContent);
  assert.deepEqual(recent, ['Italian summer', 'Violet Hour']);
  assert.deepEqual(calls(mock, /^GET \/api\/v1\/(info|session|history)$/).sort(), ['GET /api/v1/history', 'GET /api/v1/info', 'GET /api/v1/session']);
  assert.deepEqual(page.errors, []);
});
