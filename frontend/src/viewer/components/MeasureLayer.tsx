/**
 * Measure tool page layer (mode "measure"): click points to measure a distance, a perimeter or an
 * area. Points snap to the page's vector geometry (path endpoints, midpoints, intersections; from
 * GET /api/edit/drawings) and to the grid / guides; Shift keeps 45° steps, Alt places freely.
 * Finished measurements stay on the page and in the Measurements panel until added as comments.
 */
import clsx from 'clsx'
import { MessageSquarePlus, Trash2 } from 'lucide-react'
import { useEffect, useMemo, useRef, useState } from 'react'
import { useT } from '../../lib/i18n'
import { getDrawings } from '../api'
import { cssToPdf, pdfToCss, type PageGeom } from '../coords'
import { angleOf, constrain45, dist, formatMeasure, measureValue, scaleFactor, snapToGeometry, type SnapHit } from '../measure'
import { newId } from '../ops'
import { useViewer } from '../store'
import type { MeasureKind, Measurement, PointT } from '../types'
import { usePageSnapper } from '../hooks/usePageSnapper'
import { addMeasurementComment } from '../measureActions'

const SNAP_PX = 9

export default function MeasureLayer({ page, geom, cssW, cssH }: { page: number; geom: PageGeom; cssW: number; cssH: number }) {
  const t = useT()
  const kind = useViewer((s) => s.measureKind)
  const scale = useViewer((s) => s.measureScale)
  const snapOn = useViewer((s) => s.measureSnap)
  const segments = useViewer((s) => s.drawings[page])
  const fileId = useViewer((s) => s.fileId)
  const measurements = useViewer((s) => s.measurements)
  const ref = useRef<HTMLDivElement>(null)
  const [points, setPoints] = useState<PointT[]>([])
  const [hover, setHover] = useState<{ p: PointT; hit: SnapHit | null } | null>(null)
  const [justDone, setJustDone] = useState<string | null>(null)
  const gridSnap = usePageSnapper(geom.scale)

  // Vector geometry for snapping, once per page and version.
  useEffect(() => {
    if (!snapOn || segments || !fileId) return
    const s = useViewer.getState()
    let alive = true
    getDrawings(fileId, page, s.password)
      .then((r) => alive && useViewer.getState().fileId === fileId && useViewer.getState().setDrawings(page, r.segments))
      .catch(() => alive && useViewer.getState().setDrawings(page, []))
    return () => {
      alive = false
    }
  }, [snapOn, segments, fileId, page])

  // Changing the kind starts over.
  const [prevKind, setPrevKind] = useState(kind)
  if (prevKind !== kind) {
    setPrevKind(kind)
    setPoints([])
  }

  const finish = (pts: PointT[]) => {
    setPoints([])
    setHover(null)
    const s = useViewer.getState()
    s.setMeasureLive(null)
    const need = kind === 'distance' ? 2 : 3
    if (pts.length < need) return
    const m: Measurement = { id: newId(), page, kind, points: pts.map((p) => [round1(p[0]), round1(p[1])]), value: measureValue(kind, pts, s.measureScale), created: Date.now() }
    s.addMeasurement(m)
    setJustDone(m.id)
  }

  // Enter finishes, Escape cancels, Backspace undoes the last point (before the viewer's own keys).
  useEffect(() => {
    if (!points.length) return
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        e.preventDefault()
        setPoints([])
        useViewer.getState().setMeasureLive(null)
      } else if (e.key === 'Enter') {
        e.preventDefault()
        finish(points)
      } else if (e.key === 'Backspace') {
        e.preventDefault()
        setPoints(points.slice(0, -1))
      }
    }
    window.addEventListener('keydown', onKey, true)
    return () => window.removeEventListener('keydown', onKey, true)
  })

  const resolve = (e: React.PointerEvent | React.MouseEvent): { p: PointT; hit: SnapHit | null } => {
    const r = ref.current!.getBoundingClientRect()
    const css: PointT = [Math.max(0, Math.min(cssW, e.clientX - r.left)), Math.max(0, Math.min(cssH, e.clientY - r.top))]
    let p = cssToPdf(geom, css)
    let hit: SnapHit | null = null
    if (!e.altKey) {
      if (e.shiftKey && points.length) p = constrain45(points[points.length - 1], p)
      else {
        if (snapOn && segments) hit = snapToGeometry(p, segments, SNAP_PX / geom.scale, kind === 'distance' ? [] : points)
        if (!hit && snapOn && points.length >= 2) hit = snapToGeometry(p, [], SNAP_PX / geom.scale, points)
        if (hit) p = hit.point
        else if (gridSnap.active) {
          const g = gridSnap.point(css)
          if (g[0] !== css[0] || g[1] !== css[1]) {
            p = cssToPdf(geom, g)
            hit = { point: p, kind: 'grid' }
          }
        }
      }
    }
    return { p, hit }
  }

  const live = (pts: PointT[], cur: PointT | null) => {
    const s = useViewer.getState()
    const all = cur ? [...pts, cur] : pts
    if (!pts.length) return s.setMeasureLive(null)
    const last = pts[pts.length - 1]
    s.setMeasureLive({
      kind,
      value: all.length >= (kind === 'area' ? 3 : 2) ? measureValue(kind, all, s.measureScale) : 0,
      segment: cur ? dist(last, cur) * scaleFactor(s.measureScale) : 0,
      angle: cur ? angleOf(last, cur) : 0,
      points: all.length,
    })
  }

  const onPointerDown = (e: React.PointerEvent<HTMLDivElement>) => {
    if (e.button !== 0) return
    setJustDone(null)
    const { p, hit } = resolve(e)
    // Closing the shape on its first point.
    if (hit?.kind === 'start' && points.length >= 3) {
      // A perimeter closed on its first point includes the closing side.
      finish(kind === 'perimeter' ? [...points, points[0]] : points)
      return
    }
    const next = [...points, p]
    if (kind === 'distance' && next.length === 2) {
      finish(next)
      return
    }
    setPoints(next)
    live(next, null)
  }
  const onPointerMove = (e: React.PointerEvent<HTMLDivElement>) => {
    const h = resolve(e)
    setHover(h)
    if (points.length) live(points, h.p)
  }
  const onDoubleClick = () => {
    if (kind === 'distance') return
    // The two clicks of a double-click both added a point: keep one.
    const n = points.length
    const pts = n >= 2 && dist(points[n - 1], points[n - 2]) < 3 / geom.scale ? points.slice(0, -1) : points
    if (pts.length >= 3) finish(pts)
  }

  const css = (p: PointT) => pdfToCss(geom, p)
  const pageMeasurements = useMemo(() => measurements.filter((m) => m.page === page && !m.opId), [measurements, page])
  const preview = hover && points.length ? [...points, hover.p] : points
  const previewValue = preview.length >= (kind === 'area' ? 3 : 2) ? formatMeasure(kind, measureValue(kind, preview, scale), scale) : null

  return (
    <div ref={ref} className="v-measure-layer" onPointerDown={onPointerDown} onPointerMove={onPointerMove} onPointerLeave={() => setHover(null)} onDoubleClick={onDoubleClick}>
      <svg className="pointer-events-none absolute inset-0 h-full w-full overflow-visible">
        {pageMeasurements.map((m) => (
          <MeasureShape key={m.id} kind={m.kind} pts={m.points.map(css)} label={formatMeasure(m.kind, m.value, scale)} highlight={m.id === justDone} />
        ))}
        {preview.length > 0 && <MeasureShape kind={kind} pts={preview.map(css)} label={previewValue} live />}
        {hover?.hit && <SnapMark at={css(hover.hit.point)} kind={hover.hit.kind} />}
      </svg>
      {hover?.hit && <span className="v-snap-label" style={{ left: css(hover.hit.point)[0] + 10, top: css(hover.hit.point)[1] + 8 }}>{t(`ms.snap.${hover.hit.kind}`)}</span>}
      {justDone && <DoneCard id={justDone} geom={geom} onClose={() => setJustDone(null)} />}
    </div>
  )
}

function round1(n: number): number {
  return Math.round(n * 10) / 10
}

export function MeasureShape({ kind, pts, label, live, highlight }: { kind: MeasureKind; pts: PointT[]; label: string | null; live?: boolean; highlight?: boolean }) {
  if (!pts.length) return null
  const color = '#e11d48'
  const poly = pts.map((p) => p.join(',')).join(' ')
  const anchor = kind === 'area' ? centroid(pts) : midpointOfPath(pts)
  return (
    <g className={clsx(highlight && 'v-measure-new')}>
      {kind === 'area' && pts.length >= 3 ? <polygon points={poly} fill="rgba(225,29,72,0.12)" stroke={color} strokeWidth={1.5} strokeDasharray={live ? '5 3' : undefined} /> : <polyline points={poly} fill="none" stroke={color} strokeWidth={1.5} strokeDasharray={live ? '5 3' : undefined} />}
      {kind === 'distance' &&
        pts.length === 2 &&
        pts.map((p, i) => {
          const o = pts[1 - i]
          const a = Math.atan2(o[1] - p[1], o[0] - p[0]) + Math.PI / 2
          return <line key={i} x1={p[0] + Math.cos(a) * 6} y1={p[1] + Math.sin(a) * 6} x2={p[0] - Math.cos(a) * 6} y2={p[1] - Math.sin(a) * 6} stroke={color} strokeWidth={1.5} />
        })}
      {pts.map((p, i) => (
        <circle key={i} cx={p[0]} cy={p[1]} r={2.5} fill="#fff" stroke={color} strokeWidth={1.25} />
      ))}
      {label && (
        <g transform={`translate(${anchor[0]},${anchor[1] - 10})`}>
          <rect x={-label.length * 3.4 - 6} y={-10} width={label.length * 6.8 + 12} height={18} rx={4} fill={color} opacity={0.92} />
          <text textAnchor="middle" y={3} fontSize={11} fontWeight={600} fill="#fff" style={{ fontVariantNumeric: 'tabular-nums' }}>
            {label}
          </text>
        </g>
      )}
    </g>
  )
}

function centroid(pts: PointT[]): PointT {
  const x = pts.reduce((a, p) => a + p[0], 0) / pts.length
  const y = pts.reduce((a, p) => a + p[1], 0) / pts.length
  return [x, y]
}

function midpointOfPath(pts: PointT[]): PointT {
  if (pts.length < 2) return pts[0]
  const i = Math.floor((pts.length - 1) / 2)
  return [(pts[i][0] + pts[i + 1][0]) / 2, (pts[i][1] + pts[i + 1][1]) / 2]
}

function SnapMark({ at, kind }: { at: PointT; kind: SnapHit['kind'] }) {
  const [x, y] = at
  const c = '#0ea5e9'
  if (kind === 'midpoint') return <path d={`M ${x} ${y - 6} L ${x + 6} ${y + 5} L ${x - 6} ${y + 5} Z`} fill="none" stroke={c} strokeWidth={1.5} />
  if (kind === 'intersection')
    return (
      <g stroke={c} strokeWidth={1.75}>
        <line x1={x - 5} y1={y - 5} x2={x + 5} y2={y + 5} />
        <line x1={x - 5} y1={y + 5} x2={x + 5} y2={y - 5} />
      </g>
    )
  if (kind === 'path' || kind === 'grid') return <circle cx={x} cy={y} r={4} fill="none" stroke={c} strokeWidth={1.5} />
  return <rect x={x - 4.5} y={y - 4.5} width={9} height={9} fill="none" stroke={kind === 'start' ? '#16a34a' : c} strokeWidth={1.5} />
}

/** Small card after a measurement: add it as a comment (a pending `measure` edit) or discard it. */
function DoneCard({ id, geom, onClose }: { id: string; geom: PageGeom; onClose: () => void }) {
  const t = useT()
  const m = useViewer((s) => s.measurements.find((x) => x.id === id))
  const scale = useViewer((s) => s.measureScale)
  if (!m || m.opId) return null
  const last = pdfToCss(geom, m.points[m.points.length - 1])
  return (
    <div className="v-fade-in absolute z-30 flex items-center gap-1 rounded-lg border border-neutral-200 bg-white p-1 text-xs shadow-xl dark:border-neutral-700 dark:bg-neutral-900" style={{ left: last[0] + 10, top: last[1] + 10 }} onPointerDown={(e) => e.stopPropagation()}>
      <span className="px-1.5 font-semibold tabular-nums">{formatMeasure(m.kind, m.value, scale)}</span>
      <button
        type="button"
        className="inline-flex items-center gap-1 rounded bg-brand-600 px-2 py-1 font-medium text-white hover:bg-brand-700"
        onClick={() => {
          addMeasurementComment(m)
          onClose()
        }}
      >
        <MessageSquarePlus size={13} /> {t('ms.addComment')}
      </button>
      <button
        type="button"
        aria-label={t('ms.discard')}
        title={t('ms.discard')}
        className="grid size-6 place-items-center rounded text-neutral-500 hover:bg-neutral-100 hover:text-red-600 dark:hover:bg-neutral-800"
        onClick={() => {
          useViewer.getState().removeMeasurement(m.id)
          onClose()
        }}
      >
        <Trash2 size={13} />
      </button>
    </div>
  )
}

/** Finished measurements (not yet comments) stay visible on their page outside the Measure tool. */
export function MeasurementsGhost({ page, geom }: { page: number; geom: PageGeom }) {
  const measurements = useViewer((s) => s.measurements)
  const scale = useViewer((s) => s.measureScale)
  const list = useMemo(() => measurements.filter((m) => m.page === page && !m.opId), [measurements, page])
  if (!list.length) return null
  return (
    <svg className="pointer-events-none absolute inset-0 z-[2] h-full w-full overflow-visible" aria-hidden>
      {list.map((m) => (
        <MeasureShape key={m.id} kind={m.kind} pts={m.points.map((p) => pdfToCss(geom, p))} label={formatMeasure(m.kind, m.value, scale)} />
      ))}
    </svg>
  )
}
