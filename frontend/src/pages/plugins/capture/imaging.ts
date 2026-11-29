/**
 * Client-side image helpers for the capture flow: decoding, downscaling, perspective warp
 * (homography + bilinear inverse mapping) and filter previews. The server re-does warp and filter at
 * full resolution (app/tools/capture.py), so these only need to look right on screen.
 */
import type { Quad } from './detect'
import { translate } from '../../../lib/i18n'

export type FilterName = 'original' | 'auto' | 'gray' | 'bw' | 'whiteboard'

export const FILTERS: { value: FilterName; label: string }[] = [
  { value: 'auto', get label() { return translate('capture.imaging.autoColour') } },
  { value: 'original', get label() { return translate('capture.imaging.original') } },
  { value: 'gray', get label() { return translate('capture.imaging.grayscale') } },
  { value: 'bw', get label() { return translate('capture.imaging.bWDocument') } },
  { value: 'whiteboard', get label() { return translate('capture.imaging.whiteboard') } },
]

export interface Decoded {
  bitmap: ImageBitmap
  width: number
  height: number
}

/** Decode a photo honouring EXIF orientation (matches the server's ImageOps.exif_transpose). */
export async function decode(blob: Blob): Promise<Decoded> {
  const bitmap = await createImageBitmap(blob, { imageOrientation: 'from-image' })
  return { bitmap, width: bitmap.width, height: bitmap.height }
}

export function makeCanvas(w: number, h: number): HTMLCanvasElement {
  const c = document.createElement('canvas')
  c.width = Math.max(1, Math.round(w))
  c.height = Math.max(1, Math.round(h))
  return c
}

/** Draw `src` scaled so its long side is at most `max`; returns the canvas. */
export function downscale(src: CanvasImageSource, w: number, h: number, max: number): HTMLCanvasElement {
  const s = Math.min(1, max / Math.max(w, h))
  const c = makeCanvas(w * s, h * s)
  const ctx = c.getContext('2d', { willReadFrequently: true })!
  ctx.imageSmoothingQuality = 'high'
  ctx.drawImage(src, 0, 0, c.width, c.height)
  return c
}

/** Solve the 8 homography parameters mapping each `from[i]` to `to[i]`. Returns row-major 3x3. */
export function homography(from: [number, number][], to: [number, number][]): number[] {
  const A: number[][] = []
  const b: number[] = []
  for (let i = 0; i < 4; i++) {
    const [x, y] = from[i]
    const [u, v] = to[i]
    A.push([x, y, 1, 0, 0, 0, -u * x, -u * y])
    b.push(u)
    A.push([0, 0, 0, x, y, 1, -v * x, -v * y])
    b.push(v)
  }
  // Gaussian elimination with partial pivoting
  for (let c = 0; c < 8; c++) {
    let p = c
    for (let r = c + 1; r < 8; r++) if (Math.abs(A[r][c]) > Math.abs(A[p][c])) p = r
    ;[A[c], A[p]] = [A[p], A[c]]
    ;[b[c], b[p]] = [b[p], b[c]]
    const d = A[c][c] || 1e-12
    for (let r = c + 1; r < 8; r++) {
      const f = A[r][c] / d
      if (!f) continue
      for (let k = c; k < 8; k++) A[r][k] -= f * A[c][k]
      b[r] -= f * b[c]
    }
  }
  const h = new Array<number>(8).fill(0)
  for (let r = 7; r >= 0; r--) {
    let s = b[r]
    for (let k = r + 1; k < 8; k++) s -= A[r][k] * h[k]
    h[r] = s / (A[r][r] || 1e-12)
  }
  return [...h, 1]
}

/** Output size (w/h in source pixels) of a quad: max of opposite edge lengths (as the server does). */
export function quadSize(q: Quad, w: number, h: number): { width: number; height: number } {
  const P = q.map(([x, y]) => [x * w, y * h])
  const d = (a: number[], b: number[]) => Math.hypot(a[0] - b[0], a[1] - b[1])
  return {
    width: Math.max(d(P[0], P[1]), d(P[3], P[2])),
    height: Math.max(d(P[0], P[3]), d(P[1], P[2])),
  }
}

/**
 * Warp the normalised quad of `src` (a canvas) to a rectangle whose long side is `maxOut` pixels.
 * Bilinear sampling, inverse mapping.
 */
export function warp(src: HTMLCanvasElement, q: Quad, maxOut: number): HTMLCanvasElement {
  const sw = src.width
  const sh = src.height
  const { width, height } = quadSize(q, sw, sh)
  const s = Math.min(1, maxOut / Math.max(width, height, 1))
  const ow = Math.max(1, Math.round(width * s))
  const oh = Math.max(1, Math.round(height * s))
  const srcPts = q.map(([x, y]) => [x * (sw - 1), y * (sh - 1)] as [number, number])
  const dstPts: [number, number][] = [
    [0, 0],
    [ow - 1, 0],
    [ow - 1, oh - 1],
    [0, oh - 1],
  ]
  const H = homography(dstPts, srcPts) // output pixel -> source pixel
  const sdata = src.getContext('2d', { willReadFrequently: true })!.getImageData(0, 0, sw, sh).data
  const out = makeCanvas(ow, oh)
  const octx = out.getContext('2d', { willReadFrequently: true })!
  const img = octx.createImageData(ow, oh)
  const od = img.data
  for (let y = 0; y < oh; y++) {
    for (let x = 0; x < ow; x++) {
      const den = H[6] * x + H[7] * y + H[8]
      let sx = (H[0] * x + H[1] * y + H[2]) / den
      let sy = (H[3] * x + H[4] * y + H[5]) / den
      sx = Math.min(sw - 1.001, Math.max(0, sx))
      sy = Math.min(sh - 1.001, Math.max(0, sy))
      const x0 = sx | 0
      const y0 = sy | 0
      const fx = sx - x0
      const fy = sy - y0
      const i00 = (y0 * sw + x0) * 4
      const i10 = i00 + 4
      const i01 = i00 + sw * 4
      const i11 = i01 + 4
      const o = (y * ow + x) * 4
      for (let c = 0; c < 3; c++) {
        const top = sdata[i00 + c] + (sdata[i10 + c] - sdata[i00 + c]) * fx
        const bot = sdata[i01 + c] + (sdata[i11 + c] - sdata[i01 + c]) * fx
        od[o + c] = top + (bot - top) * fy
      }
      od[o + 3] = 255
    }
  }
  octx.putImageData(img, 0, 0)
  return out
}

export function rotateCanvas(src: HTMLCanvasElement, degrees: number): HTMLCanvasElement {
  const d = ((degrees % 360) + 360) % 360
  if (!d) return src
  const swap = d === 90 || d === 270
  const out = makeCanvas(swap ? src.height : src.width, swap ? src.width : src.height)
  const ctx = out.getContext('2d')!
  ctx.translate(out.width / 2, out.height / 2)
  ctx.rotate((d * Math.PI) / 180)
  ctx.drawImage(src, -src.width / 2, -src.height / 2)
  return out
}

function percentile(hist: Uint32Array, total: number, p: number): number {
  let acc = 0
  for (let v = 0; v < 256; v++) {
    acc += hist[v]
    if (acc >= total * p) return v
  }
  return 255
}

/** Box blur via an integral image (radius r) of a single channel. */
function boxBlur(ch: Uint8Array, w: number, h: number, r: number): Float32Array {
  const W = w + 1
  const integ = new Float64Array(W * (h + 1))
  for (let y = 0; y < h; y++) {
    let row = 0
    for (let x = 0; x < w; x++) {
      row += ch[y * w + x]
      integ[(y + 1) * W + x + 1] = integ[y * W + x + 1] + row
    }
  }
  const out = new Float32Array(w * h)
  for (let y = 0; y < h; y++) {
    const y0 = Math.max(0, y - r)
    const y1 = Math.min(h, y + r + 1)
    for (let x = 0; x < w; x++) {
      const x0 = Math.max(0, x - r)
      const x1 = Math.min(w, x + r + 1)
      const s = integ[y1 * W + x1] - integ[y0 * W + x1] - integ[y1 * W + x0] + integ[y0 * W + x0]
      out[y * w + x] = s / ((y1 - y0) * (x1 - x0))
    }
  }
  return out
}

/** Paper-white background estimate: local max-ish via a blurred dilation stand-in (blur of a brightened copy). */
function background(ch: Uint8Array, w: number, h: number): Float32Array {
  const r = Math.max(6, Math.round(Math.min(w, h) / 24))
  const b = boxBlur(ch, w, h, r)
  // Pull the estimate towards the brighter side so text does not darken the background.
  const lifted = new Uint8Array(w * h)
  for (let i = 0; i < lifted.length; i++) lifted[i] = Math.max(ch[i], Math.min(255, b[i] * 1.04))
  return boxBlur(lifted, w, h, r)
}

/** Apply a filter preview to a canvas in place. */
export function applyFilter(canvas: HTMLCanvasElement, filter: FilterName): HTMLCanvasElement {
  if (filter === 'original') return canvas
  const ctx = canvas.getContext('2d', { willReadFrequently: true })!
  const w = canvas.width
  const h = canvas.height
  const img = ctx.getImageData(0, 0, w, h)
  const d = img.data
  const n = w * h
  if (filter === 'gray' || filter === 'bw') {
    const g = new Uint8Array(n)
    for (let i = 0, j = 0; i < n; i++, j += 4) g[i] = (d[j] * 77 + d[j + 1] * 150 + d[j + 2] * 29) >> 8
    if (filter === 'gray') {
      const hist = new Uint32Array(256)
      for (let i = 0; i < n; i++) hist[g[i]]++
      const lo = percentile(hist, n, 0.005)
      const hi = Math.max(lo + 8, percentile(hist, n, 0.995))
      for (let i = 0, j = 0; i < n; i++, j += 4) {
        const v = Math.max(0, Math.min(255, ((g[i] - lo) * 255) / (hi - lo)))
        d[j] = d[j + 1] = d[j + 2] = v
      }
    } else {
      const bg = background(g, w, h)
      for (let i = 0, j = 0; i < n; i++, j += 4) {
        const v = g[i] < bg[i] * 0.82 ? 0 : 255
        d[j] = d[j + 1] = d[j + 2] = v
      }
    }
  } else if (filter === 'whiteboard') {
    for (let c = 0; c < 3; c++) {
      const ch = new Uint8Array(n)
      for (let i = 0; i < n; i++) ch[i] = d[i * 4 + c]
      const bg = background(ch, w, h)
      for (let i = 0; i < n; i++) d[i * 4 + c] = Math.min(255, (ch[i] / Math.max(1, bg[i])) * 255)
    }
    for (let j = 0; j < d.length; j += 4) {
      const m = (d[j] + d[j + 1] + d[j + 2]) / 3
      for (let c = 0; c < 3; c++) d[j + c] = Math.max(0, Math.min(255, (m + (d[j + c] - m) * 1.6) * 1.1 - 12))
    }
  } else {
    // auto: per-channel 1-99% stretch (white balance) + mild contrast
    for (let c = 0; c < 3; c++) {
      const hist = new Uint32Array(256)
      for (let j = c; j < d.length; j += 4) hist[d[j]]++
      const lo = percentile(hist, n, 0.01)
      const hi = Math.max(lo + 8, percentile(hist, n, 0.99))
      for (let j = c; j < d.length; j += 4) {
        const v = ((d[j] - lo) * 255) / (hi - lo)
        d[j] = Math.max(0, Math.min(255, 128 + (v - 128) * 1.08))
      }
    }
  }
  ctx.putImageData(img, 0, 0)
  return canvas
}

export function canvasToBlob(c: HTMLCanvasElement, type = 'image/jpeg', quality = 0.9): Promise<Blob> {
  return new Promise((resolve, reject) => c.toBlob((b) => (b ? resolve(b) : reject(new Error(translate('capture.imaging.couldNotEncodeImage')))), type, quality))
}
