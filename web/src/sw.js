// Couchloom Cast offline shell.
// Caches only the app's own static files so the Home Screen app opens without a connection and
// can say that the TV is unreachable. It never stores API responses, artwork, photos, transfers,
// downloads or anything else personal: those requests are not intercepted at all.
// Shell files are fetched network-first so an update on the receiver shows up on the next load.

const CACHE = 'couchloom-shell-v1';
const SHELL = [
  '/',
  '/index.html',
  '/manifest.webmanifest',
  '/css/app.css',
  '/icons/mark.svg',
  '/icons/icon-32.png',
  '/icons/icon-192.png',
  '/icons/icon-512.png',
  '/icons/icon-maskable-512.png',
  '/icons/apple-touch-icon.png',
  '/js/app.js',
  '/js/router.js',
  '/js/routes.js',
  '/js/core/api.js',
  '/js/core/commands.js',
  '/js/core/events.js',
  '/js/core/format.js',
  '/js/core/fragment.js',
  '/js/core/platform.js',
  '/js/core/shortcut-steps.js',
  '/js/core/urls.js',
  '/js/ui/components.js',
  '/js/ui/dom.js',
  '/js/ui/icons.js',
  '/js/screens/cast.js',
  '/js/screens/control.js',
  '/js/screens/guest.js',
  '/js/screens/more.js',
  '/js/screens/photos.js',
  '/js/screens/setup.js',
];
const SHELL_SET = new Set(SHELL);

self.addEventListener('install', (event) => {
  event.waitUntil(caches.open(CACHE).then((c) => c.addAll(SHELL.map((p) => new Request(p, { cache: 'reload' })))).then(() => self.skipWaiting()));
});

self.addEventListener('activate', (event) => {
  event.waitUntil(caches.keys().then((keys) => Promise.all(keys.filter((k) => k !== CACHE).map((k) => caches.delete(k)))).then(() => self.clients.claim()));
});

/** Should this request be served from (and saved to) the shell cache? */
function isShell(request, url) {
  if (request.method !== 'GET' || url.origin !== self.location.origin) return false;
  if (url.pathname.startsWith('/api/') || url.pathname.startsWith('/downloads/')) return false;
  return request.mode === 'navigate' || SHELL_SET.has(url.pathname);
}

self.addEventListener('fetch', (event) => {
  const request = event.request;
  const url = new URL(request.url);
  if (!isShell(request, url)) return; // the browser handles it normally; nothing is stored
  const key = request.mode === 'navigate' ? '/index.html' : url.pathname;
  event.respondWith((async () => {
    const cache = await caches.open(CACHE);
    try {
      const res = await fetch(request.mode === 'navigate' ? new Request('/index.html', { credentials: 'same-origin' }) : request);
      if (res.ok && res.type === 'basic') cache.put(key, res.clone());
      return res;
    } catch {
      const hit = await cache.match(key);
      if (hit) return hit;
      return new Response('Offline', { status: 503, headers: { 'Content-Type': 'text/plain' } });
    }
  })());
});
