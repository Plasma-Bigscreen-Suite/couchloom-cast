// What this browser can honestly do. Used to show only supported functions.

export function detectPlatform(nav = globalThis.navigator, mm = globalThis.matchMedia) {
  const ua = (nav && nav.userAgent) || '';
  const touchMac = /Macintosh/.test(ua) && nav && nav.maxTouchPoints > 1;
  const ios = /iPhone|iPad|iPod/.test(ua) || touchMac;
  const ipad = /iPad/.test(ua) || touchMac;
  const android = /Android/.test(ua);
  const standalone = !!((mm && mm('(display-mode: standalone)').matches) || (nav && nav.standalone));
  const clipboardRead = !!(nav && nav.clipboard && typeof nav.clipboard.readText === 'function');
  return {
    ios, ipad, android, standalone, clipboardRead,
    kind: ios ? 'ios' : android ? 'android' : 'desktop',
    pairPlatform: ios ? 'ios' : 'web',
  };
}

export function defaultDeviceName(p) {
  if (p.ipad) return 'iPad';
  if (p.ios) return 'iPhone';
  if (p.android) return 'Android phone';
  return 'Web browser';
}
