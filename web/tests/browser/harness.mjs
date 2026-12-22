// Shared browser-test setup: one WebKit, the mock receiver, an iPhone-sized context.
import { webkit, devices } from 'playwright-core';
import { createMock } from '../mock/server.mjs';

export const FIXED_NOW = new Date('2026-12-21T20:42:00Z');
// The installed web app on a 390 x 844 iPhone: status bar and home indicator insets.
export const IPHONE_INSETS = { top: 47, bottom: 34 };

export async function start() {
  const mock = await createMock();
  const browser = await webkit.launch();
  return { mock, browser, async close() { await browser.close(); await mock.close(); } };
}

/**
 * @param {object} o
 * @param {'device'|'guest'|'none'} o.role
 * @param {object} [o.scenario] passed to /__mock/reset
 * @param {boolean} [o.insets] emulate the Home Screen web app's safe-area insets
 * @param {boolean} [o.bypassCSP] only for injecting test tooling (axe, inset emulation)
 */
export async function newPage(env, { role = 'device', scenario = {}, insets = true, bypassCSP = false, ua = 'iphone', viewport = { width: 390, height: 844 }, reducedMotion = 'no-preference', contrast, storage = null, serviceWorkers = 'block', fixedClock = true } = {}) {
  await fetch(`${env.mock.url}/__mock/reset`, { method: 'POST', body: JSON.stringify({ clockNow: FIXED_NOW.getTime(), ...scenario }) });
  const base = ua === 'iphone' ? devices['iPhone 13'] : ua === 'android' ? { userAgent: 'Mozilla/5.0 (Linux; Android 15; Pixel 8) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Mobile Safari/537.36', isMobile: true, hasTouch: true } : {};
  const context = await env.browser.newContext({
    ...base, viewport, deviceScaleFactor: 3, timezoneId: 'UTC', locale: 'en-US', serviceWorkers,
    reducedMotion, ...(contrast ? { contrast } : {}), bypassCSP: bypassCSP || insets,
  });
  const page = await context.newPage();
  const errors = [];
  page.on('pageerror', (e) => errors.push(`pageerror: ${e.message}`));
  page.on('console', (m) => {
    const t = m.text();
    if (m.type() === 'error' && !/status of 401|Refused to apply a stylesheet|status of 404/.test(t)) errors.push(`console: ${t}`);
  });
  if (fixedClock) await page.clock.setFixedTime(FIXED_NOW);
  if (storage) await page.addInitScript((s) => { for (const [k, v] of Object.entries(s)) localStorage.setItem(k, v); }, storage);
  if (insets) {
    await page.addInitScript((i) => {
      const add = () => { const st = document.createElement('style'); st.textContent = `:root{--safe-top:${i.top}px !important;--safe-bottom:${i.bottom}px !important}`; document.head.append(st); };
      if (document.head) add(); else document.addEventListener('DOMContentLoaded', add);
    }, IPHONE_INSETS);
  }
  if (role !== 'none') await page.request.post(`${env.mock.url}/__mock/login`, { data: { role } });
  return { page, context, errors };
}

export async function settle(page, ms = 500) {
  await page.waitForLoadState('networkidle').catch(() => {});
  await page.evaluate(() => Promise.all([...document.images].map((i) => i.complete ? null : new Promise((r) => { i.onload = i.onerror = r; }))));
  await page.waitForTimeout(ms);
}
