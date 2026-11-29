/** Measurements panel (finished measurements, calibration, CSV export) and the calibration dialog. */
import clsx from 'clsx'
import { Check, Download, MessageSquarePlus, Ruler, Settings2, Trash2 } from 'lucide-react'
import { useMemo, useState } from 'react'
import { useT } from '../../lib/i18n'
import { DOC_UNITS, formatMeasure, measureValue, normaliseScale, pathLength, REAL_UNITS, scaleLabel } from '../measure'
import { addMeasurementComment, exportMeasurementsCsv, kindLabels, revalueMeasurements } from '../measureActions'
import { useViewer } from '../store'
import type { MeasureDocUnit, MeasureRealUnit, MeasureScale } from '../types'
import { PanelEmpty, PanelTitle } from './panelUi'
import { iconBtn, smallBtn } from './panelStyles'
import { btnCls, btnPrimaryCls, Dialog, Field, inputCls } from './ui'

export default function MeasurementsPanel() {
  const t = useT()
  const items = useViewer((s) => s.measurements)
  const scale = useViewer((s) => s.measureScale)
  const ops = useViewer((s) => s.ops)
  const mode = useViewer((s) => s.mode)
  const labels = kindLabels()
  const live = useMemo(() => new Set(ops.map((p) => p.id)), [ops])
  const totals = useMemo(() => {
    const out: Record<string, number> = {}
    for (const m of items) out[m.kind] = (out[m.kind] ?? 0) + m.value
    return out
  }, [items])
  const s = useViewer.getState()

  return (
    <div className="flex min-h-full flex-col text-sm">
      <PanelTitle title={t('ms.title')} count={items.length}>
        <button type="button" className={iconBtn} aria-label={t('ms.calibrate')} title={t('ms.calibrate')} onClick={() => s.setDialog('calibrate')}>
          <Settings2 size={15} />
        </button>
        <button type="button" className={iconBtn} aria-label={t('ms.exportCsv')} title={t('ms.exportCsv')} disabled={!items.length} onClick={exportMeasurementsCsv}>
          <Download size={15} />
        </button>
      </PanelTitle>
      <div className="flex items-center gap-2 border-b border-neutral-100 px-3 py-2 text-[11px] text-neutral-500 dark:border-neutral-800/70">
        <Ruler size={13} className="shrink-0" />
        <span className="min-w-0 flex-1 truncate">
          {t('ms.scale')}: <span className="font-medium text-neutral-700 dark:text-neutral-200">{scaleLabel(scale)}</span>
        </span>
        <button type="button" className="shrink-0 font-medium text-brand-700 hover:underline dark:text-brand-300" onClick={() => s.setDialog('calibrate')}>
          {t('ms.change')}
        </button>
      </div>
      {!items.length ? (
        <PanelEmpty icon={<Ruler size={18} />} text={t('ms.empty')}>
          {mode !== 'measure' && (
            <button type="button" className={smallBtn} onClick={() => s.setMode('measure')}>
              {t('ms.start')}
            </button>
          )}
        </PanelEmpty>
      ) : (
        <>
          <ul className="flex-1 divide-y divide-neutral-100 dark:divide-neutral-800/70">
            {items.map((m, i) => {
              // "Saved" only after a Save wrote it; an op removed by undo or deleted from the
              // pending list leaves the measurement free to be added again.
              const saved = !!m.saved
              const added = !saved && !!m.opId && live.has(m.opId)
              const xs = m.points.map((p) => p[0])
              const ys = m.points.map((p) => p[1])
              const rect: [number, number, number, number] = [Math.min(...xs), Math.min(...ys), Math.max(...xs), Math.max(...ys)]
              return (
                <li key={m.id} className="group flex items-center gap-2 px-3 py-1.5 hover:bg-neutral-50 dark:hover:bg-neutral-900">
                  <button type="button" className="flex min-w-0 flex-1 items-center gap-2 text-start" onClick={() => s.focusRect(m.page, rect)}>
                    <span className="grid size-6 shrink-0 place-items-center rounded bg-rose-50 text-[10px] font-semibold tabular-nums text-rose-700 dark:bg-rose-950/40 dark:text-rose-300">{i + 1}</span>
                    <span className="min-w-0 flex-1">
                      <span className="block truncate text-xs font-semibold tabular-nums">{formatMeasure(m.kind, m.value, scale)}</span>
                      <span className="block truncate text-[11px] text-neutral-500">
                        {labels[m.kind]} · {t('ms.pageN', { page: m.page })}
                        {m.kind !== 'distance' && ` · ${t('ms.nPoints', { count: m.points.length })}`}
                      </span>
                    </span>
                  </button>
                  {added || saved ? (
                    <span className="flex shrink-0 items-center gap-1 text-[10px] font-medium text-emerald-700 dark:text-emerald-300" title={saved ? t('ms.saved') : t('ms.addedPending')}>
                      <Check size={12} /> {saved ? t('ms.saved') : t('ms.inComments')}
                    </span>
                  ) : (
                    <button type="button" className={iconBtn} aria-label={t('ms.addComment')} title={t('ms.addComment')} onClick={() => addMeasurementComment(m)}>
                      <MessageSquarePlus size={14} />
                    </button>
                  )}
                  <button type="button" className={clsx(iconBtn, 'hover:text-red-600')} aria-label={t('ms.discard')} title={t('ms.discard')} onClick={() => s.removeMeasurement(m.id)}>
                    <Trash2 size={13} />
                  </button>
                </li>
              )
            })}
          </ul>
          <div className="space-y-0.5 border-t border-neutral-100 px-3 py-2 text-[11px] text-neutral-500 dark:border-neutral-800/70">
            {Object.entries(totals).map(([k, v]) => (
              <div key={k} className="flex justify-between">
                <span>{t('ms.total', { kind: labels[k as keyof typeof labels] })}</span>
                <span className="font-medium tabular-nums text-neutral-700 dark:text-neutral-200">{formatMeasure(k as keyof typeof labels, v, scale)}</span>
              </div>
            ))}
            <button type="button" className="mt-1 text-[11px] font-medium text-red-600 hover:underline dark:text-red-400" onClick={() => s.clearMeasurements()}>
              {t('ms.clearAll')}
            </button>
          </div>
        </>
      )}
    </div>
  )
}

/** Calibration: page distance = real distance, units and precision; or derived from the last line. */
export function CalibrateDialog({ onClose }: { onClose: () => void }) {
  const t = useT()
  const current = useViewer((s) => s.measureScale)
  const lastLine = useViewer((s) => [...s.measurements].reverse().find((m) => m.kind === 'distance'))
  const [v, setV] = useState<MeasureScale>(current)
  const [known, setKnown] = useState('')
  const num = (x: string) => {
    const n = Number(x.replace(',', '.'))
    return Number.isFinite(n) && n > 0 ? n : null
  }
  const apply = (next: MeasureScale) => {
    const sc = normaliseScale(next)
    const s = useViewer.getState()
    s.setMeasureScale(sc)
    revalueMeasurements((m) => measureValue(m.kind, m.points, sc), sc)
    s.notify('success', t('ms.calibrated', { scale: scaleLabel(sc) }))
    onClose()
  }
  const fromLine = () => {
    const k = num(known)
    if (!lastLine || !k) return
    // The line is `len` points long on the page and `k` real units in the world.
    const lenIn = pathLength(lastLine.points) / 72
    apply({ ...v, doc_value: Math.round(lenIn * 10000) / 10000, doc_unit: 'in', real_value: k })
  }
  return (
    <Dialog
      title={t('ms.calibrateTitle')}
      onClose={onClose}
      width="max-w-md"
      footer={
        <>
          <button type="button" className={btnCls} onClick={() => apply({ doc_value: 1, doc_unit: 'in', real_value: 1, real_unit: 'in', precision: 2 })}>
            {t('common.reset')}
          </button>
          <span className="flex-1" />
          <button type="button" className={btnCls} onClick={onClose}>
            {t('common.cancel')}
          </button>
          <button type="button" className={btnPrimaryCls} onClick={() => apply(v)}>
            {t('ms.apply')}
          </button>
        </>
      }
    >
      <div className="space-y-4">
        <p className="text-xs text-neutral-500">{t('ms.calibrateHint')}</p>
        <div className="flex flex-wrap items-end gap-2">
          <Field label={t('ms.onPage')}>
            <span className="flex gap-1">
              <input type="number" min={0} step="any" value={v.doc_value} onChange={(e) => setV({ ...v, doc_value: num(e.target.value) ?? v.doc_value })} className={clsx(inputCls, 'w-20')} aria-label={t('ms.onPage')} />
              <select value={v.doc_unit} onChange={(e) => setV({ ...v, doc_unit: e.target.value as MeasureDocUnit })} className={clsx(inputCls, 'w-16')} aria-label={t('ms.pageUnit')}>
                {DOC_UNITS.map((u) => (
                  <option key={u}>{u}</option>
                ))}
              </select>
            </span>
          </Field>
          <span className="pb-1.5 text-lg text-neutral-400">=</span>
          <Field label={t('ms.inReality')}>
            <span className="flex gap-1">
              <input type="number" min={0} step="any" value={v.real_value} onChange={(e) => setV({ ...v, real_value: num(e.target.value) ?? v.real_value })} className={clsx(inputCls, 'w-24')} aria-label={t('ms.inReality')} />
              <select value={v.real_unit} onChange={(e) => setV({ ...v, real_unit: e.target.value as MeasureRealUnit })} className={clsx(inputCls, 'w-16')} aria-label={t('ms.realUnit')}>
                {REAL_UNITS.map((u) => (
                  <option key={u}>{u}</option>
                ))}
              </select>
            </span>
          </Field>
          <Field label={t('ms.precision')}>
            <select value={v.precision} onChange={(e) => setV({ ...v, precision: Number(e.target.value) })} className={clsx(inputCls, 'w-24')}>
              {[0, 1, 2, 3, 4].map((p) => (
                <option key={p} value={p}>
                  {p === 0 ? '1' : `0.${'0'.repeat(p - 1)}1`}
                </option>
              ))}
            </select>
          </Field>
        </div>
        <p className="text-xs text-neutral-500">
          {t('ms.preview')}: <span className="font-medium text-neutral-800 dark:text-neutral-200">{scaleLabel(normaliseScale(v))}</span>
        </p>
        <div className="rounded-lg border border-neutral-200 p-3 dark:border-neutral-700">
          <p className="mb-2 text-xs font-medium">{t('ms.fromLine')}</p>
          {lastLine ? (
            <div className="flex items-center gap-2 text-xs">
              <span className="text-neutral-500">{t('ms.lastLineIs')}</span>
              <input type="number" min={0} step="any" value={known} onChange={(e) => setKnown(e.target.value)} placeholder="10" className={clsx(inputCls, 'w-20')} aria-label={t('ms.knownLength')} />
              <span>{v.real_unit}</span>
              <button type="button" className={smallBtn} disabled={!num(known)} onClick={fromLine}>
                {t('ms.useLine')}
              </button>
            </div>
          ) : (
            <p className="text-xs text-neutral-500">{t('ms.fromLineHint')}</p>
          )}
        </div>
      </div>
    </Dialog>
  )
}
