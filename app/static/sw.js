// Majelis Muse Studio service worker: cache the app shell only.
// API/SSE/media always go to the network; never cache account data.
const CACHE = "majelis-shell-v56";
const SHELL = ["/", "/static/fonts.css", "/static/styles.css", "/static/app.js", "/static/icons.js", "/static/sessions.js", "/static/preview.js", "/static/roles.js", "/static/handoff.js", "/static/markdown.js",
  "/static/mascots.js", "/static/usage.js", "/static/views.js", "/static/palette.js",
  "/static/org.js", "/static/motion.js", "/static/voice.js", "/static/muse_power.js",
  "/static/approvals_inbox.js", "/static/matrix.js", "/static/sse.js", "/static/rooms_ui.js",
  "/static/network_ui.js", "/static/skill_center.js", "/static/agent_ops.js", "/static/chat_drop.js", "/static/desktop_webview.js", "/static/muse_network_ui.js", "/static/gemini_ui.js", "/static/manifest.webmanifest", "/static/icon.svg"];

self.addEventListener("install", (e) => {
  e.waitUntil(caches.open(CACHE).then((c) => c.addAll(SHELL)).then(() => self.skipWaiting()));
});
self.addEventListener("activate", (e) => {
  e.waitUntil(caches.keys().then((keys) =>
    Promise.all(keys.filter((k) => k !== CACHE).map((k) => caches.delete(k))))
    .then(() => self.clients.claim()));
});
self.addEventListener("fetch", (e) => {
  const url = new URL(e.request.url);
  if (
    e.request.method !== "GET"
    || url.origin !== self.location.origin
    || url.pathname.startsWith("/api/")
    || url.pathname.startsWith("/v1/")
  ) return;
  e.respondWith(fetch(e.request).then((res) => {
    if (res.ok) {
      const copy = res.clone();
      caches.open(CACHE).then((c) => c.put(e.request, copy));
    }
    return res;
  }).catch(() => caches.match(e.request)));
});
