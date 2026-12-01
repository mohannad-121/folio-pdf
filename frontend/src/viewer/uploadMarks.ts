/**
 * Upload a signature or a stamp from a file the user already has (Recent panel buttons and drops).
 * Signatures: the image is cleaned in the browser (white background made transparent, margins
 * trimmed) and saved like a drawn one. Stamps: the file (image or PDF) becomes a custom stamp in
 * the stamp library (POST /api/stamps/custom, white background removed on the server) and goes
 * to the front of the recent stamps.
 */
import { ApiError, getFile, postJson, uploadFiles, type ToolResult } from '../lib/api'
import { translate } from '../lib/i18n'
import { handleGatingError } from '../lib/upgrade'
import { FREE_LOCAL_STAMPS, addLocalStamp, loadLocalStamps, replaceLocalStamp, type LocalStamp } from './localStamps'
import type { StampPick } from './designTypes'
import { addSignature, replaceSignature } from './hooks/useLocalSignatures'
import { newId } from './ops'
import { rememberStamp } from './recentStamps'
import { refreshStampLibrary } from './components/StampLibrary'
import { useViewer } from './store'
import type { SavedSignature } from './types'

const IMAGE = /^image\/(png|jpeg|webp|gif|bmp)$/
const MAX_SIDE = 1200
const MAX_BYTES = 10 * 1024 * 1024

export const isImageFile = (f: File) => IMAGE.test(f.type) || /\.(png|jpe?g|webp|gif|bmp)$/i.test(f.name)
export const isPdfFile = (f: File) => f.type === 'application/pdf' || /\.pdf$/i.test(f.name)

const baseName = (name: string) => name.replace(/\.[a-z0-9]+$/i, '').replace(/[_-]+/g, ' ').trim().slice(0, 80) || 'Untitled'

function loadImage(src: string): Promise<HTMLImageElement> {
  return new Promise((res, rej) => {
    const img = new Image()
    img.onload = () => res(img)
    img.onerror = () => rej(new Error(translate('rp.notImage')))
    img.src = src
  })
}

/** Image file -> PNG with near-white pixels made transparent and empty margins trimmed. */
export async function cleanImage(file: File): Promise<{ blob: Blob; dataUrl: string; aspect: number }> {
  const url = URL.createObjectURL(file)
  try {
    const img = await loadImage(url)
    const scale = Math.min(1, MAX_SIDE / Math.max(img.naturalWidth, img.naturalHeight))
    const w = Math.max(1, Math.round(img.naturalWidth * scale))
    const h = Math.max(1, Math.round(img.naturalHeight * scale))
    const c = document.createElement('canvas')
    c.width = w
    c.height = h
    const g = c.getContext('2d', { willReadFrequently: true })!
    g.drawImage(img, 0, 0, w, h)
    const data = g.getImageData(0, 0, w, h)
    const px = data.data
    let x0 = w
    let y0 = h
    let x1 = -1
    let y1 = -1
    for (let y = 0; y < h; y++) {
      for (let x = 0; x < w; x++) {
        const i = (y * w + x) * 4
        const lo = Math.min(px[i], px[i + 1], px[i + 2])
        // White and near-white become transparent; light greys fade (soft edges on scans).
        if (lo >= 235) px[i + 3] = 0
        else if (lo >= 200) px[i + 3] = Math.round(px[i + 3] * ((235 - lo) / 35))
        if (px[i + 3] > 12) {
          if (x < x0) x0 = x
          if (x > x1) x1 = x
          if (y < y0) y0 = y
          if (y > y1) y1 = y
        }
      }
    }
    if (x1 < 0) throw new Error(translate('rp.emptyImage'))
    g.putImageData(data, 0, 0)
    const pad = 4
    x0 = Math.max(0, x0 - pad)
    y0 = Math.max(0, y0 - pad)
    x1 = Math.min(w - 1, x1 + pad)
    y1 = Math.min(h - 1, y1 + pad)
    const out = document.createElement('canvas')
    out.width = x1 - x0 + 1
    out.height = y1 - y0 + 1
    out.getContext('2d')!.drawImage(c, x0, y0, out.width, out.height, 0, 0, out.width, out.height)
    const blob = await new Promise<Blob>((res, rej) => out.toBlob((b) => (b ? res(b) : rej(new Error(translate('rp.notImage')))), 'image/png'))
    return { blob, dataUrl: out.toDataURL('image/png'), aspect: out.width / Math.max(1, out.height) }
  } finally {
    URL.revokeObjectURL(url)
  }
}

/** Save an image file as a signature, make it the active one and switch to the Sign tool. */
export async function uploadSignatureFile(file: File): Promise<SavedSignature> {
  if (!isImageFile(file)) throw new Error(translate('rp.notImage'))
  if (file.size > MAX_BYTES) throw new Error(translate('rp.tooBig'))
  const { blob, dataUrl, aspect } = await cleanImage(file)
  const [out] = await uploadFiles([new File([blob], `${baseName(file.name)}.png`, { type: 'image/png' })])
  const sig: SavedSignature = { id: newId(), file_id: out.file_id, preview: dataUrl, kind: 'upload', label: baseName(file.name), created: Date.now(), aspect }
  addSignature(sig)
  const s = useViewer.getState()
  s.setActiveSignature(sig)
  if (s.signPlacement === 'date') s.setSignPlacement('signature')
  if (s.mode !== 'sign') s.setMode('sign')
  return sig
}

/**
 * Turn an image or PDF file into a stamp, choose it and switch to the Stamp tool. Plans with
 * custom stamps get a library stamp (synced); otherwise an image is kept in this browser, up to
 * FREE_LOCAL_STAMPS (localStamps.ts).
 */
export async function uploadStampFile(file: File): Promise<StampPick> {
  if (!isImageFile(file) && !isPdfFile(file)) throw new Error(translate('rp.notStampFile'))
  if (file.size > MAX_BYTES) throw new Error(translate('rp.tooBig'))
  const [out] = await uploadFiles([file])
  let pick: StampPick
  try {
    const res = await postJson<ToolResult>('/api/stamps/custom', {
      name: baseName(file.name),
      file_id: out.file_id,
      remove_white_background: true,
      trim: true,
    })
    const st = (res.data as { stamp?: { id: string; label: string; dynamic: boolean; width_px: number; height_px: number } } | undefined)?.stamp
    if (!st) throw new Error(translate('rp.uploadFailed'))
    pick = { id: st.id, label: st.label, dynamic: !!st.dynamic, custom: true, aspect: st.width_px / Math.max(1, st.height_px) }
    refreshStampLibrary()
  } catch (e) {
    if (!(e instanceof ApiError && e.code === 'upgrade_required')) throw e
    pick = await addFreeStamp(file)
  }
  rememberStamp(pick)
  const s = useViewer.getState()
  s.setStampPick(pick)
  if (s.mode !== 'stamp') s.setMode('stamp')
  return pick
}

/** Free plan: keep the stamp in this browser (images only, at most FREE_LOCAL_STAMPS). */
async function addFreeStamp(file: File): Promise<StampPick> {
  if (!isImageFile(file)) throw new Error(translate('rp.freeImageOnly'))
  if (loadLocalStamps().length >= FREE_LOCAL_STAMPS) {
    // Same window as any other plan limit (sign up / upgrade), then a short explanation.
    handleGatingError(new ApiError(402, translate('rp.freeLimit', { count: FREE_LOCAL_STAMPS }), 'upgrade_required', { feature: 'custom_stamps', required_plan: 'plus' }))
    throw new Error(translate('rp.freeLimit', { count: FREE_LOCAL_STAMPS }))
  }
  const { blob, dataUrl, aspect } = await cleanImage(file)
  const [img] = await uploadFiles([new File([blob], `${baseName(file.name)}.png`, { type: 'image/png' })])
  const st: LocalStamp = { id: `local:${newId()}`, file_id: img.file_id, preview: dataUrl, label: baseName(file.name), aspect, created: Date.now() }
  addLocalStamp(st)
  return localPick(st)
}

export const localPick = (st: LocalStamp): StampPick => ({ id: st.id, label: st.label, dynamic: false, custom: true, aspect: st.aspect, local: { file_id: st.file_id, preview: st.preview } })

/** Like ensureSignatureFile, for a stamp kept in this browser. */
export async function ensureLocalStampFile(pick: StampPick): Promise<StampPick> {
  if (!pick.local) return pick
  const st = loadLocalStamps().find((p) => p.id === pick.id)
  if (!st) return pick
  const sig = await ensureSignatureFile({ id: st.id, file_id: st.file_id, preview: st.preview, kind: 'upload', label: st.label, created: st.created, aspect: st.aspect }, false)
  if (sig.file_id === st.file_id) return pick
  const next = { ...st, file_id: sig.file_id }
  replaceLocalStamp(st.id, next)
  const fresh = localPick(next)
  if (useViewer.getState().stampPick?.id === pick.id) useViewer.getState().setStampPick(fresh)
  return fresh
}

const checked = new Map<string, Promise<SavedSignature>>()

/**
 * Uploaded files on the hosted server are temporary (and lost when it restarts), but a saved
 * signature keeps its picture in the browser. Before using a signature, make sure its image is
 * still on the server; if not, upload it again from that picture and update the saved copy.
 */
export function ensureSignatureFile(sig: SavedSignature, saved = true): Promise<SavedSignature> {
  const hit = checked.get(sig.file_id)
  if (hit) return hit
  const p = (async () => {
    try {
      await getFile(sig.file_id)
      return sig
    } catch (e) {
      const status = (e as { status?: number }).status
      if (status !== 404 && !/not found/i.test(String((e as Error).message))) return sig
      if (!sig.preview?.startsWith('data:')) return sig
      const blob = await (await fetch(sig.preview)).blob()
      const [out] = await uploadFiles([new File([blob], `${baseName(sig.label)}.png`, { type: blob.type || 'image/png' })])
      const fresh = { ...sig, file_id: out.file_id }
      if (saved) {
        replaceSignature(sig.id, fresh)
        const s = useViewer.getState()
        if (s.activeSignature?.id === sig.id) s.setActiveSignature(fresh)
      }
      return fresh
    }
  })()
  checked.set(sig.file_id, p)
  p.catch(() => checked.delete(sig.file_id))
  return p
}
