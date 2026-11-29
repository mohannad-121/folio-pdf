/**
 * Units, ruler ticks and snapping (grid + guides). Pure functions so they can be reasoned about
 * without the DOM. Positions are in displayed-page points unless a `scale` turns them into CSS px.
 */
import type { Guide, PointT, Unit } from './types'
import { translate } from '../lib/i18n'

export const UNITS: { v: Unit; label: string }[] = [
  { v: 'pt', get label() { return translate('viewer.snap.points') } },
  { v: 'mm', get label() { return translate('viewer.snap.millimetres') } },
  { v: 'cm', get label() { return translate('viewer.snap.centimetres') } },
  { v: 'in', get label() { return translate('viewer.snap.inches') } },
]

/** PDF points per unit. */
export const PT_PER_UNIT: Record<Unit, number> = { pt: 1, mm: 72 / 25.4, cm: 72 / 2.54, in: 72 }

export function toPt(value: number, unit: Unit): number {
  return value * PT_PER_UNIT[unit]
}

export function fromPt(pt: number, unit: Unit): number {
  return pt / PT_PER_UNIT[unit]
}

/** Grid step in points for the grid preferences. */
export function gridStepPt(view: { gridSpacing: number; unit: Unit }): number {
  return Math.max(1, toPt(view.gridSpacing, view.unit))
}

/** Re-express a grid spacing in another unit, rounded to a friendly value. */
export function convertSpacing(value: number, from: Unit, to: Unit): number {
  const v = fromPt(toPt(value, from), to)
  const q = to === 'pt' || to === 'mm' ? 1 : to === 'cm' ? 0.1 : 0.125
  return Math.max(q, Math.round(v / q) * q)
}

export function formatUnit(pt: number, unit: Unit): string {
  const v = fromPt(pt, unit)
  const digits = unit === 'pt' ? 0 : unit === 'mm' ? 1 : 2
  return `${v.toFixed(digits).replace(/\.?0+$/, '')} ${unit}`
}

const MAJOR_STEPS: Record<Unit, number[]> = {
  pt: [5, 10, 25, 50, 100, 250, 500, 1000],
  mm: [1, 2, 5, 10, 20, 50, 100, 200],
  cm: [0.1, 0.2, 0.5, 1, 2, 5, 10, 20],
  in: [0.0625, 0.125, 0.25, 0.5, 1, 2, 5, 10],
}

export interface RulerTicks {
  /** Major tick spacing in units. */
  major: number
  /** Minor ticks per major interval. */
  minor: number
}

/** Pick a major step so labelled ticks sit at least `minPx` apart at the given zoom (CSS px per pt). */
export function rulerTicks(unit: Unit, scale: number, minPx = 48): RulerTicks {
  const pxPerUnit = PT_PER_UNIT[unit] * scale
  const steps = MAJOR_STEPS[unit]
  let major = steps[steps.length - 1]
  for (const s of steps) {
    if (s * pxPerUnit >= minPx) {
      major = s
      break
    }
  }
  let minor = 5
  if (unit === 'in') minor = major >= 1 ? 8 : 4
  else if (unit === 'pt') minor = major % 10 === 0 ? 5 : 5
  else if (String(major).startsWith('2')) minor = 4
  return { major, minor }
}

export interface SnapOptions {
  /** Grid step in CSS px (0 / undefined = no grid snapping). */
  grid?: number
  /** Guide positions in CSS px along this axis. */
  guides?: number[]
  /** Snap radius for guides, CSS px. */
  threshold?: number
}

/**
 * Snap a 1-D value: guides win when within the threshold, else the grid when enabled.
 * Returns the input unchanged when nothing applies.
 */
export function snapValue(v: number, opts: SnapOptions): number {
  const threshold = opts.threshold ?? 6
  let best: number | null = null
  let bestD = Infinity
  for (const g of opts.guides ?? []) {
    const d = Math.abs(g - v)
    if (d <= threshold && d < bestD) {
      best = g
      bestD = d
    }
  }
  if (best != null) return best
  if (opts.grid && opts.grid > 0.5) return Math.round(v / opts.grid) * opts.grid
  return v
}

export interface Snapper {
  point: (p: PointT) => PointT
  x: (x: number) => number
  y: (y: number) => number
  /**
   * Offset that snaps the best of several edges of a moving object (e.g. left, centre, right).
   * Guides win over the grid; 0 when nothing applies.
   */
  adjust: (axis: 'x' | 'y', edges: number[]) => number
  active: boolean
}

export const NO_SNAP: Snapper = { point: (p) => p, x: (x) => x, y: (y) => y, adjust: () => 0, active: false }

function nearest(values: number[], lines: number[], threshold: number): number | null {
  let best: number | null = null
  for (const v of values) {
    for (const g of lines) {
      const d = g - v
      if (Math.abs(d) <= threshold && (best == null || Math.abs(d) < Math.abs(best))) best = d
    }
  }
  return best
}

/** Build a CSS-space snapper for a page from the grid preferences and the page's guides. */
export function makeSnapper(opts: { grid: boolean; gridStepPt: number; snapGuides: boolean; guides: Guide[]; scale: number; threshold?: number }): Snapper {
  const gridCss = opts.grid ? opts.gridStepPt * opts.scale : 0
  const threshold = opts.threshold ?? 6
  const gx = opts.snapGuides ? opts.guides.filter((g) => g.axis === 'x').map((g) => g.pos * opts.scale) : []
  const gy = opts.snapGuides ? opts.guides.filter((g) => g.axis === 'y').map((g) => g.pos * opts.scale) : []
  const active = gridCss > 0.5 || gx.length > 0 || gy.length > 0
  if (!active) return NO_SNAP
  const x = (v: number) => snapValue(v, { grid: gridCss, guides: gx, threshold })
  const y = (v: number) => snapValue(v, { grid: gridCss, guides: gy, threshold })
  const adjust = (axis: 'x' | 'y', edges: number[]): number => {
    if (!edges.length) return 0
    const guide = nearest(edges, axis === 'x' ? gx : gy, threshold)
    if (guide != null) return guide
    if (gridCss > 0.5) {
      let best: number | null = null
      for (const v of edges) {
        const d = Math.round(v / gridCss) * gridCss - v
        if (best == null || Math.abs(d) < Math.abs(best)) best = d
      }
      return best ?? 0
    }
    return 0
  }
  return { x, y, adjust, point: ([px, py]) => [x(px), y(py)], active }
}
