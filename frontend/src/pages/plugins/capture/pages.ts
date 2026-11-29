/** Captured-page model and preview rendering for the capture flow. */
import { detectIn } from './detector'
import { FULL_QUAD, type Quad } from './detect'
import { applyFilter, canvasToBlob, decode, downscale, rotateCanvas, warp, type FilterName } from './imaging'

export interface CapturedPage {
  id: string
  blob: Blob
  /** Object URL of the original photo. */
  url: string
  width: number
  height: number
  quad: Quad
  /** What detection found on the still (null = nothing). */
  detected: Quad | null
  /** null = use the document filter. */
  filter: FilterName | null
  rotation: number
  /** Object URL of the processed preview. */
  preview?: string
  /** Upload id once sent to the server (reused across retries). */
  fileId?: string
}

let n = 0
export const newId = () => `p${Date.now().toString(36)}${(n++).toString(36)}`

/** Decode a photo, detect the page on it and build the page record. */
export async function makePage(blob: Blob, fallback: Quad | null, opts: { fallbackAspect?: number } = {}): Promise<CapturedPage> {
  const { bitmap, width, height } = await decode(blob)
  try {
    const res = await detectIn(bitmap, width, height, 400)
    let quad: Quad = FULL_QUAD
    let detected: Quad | null = null
    if (res.quad && res.score > 0.3) {
      quad = res.quad
      detected = res.quad
    } else if (fallback && opts.fallbackAspect && Math.abs(width / height - opts.fallbackAspect) < 0.02) {
      quad = fallback // the live frame had the same framing
    }
    const file = blob instanceof File ? blob : new File([blob], `scan-${Date.now()}.jpg`, { type: blob.type || 'image/jpeg' })
    return { id: newId(), blob: file, url: URL.createObjectURL(file), width, height, quad, detected, filter: null, rotation: 0 }
  } finally {
    bitmap.close()
  }
}

/** Render the cropped, rotated and filtered preview of a page; returns an object URL. */
export async function renderPreview(p: CapturedPage, docFilter: FilterName, max = 900): Promise<string> {
  const { bitmap, width, height } = await decode(p.blob)
  try {
    const src = downscale(bitmap, width, height, Math.round(max * 1.4))
    let out = warp(src, p.quad, max)
    out = rotateCanvas(out, p.rotation)
    applyFilter(out, p.filter ?? docFilter)
    return URL.createObjectURL(await canvasToBlob(out, 'image/jpeg', 0.85))
  } finally {
    bitmap.close()
  }
}

export function revokePage(p: CapturedPage) {
  URL.revokeObjectURL(p.url)
  if (p.preview) URL.revokeObjectURL(p.preview)
}
