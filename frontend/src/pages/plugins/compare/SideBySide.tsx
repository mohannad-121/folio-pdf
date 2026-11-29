/**
 * Synchronised side-by-side view: two scroll panes listing the page pairs in order. With sync on,
 * scrolling one pane scrolls the other to the same pair and the same relative position inside it
 * (pages of different sizes stay aligned). Imperative `scrollTo(change|pair)` via ref.
 */
import { forwardRef, useImperativeHandle, useRef } from 'react'
import clsx from 'clsx'
import { PageView } from './PageView'
import { pageSize, pairLabel, STATUS_META, TONE_DOT, type Change, type DocSlot, type Pair } from './compareApi'
import { useT } from '../../../lib/i18n'

export interface ViewHandle {
  scrollToChange: (c: Change, pair: number) => void
  scrollToPair: (pair: number) => void
}

interface Props {
  old: DocSlot
  new: DocSlot
  pairs: Pair[]
  changesByPair: Map<number, Change[]>
  selectedId: number | null
  onSelect: (id: number) => void
  showMarks: boolean
  sync: boolean
  zoom: number
  onPairInView: (pair: number) => void
}

type Side = 'old' | 'new'

export const SideBySide = forwardRef<ViewHandle, Props>(function SideBySide({ old: oldSlot, new: newSlot, pairs, changesByPair, selectedId, onSelect, showMarks, sync, zoom, onPairInView }, ref) {
  const t = useT()
  const panes = { old: useRef<HTMLDivElement>(null), new: useRef<HTMLDivElement>(null) }
  /** scrollTop we set programmatically per pane, so its echo scroll event is not synced back. */
  const expected = useRef<Record<Side, number | null>>({ old: null, new: null })
  const frame = useRef<Record<Side, number>>({ old: 0, new: 0 })

  const rows = (side: Side) => Array.from(panes[side].current?.querySelectorAll<HTMLElement>('[data-row]') ?? [])

  /** Pair index at the top of a pane and the fraction scrolled through it. */
  const position = (side: Side): [number, number] => {
    const pane = panes[side].current
    if (!pane) return [0, 0]
    const top = pane.scrollTop + 8
    const rs = rows(side)
    let k = 0
    for (let i = 0; i < rs.length; i++) if (rs[i].offsetTop <= top) k = i
    const r = rs[k]
    if (!r) return [0, 0]
    return [k, Math.min(1, Math.max(0, (top - r.offsetTop) / Math.max(1, r.offsetHeight)))]
  }

  const setTop = (side: Side, top: number) => {
    const pane = panes[side].current
    if (!pane) return
    const clamped = Math.round(Math.max(0, Math.min(top, pane.scrollHeight - pane.clientHeight)))
    if (Math.abs(pane.scrollTop - clamped) < 1) return
    expected.current[side] = clamped
    pane.scrollTop = clamped
  }

  const onScroll = (side: Side) => {
    if (frame.current[side]) return
    frame.current[side] = requestAnimationFrame(() => {
      frame.current[side] = 0
      const pane = panes[side].current
      if (!pane) return
      const exp = expected.current[side]
      expected.current[side] = null
      const echo = exp !== null && Math.abs(pane.scrollTop - exp) < 2
      const [k, frac] = position(side)
      if (side === 'new' || !sync) onPairInView(k)
      if (!sync || echo) return
      const other: Side = side === 'old' ? 'new' : 'old'
      const target = panes[other].current
      const row = rows(other)[k]
      if (!target || !row) return
      setTop(other, row.offsetTop - 8 + frac * row.offsetHeight)
      const maxL = pane.scrollWidth - pane.clientWidth
      target.scrollLeft = maxL > 0 ? (pane.scrollLeft / maxL) * (target.scrollWidth - target.clientWidth) : 0
    })
  }

  const centerOn = (side: Side, el: HTMLElement | null | undefined) => {
    const pane = panes[side].current
    if (!pane || !el) return
    const pr = pane.getBoundingClientRect()
    const er = el.getBoundingClientRect()
    setTop(side, pane.scrollTop + er.top - pr.top - pane.clientHeight / 2 + er.height / 2)
    if (er.left < pr.left || er.right > pr.right) pane.scrollLeft += er.left - pr.left - pane.clientWidth / 2 + er.width / 2
  }

  useImperativeHandle(ref, () => ({
    scrollToChange: (c, pair) => {
      for (const side of ['old', 'new'] as Side[]) {
        const pane = panes[side].current
        const mark = pane?.querySelector<HTMLElement>(`[data-change="${c.id}"][data-side="${side}"]`)
        if (mark) centerOn(side, mark)
        else {
          const row = rows(side)[pair]
          if (row) setTop(side, row.offsetTop - 8)
        }
      }
    },
    scrollToPair: (pair) => {
      for (const side of ['old', 'new'] as Side[]) {
        const row = rows(side)[pair]
        if (row) setTop(side, row.offsetTop - 8)
      }
    },
  }))

  const pane = (side: Side) => {
    const slot = side === 'old' ? oldSlot : newSlot
    return (
      <div className="flex min-h-0 min-w-0 flex-1 flex-col">
        <div className={clsx('flex items-center gap-2 border-b border-border px-3 py-1.5 text-xs font-semibold', side === 'old' ? 'text-red-700 dark:text-red-300' : 'text-emerald-700 dark:text-emerald-300')}>
          <span className="uppercase tracking-wide">{side}</span>
          <span className="min-w-0 truncate font-normal text-muted" title={slot.file.name}>
            {slot.file.name}
          </span>
        </div>
        <div ref={panes[side]} onScroll={() => onScroll(side)} className="relative min-h-0 flex-1 overflow-auto bg-surface-2 px-3 py-2" tabIndex={0} aria-label={t('compare.sideBySide.valueDocumentPages', { value: side === 'old' ? t('common.old') : t('common.new') })}>
          {pairs.map((p, k) => {
            const page = side === 'old' ? p.old_page : p.new_page
            const counterpart = side === 'old' ? p.new_page : p.old_page
            const meta = STATUS_META[p.status]
            const frameTone = p.status === 'moved' ? 'blue' : p.status === 'inserted' && side === 'new' ? 'green' : p.status === 'deleted' && side === 'old' ? 'red' : null
            const counterSize = counterpart ? pageSize(side === 'old' ? newSlot : oldSlot, counterpart) : { w: 612, h: 792 }
            return (
              <div key={k} data-row={k} className="py-2">
                <div className="mx-auto mb-1.5 flex items-center gap-2 text-[11px] text-muted" style={{ width: `${zoom}%` }}>
                  <span className={clsx('size-1.5 rounded-full', TONE_DOT[meta.tone])} aria-hidden="true" />
                  <span className="font-medium">{page ? t('compare.sideBySide.pagePage', { page }) : '—'}</span>
                  {p.status !== 'matched' && <span>· {meta.label}</span>}
                  {p.status === 'matched' && p.changes > 0 && <span>{t('compare.sideBySide.changesChanges', { changes: p.changes })}</span>}
                </div>
                <div className="mx-auto" style={{ width: `${zoom}%` }}>
                  {page ? (
                    <PageView slot={slot} side={side} page={page} changes={changesByPair.get(k) ?? []} selectedId={selectedId} onSelect={onSelect} showMarks={showMarks} frame={showMarks ? frameTone : null} eager={k < 2} />
                  ) : (
                    <div
                      className={clsx('grid w-full place-items-center rounded border-2 border-dashed text-center text-xs', p.status === 'inserted' ? 'border-emerald-400/70 text-emerald-700 dark:text-emerald-300' : 'border-red-400/70 text-red-700 dark:text-red-300')}
                      style={{ aspectRatio: `${counterSize.w} / ${counterSize.h}` }}
                    >
                      <span className="px-4">{p.status === 'inserted' ? t('compare.sideBySide.notInTheOldVersion', { pairLabel: pairLabel(p) }) : t('compare.sideBySide.removedFromTheNewVersion', { pairLabel: pairLabel(p) })}</span>
                    </div>
                  )}
                </div>
              </div>
            )
          })}
        </div>
      </div>
    )
  }

  return (
    <div className="flex min-h-0 flex-1 divide-x divide-border">
      {pane('old')}
      {pane('new')}
    </div>
  )
})
