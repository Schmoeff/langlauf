// Offline-Speicher für die Langlauf-App.
// Seite und Loipendaten: zuerst frisch aus dem Netz, ohne Netz die zuletzt gespeicherte Version.
// Bibliotheken und Schriften: aus dem Speicher (ändern sich nie).
const CACHE = "langlauf-v1";
const CORE = ["./", "index.html", "manifest.webmanifest", "data/areas.json", "data/status.json", "data/routes.json",
              "icons/icon-192.png", "icons/apple-touch-icon.png"];

self.addEventListener("install", e => {
  e.waitUntil(caches.open(CACHE).then(c => Promise.allSettled(CORE.map(u => c.add(u)))).then(() => self.skipWaiting()));
});
self.addEventListener("activate", e => {
  e.waitUntil(caches.keys().then(ks => Promise.all(ks.filter(k => k !== CACHE).map(k => caches.delete(k))))
    .then(() => self.clients.claim()));
});

const STATIC = /^https:\/\/(cdnjs\.cloudflare\.com|fonts\.googleapis\.com|fonts\.gstatic\.com)\//;
async function networkFirst(req) {
  const c = await caches.open(CACHE);
  try {
    const r = await fetch(req);
    if (r.ok) await c.put(req.url.split("?")[0], r.clone());
    return r;
  } catch (err) {
    const hit = await c.match(req.url.split("?")[0]) || (req.mode === "navigate" && await c.match("index.html"));
    if (hit) return hit;
    throw err;
  }
}
async function cacheFirst(req) {
  const c = await caches.open(CACHE);
  const hit = await c.match(req);
  if (hit) return hit;
  const r = await fetch(req);
  if (r.ok || r.type === "opaque") await c.put(req, r.clone());
  return r;
}
self.addEventListener("fetch", e => {
  const req = e.request;
  if (req.method !== "GET") return;
  const url = new URL(req.url);
  if (url.origin === location.origin) e.respondWith(networkFirst(req));
  else if (STATIC.test(req.url)) e.respondWith(cacheFirst(req));
  else if (url.hostname === "api.open-meteo.com") e.respondWith(networkFirst(req));
  // Kartenbilder (swisstopo) laufen normal übers Netz
});
