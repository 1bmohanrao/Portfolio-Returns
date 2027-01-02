// Keeps the app working offline: every file is cached on first use and served from the phone afterwards.
const CACHE = 'returns-202701020722';
self.addEventListener('install', e => { self.skipWaiting(); e.waitUntil(caches.open(CACHE).then(c => c.addAll(["./", "index.html", "full.html", "phone.js?v=202701020722", "manifest.webmanifest", "icon-180.png", "icon-512.png", "py/lots.py", "py/irr.py", "py/tax.py", "py/deals.py", "py/engine.py", "py/api.py", "py/trades.py", "py/prices.py", "py/risk.py", "vendor/pdf.worker.min.mjs", "vendor/LICENSE", "vendor/pdf.min.mjs", "pyodide/pyodide.asm.wasm", "pyodide/pyodide-lock.json", "pyodide/pyodide.js", "pyodide/pyodide.asm.js", "pyodide/python_stdlib.zip"]))); });
self.addEventListener('activate', e => e.waitUntil(caches.keys().then(ks => Promise.all(ks.filter(k => k !== CACHE).map(k => caches.delete(k)))).then(() => self.clients.claim())));
self.addEventListener('fetch', e => {
  const u = new URL(e.request.url);
  if (e.request.method !== 'GET' || u.origin !== location.origin) return;
  // pages: newest from the site when online (so updates show at once), the saved copy when offline
  if (e.request.mode === 'navigate' || u.pathname.includes('/deals/')) {
    e.respondWith(caches.open(CACHE).then(c => fetch(e.request).then(r => { if (r.ok) c.put(e.request, r.clone()); return r; })
      .catch(() => c.match(e.request, { ignoreSearch: true }))));
    return;
  }
  e.respondWith(caches.open(CACHE).then(c => c.match(e.request, { ignoreSearch: true }).then(hit => hit || fetch(e.request).then(r => { if (r.ok) c.put(e.request, r.clone()); return r; }))));
});
