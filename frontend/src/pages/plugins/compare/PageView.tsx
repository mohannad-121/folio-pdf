/** One rendered page with colour-coded change boxes on top. */
import { memo, useState } from 'react'
import clsx from 'clsx'
import { renderUrl } from '../../../lib/api'
import { pageSize, RENDER_SCALE, rectStyle, TONE_BOX, TYPE_LABELS, TYPE_TONE, type Change, type DocSlot } from './compareApi'
import { useT } from '../../../lib/i18n'

interface Props {
  slot: DocSlot
  side: 'old' | 'new'
  page: number
  changes: Change[]
  selectedId: number | null
  onSelect?: (id: number) => void
  showMarks: boolean
  /** Whole-page outline (moved / inserted / deleted pages). */
  frame?: 'blue' | 'green' | 'red' | null
  className?: string
  eager?: boolean
}

const FRAME: Record<string, string> = {
  blue: 'ring-4 ring-blue-500',
  green: 'ring-4 ring-emerald-500',
  red: 'ring-4 ring-red-500',
}

export const PageView = memo(function PageView({ slot, side, page, changes, selectedId, onSelect, showMarks, frame, className, eager }: Props) {
  const t = useT()
  const [state, setState] = useState<'loading' | 'ok' | 'error'>('loading')
  const { w, h } = pageSize(slot, page)
  const src = renderUrl(slot.file.file_id, page, RENDER_SCALE, slot.password)

  return (
    <div className={clsx('relative w-full bg-white shadow-card', frame && FRAME[frame], className)} style={{ aspectRatio: `${w} / ${h}` }}>
      {state === 'loading' && <div className="absolute inset-0 animate-pulse bg-surface-3" aria-hidden="true" />}
      {state === 'error' ? (
        <div className="absolute inset-0 grid place-items-center bg-surface-2 text-xs text-muted">{t('compare.pageView.couldNotRenderPagePage', { page })}</div>
      ) : (
        <img
          src={src}
          alt={t('compare.pageView.valuePagePage', { value: side === 'old' ? t('common.old') : t('common.new'), page })}
          loading={eager ? 'eager' : 'lazy'}
          decoding="async"
          draggable={false}
          className="absolute inset-0 size-full select-none"
          onLoad={() => setState('ok')}
          onError={() => setState('error')}
        />
      )}
      {showMarks &&
        changes.map((c) => {
          const rects = side === 'old' ? c.old_rects : c.new_rects
          const tone = TYPE_TONE[c.type]
          const sel = c.id === selectedId
          if (c.type.startsWith('page-')) return null
          return rects.map((r, i) => (
            <button
              key={`${c.id}-${i}`}
              type="button"
              tabIndex={-1}
              data-change={i === 0 ? c.id : undefined}
              data-side={side}
              title={`#${c.id} ${TYPE_LABELS[c.type]}`}
              aria-label={t('compare.pageView.changeIdValue', { id: c.id, value: TYPE_LABELS[c.type] })}
              onClick={() => onSelect?.(c.id)}
              className={clsx(
                'absolute cursor-pointer rounded-[2px] border transition-shadow',
                TONE_BOX[tone],
                sel ? 'z-[3] border-2 shadow-[0_0_0_3px_rgb(59_130_246/0.45)]' : 'z-[2] hover:shadow-[0_0_0_2px_rgb(15_23_42/0.25)]',
              )}
              style={rectStyle(r, w, h)}
            />
          ))
        })}
    </div>
  )
})
