// Service worker voor de PWA.
// Bewust minimaal: er wordt GEEN data of API-antwoord gecachet (je wilt nooit oude cijfers zien).
// Alleen als de server onbereikbaar is, tonen we een offline-pagina i.p.v. een browserfout.
const CACHE = 'dashboard-offline-{{ version }}';
const OFFLINE_FILES = ['/offline', '{{ offline_css }}', '{{ icon }}'];

self.addEventListener('install', event => {
    event.waitUntil(caches.open(CACHE).then(cache => cache.addAll(OFFLINE_FILES)));
    self.skipWaiting();
});

self.addEventListener('activate', event => {
    // Oude versies van de offline-cache opruimen
    event.waitUntil(caches.keys().then(keys =>
        Promise.all(keys.filter(k => k.startsWith('dashboard-offline-') && k !== CACHE).map(k => caches.delete(k)))
    ).then(() => self.clients.claim()));
});

self.addEventListener('fetch', event => {
    const req = event.request;
    // Alleen paginanavigatie; al de rest (API, CSS, JS) gaat gewoon naar het netwerk
    if (req.mode !== 'navigate') return;
    event.respondWith(fetch(req).catch(() => caches.match('/offline')));
});
