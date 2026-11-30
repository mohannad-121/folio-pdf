/**
 * The size the user last gave a placed signature (per saved signature image, in PDF points),
 * reused as the default size of the next placements on any page. Kept in localStorage; every
 * access is guarded (private windows and blocked storage just fall back to the default size).
 */
const KEY = 'folio.viewer.signatureSizes'
const MAX_ENTRIES = 50

type Sizes = Record<string, { w: number; h: number; at: number }>

function load(): Sizes {
  try {
    const raw = localStorage.getItem(KEY)
    const v = raw ? (JSON.parse(raw) as unknown) : null
    return v && typeof v === 'object' ? (v as Sizes) : {}
  } catch {
    return {}
  }
}

/** Remember `w` x `h` (points) as the size of signature image `imageFileId`. */
export function rememberSignatureSize(imageFileId: string, w: number, h: number): void {
  if (!imageFileId || !(w > 4) || !(h > 4)) return
  const all = load()
  all[imageFileId] = { w: Math.round(w * 10) / 10, h: Math.round(h * 10) / 10, at: Date.now() }
  const keys = Object.keys(all).sort((a, b) => all[b].at - all[a].at)
  for (const k of keys.slice(MAX_ENTRIES)) delete all[k]
  try {
    localStorage.setItem(KEY, JSON.stringify(all))
  } catch {
    // storage full or blocked: the next placement uses the default size
  }
}

/** The remembered size of signature image `imageFileId`, if any. */
export function signatureSize(imageFileId: string): { w: number; h: number } | null {
  const v = load()[imageFileId]
  return v && Number.isFinite(v.w) && Number.isFinite(v.h) && v.w > 4 && v.h > 4 ? { w: v.w, h: v.h } : null
}
