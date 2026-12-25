/* YT Studio service worker — app-shell cache for static files only.
   API calls and downloads always go to the network. */
const CACHE = 'yt-studio-shell-v2';
const SHELL = ['/', '/static/css/style.css', '/static/js/app.js', '/static/icon.svg', '/manifest.webmanifest'];

self.addEventListener('install', (event) => {
    event.waitUntil(caches.open(CACHE).then((c) => c.addAll(SHELL)).catch(() => {}));
    self.skipWaiting();
});

self.addEventListener('activate', (event) => {
    event.waitUntil(
        caches.keys().then((keys) => Promise.all(keys.filter((k) => k !== CACHE).map((k) => caches.delete(k))))
            .then(() => self.clients.claim())
    );
});

self.addEventListener('fetch', (event) => {
    const req = event.request;
    if (req.method !== 'GET') return;
    const url = new URL(req.url);
    if (url.origin !== self.location.origin) return;
    if (url.pathname.startsWith('/api/') || url.pathname === '/sw.js') return; // network only

    // Static assets: cache-first, refresh in background
    if (url.pathname.startsWith('/static/') || url.pathname === '/manifest.webmanifest') {
        event.respondWith(
            caches.match(req).then((cached) => {
                const network = fetch(req).then((res) => {
                    if (res && res.ok) caches.open(CACHE).then((c) => c.put(req, res.clone()));
                    return res;
                }).catch(() => cached);
                return cached || network;
            })
        );
        return;
    }

    // Page navigation: network first, fall back to cached shell when offline
    if (req.mode === 'navigate') {
        event.respondWith(
            fetch(req).catch(() => caches.match('/'))
        );
    }
});
