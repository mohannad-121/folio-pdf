/**
 * Lightweight document edge detection (no dependencies), run in a Web Worker on a downscaled frame.
 *
 * Two complementary strategies, the better-scoring result wins:
 *  1. Edges: grayscale -> 5x5 Gaussian -> Sobel magnitude -> adaptive threshold -> dilate.
 *  2. Paper: Otsu threshold on the blurred frame (paper is usually lighter than the table) -> open.
 * For each large connected component the convex hull is computed (row extremes + monotone chain),
 * simplified (Visvalingam) and the maximum-area inscribed quadrilateral is found exactly over the
 * hull vertices. A component is a page when that quad covers most of its hull (it really is
 * four-sided), its angles are plausible and it covers a reasonable part of the frame.
 *
 * Coordinates in the result are normalised to 0..1 and ordered top-left, top-right, bottom-right,
 * bottom-left.
 */

export type Pt = [number, number]
export type Quad = [Pt, Pt, Pt, Pt]

export interface DetectResult {
  quad: Quad | null
  /** 0..1; > ~0.5 is a confident page. */
  score: number
}

const MIN_AREA = 0.1 // of the frame
const MAX_AREA = 0.985
const MIN_FIT = 0.86 // quad area / hull area
const HULL_MAX = 40

export function toGray(rgba: Uint8ClampedArray | Uint8Array, w: number, h: number): Uint8Array {
  const g = new Uint8Array(w * h)
  for (let i = 0, j = 0; i < g.length; i++, j += 4) g[i] = (rgba[j] * 77 + rgba[j + 1] * 150 + rgba[j + 2] * 29) >> 8
  return g
}

/** Separable [1 4 6 4 1] / 16 Gaussian blur with clamped borders. */
export function blur5(src: Uint8Array, w: number, h: number): Uint8Array {
  const tmp = new Uint16Array(w * h)
  const out = new Uint8Array(w * h)
  for (let y = 0; y < h; y++) {
    const row = y * w
    for (let x = 0; x < w; x++) {
      const a = src[row + Math.max(0, x - 2)]
      const b = src[row + Math.max(0, x - 1)]
      const c = src[row + x]
      const d = src[row + Math.min(w - 1, x + 1)]
      const e = src[row + Math.min(w - 1, x + 2)]
      tmp[row + x] = a + 4 * b + 6 * c + 4 * d + e
    }
  }
  for (let y = 0; y < h; y++) {
    const r0 = Math.max(0, y - 2) * w
    const r1 = Math.max(0, y - 1) * w
    const r2 = y * w
    const r3 = Math.min(h - 1, y + 1) * w
    const r4 = Math.min(h - 1, y + 2) * w
    for (let x = 0; x < w; x++) {
      out[r2 + x] = (tmp[r0 + x] + 4 * tmp[r1 + x] + 6 * tmp[r2 + x] + 4 * tmp[r3 + x] + tmp[r4 + x] + 128) >> 8
    }
  }
  return out
}

/** Binary edge map from the Sobel gradient magnitude with an adaptive (percentile) threshold. */
export function sobelEdges(g: Uint8Array, w: number, h: number): Uint8Array {
  const mag = new Uint16Array(w * h)
  const hist = new Uint32Array(1024)
  for (let y = 1; y < h - 1; y++) {
    for (let x = 1; x < w - 1; x++) {
      const i = y * w + x
      const tl = g[i - w - 1], t = g[i - w], tr = g[i - w + 1]
      const l = g[i - 1], r = g[i + 1]
      const bl = g[i + w - 1], b = g[i + w], br = g[i + w + 1]
      const gx = tr + 2 * r + br - tl - 2 * l - bl
      const gy = bl + 2 * b + br - tl - 2 * t - tr
      const m = Math.min(1023, (Math.abs(gx) + Math.abs(gy)) >> 1)
      mag[i] = m
      hist[m]++
    }
  }
  // Threshold at the 90th percentile, but never below a noise floor.
  const total = (w - 2) * (h - 2)
  let acc = 0
  let t = 1023
  for (let v = 0; v < 1024; v++) {
    acc += hist[v]
    if (acc >= total * 0.9) {
      t = v
      break
    }
  }
  t = Math.max(t, 24)
  const e = new Uint8Array(w * h)
  for (let i = 0; i < e.length; i++) e[i] = mag[i] > t ? 1 : 0
  return e
}

export function otsu(g: Uint8Array): number {
  const hist = new Float64Array(256)
  for (let i = 0; i < g.length; i++) hist[g[i]]++
  let sum = 0
  for (let v = 0; v < 256; v++) sum += v * hist[v]
  let sumB = 0
  let wB = 0
  let best = 0
  let t = 127
  for (let v = 0; v < 256; v++) {
    wB += hist[v]
    if (!wB) continue
    const wF = g.length - wB
    if (!wF) break
    sumB += v * hist[v]
    const mB = sumB / wB
    const mF = (sum - sumB) / wF
    const between = wB * wF * (mB - mF) * (mB - mF)
    if (between > best) {
      best = between
      t = v
    }
  }
  return t
}

function morph(src: Uint8Array, w: number, h: number, dilate: boolean): Uint8Array {
  const out = new Uint8Array(w * h)
  for (let y = 0; y < h; y++) {
    for (let x = 0; x < w; x++) {
      let v = dilate ? 0 : 1
      for (let dy = -1; dy <= 1 && v === (dilate ? 0 : 1); dy++) {
        const yy = y + dy
        if (yy < 0 || yy >= h) continue
        for (let dx = -1; dx <= 1; dx++) {
          const xx = x + dx
          if (xx < 0 || xx >= w) continue
          const s = src[yy * w + xx]
          if (dilate ? s : !s) {
            v = dilate ? 1 : 0
            break
          }
        }
      }
      out[y * w + x] = v
    }
  }
  return out
}

interface Component {
  label: number
  count: number
  minX: number
  maxX: number
  minY: number
  maxY: number
}

/** 8-connected component labelling (iterative flood fill). */
function components(bin: Uint8Array, w: number, h: number): { labels: Int32Array; comps: Component[] } {
  const labels = new Int32Array(w * h)
  const stack = new Int32Array(w * h)
  const comps: Component[] = []
  let next = 1
  for (let start = 0; start < bin.length; start++) {
    if (!bin[start] || labels[start]) continue
    const c: Component = { label: next, count: 0, minX: w, maxX: 0, minY: h, maxY: 0 }
    let sp = 0
    stack[sp++] = start
    labels[start] = next
    while (sp) {
      const i = stack[--sp]
      const x = i % w
      const y = (i - x) / w
      c.count++
      if (x < c.minX) c.minX = x
      if (x > c.maxX) c.maxX = x
      if (y < c.minY) c.minY = y
      if (y > c.maxY) c.maxY = y
      for (let dy = -1; dy <= 1; dy++) {
        const yy = y + dy
        if (yy < 0 || yy >= h) continue
        for (let dx = -1; dx <= 1; dx++) {
          const xx = x + dx
          if (xx < 0 || xx >= w) continue
          const j = yy * w + xx
          if (bin[j] && !labels[j]) {
            labels[j] = next
            stack[sp++] = j
          }
        }
      }
    }
    comps.push(c)
    next++
  }
  return { labels, comps }
}

const cross = (o: Pt, a: Pt, b: Pt) => (a[0] - o[0]) * (b[1] - o[1]) - (a[1] - o[1]) * (b[0] - o[0])

/** Andrew's monotone chain; returns the hull counter-clockwise (in y-up terms) without repeats. */
export function convexHull(points: Pt[]): Pt[] {
  const pts = points.slice().sort((a, b) => a[0] - b[0] || a[1] - b[1])
  if (pts.length < 3) return pts
  const lower: Pt[] = []
  for (const p of pts) {
    while (lower.length >= 2 && cross(lower[lower.length - 2], lower[lower.length - 1], p) <= 0) lower.pop()
    lower.push(p)
  }
  const upper: Pt[] = []
  for (let i = pts.length - 1; i >= 0; i--) {
    const p = pts[i]
    while (upper.length >= 2 && cross(upper[upper.length - 2], upper[upper.length - 1], p) <= 0) upper.pop()
    upper.push(p)
  }
  upper.pop()
  lower.pop()
  return lower.concat(upper)
}

export function polygonArea(poly: Pt[]): number {
  let a = 0
  for (let i = 0; i < poly.length; i++) {
    const p = poly[i]
    const q = poly[(i + 1) % poly.length]
    a += p[0] * q[1] - q[0] * p[1]
  }
  return Math.abs(a) / 2
}

/** Visvalingam-Whyatt: drop the vertex with the smallest triangle until `max` remain. */
function simplify(poly: Pt[], max: number): Pt[] {
  const p = poly.slice()
  while (p.length > max) {
    let bi = 0
    let ba = Infinity
    for (let i = 0; i < p.length; i++) {
      const a = Math.abs(cross(p[(i - 1 + p.length) % p.length], p[i], p[(i + 1) % p.length]))
      if (a < ba) {
        ba = a
        bi = i
      }
    }
    p.splice(bi, 1)
  }
  return p
}

/** Maximum-area quadrilateral with vertices on the (convex) polygon. O(n^3). */
export function maxAreaQuad(hull: Pt[]): { quad: Pt[]; area: number } | null {
  const n = hull.length
  if (n < 4) return null
  const tri = (a: number, b: number, c: number) => Math.abs(cross(hull[a % n], hull[b % n], hull[c % n])) / 2
  let best = -1
  let bq: number[] = []
  for (let i = 0; i < n; i++) {
    for (let k = i + 2; k < i + n - 1; k++) {
      let bj = -1
      let aj = -1
      for (let j = i + 1; j < k; j++) {
        const a = tri(i, j, k)
        if (a > aj) {
          aj = a
          bj = j
        }
      }
      let bl = -1
      let al = -1
      for (let l = k + 1; l < i + n; l++) {
        const a = tri(i, k, l)
        if (a > al) {
          al = a
          bl = l
        }
      }
      if (aj + al > best) {
        best = aj + al
        bq = [i % n, bj % n, k % n, bl % n]
      }
    }
  }
  return best > 0 ? { quad: bq.map((i) => hull[i]), area: best } : null
}

/** Order four points top-left, top-right, bottom-right, bottom-left (image coordinates, y down). */
export function orderQuad(pts: Pt[]): Quad {
  const cx = pts.reduce((s, p) => s + p[0], 0) / pts.length
  const cy = pts.reduce((s, p) => s + p[1], 0) / pts.length
  const sorted = pts.slice().sort((a, b) => Math.atan2(a[1] - cy, a[0] - cx) - Math.atan2(b[1] - cy, b[0] - cx))
  let start = 0
  for (let i = 1; i < sorted.length; i++) if (sorted[i][0] + sorted[i][1] < sorted[start][0] + sorted[start][1]) start = i
  const r = [0, 1, 2, 3].map((k) => sorted[(start + k) % 4]) as Pt[]
  return [r[0], r[1], r[2], r[3]]
}

function anglesOk(q: Quad): boolean {
  for (let i = 0; i < 4; i++) {
    const p = q[(i + 3) % 4]
    const c = q[i]
    const n = q[(i + 1) % 4]
    const v1x = p[0] - c[0], v1y = p[1] - c[1]
    const v2x = n[0] - c[0], v2y = n[1] - c[1]
    const den = Math.hypot(v1x, v1y) * Math.hypot(v2x, v2y)
    if (!den) return false
    const ang = (Math.acos(Math.max(-1, Math.min(1, (v1x * v2x + v1y * v2y) / den))) * 180) / Math.PI
    if (ang < 35 || ang > 145) return false
  }
  return true
}

/** Is the (normalised) quad convex and non-degenerate? Used by the crop editor too. */
export function isConvexQuad(q: Quad): boolean {
  let sign = 0
  for (let i = 0; i < 4; i++) {
    const c = cross(q[i], q[(i + 1) % 4], q[(i + 2) % 4])
    if (Math.abs(c) < 1e-9) return false
    const s = Math.sign(c)
    if (sign && s !== sign) return false
    sign = s
  }
  return polygonArea(q) > 0.002
}

function bestFromBinary(bin: Uint8Array, w: number, h: number): DetectResult {
  const { labels, comps } = components(bin, w, h)
  const frame = w * h
  const big = comps
    .filter((c) => (c.maxX - c.minX + 1) * (c.maxY - c.minY + 1) >= MIN_AREA * frame && c.count > 30)
    .sort((a, b) => (b.maxX - b.minX) * (b.maxY - b.minY) - (a.maxX - a.minX) * (a.maxY - a.minY))
    .slice(0, 6)
  let best: DetectResult = { quad: null, score: 0 }
  for (const c of big) {
    const pts: Pt[] = []
    for (let y = c.minY; y <= c.maxY; y++) {
      let lo = -1
      let hi = -1
      const row = y * w
      for (let x = c.minX; x <= c.maxX; x++) {
        if (labels[row + x] === c.label) {
          if (lo < 0) lo = x
          hi = x
        }
      }
      if (lo >= 0) {
        pts.push([lo, y])
        if (hi !== lo) pts.push([hi, y])
      }
    }
    const hull = convexHull(pts)
    if (hull.length < 4) continue
    const hullArea = polygonArea(hull)
    if (hullArea < MIN_AREA * frame || hullArea > MAX_AREA * frame) continue
    const mq = maxAreaQuad(simplify(hull, HULL_MAX))
    if (!mq) continue
    const fit = mq.area / hullArea
    if (fit < MIN_FIT) continue
    const q = orderQuad(mq.quad)
    if (!anglesOk(q)) continue
    const coverage = mq.area / frame
    const score = Math.min(1, ((fit - MIN_FIT) / (1 - MIN_FIT)) * 0.6 + Math.min(1, coverage / 0.35) * 0.4)
    if (score > best.score) {
      best = { quad: q.map(([x, y]) => [x / (w - 1), y / (h - 1)]) as Quad, score }
    }
  }
  return best
}

/** Find the document in an RGBA frame (ideally 240-400 px on the long side). */
export function detectQuad(rgba: Uint8ClampedArray | Uint8Array, w: number, h: number): DetectResult {
  if (w < 16 || h < 16) return { quad: null, score: 0 }
  const g = blur5(toGray(rgba, w, h), w, h)

  const edges = morph(sobelEdges(g, w, h), w, h, true)
  const byEdges = bestFromBinary(edges, w, h)
  if (byEdges.score > 0.85) return byEdges

  const t = otsu(g)
  const paper = new Uint8Array(w * h)
  for (let i = 0; i < g.length; i++) paper[i] = g[i] > t ? 1 : 0
  const opened = morph(morph(paper, w, h, false), w, h, true)
  const byPaper = bestFromBinary(opened, w, h)
  return byPaper.score > byEdges.score ? byPaper : byEdges
}

/** Largest corner displacement between two normalised quads. */
export function quadDistance(a: Quad, b: Quad): number {
  let d = 0
  for (let i = 0; i < 4; i++) d = Math.max(d, Math.hypot(a[i][0] - b[i][0], a[i][1] - b[i][1]))
  return d
}

export const FULL_QUAD: Quad = [
  [0, 0],
  [1, 0],
  [1, 1],
  [0, 1],
]

/** A gently inset quad: the default when nothing was detected. */
export const INSET_QUAD: Quad = [
  [0.06, 0.06],
  [0.94, 0.06],
  [0.94, 0.94],
  [0.06, 0.94],
]
