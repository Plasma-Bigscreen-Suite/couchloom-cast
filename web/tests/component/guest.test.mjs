// P16 guest screen and P24 guest request, in happy-dom against the mock receiver over HTTP and
// WebSocket on loopback.
import { test, before, after, afterEach } from 'node:test';
import assert from 'node:assert/strict';
import { startMock, openMockApp, calls } from '../support/mock-app.mjs';
import { tick } from '../support/dom.mjs';

let mock;
let page;
before(async () => { mock = await startMock(); });
after(async () => { await mock.close(); });
afterEach(async () => { if (page) await page.close(); page = null; });

const INVITE = '/g#i=fixture-invite-not-a-secret';
const press = (el, key) => el.dispatchEvent(new page.window.KeyboardEvent('keydown', { key, bubbles: true, cancelable: true }));

test('without an invite the guest page explains how to join; a bad code says it does not work', async () => {
  page = await openMockApp(mock, { role: 'none', path: '/g' });
  await page.see('Scan the guest code');
  await page.see('No app or account needed');
  assert.equal(page.$('#g-link'), null);
  await page.close();
  page = await openMockApp(mock, { role: 'none', path: '/g#i=short' });
  await page.see('This guest code does not work');
});

test('a joined guest whose access has ended sees that instead of the form', async () => {
  page = await openMockApp(mock, { role: 'guest', path: '/g', scenario: { guestExpires: '2020-01-01T00:00:00Z' } });
  await page.see('Guest access has ended');
  await page.see('Your guest access to Living Room TV is over.');
});

test('invite: a name is needed; links are checked; a join that fails says why', async () => {
  page = await openMockApp(mock, { role: 'none', path: INVITE, local: { 'couchloom.guestname': '' } });
  await page.see('Join the queue or ask to play something now.');
  assert.equal(page.$('#g-name').readOnly, false);
  assert.equal(page.$('.field-help').hidden, false);
  const err = () => page.$('.field-error').textContent;
  await page.click('Preview');
  assert.equal(err(), 'Paste a link to share.');
  await page.fill('#g-link', 'not a link');
  assert.equal(page.$('.field-error').hidden, true, 'typing clears the error');
  await page.click('Preview');
  assert.equal(err(), 'That is not a web link. Links start with https://');
  await page.fill('#g-link', 'https://youtu.be/COASTBYRAIL');
  await page.click('Preview');
  assert.equal(err(), 'Add your name so the TV can show who is asking.');
  assert.equal(page.document.activeElement, page.$('#g-name'));
  assert.equal(calls(mock, /guest\/join/).length, 0);
  await page.fill('#g-name', 'Jules');
  mock.scenario().guestJoin = false;
  await page.click('Preview');
  await page.wait(() => err() === 'This guest code has ended. Ask for a new one at the TV.');
  mock.scenario().guestJoin = true;
  mock.scenario().fail = { 'POST /api/v1/guest/join': { status: 429, code: 'rate_limited', once: true } };
  await page.click('Preview');
  await page.wait(() => err() === 'Too many tries. Wait a minute and try again.');
  // Clear link empties the field and the result.
  await page.click('Clear link');
  assert.equal(page.$('#g-link').value, '');
  assert.equal(page.control('Clear link').hidden, true);
});

test('invite: join, preview with the time in the link, then ask to play now and change to the queue', async () => {
  page = await openMockApp(mock, { role: 'none', path: INVITE, local: { 'couchloom.guestname': 'Jules' } });
  await page.see('Join the queue or ask to play something now.');
  assert.equal(page.$('#g-name').value, 'Jules', 'the last name used is offered');
  const queueBtn = page.control('Add to queue');
  const askBtn = page.control('Ask to play now');
  assert.equal(queueBtn.disabled, true);
  assert.equal(askBtn.disabled, true);
  await page.fill('#g-link', 'Look https://youtu.be/COASTBYRAIL?t=90 !');
  press(page.$('#g-link'), 'a');
  press(page.$('#g-link'), 'Enter');
  await page.see('Starts at 1:30 (time in the link)');
  assert.equal(page.$('.media-row strong').textContent, 'Coast by Rail');
  assert.equal(page.$('.media-row .dot-sep').textContent, '18:32');
  assert.ok(page.$('.media-row img'));
  assert.equal(page.$('#g-name').readOnly, true, 'joined: the name is fixed');
  assert.equal(page.window.localStorage.getItem('couchloom.guestname'), 'Jules');
  assert.equal(page.control('Preview').hidden, true);
  assert.equal(queueBtn.disabled, false);
  assert.equal(askBtn.disabled, false);
  // The same link again does not ask the TV a second time.
  const resolves = calls(mock, /^POST \/api\/v1\/resolve$/).length;
  press(page.$('#g-link'), 'Enter');
  await tick();
  assert.equal(calls(mock, /^POST \/api\/v1\/resolve$/).length, resolves);
  assert.equal(calls(mock, /^POST \/api\/v1\/guest\/join$/).length, 1);
  askBtn.click();
  await page.at(/^\/g\/request\//);
  await page.see('Waiting for approval');
  const id = page.window.location.pathname.split('/').pop();
  const posted = mock.requestLog.find((r) => r.method === 'POST' && r.path === '/api/v1/commands');
  assert.ok(posted);
  assert.equal(page.$('h1').textContent, 'Coast by Rail');
  assert.equal(page.$('.stack-sm p.body').textContent, 'JulesLiving Room TV');
  const toQueue = page.control('Add to queue instead');
  toQueue.focus();
  toQueue.click();
  await page.see('In the queue');
  assert.equal(page.document.activeElement, page.control('Remove from queue'), 'focus moves to the first control of the new view');
  // Removing it again from the queue.
  mock.scenario().fail = { [`DELETE /api/v1/queue/i-${id.slice(0, 8)}`]: { status: 403, code: 'forbidden', once: true } };
  await page.click('Remove from queue');
  await page.see('The TV does not allow this from your phone.');
  assert.equal(page.control('Remove from queue').disabled, false);
  await page.click('Remove from queue');
  await page.see('Canceled');
  assert.ok(calls(mock, new RegExp(`^DELETE /api/v1/queue/i-${id.slice(0, 8)}$`)).length === 2);
  await page.click('Share another link');
  await page.at('/g');
});

test('joined guest: paste previews by itself; a refused link or an error is shown; queue it', async () => {
  page = await openMockApp(mock, { role: 'guest', path: '/g' });
  await page.see('Guest access ends at');
  const link = page.$('#g-link');
  link.value = 'https://youtu.be/signin';
  link.dispatchEvent(new page.window.Event('paste'));
  await page.see('This page needs a sign-in');
  assert.equal(page.control('Add to queue').disabled, true);
  mock.scenario().fail = { 'POST /api/v1/resolve': { status: 503, code: 'unavailable', once: true } };
  await page.fill('#g-link', 'https://youtu.be/ALPINELIGHT');
  await page.click('Preview');
  await page.see('The TV cannot do this right now.');
  mock.scenario().resolve = { preview_id: 'pv-none', candidates: [], ambiguous: false, problem: null };
  await page.fill('#g-link', 'https://youtu.be/NONE');
  await page.click('Preview');
  await page.see('The TV cannot play this link.');
  delete mock.scenario().resolve;
  await page.fill('#g-link', 'https://youtu.be/COASTBYRAIL');
  await page.click('Preview');
  await page.wait(() => !page.control('Add to queue').disabled);
  assert.equal(page.$('.meta'), page.$('.bottom-actions .meta'), 'no start time line without a time');
  mock.scenario().fail = { 'POST /api/v1/commands': { status: 403, code: 'forbidden', once: true } };
  await page.click('Add to queue');
  await page.see('The TV does not allow this from your phone.');
  assert.equal(page.control('Add to queue').disabled, false);
  await page.click('Add to queue');
  await page.at(/^\/g\/request\//);
  await page.see('In the queue');
});

test('a link that can only play now is sent as play now and shows as approved', async () => {
  const resolve = { preview_id: 'pv-now', ambiguous: false, problem: null, candidates: [{ media: { type: 'youtube_video', title: 'Alpine Light', source: 'YouTube', artwork: null, duration: null }, start_time: null, players: [], actions: ['play_now'] }] };
  page = await openMockApp(mock, { role: 'guest', path: '/g', scenario: { resolve } });
  await page.fill('#g-link', 'https://youtu.be/ALPINELIGHT');
  await page.click('Preview');
  await page.wait(() => !page.control('Ask to play now').disabled);
  assert.equal(page.control('Add to queue').hidden, true);
  assert.equal(page.$('.media-row img'), null);
  await page.click('Ask to play now');
  await page.at(/^\/g\/request\//);
  const body = mock.requestLog.find((r) => r.method === 'POST' && r.path === '/api/v1/commands');
  assert.ok(body);
  await page.see('Approved');
  await page.wait(() => /Playing on Living Room TV now\./.test(page.text()));
  assert.ok(page.control('Share another link'));
});

test('request: approval to ready, a cancel, a decline and a request that ran out', async () => {
  page = await openMockApp(mock, { role: 'guest', path: '/g' });
  await page.fill('#g-link', 'https://youtu.be/COASTBYRAIL');
  await page.click('Preview');
  await page.wait(() => !page.control('Ask to play now').disabled);
  await page.click('Ask to play now');
  await page.see('Waiting for approval');
  await fetch(`${mock.url}/__mock/decide`, { method: 'POST', body: JSON.stringify({ status: 'ready' }) });
  await page.see('Ready on Living Room TV.');
  await page.click('Share another link');
  await page.at('/g');

  await page.fill('#g-link', 'https://youtu.be/ALPINELIGHT');
  await page.click('Preview');
  await page.wait(() => !page.control('Ask to play now').disabled);
  await page.click('Ask to play now');
  await page.see('Waiting for approval');
  await page.click('Cancel request');
  await page.see('You canceled this request.');

  await page.go('/g');
  await page.fill('#g-link', 'https://youtu.be/ALPINELIGHT?t=5');
  await page.click('Preview');
  await page.wait(() => !page.control('Ask to play now').disabled);
  await page.click('Ask to play now');
  await page.see('Waiting for approval');
  await fetch(`${mock.url}/__mock/decide`, { method: 'POST', body: JSON.stringify({ status: 'declined' }) });
  await page.see('The TV declined this request.');
});

test('request: access ending while waiting turns the request into expired', async () => {
  const soon = new Date(Date.now() + 1500).toISOString();
  page = await openMockApp(mock, { role: 'guest', path: '/g', scenario: { guestExpires: soon } });
  await page.fill('#g-link', 'https://youtu.be/COASTBYRAIL');
  await page.click('Preview');
  await page.wait(() => !page.control('Ask to play now').disabled);
  await page.click('Ask to play now');
  await page.see('Waiting for approval');
  await page.wait(() => Date.now() > Date.parse(soon) + 50, { timeout: 4000 });
  mock.bump('noop', {});
  await page.see('Nobody answered on the TV in time. Nothing changed.');
});

test('request: an unknown command goes back; an unconfirmed one shows it is still sending', async () => {
  page = await openMockApp(mock, { role: 'guest', path: '/g/request/00000000-0000-4000-8000-000000000000' });
  await page.at('/g');
  await page.fill('#g-link', 'https://youtu.be/COASTBYRAIL');
  await page.click('Preview');
  await page.wait(() => !page.control('Add to queue').disabled);
  page.fetch.fail = (e) => e.path.startsWith('/api/v1/commands');
  await page.click('Add to queue');
  await page.at(/^\/g\/request\//);
  await page.see('Sending to Living Room TV…');
  assert.equal(page.$('.status-card strong').textContent, 'Sending');
  assert.equal(page.$('.stack-sm p.body').textContent, 'JulesLiving Room TV');
});
