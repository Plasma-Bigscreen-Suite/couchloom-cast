// Static checks on the app shell: the offline cache lists exactly the shipped static files and
// nothing personal; the page and manifest carry the product name; formats are right.
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync, readdirSync, statSync } from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { clock, spokenDuration, livePosition, bytes, safeArt, dayLabel } from '../../src/js/core/format.js';

const SRC = fileURLToPath(new URL('../../src/', import.meta.url));
const read = (p) => readFileSync(path.join(SRC, p), 'utf8');

function walk(dir, out = []) {
  for (const n of readdirSync(dir)) {
    const p = path.join(dir, n);
    if (statSync(p).isDirectory()) walk(p, out); else out.push('/' + path.relative(SRC, p).split(path.sep).join('/'));
  }
  return out;
}

test('service worker shell lists every static file and only those', () => {
  const sw = read('sw.js');
  const list = JSON.parse(sw.match(/const SHELL = (\[[\s\S]*?\]);/)[1].replace(/'/g, '"').replace(/,\s*\]/, ']'));
  const files = walk(SRC).filter((f) => f !== '/sw.js');
  assert.deepEqual(list.filter((f) => f !== '/').sort(), files.sort());
  assert.ok(!list.some((f) => f.startsWith('/api/') || f.startsWith('/downloads/')));
});

test('service worker never handles API, download or cross-origin requests', () => {
  const sw = read('sw.js');
  assert.match(sw, /\/api\//);
  assert.match(sw, /\/downloads\//);
  assert.match(sw, /origin !== self\.location\.origin|url\.origin !== location\.origin|origin !== location\.origin/);
  assert.doesNotMatch(sw, /cache\.put\([^)]*api/i);
});

test('page and manifest use the product name and a strict policy', () => {
  const html = read('index.html');
  assert.match(html, /<title>Couchloom Cast<\/title>/);
  assert.match(html, /http-equiv="Content-Security-Policy"/);
  assert.match(html, /script-src 'self'/);
  assert.doesNotMatch(html, /unsafe-inline|unsafe-eval/);
  assert.match(html, /name="referrer" content="no-referrer"/);
  const m = JSON.parse(read('manifest.webmanifest'));
  assert.equal(m.name, 'Couchloom Cast');
  assert.equal(m.display, 'standalone');
  assert.ok(m.icons.some((i) => i.purpose === 'maskable'));
});

test('no inline handlers or inline styles in the shell', () => {
  const html = read('index.html');
  assert.doesNotMatch(html, /\son[a-z]+=/i);
  assert.doesNotMatch(html, /<style|style="/i);
});

test('format helpers', () => {
  assert.equal(clock(734), '12:14');
  assert.equal(clock(3725), '1:02:05');
  assert.equal(spokenDuration(734), '12 minutes 14 seconds');
  assert.equal(livePosition({ position: 100, position_at: '2026-12-21T20:41:50Z', rate: 1, status: 'playing' }, Date.parse('2026-12-21T20:42:00Z')), 110);
  assert.equal(livePosition({ position: 100, position_at: '2026-12-21T20:41:50Z', rate: 1, status: 'paused' }, Date.parse('2026-12-21T20:42:00Z')), 100);
  assert.equal(bytes(1536 * 1024 * 1024), '1.5 GB');
  assert.equal(safeArt('/api/v1/art/abc'), '/api/v1/art/abc');
  assert.equal(safeArt('https://img.example/x.jpg'), null);
  assert.equal(safeArt('fixture:alpine.jpg'), null);
  const now = Date.parse('2026-12-21T20:42:00Z');
  assert.equal(dayLabel('2026-12-21T08:00:00Z', now, 'en-US'), 'Today');
  assert.equal(dayLabel('2026-12-20T08:00:00Z', now, 'en-US'), 'Yesterday');
});
