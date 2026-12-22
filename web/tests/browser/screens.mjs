// Render every web screen at 390 x 844 @3x from fixtures into docs/screens/, and a side-by-side
// sheet against the design reference into docs/screens/compare/.
//   node tests/browser/screens.mjs [P05 ...]
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';
import { start, newPage, settle } from './harness.mjs';
import { SCREENS } from './screens-spec.mjs';

const here = path.dirname(fileURLToPath(import.meta.url));
const OUT = path.resolve(here, '../../docs/screens');
const CMP = path.join(OUT, 'compare');
const DESIGN = path.resolve(here, '../../../design/Phone');
fs.mkdirSync(CMP, { recursive: true });

const only = process.argv.slice(2);
const env = await start();
const results = [];
try {
  for (const s of SCREENS) {
    if (only.length && !only.includes(s.id) && !only.includes(`${s.id}-${s.name}`)) continue;
    const { page, context, errors } = await newPage(env, { role: s.role, scenario: s.scenario || {}, ua: s.ua || 'iphone', storage: s.storage });
    const file = path.join(OUT, `${s.id}-${s.name}.png`);
    try {
      if (s.path) await page.goto(env.mock.url + s.path);
      if (s.act) await s.act(page, env.mock.url, context);
      await settle(page);
      await page.screenshot({ path: file });
      // Screens that cut the network on purpose expect the browser to log the failed loads.
      if (s.expectNetworkErrors) errors.splice(0, errors.length, ...errors.filter((e) => !/Failed to load resource|network connection was lost|WebSocket/i.test(e)));
      results.push({ s, file, errors });
      console.log(`${s.id}-${s.name}: ok${errors.length ? ` (${errors.length} console errors: ${errors.join(' | ')})` : ''}`);
    } catch (e) {
      console.log(`${s.id}-${s.name}: FAILED ${e.message.split('\n')[0]}`);
      await page.screenshot({ path: file }).catch(() => {});
      results.push({ s, file, errors: [...errors, e.message], failed: true });
    }
    await context.close();
  }

  // Side-by-side sheets: reference left, rendered right, same 390 x 844 scale.
  const ctx = await env.browser.newContext({ viewport: { width: 900, height: 980 }, deviceScaleFactor: 1.5 });
  const page = await ctx.newPage();
  for (const r of results) {
    if (r.s.extra) continue;
    const ref = pathToFileURL(path.join(DESIGN, r.s.design)).href;
    const ours = pathToFileURL(r.file).href;
    const html = `<!doctype html><meta charset=utf-8><body style="margin:0;background:#05080c;color:#ccd;font:14px -apple-system,sans-serif">
      <div style="display:flex;gap:40px;padding:24px 40px;justify-content:center">
        <figure style="margin:0;text-align:center"><img src="${ref}" style="width:390px;height:844px;border-radius:28px;display:block"><figcaption style="margin-top:10px">${r.s.id} reference (${r.s.design})</figcaption></figure>
        <figure style="margin:0;text-align:center"><img src="${ours}" style="width:390px;height:844px;border-radius:28px;display:block"><figcaption style="margin-top:10px">${r.s.id} web, WebKit 390×844 (${r.s.fixture})</figcaption></figure>
      </div></body>`;
    const tmp = path.join(CMP, `.sheet-${r.s.id}.html`);
    fs.writeFileSync(tmp, html);
    await page.goto(pathToFileURL(tmp).href);
    await page.waitForTimeout(150);
    await page.screenshot({ path: path.join(CMP, `${r.s.id}-${r.s.name}-compare.png`), fullPage: true });
    fs.unlinkSync(tmp);
  }
  await ctx.close();
} finally {
  await env.close();
}
const failed = results.filter((r) => r.failed || r.errors.length);
console.log(`${results.length} screens, ${failed.length} with failures or console errors`);
process.exit(failed.some((r) => r.failed) ? 1 : 0);
