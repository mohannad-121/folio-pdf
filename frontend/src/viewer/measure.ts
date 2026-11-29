/**
 * Measure tool maths (Acrobat's Measure: distance, perimeter, area): calibration, values,
 * formatting, snapping to vector geometry and CSV export. Coordinates are displayed-page points.
 */
import { loadPref, savePref } from './prefs'
import type { MeasureDocUnit, MeasureKind, MeasureRealUnit, MeasureScale, Measurement, PointT } from './types'

export const DOC_UNITS: MeasureDocUnit[] = ['pt', 'in', 'mm', 'cm']
export const REAL_UNITS: MeasureRealUnit[] = ['pt', 'in', 'ft', 'yd', 'mi', 'mm', 'cm', 'm', 'km']
const PT_PER: Record<MeasureDocUnit, number> = { pt: 1, in: 72, mm: 72 / 25.4, cm: 72 / 2.54 }

export const DEFAULT_SCALE: MeasureScale = { doc_value: 1, doc_unit: 'in', real_value: 1, real_unit: 'in', precision: 2 }

/** Real units per PDF point. */
export function scaleFactor(s: MeasureScale): number {
  return s.real_value / (s.doc_value * PT_PER[s.doc_unit])
}

export function scaleLabel(s: MeasureScale): string {
  return `${trim(s.doc_value)} ${s.doc_unit} = ${trim(s.real_value)} ${s.real_unit}`
}

function trim(n: number): string {
  return String(Math.round(n * 1e6) / 1e6)
}

export function isDefaultScale(s: MeasureScale): boolean {
  return s.doc_value === 1 && s.doc_unit === 'in' && s.real_value === 1 && s.real_unit === 'in' && s.precision === 2
}

export function normaliseScale(raw: unknown): MeasureScale {
  const r = (raw && typeof raw === 'object' ? raw : {}) as Partial<MeasureScale>
  const pos = (v: unknown, d: number) => (typeof v === 'number' && Number.isFinite(v) && v > 0 ? v : d)
  return {
    doc_value: pos(r.doc_value, 1),
    doc_unit: DOC_UNITS.includes(r.doc_unit as MeasureDocUnit) ? (r.doc_unit as MeasureDocUnit) : 'in',
    real_value: pos(r.real_value, 1),
    real_unit: REAL_UNITS.includes(r.real_unit as MeasureRealUnit) ? (r.real_unit as MeasureRealUnit) : 'in',
    precision: typeof r.precision === 'number' && r.precision >= 0 && r.precision <= 6 ? Math.round(r.precision) : 2,
  }
}

const scaleKey = (fp: string) => `folio.viewer.measureScale.${fp}`
export function loadScale(fingerprint: string): MeasureScale | null {
  const raw = loadPref<unknown>(scaleKey(fingerprint), null)
  return raw ? normaliseScale(raw) : null
}
export function saveScale(fingerprint: string, s: MeasureScale): void {
  savePref(scaleKey(fingerprint), s)
}

export function dist(a: PointT, b: PointT): number {
  return Math.hypot(b[0] - a[0], b[1] - a[1])
}

export function pathLength(points: PointT[], closed = false): number {
  let d = 0
  for (let i = 1; i < points.length; i++) d += dist(points[i - 1], points[i])
  if (closed && points.length > 2) d += dist(points[points.length - 1], points[0])
  return d
}

export function polygonArea(points: PointT[]): number {
  let a = 0
  for (let i = 0; i < points.length; i++) {
    const [x0, y0] = points[i]
    const [x1, y1] = points[(i + 1) % points.length]
    a += x0 * y1 - x1 * y0
  }
  return Math.abs(a) / 2
}

/** Measured value in real units (distance, perimeter) or square real units (area). Matches edit.py. */
export function measureValue(kind: MeasureKind, points: PointT[], s: MeasureScale): number {
  const f = scaleFactor(s)
  if (kind === 'area') return polygonArea(points) * f * f
  return pathLength(points) * f
}

export function unitOf(kind: MeasureKind, s: MeasureScale): string {
  return kind === 'area' ? `sq ${s.real_unit}` : s.real_unit
}

export function formatMeasure(kind: MeasureKind, value: number, s: MeasureScale): string {
  return `${value.toFixed(s.precision)} ${unitOf(kind, s)}`
}

/** Angle of a segment in degrees, counter-clockwise from the x axis (as Acrobat shows it). */
export function angleOf(a: PointT, b: PointT): number {
  const deg = (Math.atan2(a[1] - b[1], b[0] - a[0]) * 180) / Math.PI
  return Math.round(((deg + 360) % 360) * 10) / 10
}

/** Constrain `p` to 45° steps from `from` (Shift while measuring). */
export function constrain45(from: PointT, p: PointT): PointT {
  const d = dist(from, p)
  const ang = Math.round(Math.atan2(p[1] - from[1], p[0] - from[0]) / (Math.PI / 4)) * (Math.PI / 4)
  return [from[0] + Math.cos(ang) * d, from[1] + Math.sin(ang) * d]
}

// ---- snapping to vector geometry --------------------------------------------------------------

export type Segment = [number, number, number, number]
export type SnapKind = 'endpoint' | 'midpoint' | 'intersection' | 'path' | 'start' | 'grid'

export interface SnapHit {
  point: PointT
  kind: SnapKind
}

function closestOnSegment(p: PointT, s: Segment): PointT {
  const dx = s[2] - s[0]
  const dy = s[3] - s[1]
  const len2 = dx * dx + dy * dy
  if (!len2) return [s[0], s[1]]
  const t = Math.max(0, Math.min(1, ((p[0] - s[0]) * dx + (p[1] - s[1]) * dy) / len2))
  return [s[0] + t * dx, s[1] + t * dy]
}

export function intersect(a: Segment, b: Segment): PointT | null {
  const d = (a[2] - a[0]) * (b[3] - b[1]) - (a[3] - a[1]) * (b[2] - b[0])
  if (Math.abs(d) < 1e-9) return null
  const t = ((b[0] - a[0]) * (b[3] - b[1]) - (b[1] - a[1]) * (b[2] - b[0])) / d
  const u = ((b[0] - a[0]) * (a[3] - a[1]) - (b[1] - a[1]) * (a[2] - a[0])) / d
  if (t < -1e-6 || t > 1 + 1e-6 || u < -1e-6 || u > 1 + 1e-6) return null
  return [a[0] + t * (a[2] - a[0]), a[1] + t * (a[3] - a[1])]
}

/**
 * Best snap target within `radius` points of `p`: endpoints and intersections first, then
 * midpoints, then the nearest point on a path. `extra` are points of the measurement in progress
 * (its first point closes a polygon).
 */
export function snapToGeometry(p: PointT, segments: Segment[], radius: number, extra: PointT[] = []): SnapHit | null {
  const r2 = radius * radius
  const near: Segment[] = []
  for (const s of segments) {
    const minX = Math.min(s[0], s[2]) - radius
    const maxX = Math.max(s[0], s[2]) + radius
    const minY = Math.min(s[1], s[3]) - radius
    const maxY = Math.max(s[1], s[3]) + radius
    if (p[0] >= minX && p[0] <= maxX && p[1] >= minY && p[1] <= maxY) near.push(s)
  }
  let best: SnapHit | null = null
  let bestD = Infinity
  const consider = (pt: PointT, kind: SnapKind, bias = 0) => {
    const d = (pt[0] - p[0]) ** 2 + (pt[1] - p[1]) ** 2
    if (d > r2) return
    const score = d + bias * r2
    if (score < bestD) {
      bestD = score
      best = { point: pt, kind }
    }
  }
  extra.forEach((pt, i) => consider(pt, i === 0 ? 'start' : 'endpoint'))
  for (const s of near) {
    consider([s[0], s[1]], 'endpoint')
    consider([s[2], s[3]], 'endpoint')
  }
  const limited = near.length > 80 ? near.slice(0, 80) : near
  for (let i = 0; i < limited.length; i++) {
    for (let j = i + 1; j < limited.length; j++) {
      const x = intersect(limited[i], limited[j])
      if (x) consider(x, 'intersection')
    }
  }
  for (const s of near) consider([(s[0] + s[2]) / 2, (s[1] + s[3]) / 2], 'midpoint', 0.15)
  if (!best) for (const s of near) consider(closestOnSegment(p, s), 'path', 0.4)
  return best
}

// ---- CSV ------------------------------------------------------------------------------------------

function csvCell(v: string | number): string {
  const s = String(v)
  return /[",\n]/.test(s) ? `"${s.replace(/"/g, '""')}"` : s
}

export function measurementsCsv(items: Measurement[], s: MeasureScale, labels: Record<MeasureKind, string>): string {
  const rows: (string | number)[][] = [['#', 'Page', 'Type', 'Value', 'Unit', 'Scale', 'Points (pt)']]
  items.forEach((m, i) => {
    rows.push([i + 1, m.page, labels[m.kind], m.value.toFixed(s.precision), unitOf(m.kind, s), scaleLabel(s), m.points.map((p) => `${p[0].toFixed(1)} ${p[1].toFixed(1)}`).join('; ')])
  })
  return '﻿' + rows.map((r) => r.map(csvCell).join(',')).join('\r\n') + '\r\n'
}

/** Save text as a file in the browser. */
export function downloadText(name: string, text: string, type = 'text/csv'): void {
  const url = URL.createObjectURL(new Blob([text], { type }))
  const a = document.createElement('a')
  a.href = url
  a.download = name
  document.body.appendChild(a)
  a.click()
  a.remove()
  setTimeout(() => URL.revokeObjectURL(url), 1000)
}
