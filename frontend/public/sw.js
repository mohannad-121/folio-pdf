/* AM PDF Editor service worker.
 *
 * - Hashed build assets (/assets/*) are cache-first: their names change whenever their content does.
 * - Page navigations are network-first; the last good index.html is the offline fallback (app shell).
 * - /api/* is never cached or intercepted (documents, auth and billing must always be live).
 * - Web Share Target: POST /share-target (multipart, field "file") is handled here. The shared files
 *   are stashed in IndexedDB ("folio-inbox") and the app is opened at /capture/received, which
 *   uploads them and opens the viewer.
 * - A new version waits until the page posts {type: "SKIP_WAITING"} (the "Update available" toast).
 *
 * Bump VERSION when this file's caching rules change; asset caches are pruned on activate.
 */
'use strict'

const VERSION = 'v2'
const SHELL_CACHE = `folio-shell-${VERSION}`
const ASSET_CACHE = `folio-assets-${VERSION}`
const STATIC_CACHE = `folio-static-${VERSION}`
const CURRENT = new Set([SHELL_CACHE, ASSET_CACHE, STATIC_CACHE])
const SHELL_URL = '/index.html'
const PRECACHE = ['/manifest.webmanifest', '/favicon.ico', '/logo.png', '/icons/icon-192.png', '/icons/icon-512.png', '/icons/maskable-192.png']
const MAX_ASSETS = 160
const MAX_STATIC = 60

const INBOX_DB = 'folio-inbox'
const INBOX_STORE = 'items'
const MAX_SHARE_BYTES = 200 * 1024 * 1024

const OFFLINE_HTML = `<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Offline - AM PDF Editor</title><style>
:root{color-scheme:light dark;--bg:#fafafa;--fg:#111827;--muted:#6b7280;--brand:#355cff}
@media (prefers-color-scheme:dark){:root{--bg:#0a0a0f;--fg:#f3f4f6;--muted:#9ca3af}}
body{margin:0;min-height:100vh;display:grid;place-items:center;background:var(--bg);color:var(--fg);font:16px/1.5 system-ui,sans-serif;padding:24px;box-sizing:border-box}
main{max-width:28rem;text-align:center}h1{font-size:1.4rem;margin:0 0 .5rem}p{color:var(--muted);margin:0 0 1.25rem}
button{font:inherit;font-weight:600;background:var(--brand);color:#fff;border:0;border-radius:12px;padding:.75rem 1.5rem;min-height:48px;cursor:pointer}
</style></head><body><main><h1>You are offline</h1><p>AM PDF Editor needs a connection to its server to open this page. Check your network and try again.</p>
<button onclick="location.reload()">Try again</button></main></body></html>`

// ---- lifecycle ---------------------------------------------------------------------------------

self.addEventListener('install', (event) => {
  event.waitUntil(
    (async () => {
      const shell = await caches.open(SHELL_CACHE)
      try {
        const res = await fetch(new Request('/', { cache: 'reload', credentials: 'same-origin' }))
        if (isHtml(res)) await shell.put(SHELL_URL, res)
      } catch {
        /* offline during install: the shell is cached on the next navigation */
      }
      const statics = await caches.open(STATIC_CACHE)
      await Promise.all(
        PRECACHE.map((url) =>
          fetch(new Request(url, { cache: 'reload' }))
            .then((r) => (r.ok ? statics.put(url, r) : undefined))
            .catch(() => undefined),
        ),
      )
    })(),
  )
})

self.addEventListener('activate', (event) => {
  event.waitUntil(
    (async () => {
      const names = await caches.keys()
      await Promise.all(names.filter((n) => n.startsWith('folio-') && !CURRENT.has(n)).map((n) => caches.delete(n)))
      if (self.registration.navigationPreload) {
        try {
          await self.registration.navigationPreload.enable()
        } catch {
          /* unsupported */
        }
      }
      await self.clients.claim()
    })(),
  )
})

self.addEventListener('message', (event) => {
  const data = event.data
  if (!data || typeof data !== 'object') return
  if (data.type === 'SKIP_WAITING') self.skipWaiting()
  else if (data.type === 'GET_VERSION' && event.ports && event.ports[0]) event.ports[0].postMessage({ version: VERSION })
})

// ---- fetch routing -----------------------------------------------------------------------------

self.addEventListener('fetch', (event) => {
  const req = event.request
  const url = new URL(req.url)
  const sameOrigin = url.origin === self.location.origin

  if (sameOrigin && url.pathname === '/share-target' && req.method === 'POST') {
    event.respondWith(receiveShare(req))
    return
  }
  if (req.method !== 'GET') return
  if (sameOrigin && (url.pathname.startsWith('/api/') || url.pathname === '/api')) return // never cached
  if (req.headers.has('range')) return // media/PDF range requests go straight to the network

  if (req.mode === 'navigate' && sameOrigin) {
    event.respondWith(networkFirstShell(event))
    return
  }
  if (sameOrigin && url.pathname.startsWith('/assets/')) {
    event.respondWith(cacheFirst(req, ASSET_CACHE, MAX_ASSETS))
    return
  }
  if (sameOrigin && url.pathname !== '/sw.js') {
    event.respondWith(staleWhileRevalidate(req, STATIC_CACHE, MAX_STATIC))
    return
  }
  if (url.hostname === 'fonts.googleapis.com' || url.hostname === 'fonts.gstatic.com') {
    event.respondWith(staleWhileRevalidate(req, STATIC_CACHE, MAX_STATIC))
  }
})

function isHtml(res) {
  return !!res && res.ok && res.type !== 'opaqueredirect' && (res.headers.get('content-type') || '').includes('text/html')
}

async function networkFirstShell(event) {
  const cache = await caches.open(SHELL_CACHE)
  try {
    const preloaded = event.preloadResponse ? await event.preloadResponse : undefined
    const res = preloaded || (await fetch(event.request))
    // Every route is the SPA's index.html; keep the latest copy as the offline shell.
    if (isHtml(res) && !res.redirected) await cache.put(SHELL_URL, res.clone())
    return res
  } catch {
    const cached = await cache.match(SHELL_URL)
    if (cached) return cached
    return new Response(OFFLINE_HTML, { status: 503, headers: { 'Content-Type': 'text/html; charset=utf-8' } })
  }
}

async function cacheFirst(req, cacheName, max) {
  const cache = await caches.open(cacheName)
  const hit = await cache.match(req)
  if (hit) return hit
  const res = await fetch(req)
  if (res.ok && res.type === 'basic') {
    await cache.put(req, res.clone())
    void trim(cache, max)
  }
  return res
}

async function staleWhileRevalidate(req, cacheName, max) {
  const cache = await caches.open(cacheName)
  const hit = await cache.match(req)
  const network = fetch(req)
    .then(async (res) => {
      if (res.ok && (res.type === 'basic' || res.type === 'cors')) {
        await cache.put(req, res.clone())
        void trim(cache, max)
      }
      return res
    })
    .catch(() => undefined)
  if (hit) return hit
  const res = await network
  return res || new Response('', { status: 504, statusText: 'Offline' })
}

/** Keep at most `max` entries (oldest inserted first out). */
async function trim(cache, max) {
  try {
    const keys = await cache.keys()
    for (let i = 0; i < keys.length - max; i++) await cache.delete(keys[i])
  } catch {
    /* best effort */
  }
}

// ---- Web Share Target --------------------------------------------------------------------------

function openInbox() {
  return new Promise((resolve, reject) => {
    const open = indexedDB.open(INBOX_DB, 1)
    open.onupgradeneeded = () => {
      const db = open.result
      if (!db.objectStoreNames.contains(INBOX_STORE)) db.createObjectStore(INBOX_STORE, { keyPath: 'id' })
    }
    open.onsuccess = () => resolve(open.result)
    open.onerror = () => reject(open.error)
  })
}

function putAll(db, records) {
  return new Promise((resolve, reject) => {
    const tx = db.transaction(INBOX_STORE, 'readwrite')
    const store = tx.objectStore(INBOX_STORE)
    for (const r of records) store.put(r)
    tx.oncomplete = () => resolve()
    tx.onerror = () => reject(tx.error)
    tx.onabort = () => reject(tx.error)
  })
}

function randomId() {
  const a = new Uint8Array(16)
  self.crypto.getRandomValues(a)
  return Array.from(a, (b) => b.toString(16).padStart(2, '0')).join('')
}

async function receiveShare(req) {
  const batch = randomId()
  try {
    const form = await req.formData()
    const files = form.getAll('file').filter((f) => f && typeof f === 'object' && 'size' in f)
    let total = 0
    const records = []
    const now = Date.now()
    for (const f of files.slice(0, 20)) {
      total += f.size
      if (total > MAX_SHARE_BYTES) break
      records.push({ id: randomId(), batch, kind: 'file', name: f.name || 'shared-file', type: f.type || '', blob: f, at: now })
    }
    const pick = (k) => {
      const v = form.get(k)
      return typeof v === 'string' ? v.slice(0, 4000) : ''
    }
    const link = pick('url') || (pick('text').match(/https?:\/\/\S+/) || [''])[0]
    if (!records.length && (link || pick('text'))) {
      records.push({ id: randomId(), batch, kind: 'link', name: pick('title') || 'Shared link', url: link, text: pick('text'), at: now })
    }
    if (records.length) {
      const db = await openInbox()
      try {
        await putAll(db, records)
      } finally {
        db.close()
      }
    }
    return Response.redirect(`/capture/received?batch=${batch}${records.length ? '' : '&empty=1'}`, 303)
  } catch {
    return Response.redirect('/capture/received?error=share', 303)
  }
}
