#!/usr/bin/env node
// Check a Couchloom Cast browser deployment from the outside, the way a phone sees it.
//
//   node web/tools/check-deploy.mjs https://cast.example.net
//
// Checks:
//   1. TLS: the certificate chains to a CA this machine trusts and matches the host name.
//      Uses Node's default trust store. There is no option to skip verification, on purpose.
//   2. Origin: GET /api/v1/info answers through the proxy and its browser_origin equals the address
//      you typed (scheme, host and port), so the receiver's exact Origin/Host check will pass.
//   3. Headers: the app page is HTML with a Content-Security-Policy, nosniff and no-referrer; HSTS
//      is reported (recommended, not required). Deep links such as /remote fall back to the app.
//   4. Cookies: every Set-Cookie seen is Secure, HttpOnly, SameSite=Strict, Path=/ and has no
//      Domain (the __Host- rules). The session cookie is only issued after pairing, so before that
//      it is reported as not observable.
//   5. WebSocket: an upgrade to /api/v1/events reaches the receiver (101, or the receiver's own 401
//      for an unpaired client). A 400/404/502 or a plain HTML error means the proxy dropped Upgrade.
//   6. Mixed content: the page and its scripts reference no http:// or ws:// resources.
//
// Exit code 0 when every required check passes, 1 otherwise. Prints no cookies or tokens.

import https from 'node:https';
import tls from 'node:tls';
import net from 'node:net';
import crypto from 'node:crypto';

const args = process.argv.slice(2);
if (!args[0] || args[0] === '--help') {
  console.log('Usage: node web/tools/check-deploy.mjs https://<your Couchloom Cast address>');
  process.exit(args[0] ? 0 : 2);
}
let base;
try { base = new URL(args[0]); } catch { console.error('Not a URL:', args[0]); process.exit(2); }
if (base.protocol !== 'https:') { console.error('The address must start with https:// (phones refuse the app otherwise).'); process.exit(2); }
const origin = base.origin;
const TIMEOUT = 10000;

const results = [];
const pass = (name, detail = '') => results.push({ ok: true, name, detail });
const fail = (name, detail) => results.push({ ok: false, name, detail });
const note = (name, detail) => results.push({ ok: null, name, detail });

function get(path, { headers = {}, method = 'GET' } = {}) {
  return new Promise((resolve, reject) => {
    const req = https.request(new URL(path, origin), { method, headers: { 'User-Agent': 'couchloom-check-deploy', ...headers }, timeout: TIMEOUT }, (res) => {
      const chunks = [];
      res.on('data', (c) => chunks.push(c));
      res.on('end', () => resolve({ status: res.statusCode, headers: res.headers, body: Buffer.concat(chunks).toString('utf8') }));
    });
    req.on('timeout', () => req.destroy(new Error('timed out')));
    req.on('error', reject);
    req.end();
  });
}

async function checkTls() {
  return new Promise((resolve) => {
    const port = Number(base.port || 443);
    const sock = tls.connect({ host: base.hostname, port, ...(net.isIP(base.hostname) ? {} : { servername: base.hostname }), timeout: TIMEOUT }, () => {
      const cert = sock.getPeerCertificate();
      const days = Math.floor((new Date(cert.valid_to) - Date.now()) / 86400000);
      pass('TLS certificate trusted', `issuer ${cert.issuer && (cert.issuer.O || cert.issuer.CN)}, expires in ${days} days`);
      if (days < 20) fail('Certificate renewal', `expires in ${days} days; renewal should have run by now (see web/docs/DEPLOY.md)`);
      sock.end();
      resolve(true);
    });
    sock.on('timeout', () => { fail('TLS certificate trusted', 'timed out'); sock.destroy(); resolve(false); });
    sock.on('error', (e) => {
      const network = ['ECONNREFUSED', 'ENOTFOUND', 'EHOSTUNREACH', 'ETIMEDOUT', 'ECONNRESET'].includes(e.code);
      fail(network ? 'Address reachable' : 'TLS certificate trusted', network
        ? `${e.code}: nothing answers at ${base.host}. Check local DNS and that the proxy listens on 443.`
        : `${e.code || ''} ${e.message}. Phones will refuse this address. Use a certificate from a public CA (DNS-01), not a self-signed one.`);
      resolve(false);
    });
  });
}

function checkCookies(res, where) {
  const list = [].concat(res.headers['set-cookie'] || []);
  for (const c of list) {
    const [pair, ...attrs] = c.split(';').map((x) => x.trim());
    const name = pair.split('=')[0];
    const a = attrs.map((x) => x.toLowerCase());
    const problems = [];
    if (!a.includes('secure')) problems.push('no Secure');
    if (!a.includes('httponly')) problems.push('no HttpOnly');
    if (!a.some((x) => x === 'samesite=strict')) problems.push('not SameSite=Strict');
    if (!a.some((x) => x === 'path=/')) problems.push('no Path=/');
    if (a.some((x) => x.startsWith('domain='))) problems.push('has Domain');
    if (problems.length) fail(`Cookie ${name} (${where})`, problems.join(', ')); else pass(`Cookie ${name} (${where})`, 'Secure; HttpOnly; SameSite=Strict; Path=/');
  }
  return list.length;
}

function checkWebSocket() {
  return new Promise((resolve) => {
    const key = crypto.randomBytes(16).toString('base64');
    const req = https.request(new URL('/api/v1/events', origin), {
      headers: { Connection: 'Upgrade', Upgrade: 'websocket', 'Sec-WebSocket-Version': '13', 'Sec-WebSocket-Key': key, Origin: origin, 'User-Agent': 'couchloom-check-deploy' },
      timeout: TIMEOUT,
    });
    req.on('upgrade', (res, socket) => {
      const accept = crypto.createHash('sha1').update(key + '258EAFA5-E914-47DA-95CA-C5AB0DC85B11').digest('base64');
      if (res.headers['sec-websocket-accept'] === accept) pass('WebSocket upgrade', '101 through the proxy');
      else fail('WebSocket upgrade', '101 without a valid Sec-WebSocket-Accept');
      socket.destroy();
      resolve();
    });
    req.on('response', (res) => {
      let body = '';
      res.on('data', (c) => { body += c; });
      res.on('end', () => {
        const fromReceiver = /"ok"\s*:\s*false/.test(body);
        if ((res.statusCode === 401 || res.statusCode === 403) && fromReceiver) pass('WebSocket upgrade', `reached the receiver (${res.statusCode} for an unpaired client)`);
        else fail('WebSocket upgrade', `${res.statusCode}: the proxy did not pass Upgrade/Connection headers to 127.0.0.1:8772`);
        resolve();
      });
    });
    req.on('timeout', () => { req.destroy(); fail('WebSocket upgrade', 'timed out (proxy read timeout too short?)'); resolve(); });
    req.on('error', (e) => { fail('WebSocket upgrade', e.message); resolve(); });
    req.end();
  });
}

function mixed(text, where) {
  const hits = [...text.matchAll(/(?:src|href|action|content)\s*=\s*["'](http:|ws:)\/\/[^"']+/gi), ...text.matchAll(/["'`](?:http|ws):\/\/(?!www\.w3\.org)[^"'`\s]+/g)];
  return hits.map((m) => `${where}: ${m[0].slice(0, 80)}`);
}

async function main() {
  console.log(`Checking ${origin}\n`);
  if (!(await checkTls())) return report();

  // Origin
  try {
    const r = await get('/api/v1/info');
    checkCookies(r, '/api/v1/info');
    let info = null;
    try { info = JSON.parse(r.body); } catch { /* */ }
    if (r.status !== 200 || !info) fail('Receiver reachable', `GET /api/v1/info returned ${r.status}${info ? '' : ' (not JSON: is the proxy pointing at 127.0.0.1:8772?)'}`);
    else {
      pass('Receiver reachable', `${info.name || 'TV'}, receiver ${info.version || '?'}`);
      if (!info.browser_origin) fail('Browser origin', 'browser_origin is not set on the receiver. Set it to exactly ' + origin);
      else if (info.browser_origin.replace(/\/+$/, '') !== origin) fail('Browser origin', `receiver expects ${info.browser_origin}, you are using ${origin}. They must match exactly (scheme, host, port).`);
      else pass('Browser origin', origin);
    }
  } catch (e) { fail('Receiver reachable', e.message); }

  // Headers and SPA fallback
  let html = '';
  try {
    const r = await get('/');
    html = r.body;
    checkCookies(r, '/');
    const h = r.headers;
    if (r.status !== 200 || !/text\/html/.test(h['content-type'] || '')) fail('App page', `GET / returned ${r.status} ${h['content-type'] || ''}`);
    else if (!/Couchloom Cast/.test(html)) fail('App page', 'GET / is HTML but not the Couchloom Cast app (proxying the wrong upstream?)');
    else pass('App page', 'served');
    if (h['content-security-policy'] || /http-equiv="Content-Security-Policy"/.test(html)) pass('Content-Security-Policy', h['content-security-policy'] ? 'header' : 'meta tag only (header recommended for frame-ancestors)');
    else fail('Content-Security-Policy', 'missing');
    if ((h['x-content-type-options'] || '').toLowerCase() === 'nosniff') pass('X-Content-Type-Options', 'nosniff'); else fail('X-Content-Type-Options', 'missing nosniff');
    if (/no-referrer/.test(h['referrer-policy'] || '') || /name="referrer" content="no-referrer"/.test(html)) pass('Referrer policy', 'no-referrer'); else fail('Referrer policy', 'missing');
    if (h['strict-transport-security']) pass('HSTS', h['strict-transport-security']); else note('HSTS', 'not set (recommended once the certificate renews reliably)');
    const deep = await get('/remote');
    if (deep.status === 200 && /Couchloom Cast/.test(deep.body)) pass('Deep links', '/remote falls back to the app'); else fail('Deep links', `/remote returned ${deep.status}; enable the SPA fallback (web/README.md)`);
    const sw = await get('/sw.js');
    if (sw.status === 200 && /javascript/.test(sw.headers['content-type'] || '')) pass('Service worker', `served${/no-cache|max-age=0/.test(sw.headers['cache-control'] || '') ? ', not cached' : ' (set Cache-Control: no-cache so updates apply)'}`);
    else fail('Service worker', `/sw.js returned ${sw.status} ${sw.headers['content-type'] || ''}`);
  } catch (e) { fail('App page', e.message); }

  // Cookies issued after sign-in cannot be seen without pairing.
  if (!results.some((r) => r.name.startsWith('Cookie '))) note('Session cookie', 'not observable before pairing. After pairing, check in Safari > Develop or with check-deploy on a paired Mac that __Host-couchloom is Secure, HttpOnly, SameSite=Strict.');

  await checkWebSocket();

  // Mixed content: the page and the scripts it loads.
  const issues = mixed(html, '/');
  for (const m of html.matchAll(/<script[^>]+src="([^"]+)"/g)) {
    try { const r = await get(m[1]); issues.push(...mixed(r.body, m[1])); } catch { /* reported elsewhere */ }
  }
  if (issues.length) fail('Mixed content', issues.slice(0, 5).join('\n    ')); else pass('Mixed content', 'none');

  report();
}

function report() {
  for (const r of results) console.log(`${r.ok === true ? 'PASS' : r.ok === false ? 'FAIL' : 'NOTE'}  ${r.name}${r.detail ? ` - ${r.detail}` : ''}`);
  const failed = results.filter((r) => r.ok === false).length;
  console.log(`\n${failed ? `${failed} check(s) failed.` : 'All required checks passed.'}`);
  process.exit(failed ? 1 : 0);
}

main().catch((e) => { fail('Unexpected error', e.message); report(); });
