/* ClearCheck caches public static files only, never reports or billing data. */
const CACHE_NAME = "clearcheck-render-shell-v2";
const SHELL_ASSETS = ["/", "/manifest.webmanifest", "/icon.svg", "/icon-maskable.svg"];
const PAGE_PATHS = new Set(["/", "/index.html", "/clearcheck", "/governance", "/settlement", "/provenance", "/custody", "/edge", "/musicguard", "/custos"]);
const NETWORK_ONLY_PREFIXES = ["/api", "/risk", "/health", "/billing", "/v1", "/docs", "/redoc", "/openapi.json"];

self.addEventListener("install", (event) => {
  event.waitUntil(caches.open(CACHE_NAME).then((cache) => cache.addAll(SHELL_ASSETS)).then(() => self.skipWaiting()));
});

self.addEventListener("activate", (event) => {
  event.waitUntil(caches.keys().then((keys) => Promise.all(
    keys.filter((key) => key.startsWith("clearcheck-") || key.startsWith("arkheia-dve-shell-"))
      .filter((key) => key !== CACHE_NAME).map((key) => caches.delete(key))
  )).then(() => self.clients.claim()));
});

self.addEventListener("fetch", (event) => {
  const request = event.request;
  if (request.method !== "GET") return;
  const url = new URL(request.url);
  if (url.origin !== self.location.origin || url.search) return;
  if (NETWORK_ONLY_PREFIXES.some((prefix) => url.pathname === prefix || url.pathname.startsWith(prefix + "/"))) return;
  if (request.mode === "navigate" && PAGE_PATHS.has(url.pathname)) {
    event.respondWith(fetch(request).then((response) => {
      if (response.ok && response.headers.get("content-type")?.includes("text/html")) {
        const copy = response.clone();
        caches.open(CACHE_NAME).then((cache) => cache.put("/", copy));
      }
      return response;
    }).catch(() => caches.match("/")));
    return;
  }
  if (!url.pathname.startsWith("/assets/") && !SHELL_ASSETS.includes(url.pathname)) return;
  event.respondWith(caches.match(request).then((cached) => cached || fetch(request).then((response) => {
    if (response.ok && response.type === "basic") {
      const copy = response.clone();
      caches.open(CACHE_NAME).then((cache) => cache.put(request, copy));
    }
    return response;
  })));
});
