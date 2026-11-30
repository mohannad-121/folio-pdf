/**
 * Device signals for the hosted website's anonymous free trial (backend/app/trial.py).
 *
 * - Device id: issued by the API (`X-AM-Device` response header + an httpOnly cookie) and mirrored
 *   here in localStorage AND IndexedDB, so clearing one store does not reset it. Sent back as the
 *   `X-AM-Device` request header: the frontend and the API are different sites, so the cookie may
 *   never reach the API.
 * - Fingerprint: a SHA-256 of stable browser traits (no third-party service), sent as `X-AM-FP`.
 *   It is only computed once the API has shown it runs the trial (it sent a device id), and only
 *   sent while signed out. The server stores keyed hashes of both, never the values.
 *
 * Nothing here ever throws: a blocked storage or API just means a weaker signal.
 */

const STORAGE_KEY = 'am.device'
const FP_CACHE_KEY = 'am.fp.v1'
const IDB_NAME = 'am-device'
const IDB_STORE = 'kv'
const ID_RE = /^[A-Za-z0-9_-]{16,64}$/

let deviceId: string | null = null
let idbLoaded: Promise<void> | null = null

function readLocal(): string | null {
  try {
    const v = localStorage.getItem(STORAGE_KEY)
    return v && ID_RE.test(v) ? v : null
  } catch {
    return null
  }
}

function writeLocal(id: string): void {
  try {
    localStorage.setItem(STORAGE_KEY, id)
  } catch {
    /* storage blocked */
  }
}

function openIdb(): Promise<IDBDatabase | null> {
  return new Promise((resolve) => {
    try {
      if (typeof indexedDB === 'undefined') return resolve(null)
      const req = indexedDB.open(IDB_NAME, 1)
      req.onupgradeneeded = () => req.result.createObjectStore(IDB_STORE)
      req.onsuccess = () => resolve(req.result)
      req.onerror = () => resolve(null)
      req.onblocked = () => resolve(null)
    } catch {
      resolve(null)
    }
  })
}

async function idbGet(): Promise<string | null> {
  const db = await openIdb()
  if (!db) return null
  return new Promise((resolve) => {
    try {
      const req = db.transaction(IDB_STORE, 'readonly').objectStore(IDB_STORE).get(STORAGE_KEY)
      req.onsuccess = () => {
        const v = req.result
        resolve(typeof v === 'string' && ID_RE.test(v) ? v : null)
        db.close()
      }
      req.onerror = () => {
        resolve(null)
        db.close()
      }
    } catch {
      resolve(null)
    }
  })
}

async function idbSet(id: string): Promise<void> {
  const db = await openIdb()
  if (!db) return
  try {
    const tx = db.transaction(IDB_STORE, 'readwrite')
    tx.objectStore(IDB_STORE).put(id, STORAGE_KEY)
    tx.oncomplete = () => db.close()
    tx.onerror = () => db.close()
  } catch {
    db.close()
  }
}

/** Restore the device id from IndexedDB when localStorage lost it (started once, awaited briefly). */
function loadFromIdb(): Promise<void> {
  if (!idbLoaded) {
    idbLoaded = idbGet().then((v) => {
      if (v && !deviceId) {
        deviceId = v
        writeLocal(v)
      } else if (deviceId && v !== deviceId) {
        void idbSet(deviceId)
      }
    })
  }
  return idbLoaded
}

/** The device id to send (null before the API ever issued one). */
export async function getDeviceId(): Promise<string | null> {
  if (!deviceId) deviceId = readLocal()
  if (!deviceId) await Promise.race([loadFromIdb(), new Promise((r) => setTimeout(r, 300))])
  else void loadFromIdb()
  return deviceId
}

/** Keep the id the API echoed (`X-AM-Device`) in both browser stores. */
export function rememberDeviceId(id: string | null | undefined): void {
  if (!id || !ID_RE.test(id) || id === deviceId) return
  deviceId = id
  writeLocal(id)
  void idbSet(id)
  // The API runs the free trial: have the fingerprint ready before the first edit needs it.
  void getFingerprint()
}

/** Read `X-AM-Device` from an API response (fetch Response or XHR). */
export function noteDeviceHeader(res: Response | XMLHttpRequest): void {
  try {
    const v = res instanceof XMLHttpRequest ? res.getResponseHeader('X-AM-Device') : res.headers.get('X-AM-Device')
    rememberDeviceId(v)
  } catch {
    /* header not exposed */
  }
}

// ---------------------------------------------------------------------------
// Fingerprint
// ---------------------------------------------------------------------------

let fpPromise: Promise<string | null> | null = null

function safe<T>(fn: () => T, fallback: T): T {
  try {
    return fn()
  } catch {
    return fallback
  }
}

function canvasSignal(): string {
  return safe(() => {
    const c = document.createElement('canvas')
    c.width = 240
    c.height = 60
    const g = c.getContext('2d')
    if (!g) return 'no2d'
    g.textBaseline = 'top'
    g.font = "16px 'Arial'"
    g.fillStyle = '#f60'
    g.fillRect(100, 1, 62, 20)
    g.fillStyle = '#069'
    g.fillText('AM PDF Editor \u{1F4C4} 1.0', 2, 15)
    g.fillStyle = 'rgba(102, 204, 0, 0.7)'
    g.fillText('AM PDF Editor \u{1F4C4} 1.0', 4, 17)
    g.globalCompositeOperation = 'multiply'
    g.fillStyle = 'rgb(255,0,255)'
    g.beginPath()
    g.arc(50, 30, 25, 0, Math.PI * 2)
    g.fill()
    return c.toDataURL()
  }, 'err')
}

function webglSignal(): string {
  return safe(() => {
    const c = document.createElement('canvas')
    const gl = (c.getContext('webgl') ?? c.getContext('experimental-webgl')) as WebGLRenderingContext | null
    if (!gl) return 'nogl'
    const ext = gl.getExtension('WEBGL_debug_renderer_info')
    const vendor = ext ? gl.getParameter(ext.UNMASKED_VENDOR_WEBGL) : gl.getParameter(gl.VENDOR)
    const renderer = ext ? gl.getParameter(ext.UNMASKED_RENDERER_WEBGL) : gl.getParameter(gl.RENDERER)
    const out = `${vendor}|${renderer}|${gl.getParameter(gl.MAX_TEXTURE_SIZE)}`
    gl.getExtension('WEBGL_lose_context')?.loseContext()
    return out
  }, 'err')
}

/** A short offline-audio render (cheap: no sound is played). */
async function audioSignal(): Promise<string> {
  try {
    const Ctx = (window as unknown as { OfflineAudioContext?: typeof OfflineAudioContext }).OfflineAudioContext
    if (!Ctx) return 'noaudio'
    const ctx = new Ctx(1, 5000, 44100)
    const osc = ctx.createOscillator()
    osc.type = 'triangle'
    osc.frequency.value = 10000
    const comp = ctx.createDynamicsCompressor()
    comp.threshold.value = -50
    comp.knee.value = 40
    comp.ratio.value = 12
    comp.attack.value = 0
    comp.release.value = 0.25
    osc.connect(comp)
    comp.connect(ctx.destination)
    osc.start(0)
    const buf = await Promise.race([ctx.startRendering(), new Promise<null>((r) => setTimeout(() => r(null), 500))])
    if (!buf) return 'timeout'
    const data = buf.getChannelData(0)
    let sum = 0
    for (let i = 4500; i < 5000; i++) sum += Math.abs(data[i])
    return sum.toFixed(6)
  } catch {
    return 'err'
  }
}

async function sha256Hex(text: string): Promise<string> {
  const bytes = new TextEncoder().encode(text)
  if (typeof crypto !== 'undefined' && crypto.subtle) {
    const digest = await crypto.subtle.digest('SHA-256', bytes)
    return Array.from(new Uint8Array(digest), (b) => b.toString(16).padStart(2, '0')).join('')
  }
  // No WebCrypto (insecure context): four seeded 32-bit FNV-1a passes, still 64 hex characters.
  let out = ''
  for (let seed = 0; seed < 8; seed++) {
    let h = (0x811c9dc5 ^ (seed * 0x9e3779b1)) >>> 0
    for (const b of bytes) h = Math.imul(h ^ b, 0x01000193) >>> 0
    out += h.toString(16).padStart(8, '0')
  }
  return out
}

async function computeFingerprint(): Promise<string> {
  const nav = navigator as Navigator & {
    deviceMemory?: number
    userAgentData?: { platform?: string; mobile?: boolean; brands?: { brand: string; version: string }[] }
  }
  const brands = nav.userAgentData?.brands?.map((b) => `${b.brand}/${b.version}`).sort().join(',') ?? ''
  const parts = [
    nav.userAgentData?.platform ?? nav.platform ?? '',
    String(nav.userAgentData?.mobile ?? ''),
    brands || nav.userAgent,
    `${screen.width}x${screen.height}x${screen.colorDepth}`,
    String(window.devicePixelRatio || 1),
    safe(() => Intl.DateTimeFormat().resolvedOptions().timeZone, ''),
    (nav.languages ?? [nav.language]).join(','),
    String(nav.hardwareConcurrency ?? ''),
    String(nav.deviceMemory ?? ''),
    String(nav.maxTouchPoints ?? 0),
    String('ontouchstart' in window),
    canvasSignal(),
    webglSignal(),
    await audioSignal(),
  ]
  return sha256Hex(parts.join('␞'))
}

/** The browser fingerprint (computed once per tab session, cached in sessionStorage). */
export function getFingerprint(): Promise<string | null> {
  if (!fpPromise) {
    fpPromise = (async () => {
      try {
        const cached = sessionStorage.getItem(FP_CACHE_KEY)
        if (cached && /^[0-9a-f]{64}$/.test(cached)) return cached
      } catch {
        /* storage blocked */
      }
      try {
        const fp = await computeFingerprint()
        try {
          sessionStorage.setItem(FP_CACHE_KEY, fp)
        } catch {
          /* storage blocked */
        }
        return fp
      } catch {
        return null
      }
    })()
  }
  return fpPromise
}

/**
 * Headers for an API request. The fingerprint is only computed and sent to an API that runs the
 * trial (it has issued a device id) and only while signed out.
 */
export async function deviceHeaders(signedIn: boolean): Promise<Record<string, string>> {
  const id = await getDeviceId()
  if (!id) return {}
  const out: Record<string, string> = { 'X-AM-Device': id }
  if (!signedIn) {
    const fp = await Promise.race([getFingerprint(), new Promise<null>((r) => setTimeout(() => r(null), 4000))])
    if (fp) out['X-AM-FP'] = fp
  }
  return out
}
