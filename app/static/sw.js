/* Service worker for the Task Manager PWA.
   - Static assets: network-first with cache fallback (always fresh when online).
   - Page navigations: network-first; on failure, fall back to the cached
     public login shell for / and /login, otherwise a friendly offline page.
   - Task pages are NEVER cached (they contain private data). */
const CACHE = "tm-shell-v1";
const CORE = [
  "/static/style.css",
  "/static/app.js",
  "/static/manifest.webmanifest",
  "/static/offline.html",
  "/static/icons/icon-192.png",
  "/static/icons/icon-512.png",
  "/static/icons/maskable-512.png",
  "/static/icons/apple-touch-icon.png",
  "/login",
];

self.addEventListener("install", (event) => {
  event.waitUntil(
    caches.open(CACHE).then((c) => c.addAll(CORE)).then(() => self.skipWaiting())
  );
});

self.addEventListener("activate", (event) => {
  event.waitUntil(
    caches.keys()
      .then((keys) => Promise.all(keys.filter((k) => k !== CACHE).map((k) => caches.delete(k))))
      .then(() => self.clients.claim())
  );
});

self.addEventListener("fetch", (event) => {
  const url = new URL(event.request.url);
  if (event.request.method !== "GET" || url.origin !== self.location.origin) return;

  if (url.pathname.startsWith("/static/")) {
    // network-first, cache fallback
    event.respondWith(
      fetch(event.request)
        .then((res) => {
          const copy = res.clone();
          caches.open(CACHE).then((c) => c.put(event.request, copy));
          return res;
        })
        .catch(() => caches.match(event.request))
    );
    return;
  }

  if (event.request.mode === "navigate") {
    event.respondWith(
      fetch(event.request).catch(() => {
        if (url.pathname === "/" || url.pathname === "/login") {
          return caches.match("/login");
        }
        return caches.match("/static/offline.html");
      })
    );
  }
});
