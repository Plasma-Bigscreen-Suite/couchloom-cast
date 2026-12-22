// Accessibility and layout resilience in WebKit: axe-core rules, 200% text, reduced motion,
// right-to-left, landscape and a 320-point-wide screen.
import { test, before, after } from 'node:test';
import assert from 'node:assert/strict';
import { createRequire } from 'node:module';
import { start, newPage, settle } from './harness.mjs';

const require = createRequire(import.meta.url);
const AXE = require.resolve('axe-core/axe.min.js');
const SHARE = encodeURIComponent('https://youtu.be/ALPINELIGHT?t=734');

// Screens reachable by URL, with the role and scenario they need.
const PAGES = [
  { path: '/setup', role: 'none' },
  { path: '/connect', role: 'none' },
  { path: '/setup/iphone', role: 'none' },
  { path: '/setup/iphone/shortcut', role: 'none' },
  { path: '/' },
  { path: '/cast' },
  { path: `/cast#u=${SHARE}`, wait: 'Play now' },
  { path: '/remote' },
  { path: '/queue' },
  { path: '/now', scenario: { fixture: 'music' } },
  { path: '/more' },
  { path: '/history' },
  { path: '/tvs' },
  { path: '/mirror' },
  { path: '/photos' },
  { path: '/photos/now', scenario: { fixture: 'photos' } },
  { path: '/file' },
  { path: '/help' },
  { path: '/g#i=InviteFixtureOnly001', role: 'none', scenario: { fixture: 'guest-request-guest-view' } },
];

let env;
before(async () => { env = await start(); });
after(async () => { await env.close(); });

async function open(p, opts = {}) {
  const r = await newPage(env, { role: p.role || 'device', scenario: p.scenario || {}, insets: false, bypassCSP: true, ...opts });
  await r.page.goto(env.mock.url + p.path);
  if (p.wait) await r.page.getByRole('button', { name: p.wait }).first().waitFor();
  await settle(r.page, 250);
  return r;
}

const overflow = (page) => page.evaluate(() => {
  const w = document.documentElement.clientWidth;
  const bad = [];
  for (const el of document.querySelectorAll('#main *, #tabbar *')) {
    const r = el.getBoundingClientRect();
    if (!r.width || getComputedStyle(el).visibility === 'hidden') continue;
    if (el.closest('.strip, .q-strip, [data-scroll-x]')) continue; // intentional horizontal scrollers
    if (r.right > w + 1 || r.left < -1) bad.push(`${el.tagName.toLowerCase()}.${el.className && el.className.baseVal === undefined ? el.className : ''} ${Math.round(r.left)}..${Math.round(r.right)}`);
  }
  return { scroll: document.documentElement.scrollWidth - w, bad: bad.slice(0, 5) };
});

test('axe-core: no WCAG 2.1 A/AA violations on every reachable screen', async () => {
  const failures = [];
  for (const p of PAGES) {
    const { page, context } = await open(p);
    await page.addScriptTag({ path: AXE });
    const res = await page.evaluate(async () => {
      const r = await window.axe.run(document, { runOnly: { type: 'tag', values: ['wcag2a', 'wcag2aa', 'wcag21a', 'wcag21aa'] }, resultTypes: ['violations'] });
      return r.violations.map((v) => `${v.id} (${v.impact}): ${v.nodes.slice(0, 3).map((n) => n.target.join(' ')).join(' | ')}`);
    });
    if (res.length) failures.push(`${p.path}\n  ${res.join('\n  ')}`);
    await context.close();
  }
  assert.equal(failures.length, 0, failures.join('\n'));
});

test('200% text: nothing is cut off sideways', async () => {
  const failures = [];
  for (const p of PAGES) {
    const { page, context } = await open(p);
    await page.addStyleTag({ content: 'html { font-size: 200% !important; }' });
    await settle(page, 100);
    const o = await overflow(page);
    if (o.scroll > 0 || o.bad.length) failures.push(`${p.path}: scroll ${o.scroll}px ${o.bad.join('; ')}`);
    await context.close();
  }
  assert.equal(failures.length, 0, failures.join('\n'));
});

test('320 wide and landscape: no sideways overflow', async () => {
  const failures = [];
  for (const viewport of [{ width: 320, height: 568 }, { width: 844, height: 390 }]) {
    for (const p of PAGES) {
      const { page, context } = await open(p, { viewport });
      const o = await overflow(page);
      if (o.scroll > 0 || o.bad.length) failures.push(`${viewport.width}x${viewport.height} ${p.path}: scroll ${o.scroll}px ${o.bad.join('; ')}`);
      await context.close();
    }
  }
  assert.equal(failures.length, 0, failures.join('\n'));
});

test('right-to-left: layout mirrors and stays inside the screen', async () => {
  const failures = [];
  for (const p of PAGES.filter((x) => ['/', '/remote', '/queue', '/more', '/cast'].includes(x.path))) {
    const { page, context } = await open(p);
    await page.evaluate(() => document.documentElement.setAttribute('dir', 'rtl'));
    await settle(page, 100);
    const o = await overflow(page);
    if (o.scroll > 0 || o.bad.length) failures.push(`${p.path}: ${o.bad.join('; ')}`);
    if (p.path === '/') {
      const xs = await page.locator('#tabbar a').evaluateAll((as) => as.map((a) => a.getBoundingClientRect().left));
      if (!(xs[0] > xs[3])) failures.push('tab bar did not mirror');
    }
    await context.close();
  }
  assert.equal(failures.length, 0, failures.join('\n'));
});

test('reduced motion: transitions and animations are off', async () => {
  const { page, context } = await open({ path: '/' }, { reducedMotion: 'reduce' });
  const longest = await page.evaluate(() => {
    let max = 0;
    for (const el of document.querySelectorAll('*')) {
      const cs = getComputedStyle(el);
      for (const v of [...cs.transitionDuration.split(','), ...cs.animationDuration.split(',')]) max = Math.max(max, parseFloat(v) * (v.trim().endsWith('ms') ? 1 : 1000) || 0);
    }
    return max;
  });
  assert.ok(longest <= 10, `longest motion ${longest}ms`);
  await context.close();
});

test('VoiceOver semantics: one h1 per screen, labelled controls, live status region', async () => {
  const failures = [];
  for (const p of PAGES) {
    const { page, context } = await open(p);
    const r = await page.evaluate(() => ({
      h1: document.querySelectorAll('#main h1').length,
      unlabelled: [...document.querySelectorAll('#main button, #main a[href], #main input, #main [role=switch]')]
        .filter((el) => !el.hidden && el.getClientRects().length)
        .filter((el) => !(el.getAttribute('aria-label') || el.getAttribute('aria-labelledby') || el.textContent.trim() || (el.id && document.querySelector(`label[for="${el.id}"]`)) || el.closest('label') || el.type === 'file'))
        .map((el) => el.outerHTML.slice(0, 80)),
      status: !!document.querySelector('#announcer[role=status]'),
    }));
    if (r.h1 !== 1) failures.push(`${p.path}: ${r.h1} h1`);
    if (r.unlabelled.length) failures.push(`${p.path}: unlabelled ${r.unlabelled.join(' ; ')}`);
    if (!r.status) failures.push(`${p.path}: no status region`);
    await context.close();
  }
  assert.equal(failures.length, 0, failures.join('\n'));
});
