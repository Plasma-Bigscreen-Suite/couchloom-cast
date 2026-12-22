// The web app against the in-process mock receiver (web/tests/mock/server.mjs) on loopback.
import { createMock } from '../mock/server.mjs';
import { openApp } from './app.mjs';
import { CookieJar, rawRequest } from './net.mjs';

export async function startMock() {
  const mock = await createMock();
  const u = new URL(mock.url);
  mock.upstream = { host: u.hostname, port: Number(u.port) };
  return mock;
}

/** Sign a cookie jar in on the mock as a paired device or a guest. */
export async function mockLogin(mock, jar, role = 'device', name) {
  const res = await rawRequest(mock.upstream, { method: 'POST', path: '/__mock/login', body: Buffer.from(JSON.stringify({ role, name })) });
  jar.take(res.headers['set-cookie']);
}

/**
 * Reset the mock to a scenario, sign in as `role` ('device', 'guest' or 'none') and open `path`.
 * `snap` patches the mock's snapshot before the page loads.
 */
export async function openMockApp(mock, { role = 'device', scenario = {}, snap = null, path = '/', jar = new CookieJar(), reset = true, ...rest } = {}) {
  if (reset) mock.reset(scenario);
  if (snap) Object.assign(mock.snap(), snap);
  if (role !== 'none' && !jar.header()) await mockLogin(mock, jar, role);
  return openApp({ origin: mock.url, upstream: mock.upstream, path, jar, ...rest });
}

/** Requests the mock received, as "METHOD /path". */
export const calls = (mock, re) => mock.requestLog.map((r) => `${r.method} ${r.path}`).filter((x) => !re || re.test(x));
