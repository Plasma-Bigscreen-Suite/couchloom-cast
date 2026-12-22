// The Shortcut generator as a program: its command line, the files it writes, and (on macOS)
// Apple's plutil reading them. Run: node --test shortcuts/tests/component/*.test.mjs
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import { mkdtempSync, writeFileSync, rmSync, existsSync, readFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { buildWorkflow, toPlist, SHORTCUTS } from '../../build/generate.mjs';

const GENERATOR = fileURLToPath(new URL('../../build/generate.mjs', import.meta.url));
const DIST = fileURLToPath(new URL('../../dist/', import.meta.url));

test('the command line prints one Shortcut, the cast one by default', () => {
  const run = (...a) => execFileSync(process.execPath, [GENERATOR, ...a], { encoding: 'utf8' });
  assert.equal(run('--stdout'), toPlist(buildWorkflow('cast')));
  assert.equal(run('--stdout', 'remote'), toPlist(buildWorkflow('remote')));
});

test('the command line writes the three unsigned files, identical to the committed ones', () => {
  const before = Object.values(SHORTCUTS).map((d) => readFileSync(path.join(DIST, `${d.file}.unsigned.shortcut`), 'utf8'));
  const cwd = mkdtempSync(path.join(tmpdir(), 'couchloom-shortcut-cli-'));
  try {
    const out = execFileSync(process.execPath, [GENERATOR], { encoding: 'utf8', cwd });
    for (const d of Object.values(SHORTCUTS)) assert.match(out, new RegExp(`wrote .*${d.file}\\.unsigned\\.shortcut \\(UNSIGNED\\)`));
  } finally { rmSync(cwd, { recursive: true, force: true }); }
  Object.entries(SHORTCUTS).forEach(([kind, d], i) => {
    const now = readFileSync(path.join(DIST, `${d.file}.unsigned.shortcut`), 'utf8');
    assert.equal(now, toPlist(buildWorkflow(kind)), `${d.file} matches the generator`);
    assert.equal(now, before[i], `shortcuts/dist/${d.file} was up to date`);
  });
});

test('plutil accepts the property list (macOS only)', { skip: !existsSync('/usr/bin/plutil') && 'plutil not available' }, () => {
  const dir = mkdtempSync(path.join(tmpdir(), 'couchloom-shortcut-'));
  try {
    for (const kind of Object.keys(SHORTCUTS)) {
      const f = path.join(dir, `${kind}.shortcut`);
      writeFileSync(f, toPlist(buildWorkflow(kind)));
      const out = execFileSync('/usr/bin/plutil', ['-lint', f], { encoding: 'utf8' });
      assert.match(out, /OK/);
      const json = JSON.parse(execFileSync('/usr/bin/plutil', ['-convert', 'json', '-o', '-', f], { encoding: 'utf8' }));
      assert.deepEqual(json, JSON.parse(JSON.stringify(buildWorkflow(kind))));
    }
  } finally { rmSync(dir, { recursive: true, force: true }); }
});
