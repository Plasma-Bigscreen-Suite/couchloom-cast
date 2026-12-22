// Link handling on the phone side. The receiver classifies and resolves; the phone only finds
// candidate http(s) links, refuses obviously unsafe ones and leaves everything else (including
// timestamps such as ?t=734 or &start=90) untouched for the receiver to interpret.

export const MAX_URL_LENGTH = 2048;
export const MAX_TEXT_LENGTH = 8192;
export const MAX_URLS = 20;

const TRAILING = /[)\]}>.,;:!?'"’”»]+$/;
const CANDIDATE = /\b(?:https?:\/\/|www\.)[^\s<>"'“”‘’«»]+/gi;

/**
 * Normalise one user- or share-supplied link. Returns a string or null.
 * Accepts http and https only, refuses embedded credentials and oversize input, adds https://
 * to a bare "www." link. Never rewrites the path, query or fragment.
 */
export function normalizeUrl(raw) {
  if (typeof raw !== 'string') return null;
  let s = raw.trim();
  if (!s || s.length > MAX_URL_LENGTH) return null;
  // A link has no spaces; text with a space in it is shared text, handled by extractUrls.
  if (/\s/.test(s)) return null;
  if (/^www\./i.test(s)) s = 'https://' + s;
  let u;
  try { u = new URL(s); } catch { return null; }
  if (u.protocol !== 'https:' && u.protocol !== 'http:') return null;
  if (u.username || u.password) return null;
  if (!u.hostname || /[\s]/.test(u.hostname)) return null;
  // A bare hostname without a dot is almost always a typo ("https://youtube"); local names
  // such as "nas.local" still have a dot. IP literals are allowed here and judged by the receiver.
  if (!u.hostname.includes('.') && !u.hostname.startsWith('[')) return null;
  const out = u.href;
  return out.length > MAX_URL_LENGTH ? null : out;
}

/** Find http(s) links in shared text, in order, without duplicates. */
export function extractUrls(text) {
  if (typeof text !== 'string') return [];
  const src = text.length > MAX_TEXT_LENGTH ? text.slice(0, MAX_TEXT_LENGTH) : text;
  const seen = new Set();
  const out = [];
  for (const m of src.matchAll(CANDIDATE)) {
    let c = m[0];
    // Trim closing punctuation, but keep a ")" that closes an opening "(" inside the link.
    while (TRAILING.test(c)) {
      const last = c[c.length - 1];
      if (last === ')' && (c.split('(').length - 1) >= (c.split(')').length - 1)) break;
      c = c.slice(0, -1);
    }
    const n = normalizeUrl(c);
    if (n && !seen.has(n)) {
      seen.add(n);
      out.push(n);
      if (out.length >= MAX_URLS) break;
    }
  }
  return out;
}

/** Short display form: host + shortened path, keeping a visible timestamp hint. */
export function displayUrl(href, max = 34) {
  let u;
  try { u = new URL(href); } catch { return href; }
  const host = u.hostname.replace(/^www\./, '');
  const rest = (u.pathname === '/' ? '' : u.pathname) + u.search;
  const full = host + rest;
  if (full.length <= max) return full;
  const t = u.searchParams.get('t') || u.searchParams.get('start');
  const tail = t ? `?t=${t}` : '';
  return `${host}/…${tail}`;
}
