/** Store actions of the Measure tool (kept apart from measure.ts, which the store itself imports). */
import { translate } from '../lib/i18n'
import { reviewerName } from './comments'
import { downloadText, formatMeasure, measurementsCsv } from './measure'
import { useViewer, type DocStore } from './store'
import type { MeasureKind, MeasureScale, Measurement } from './types'

/** Queue a measurement as a `measure` edit (Line / PolyLine / Polygon with /Measure), saved with the document. */
export function addMeasurementComment(m: Measurement): void {
  const s = useViewer.getState()
  if (m.opId && s.ops.some((p) => p.id === m.opId)) return
  const opId = s.addOp(
    {
      type: 'measure',
      page: m.page,
      kind: m.kind,
      points: m.points,
      scale: s.measureScale,
      stroke: '#e11d48',
      fill: m.kind === 'area' ? '#fecdd3' : null,
      width: 1,
      opacity: 1,
      label: formatMeasure(m.kind, m.value, s.measureScale),
      author: reviewerName(),
    },
    false,
  )
  s.updateMeasurement(m.id, { opId })
  s.notify('success', translate('ms.added'))
}

export function kindLabels(): Record<MeasureKind, string> {
  return { distance: translate('ms.kind.distance'), perimeter: translate('ms.kind.perimeter'), area: translate('ms.kind.area') }
}

export function exportMeasurementsCsv(): void {
  const s = useViewer.getState()
  if (!s.measurements.length) return
  const base = (s.info?.file.name ?? 'document').replace(/\.pdf$/i, '')
  downloadText(`${base}-measurements.csv`, measurementsCsv(s.measurements, s.measureScale, kindLabels()))
}

/**
 * Recompute every measurement's value after the calibration changed. Measurements already queued
 * as `measure` ops get the new scale and label too (one undo step), so what is saved matches what
 * the panel shows.
 */
export function revalueMeasurements(value: (m: Measurement) => number, scale?: MeasureScale): void {
  const s = useViewer.getState()
  const measurements = s.measurements.map((m) => ({ ...m, value: value(m) }))
  useViewer.setState({ measurements })
  if (!scale) return
  const byOp = new Map(measurements.filter((m) => m.opId).map((m) => [m.opId!, m]))
  let changed = false
  const ops = s.ops.map((p) => {
    const m = byOp.get(p.id)
    if (!m || p.op.type !== 'measure') return p
    changed = true
    return { id: p.id, op: { ...p.op, scale, label: formatMeasure(m.kind, m.value, scale) } }
  })
  if (changed) s.commitOps(ops)
}

/** After a successful save: measurements whose comment was written are marked as saved. */
export function markSavedMeasurements(store: DocStore | undefined, savedOpIds: Iterable<string>): void {
  if (!store) return
  const ids = new Set(savedOpIds)
  const list = store.getState().measurements
  if (!list.some((m) => m.opId && ids.has(m.opId))) return
  store.setState({ measurements: list.map((m) => (m.opId && ids.has(m.opId) ? { ...m, saved: true } : m)) })
}
