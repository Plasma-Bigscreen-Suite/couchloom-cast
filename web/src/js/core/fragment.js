// Hand-off links carry their payload in the URL fragment, which browsers never send to a server.
// The fragment is read once, removed from the address bar with history.replaceState before the
// app makes any request, and parsed locally with strict bounds. Nothing in it is a credential the
// browser keeps: an invite or pairing offer is spent by the receiver on first use.
//
//   /cast#u=<percent-encoded link>[&a=queue]   from the Cast to Couchloom Shortcut
//   /pair#v=1&tv=<tv_id>&pin=<pin>&o=<offer>   from the TV's pairing QR (T03)
//   /g#i=<invite>                              from the TV's guest QR (T04)

import { normalizeUrl, extractUrls, MAX_TEXT_LENGTH } from './urls.js';

export const MAX_FRAGMENT_LENGTH = 6144;
const MAX_KEYS = 8;
const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;
// Shapes from couchloom_protocol.schemas: offer and invite tokens are 16-128 base64url
// characters, the pin is a 43-64 character base64url SPKI hash.
const TOKENISH = /^[A-Za-z0-9_-]{16,128}$/;
const PIN = /^[A-Za-z0-9_-]{43,64}$/;

/** Parse "a=1&b=2" with bounds. Returns null when the fragment is oversized or malformed. */
export function parseFragmentParams(fragment) {
  if (typeof fragment !== 'string') return null;
  let f = fragment.startsWith('#') ? fragment.slice(1) : fragment;
  if (f.length === 0) return new Map();
  if (f.length > MAX_FRAGMENT_LENGTH) return null;
  const out = new Map();
  const parts = f.split('&');
  if (parts.length > MAX_KEYS) return null;
  for (const part of parts) {
    if (!part) continue;
    const eq = part.indexOf('=');
    const k = eq < 0 ? part : part.slice(0, eq);
    const v = eq < 0 ? '' : part.slice(eq + 1);
    if (!/^[a-z]{1,8}$/.test(k) || out.has(k)) return null;
    let dv;
    // Not form encoding: a literal "+" stays a "+" (links often carry one in their query).
    try { dv = decodeURIComponent(v); } catch { return null; }
    out.set(k, dv);
  }
  return out;
}

/** Interpret a hand-off for a given path. Pure; does not touch the location. */
export function interpretHandoff(pathname, fragment) {
  const path = (pathname || '/').replace(/\/+$/, '') || '/';
  const empty = !fragment || fragment === '#';
  if (path === '/cast') {
    if (empty) return { kind: 'cast', url: null };
    const p = parseFragmentParams(fragment);
    if (!p) return { kind: 'cast', url: null, error: 'too_long' };
    const raw = p.get('u') || '';
    if (raw.length > MAX_TEXT_LENGTH) return { kind: 'cast', url: null, error: 'too_long' };
    const action = p.get('a') === 'queue' ? 'queue' : null;
    const direct = normalizeUrl(raw);
    if (direct) return { kind: 'cast', url: direct, action };
    // Shared text with a link inside it ("Watch this https://youtu.be/... !")
    const found = extractUrls(raw);
    if (found.length === 1) return { kind: 'cast', url: found[0], action };
    if (found.length > 1) return { kind: 'cast', url: null, choices: found, action };
    return { kind: 'cast', url: null, action, error: raw ? 'no_link' : undefined };
  }
  if (path === '/pair') {
    if (empty) return { kind: 'pair', offer: null };
    const p = parseFragmentParams(fragment);
    if (!p) return { kind: 'pair', offer: null, error: 'invalid' };
    const v = p.get('v'), tv = p.get('tv'), pin = p.get('pin'), o = p.get('o');
    if (v !== '1') return { kind: 'pair', offer: null, error: 'version' };
    if (!tv || !UUID.test(tv) || !o || !TOKENISH.test(o) || (pin && !PIN.test(pin))) {
      return { kind: 'pair', offer: null, error: 'invalid' };
    }
    return { kind: 'pair', offer: { tv_id: tv.toLowerCase(), pin: pin || null, offer: o } };
  }
  if (path === '/g') {
    if (empty) return { kind: 'guest', invite: null };
    const p = parseFragmentParams(fragment);
    const i = p && p.get('i');
    if (!i || !TOKENISH.test(i)) return { kind: 'guest', invite: null, error: 'invalid' };
    return { kind: 'guest', invite: i };
  }
  return { kind: 'none' };
}

/**
 * Read and strip the fragment from the live location. Must run before the app issues any
 * request. The fragment is removed first, then parsed from a local copy.
 */
export function captureHandoff(loc, hist) {
  const fragment = loc.hash || '';
  if (fragment) {
    // Keep path and query; drop the fragment from the address bar and session history.
    hist.replaceState(hist.state, '', loc.pathname + loc.search);
  }
  return interpretHandoff(loc.pathname, fragment);
}
