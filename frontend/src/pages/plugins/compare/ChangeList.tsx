/** Change list sidebar: type filters with counts, changes grouped by page pair. */
import { useEffect, useMemo, useRef } from 'react'
import clsx from 'clsx'
import { EmptyState } from '../../../components/ui'
import { ListFilter } from 'lucide-react'
import { pairLabel, TONE_DOT, TYPE_LABELS, TYPE_ORDER, TYPE_TONE, type Change, type ChangeType, type Pair } from './compareApi'

interface Props {
  all: Change[]
  visible: Change[]
  pairs: Pair[]
  pairOf: (c: Change) => number
  hidden: Set<ChangeType>
  onToggleType: (t: ChangeType) => void
  onSetHidden: (s: Set<ChangeType>) => void
  selectedId: number | null
  onSelect: (id: number) => void
}

function clip(s: string | null, n = 140): string {
  if (!s) return ''
  return s.length > n ? `${s.slice(0, n - 1)}…` : s
}

export function ChangeList({ all, visible, pairs, pairOf, hidden, onToggleType, onSetHidden, selectedId, onSelect }: Props) {
  const listRef = useRef<HTMLDivElement>(null)
  const counts = useMemo(() => {
    const m = new Map<ChangeType, number>()
    for (const c of all) m.set(c.type, (m.get(c.type) ?? 0) + 1)
    return m
  }, [all])
  const types = TYPE_ORDER.filter((t) => counts.get(t))

  const groups = useMemo(() => {
    const out: { pair: number; items: Change[] }[] = []
    for (const c of visible) {
      const k = pairOf(c)
      const last = out[out.length - 1]
      if (last && last.pair === k) last.items.push(c)
      else out.push({ pair: k, items: [c] })
    }
    return out
  }, [visible, pairOf])

  useEffect(() => {
    if (selectedId == null) return
    const el = listRef.current?.querySelector<HTMLElement>(`[data-item="${selectedId}"]`)
    el?.scrollIntoView({ block: 'nearest' })
  }, [selectedId])

  return (
    <div className="flex min-h-0 flex-1 flex-col">
      <div className="border-b border-border p-3">
        <div className="mb-2 flex items-center justify-between">
          <h2 className="text-sm font-semibold">
            Changes <span className="font-normal text-muted">({visible.length === all.length ? all.length : `${visible.length} of ${all.length}`})</span>
          </h2>
          {types.length > 1 && (
            <div className="flex gap-1 text-xs">
              <button type="button" className="rounded px-1.5 py-0.5 text-muted hover:bg-surface-2 hover:text-fg focus-visible:outline-2 focus-visible:outline-brand-500" onClick={() => onSetHidden(new Set())}>
                All
              </button>
              <button type="button" className="rounded px-1.5 py-0.5 text-muted hover:bg-surface-2 hover:text-fg focus-visible:outline-2 focus-visible:outline-brand-500" onClick={() => onSetHidden(new Set(types))}>
                None
              </button>
            </div>
          )}
        </div>
        <div className="flex flex-wrap gap-1.5" role="group" aria-label="Filter by change type">
          {types.map((t) => {
            const on = !hidden.has(t)
            return (
              <button
                key={t}
                type="button"
                aria-pressed={on}
                onClick={() => onToggleType(t)}
                className={clsx(
                  'inline-flex items-center gap-1.5 rounded-full border px-2 py-0.5 text-[11px] font-medium transition-colors focus-visible:outline-2 focus-visible:outline-brand-500',
                  on ? 'border-border-strong bg-surface text-fg' : 'border-border bg-surface-2 text-muted line-through opacity-70',
                )}
              >
                <span className={clsx('size-2 rounded-full', TONE_DOT[TYPE_TONE[t]])} aria-hidden="true" />
                {TYPE_LABELS[t]}
                <span className="tabular-nums text-muted">{counts.get(t)}</span>
              </button>
            )
          })}
        </div>
      </div>
      <div ref={listRef} className="min-h-0 flex-1 overflow-y-auto">
        {all.length === 0 ? (
          <EmptyState compact title="No differences" description="The selected pages match under the current options." />
        ) : visible.length === 0 ? (
          <EmptyState compact icon={<ListFilter size={20} />} title="All change types are hidden" description="Turn a filter back on to see changes." />
        ) : (
          groups.map((g) => (
            <section key={`${g.pair}-${g.items[0]?.id}`} aria-label={pairs[g.pair] ? pairLabel(pairs[g.pair]) : 'Changes'}>
              <h3 className="sticky top-0 z-[1] flex items-center justify-between border-b border-border bg-surface-2/95 px-3 py-1.5 text-xs font-semibold text-muted backdrop-blur">
                <span>{pairs[g.pair] ? pairLabel(pairs[g.pair]) : '—'}</span>
                <span className="tabular-nums">{g.items.length}</span>
              </h3>
              <ul>
                {g.items.map((c) => {
                  const sel = c.id === selectedId
                  return (
                    <li key={c.id}>
                      <button
                        type="button"
                        data-item={c.id}
                        aria-current={sel ? 'true' : undefined}
                        onClick={() => onSelect(c.id)}
                        className={clsx(
                          'flex w-full gap-2.5 border-b border-border px-3 py-2 text-left text-xs transition-colors focus-visible:outline-2 focus-visible:-outline-offset-2 focus-visible:outline-brand-500',
                          sel ? 'bg-brand-50 dark:bg-brand-500/15' : 'hover:bg-surface-2',
                        )}
                      >
                        <span className={clsx('mt-1 size-2.5 shrink-0 rounded-full', TONE_DOT[TYPE_TONE[c.type]])} aria-hidden="true" />
                        <span className="min-w-0 flex-1">
                          <span className="flex items-baseline justify-between gap-2">
                            <span className="font-medium text-fg">{TYPE_LABELS[c.type]}</span>
                            <span className="tabular-nums text-muted">#{c.id}</span>
                          </span>
                          {c.type.startsWith('text-') ? (
                            <>
                              {c.old && c.type !== 'text-insert' && <span className="mt-0.5 block break-words text-red-700 line-through decoration-red-400/70 dark:text-red-300">{clip(c.old)}</span>}
                              {c.new && c.type !== 'text-delete' && <span className="mt-0.5 block break-words text-emerald-700 dark:text-emerald-300">{clip(c.new)}</span>}
                            </>
                          ) : (
                            <span className="mt-0.5 block break-words text-muted">
                              {c.old && c.new && c.old !== c.new ? `${clip(c.old, 70)} → ${clip(c.new, 70)}` : clip(c.new || c.old)}
                            </span>
                          )}
                        </span>
                      </button>
                    </li>
                  )
                })}
              </ul>
            </section>
          ))
        )}
      </div>
    </div>
  )
}
