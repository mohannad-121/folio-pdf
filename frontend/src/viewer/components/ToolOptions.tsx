/** Second toolbar row for the comment tools and the Measure tool. */
import clsx from 'clsx'
import { Cloud, List, Magnet, MessageSquareQuote, Mic, Paperclip, Pentagon, Replace, Ruler, Spline, TextCursorInput } from 'lucide-react'
import type { ReactNode } from 'react'
import { useT } from '../../lib/i18n'
import { recordingSupported } from '../comments'
import { formatMeasure, scaleLabel, unitOf } from '../measure'
import { useViewer } from '../store'
import type { CommentTool, MeasureKind } from '../types'
import { ColorSwatches } from './ui'

const COMMENT_COLORS = ['#e11d48', '#f59e0b', '#16a34a', '#2563eb', '#7c3aed', '#111827']

function Seg<T extends string>({ items, value, onChange, label }: { items: { v: T; label: string; icon: ReactNode }[]; value: T; onChange: (v: T) => void; label: string }) {
  return (
    <div role="radiogroup" aria-label={label} className="flex shrink-0 items-center gap-0.5 rounded-md border border-neutral-200 p-0.5 dark:border-neutral-700">
      {items.map((it) => (
        <button
          key={it.v}
          type="button"
          role="radio"
          aria-checked={value === it.v}
          title={it.label}
          onClick={() => onChange(it.v)}
          className={clsx('flex items-center gap-1 rounded px-1.5 py-0.5 whitespace-nowrap', value === it.v ? 'bg-brand-100 font-medium text-brand-700 dark:bg-brand-900/50 dark:text-brand-200' : 'hover:bg-neutral-100 dark:hover:bg-neutral-800')}
        >
          {it.icon}
          <span className="hidden lg:inline">{it.label}</span>
        </button>
      ))}
    </div>
  )
}

export function CommentToolOptions({ row }: { row: string }) {
  const t = useT()
  const tool = useViewer((s) => s.commentTool)
  const color = useViewer((s) => s.style.color)
  const s = useViewer.getState()
  const tools: { v: CommentTool; label: string; icon: ReactNode }[] = [
    { v: 'callout', label: t('ct.tool.callout'), icon: <MessageSquareQuote size={14} /> },
    { v: 'cloud', label: t('ct.tool.cloud'), icon: <Cloud size={14} /> },
    { v: 'cloud-polygon', label: t('ct.tool.cloudPolygon'), icon: <Pentagon size={14} /> },
    { v: 'insert', label: t('ct.tool.insert'), icon: <TextCursorInput size={14} /> },
    { v: 'replace', label: t('ct.tool.replace'), icon: <Replace size={14} /> },
    { v: 'file', label: t('ct.tool.file'), icon: <Paperclip size={14} /> },
    { v: 'sound', label: t('ct.tool.sound'), icon: <Mic size={14} /> },
  ]
  const hints: Record<CommentTool, string> = {
    callout: t('ct.hint.callout'),
    cloud: t('ct.hint.cloud'),
    'cloud-polygon': t('ct.hint.cloudPolygon'),
    insert: t('ct.hint.insert'),
    replace: t('ct.hint.replace'),
    file: t('ct.hint.file'),
    sound: recordingSupported() ? t('ct.hint.sound') : t('ct.hint.soundNoMic'),
  }
  return (
    <div className={row}>
      <Seg items={tools} value={tool} onChange={(v) => s.setCommentTool(v)} label={t('v.commentTools')} />
      {tool !== 'insert' && tool !== 'replace' && <ColorSwatches colors={COMMENT_COLORS} value={color} onChange={(c) => s.setStyle({ color: c })} size="sm" />}
      <span className="truncate text-neutral-400">{hints[tool]}</span>
      <button type="button" className="ms-auto shrink-0 rounded-md px-2 py-0.5 font-medium text-brand-700 hover:bg-brand-50 dark:text-brand-300 dark:hover:bg-brand-900/30" onClick={() => s.setSidebar(true, 'annotations')}>
        {t('ct.openPanel')}
      </button>
    </div>
  )
}

export function MeasureToolOptions({ row }: { row: string }) {
  const t = useT()
  const kind = useViewer((s) => s.measureKind)
  const scale = useViewer((s) => s.measureScale)
  const snap = useViewer((s) => s.measureSnap)
  const live = useViewer((s) => s.measureLive)
  const count = useViewer((s) => s.measurements.length)
  const s = useViewer.getState()
  const kinds: { v: MeasureKind; label: string; icon: ReactNode }[] = [
    { v: 'distance', label: t('ms.kind.distance'), icon: <Ruler size={14} /> },
    { v: 'perimeter', label: t('ms.kind.perimeter'), icon: <Spline size={14} /> },
    { v: 'area', label: t('ms.kind.area'), icon: <Pentagon size={14} /> },
  ]
  const hint = kind === 'distance' ? t('ms.hint.distance') : t('ms.hint.poly')
  return (
    <div className={row}>
      <Seg items={kinds} value={kind} onChange={(v) => s.setMeasureKind(v)} label={t('v.measure')} />
      <button type="button" className="shrink-0 rounded-md border border-neutral-300 px-2 py-0.5 hover:bg-neutral-50 dark:border-neutral-600 dark:hover:bg-neutral-800" onClick={() => s.setDialog('calibrate')} title={t('ms.calibrate')}>
        {scaleLabel(scale)}
      </button>
      <button type="button" aria-pressed={snap} onClick={() => s.setMeasureSnap(!snap)} title={t('ms.snapTitle')} className={clsx('flex shrink-0 items-center gap-1 rounded-md px-2 py-0.5', snap ? 'bg-sky-100 text-sky-800 dark:bg-sky-900/40 dark:text-sky-200' : 'hover:bg-neutral-100 dark:hover:bg-neutral-800')}>
        <Magnet size={13} /> {t('ms.snap')}
      </button>
      <output aria-live="polite" className="min-w-0 shrink-0 tabular-nums font-medium text-neutral-800 dark:text-neutral-100">
        {live ? (
          <>
            {live.value > 0 && formatMeasure(live.kind, live.value, scale)}
            {live.segment > 0 && (
              <span className="ms-2 font-normal text-neutral-500">
                {t('ms.segment')} {live.segment.toFixed(scale.precision)} {unitOf('distance', scale)} · {live.angle}°
              </span>
            )}
          </>
        ) : null}
      </output>
      <span className="truncate text-neutral-400">{hint}</span>
      <button type="button" className="ms-auto flex shrink-0 items-center gap-1 rounded-md px-2 py-0.5 font-medium text-brand-700 hover:bg-brand-50 dark:text-brand-300 dark:hover:bg-brand-900/30" onClick={() => s.setSidebar(true, 'measurements')}>
        <List size={13} /> {t('ms.listN', { count })}
      </button>
    </div>
  )
}
