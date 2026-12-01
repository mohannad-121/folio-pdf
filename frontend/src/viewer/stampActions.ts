/**
 * Placing a stamp from the stamp library. Like a signature, the stamp becomes an image box on the
 * page (a pending `signature` op) that can be moved, resized or deleted until the document is
 * saved. The picture comes from the library preview (GET /api/stamps/preview, which fills in the
 * name / date of dynamic stamps), with the toolbar's opacity applied, uploaded once per stamp.
 */
import { apiFetch, getFile, uploadFiles } from '../lib/api'
import { translate } from '../lib/i18n'
import type { StampPick } from './designTypes'
import { clampRect, roundRect, type PageGeom } from './coords'
import { rememberStamp } from './recentStamps'
import { markStampFile } from './stampFiles'
import { signatureSize } from './signatureSize'
import { useViewer } from './store'
import type { PointT } from './types'

/** Rendered width of the stamp picture (pixels): sharp up to about A4 width when enlarged. */
const RENDER_W = 1400

const cache = new Map<string, Promise<string>>()

async function renderStampFile(pick: StampPick, opacity: number): Promise<string> {
  const tz = Intl.DateTimeFormat().resolvedOptions().timeZone
  const res = await apiFetch(`/api/stamps/preview/${encodeURIComponent(pick.id)}?w=${RENDER_W}&timezone=${encodeURIComponent(tz)}`)
  if (!res.ok) throw new Error(translate('stl.renderFailed'))
  let blob = await res.blob()
  if (opacity < 0.999) blob = await withOpacity(blob, opacity)
  const name = `${pick.label.replace(/[^\w\- ]+/g, '').trim() || 'stamp'}.png`
  const [out] = await uploadFiles([new File([blob], name, { type: 'image/png' })])
  return out.file_id
}

/** The stamp picture as a stored file, reused while it still exists on the server. */
async function stampFile(pick: StampPick, opacity: number): Promise<string> {
  // Dynamic stamps carry today's date: one picture per stamp, opacity and day.
  const key = `${pick.id}|${opacity.toFixed(2)}|${new Date().toDateString()}`
  const hit = cache.get(key)
  if (hit) {
    try {
      const fid = await hit
      await getFile(fid)
      return fid
    } catch {
      cache.delete(key)
    }
  }
  const p = renderStampFile(pick, opacity)
  cache.set(key, p)
  p.catch(() => cache.delete(key))
  return p
}

async function withOpacity(blob: Blob, opacity: number): Promise<Blob> {
  const url = URL.createObjectURL(blob)
  try {
    const img = await new Promise<HTMLImageElement>((ok, fail) => {
      const i = new Image()
      i.onload = () => ok(i)
      i.onerror = () => fail(new Error(translate('stl.renderFailed')))
      i.src = url
    })
    const c = document.createElement('canvas')
    c.width = img.naturalWidth
    c.height = img.naturalHeight
    const g = c.getContext('2d')!
    g.globalAlpha = Math.max(0.05, opacity)
    g.drawImage(img, 0, 0)
    return await new Promise<Blob>((ok, fail) => c.toBlob((b) => (b ? ok(b) : fail(new Error(translate('stl.renderFailed')))), 'image/png'))
  } finally {
    URL.revokeObjectURL(url)
  }
}

/** Place the chosen library stamp centred on `p` (displayed-page points) as a movable box. */
export function placeLibraryStamp(page: number, p: PointT, geom: PageGeom): void {
  const s = useViewer.getState()
  const pick = s.stampPick
  if (!pick) return
  rememberStamp(pick)
  const w = Math.min(s.stamp.libWidth, geom.width)
  const h = w / Math.max(0.1, pick.aspect)
  const r = roundRect(clampRect(geom, [p[0] - w / 2, p[1] - h / 2, p[0] + w / 2, p[1] + h / 2]))
  if (pick.local) {
    // A stamp kept in this browser (free plan): its picture is already on the server.
    markStampFile(pick.local.file_id)
    s.addOp({ type: 'signature', page, rect: r, image_file_id: pick.local.file_id })
    return
  }
  const opacity = s.stamp.opacity
  void stampFile(pick, opacity).then(
    (fid) => {
      // Placed on the document that was active when the page was clicked, at the size this
      // stamp was last resized to (like signatures), else the toolbar size.
      markStampFile(fid)
      const saved = signatureSize(fid)
      const rect = saved ? roundRect(clampRect(geom, [p[0] - saved.w / 2, p[1] - saved.h / 2, p[0] + saved.w / 2, p[1] + saved.h / 2])) : r
      s.addOp({ type: 'signature', page, rect, image_file_id: fid })
    },
    (e: unknown) => s.notify('error', `${translate('stl.renderFailed')} ${(e as Error).message ?? ''}`.trim()),
  )
}
