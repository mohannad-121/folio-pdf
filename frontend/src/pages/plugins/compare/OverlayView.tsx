/**
 * Single-pair views: onion skin (old blended over new with an opacity slider, or a difference
 * blend) and swipe (a draggable divider revealing old on the left and new on the right).
 */
import { useRef, useState, type PointerEvent as RPointerEvent } from 'react'
import clsx from 'clsx'
import { renderUrl } from '../../../lib/api'
import { Switch } from '../../../components/ui'
import { PageView } from './PageView'
import { pageSize, pairLabel, RENDER_SCALE, type Change, type DocSlot, type Pair } from './compareApi'
import { useT } from '../../../lib/i18n'

interface Props {
  kind: 'overlay' | 'swipe'
  old: DocSlot
  new: DocSlot
  pair: Pair
  changes: Change[]
  selectedId: number | null
  onSelect: (id: number) => void
  showMarks: boolean
  zoom: number
}

export function OverlayView({ kind, old: oldSlot, new: newSlot, pair, changes, selectedId, onSelect, showMarks, zoom }: Props) {
  const t = useT()
  const [blend, setBlend] = useState(50)
  const [diff, setDiff] = useState(false)
  const [split, setSplit] = useState(50)
  const box = useRef<HTMLDivElement>(null)
  const dragging = useRef(false)

  if (!pair.old_page || !pair.new_page) {
    const side = pair.new_page ? 'new' : 'old'
    const slot = side === 'new' ? newSlot : oldSlot
    const page = (pair.new_page ?? pair.old_page)!
    return (
      <div className="min-h-0 flex-1 overflow-auto bg-surface-2 p-4">
        <p className={clsx('mb-3 text-center text-sm', side === 'new' ? 'text-emerald-700 dark:text-emerald-300' : 'text-red-700 dark:text-red-300')}>
          {pairLabel(pair)} {side === 'new' ? t('compare.overlayView.wasInsertedAndHasNo') : t('compare.overlayView.wasDeletedAndHasNo')}
        </p>
        <div className="mx-auto" style={{ width: `${Math.min(zoom, 100)}%`, maxWidth: 900 }}>
          <PageView key={`${side}-${page}`} slot={slot} side={side} page={page} changes={changes} selectedId={selectedId} onSelect={onSelect} showMarks={showMarks} frame={showMarks ? (side === 'new' ? 'green' : 'red') : null} eager />
        </div>
      </div>
    )
  }

  const { w, h } = pageSize(newSlot, pair.new_page)
  const oldSize = pageSize(oldSlot, pair.old_page)
  const oldSrc = renderUrl(oldSlot.file.file_id, pair.old_page, RENDER_SCALE, oldSlot.password)

  const fromPointer = (e: RPointerEvent) => {
    const r = box.current?.getBoundingClientRect()
    if (!r) return
    setSplit(Math.round(Math.min(100, Math.max(0, ((e.clientX - r.left) / r.width) * 100))))
  }

  return (
    <div className="flex min-h-0 flex-1 flex-col">
      <div className="flex flex-wrap items-center gap-x-4 gap-y-2 border-b border-border px-3 py-2 text-xs">
        <span className="font-medium">
          {pairLabel(pair)}
          {pair.status === 'moved' && <span className="ml-1 text-blue-600 dark:text-blue-400">{t('compare.overlayView.moved')}</span>}
        </span>
        {kind === 'overlay' ? (
          <>
            <label className="flex min-w-[14rem] flex-1 items-center gap-2">
              <span className="text-red-700 dark:text-red-300">{t('common.old')}</span>
              <input type="range" min={0} max={100} value={blend} disabled={diff} onChange={(e) => setBlend(Number(e.target.value))} className="flex-1 accent-brand-600" aria-label={t('compare.overlayView.blendBetweenOldAndNew')} aria-valuetext={t('compare.overlayView.countOldBlendNew', { count: 100 - blend, blend })} />
              <span className="text-emerald-700 dark:text-emerald-300">{t('common.new')}</span>
            </label>
            <Switch size="sm" checked={diff} onChange={setDiff} label={t('compare.overlayView.differenceBlend')} />
          </>
        ) : (
          <label className="flex min-w-[14rem] flex-1 items-center gap-2">
            <span className="text-red-700 dark:text-red-300">{t('common.old')}</span>
            <input type="range" min={0} max={100} value={split} onChange={(e) => setSplit(Number(e.target.value))} className="flex-1 accent-brand-600" aria-label={t('compare.overlayView.swipePosition')} aria-valuetext={t('compare.overlayView.splitOld', { split })} />
            <span className="text-emerald-700 dark:text-emerald-300">{t('common.new')}</span>
          </label>
        )}
      </div>
      <div className="min-h-0 flex-1 overflow-auto bg-surface-2 p-4">
        <div
          ref={box}
          className={clsx('relative mx-auto', kind === 'swipe' && 'cursor-ew-resize touch-none select-none')}
          style={{ width: `${zoom}%`, maxWidth: zoom <= 100 ? 1000 : undefined }}
          onPointerDown={
            kind === 'swipe'
              ? (e) => {
                  if ((e.target as HTMLElement).closest('button')) return
                  dragging.current = true
                  e.currentTarget.setPointerCapture(e.pointerId)
                  fromPointer(e)
                }
              : undefined
          }
          onPointerMove={kind === 'swipe' ? (e) => dragging.current && fromPointer(e) : undefined}
          onPointerUp={() => (dragging.current = false)}
          onPointerCancel={() => (dragging.current = false)}
        >
          <PageView key={`new-${pair.new_page}`} slot={newSlot} side="new" page={pair.new_page} changes={changes} selectedId={selectedId} onSelect={onSelect} showMarks={showMarks && !(kind === 'overlay' && diff)} eager />
          <img
            key={oldSrc}
            src={oldSrc}
            alt={t('compare.overlayView.oldPageOldPage', { old_page: pair.old_page })}
            draggable={false}
            className="pointer-events-none absolute inset-0 z-[1] size-full bg-white select-none"
            style={
              kind === 'overlay'
                ? diff
                  ? { mixBlendMode: 'difference', opacity: 1, background: 'transparent' }
                  : { opacity: (100 - blend) / 100 }
                : { clipPath: `inset(0 ${100 - split}% 0 0)` }
            }
          />
          {kind === 'swipe' && (
            <div className="pointer-events-none absolute inset-y-0 z-20 w-0.5 -translate-x-1/2 bg-brand-600 shadow-[0_0_0_1px_rgb(255_255_255/0.7)]" style={{ left: `${split}%` }} aria-hidden="true">
              <span className="absolute top-1/2 left-1/2 grid size-7 -translate-x-1/2 -translate-y-1/2 place-items-center rounded-full bg-brand-600 text-[10px] font-bold text-white shadow-lift">⇆</span>
            </div>
          )}
        </div>
        {(Math.abs(w - oldSize.w) > 1 || Math.abs(h - oldSize.h) > 1) && <p className="mt-2 text-center text-xs text-muted">{t('compare.overlayView.thePagesDifferInSize')}</p>}
      </div>
    </div>
  )
}
