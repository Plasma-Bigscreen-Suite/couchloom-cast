// The real receiver for integration tests: couchloom-castd (from PATH, or $COUCHLOOM_CASTD) in
// test mode with the household fixture, private XDG directories under a temporary directory, no
// mDNS and ports chosen by the system. The web app reaches its browser listener on loopback with
// the Host and Origin of the fixture's browser address, as the owner's reverse proxy would.
import { spawn } from 'node:child_process';
import fs from 'node:fs';
import net from 'node:net';
import os from 'node:os';
import path from 'node:path';
import { waitFor } from './dom.mjs';
import { openApp } from './app.mjs';
import { CookieJar } from './net.mjs';

export const ORIGIN = 'https://cast.home.example'; // the fixture's browser.origin (sample name)

export async function startReceiver({ fixture = 'household' } = {}) {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'couchloom-web-it-'));
  const xdg = Object.fromEntries(['config', 'data', 'cache', 'state', 'run'].map((n) => [n, path.join(dir, n)]));
  for (const d of Object.values(xdg)) fs.mkdirSync(d, { recursive: true, mode: 0o700 });
  const ready = path.join(xdg.run, 'ready-file.json');
  const bin = process.env.COUCHLOOM_CASTD || 'couchloom-castd';
  const output = [];
  const child = spawn(bin, ['--fixture', fixture, '--no-mdns', '--native-port', '0', '--browser-port', '0', '--ui-socket', path.join(xdg.run, 'ui.sock'), '--ready-file', ready, '--log-level', 'WARNING'], {
    env: {
      ...process.env, COUCHLOOM_CAST_TEST: '1', HOME: dir,
      XDG_CONFIG_HOME: xdg.config, XDG_DATA_HOME: xdg.data, XDG_CACHE_HOME: xdg.cache, XDG_STATE_HOME: xdg.state, XDG_RUNTIME_DIR: xdg.run,
    },
    stdio: ['ignore', 'pipe', 'pipe'],
  });
  child.stdout.on('data', (d) => output.push(String(d)));
  child.stderr.on('data', (d) => output.push(String(d)));
  let exited = null;
  child.on('exit', (code, signal) => { exited = { code, signal }; });
  const info = await waitFor(() => {
    if (exited) throw new Error(`couchloom-castd exited (${JSON.stringify(exited)}): ${output.join('')}`);
    return fs.existsSync(ready) ? JSON.parse(fs.readFileSync(ready, 'utf8')) : null;
  }, { timeout: 30000, message: 'the receiver to be ready' }).catch((e) => {
    child.kill('SIGKILL');
    throw new Error(`${e.message}\n${output.join('')}`);
  });
  if (exited) throw new Error(`couchloom-castd exited: ${output.join('')}`);
  const upstream = { host: '127.0.0.1', port: info.browser_port };
  return {
    info, upstream, output, dir,
    /** Open the web app at `p` as a browser on the fixture's address. */
    open(p, opts = {}) { return openApp({ origin: ORIGIN, upstream, path: p, jar: opts.jar || new CookieJar(), ...opts }); },
    ui() { return uiSocket(info.ui_socket); },
    async stop() {
      if (!exited) {
        const gone = new Promise((r) => child.once('exit', r));
        child.kill('SIGTERM');
        await Promise.race([gone, new Promise((r) => setTimeout(r, 10000))]);
        if (!exited) child.kill('SIGKILL');
      }
      fs.rmSync(dir, { recursive: true, force: true });
    },
  };
}

/** Newline-delimited JSON client for the receiver's local UI socket: acts as the TV app. */
export function uiSocket(file) {
  const sock = net.connect(file);
  const lines = [];
  const waiters = [];
  let buf = '';
  let id = 0;
  sock.on('data', (d) => {
    buf += d;
    let i;
    while ((i = buf.indexOf('\n')) >= 0) {
      const line = buf.slice(0, i); buf = buf.slice(i + 1);
      let msg; try { msg = JSON.parse(line); } catch { continue; }
      lines.push(msg);
      for (const w of [...waiters]) if (w.test(msg)) { waiters.splice(waiters.indexOf(w), 1); clearTimeout(w.timer); w.resolve(msg); }
    }
  });
  const waitFor_ = (fn, ms = 15000) => {
    const hit = lines.find(fn);
    if (hit) return Promise.resolve(hit);
    return new Promise((resolve, reject) => {
      const w = { test: fn, resolve };
      w.timer = setTimeout(() => { waiters.splice(waiters.indexOf(w), 1); reject(new Error('UI socket: timed out')); }, ms);
      waiters.push(w);
    });
  };
  return {
    lines,
    waitFor: waitFor_,
    async call(command, args = {}) {
      const n = ++id;
      sock.write(JSON.stringify({ id: n, command, ...args }) + '\n');
      const r = await waitFor_((m) => m.id === n);
      if (!r.ok) throw new Error(`${command}: ${JSON.stringify(r.error)}`);
      return r.result;
    },
    close() { sock.destroy(); },
  };
}
