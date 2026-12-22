// /api/v1 client. Authentication is the receiver's Secure, HttpOnly, SameSite=Strict cookie,
// which script never sees. Every state-changing request carries the CSRF value that
// GET /api/v1/session returns, in the X-Couchloom-CSRF header. Requests are same-origin only.

export const CSRF_HEADER = 'X-Couchloom-CSRF'; // couchloom_protocol.constants.CSRF_HEADER
const UNSAFE = new Set(['POST', 'PUT', 'PATCH', 'DELETE']);

export class ApiError extends Error {
  constructor(code, message, status = 0, body = null) {
    super(message || code);
    this.name = 'ApiError';
    this.code = code;
    this.status = status;
    this.body = body;
  }
  /** True when the receiver may or may not have acted on the request. */
  get uncertain() { return this.code === 'network' || this.code === 'timeout' || this.status >= 500; }
}

/**
 * @param {object} opts
 * @param {Function} opts.fetch  fetch implementation (window.fetch in the browser)
 * @param {string} [opts.base]   '' for same origin
 * @param {number} [opts.timeoutMs]
 */
export function createApi({ fetch: f, base = '', timeoutMs = 15000 } = {}) {
  let csrf = null;
  let session = null;
  let sessionPromise = null;

  async function raw(method, path, { body, headers = {}, timeout = timeoutMs, signal, rawBody } = {}) {
    if (!path.startsWith('/api/v1/')) throw new ApiError('invalid_request', 'Not an API path');
    const ctrl = new AbortController();
    const timer = timeout ? setTimeout(() => ctrl.abort(new DOMException('timeout', 'TimeoutError')), timeout) : null;
    const onAbort = () => ctrl.abort(signal.reason);
    if (signal) { if (signal.aborted) ctrl.abort(signal.reason); else signal.addEventListener('abort', onAbort, { once: true }); }
    const h = { Accept: 'application/json', ...headers };
    if (UNSAFE.has(method) && csrf) h[CSRF_HEADER] = csrf;
    let payload;
    if (rawBody !== undefined) payload = rawBody;
    else if (body !== undefined) { h['Content-Type'] = 'application/json'; payload = JSON.stringify(body); }
    let res;
    try {
      res = await f(base + path, {
        method, headers: h, body: payload, credentials: 'same-origin', cache: 'no-store',
        redirect: 'error', referrerPolicy: 'no-referrer', signal: ctrl.signal,
      });
    } catch (e) {
      if (signal && signal.aborted) throw new ApiError('aborted', 'Canceled');
      const timedOut = ctrl.signal.aborted;
      throw new ApiError(timedOut ? 'timeout' : 'network', timedOut ? 'The TV did not answer in time' : 'Could not reach the TV');
    } finally {
      if (timer) clearTimeout(timer);
      if (signal) signal.removeEventListener('abort', onAbort);
    }
    let data = null;
    const text = await res.text().catch(() => '');
    if (text) { try { data = JSON.parse(text); } catch { data = null; } }
    if (!res.ok || (data && data.ok === false)) {
      const err = (data && data.error) || {};
      const code = err.code || statusCode(res.status);
      throw new ApiError(code, err.message || res.statusText || code, res.status, data);
    }
    return data;
  }

  async function loadSession(force = false) {
    if (session && !force) return session;
    if (sessionPromise && !force) return sessionPromise;
    sessionPromise = (async () => {
      try {
        const s = await raw('GET', '/api/v1/session');
        session = s;
        csrf = (s && s.csrf) || null;
        return s;
      } catch (e) {
        if (e.code === 'unauthorized' || e.status === 401) { session = null; csrf = null; return null; }
        throw e;
      } finally { sessionPromise = null; }
    })();
    return sessionPromise;
  }

  async function request(method, path, opts = {}) {
    if (UNSAFE.has(method) && !csrf && !opts.noSession) await loadSession().catch(() => null);
    try {
      return await raw(method, path, opts);
    } catch (e) {
      // A rejected CSRF value means the receiver did not act: refresh it once and retry.
      const csrfRejected = e.status === 403 && e.code === 'forbidden' &&
        ((e.body && e.body.error && e.body.error.reason === 'csrf') || /csrf/i.test(e.message || ''));
      if (UNSAFE.has(method) && csrfRejected && !opts._retried) {
        await loadSession(true);
        return raw(method, path, { ...opts, _retried: true });
      }
      if (e.status === 401 || e.code === 'unauthorized') { session = null; csrf = null; }
      throw e;
    }
  }

  return {
    request,
    get: (p, o) => request('GET', p, o),
    post: (p, body, o = {}) => request('POST', p, { ...o, body }),
    put: (p, body, o = {}) => request('PUT', p, { ...o, body }),
    del: (p, o) => request('DELETE', p, o),
    loadSession,
    forget() { session = null; csrf = null; },
    get session() { return session; },
    get csrf() { return csrf; },
  };
}

function statusCode(status) {
  switch (status) {
    case 400: return 'invalid_request';
    case 401: return 'unauthorized';
    case 403: return 'forbidden';
    case 404: return 'not_found';
    case 409: return 'conflict';
    case 410: return 'expired';
    case 413: return 'too_large';
    case 429: return 'rate_limited';
    case 501: return 'unsupported';
    case 503: return 'unavailable';
    default: return status >= 500 ? 'internal' : 'invalid_request';
  }
}

/** Human message for an error code from the contract's list. */
export function errorMessage(e) {
  const code = e && e.code;
  switch (code) {
    case 'network': return 'Could not reach the TV. Check that this phone is on the same network.';
    case 'timeout': return 'The TV did not answer in time.';
    case 'unauthorized': return 'This browser is not paired with the TV any more.';
    case 'forbidden': return 'The TV does not allow this from your phone.';
    case 'not_found': return 'That is no longer on the TV.';
    case 'conflict': return 'The TV changed while you were sending. Check and try again.';
    case 'stale_revision': return 'The queue changed on the TV. Showing the latest order.';
    case 'rate_limited': return 'Too many tries. Wait a minute and try again.';
    case 'expired': return 'This has expired.';
    case 'unavailable': return 'The TV cannot do this right now.';
    case 'unsupported': return 'The current player does not support this.';
    case 'too_large': return 'The TV does not have room for this file.';
    case 'invalid_request': return (e.message && e.message !== code) ? e.message : 'The TV could not use that.';
    default: return 'Something went wrong on the TV.';
  }
}
