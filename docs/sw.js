// The Embodied Times service worker: shows the daily push notification, and keeps the last pages and data
// so the installed app opens offline. Every same-origin GET goes to the network first; the cache is the fallback.
const CACHE = "et-v2";

self.addEventListener("install", (e) => {
  self.skipWaiting();
  // Cache the page, the latest day and the library now: the first visit's own requests happened before this worker existed.
  e.waitUntil((async () => {
    const cache = await caches.open(CACHE);
    await cache.addAll(["./", "data/index.json"]);
    await cache.add("data/library.json").catch(() => {});  // a site with no library yet still installs
    const index = await (await cache.match("data/index.json")).json();
    if (index.days?.length) await cache.add(`data/${index.days[0].date}.json`);
  })());
});

self.addEventListener("activate", (e) => {
  e.waitUntil((async () => {
    for (const key of await caches.keys()) if (key !== CACHE) await caches.delete(key);
    await self.clients.claim();
  })());
});

self.addEventListener("fetch", (e) => {
  const req = e.request;
  if (req.method !== "GET" || new URL(req.url).origin !== location.origin) return;
  e.respondWith((async () => {
    try {
      // Pages lets browsers keep a copy for 10 minutes (max-age=600): ask the server every time (a 304 is cheap), so
      // a new version shows on the next open. A page load is fetched by its URL, since its request cannot be reused.
      const res = await fetch(req.mode === "navigate" ? new Request(req.url, { credentials: "same-origin", cache: "no-cache" })
        : new Request(req, { cache: "no-cache" }));
      if (res.ok) {
        const copy = res.clone();
        e.waitUntil(caches.open(CACHE).then((c) => c.put(req, copy)));
      }
      return res;
    } catch (err) {
      // Offline. A page URL differs only in ?view, ?date, ?lang and ?open, so any cached copy of the page will do.
      const hit = await caches.match(req, { ignoreSearch: req.mode === "navigate" });
      if (hit) return hit;
      throw err;
    }
  })());
});

self.addEventListener("push", (e) => {
  const d = e.data?.json() ?? {};
  e.waitUntil(self.registration.showNotification(d.title || "The Embodied Times", {
    body: d.body, icon: d.icon, badge: d.badge, tag: d.tag, renotify: Boolean(d.tag), data: { url: d.url || "./" },
  }));
});

self.addEventListener("notificationclick", (e) => {
  e.notification.close();
  const url = new URL(e.notification.data?.url || "./", self.registration.scope).href;
  e.waitUntil((async () => {
    const open = (await self.clients.matchAll({ type: "window" })).find((c) => c.url.startsWith(self.registration.scope));
    if (!open) return self.clients.openWindow(url);
    // A browser without WindowClient.navigate gets a new window instead.
    return open.focus().then((c) => c.navigate(url)).catch(() => self.clients.openWindow(url));
  })());
});
