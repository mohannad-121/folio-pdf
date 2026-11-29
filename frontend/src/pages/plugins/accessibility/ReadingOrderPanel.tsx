/**
 * Reading order of the current page: the reading-order units (first non-grouping elements with
 * content on the page) as a sortable list. Drag (mouse or keyboard: Space, arrows, Space) or use the
 * arrow buttons, then save; or re-derive the order from the layout for this page or all pages.
 * "Tag a region" (Acrobat's Touch Up Reading Order): select a box on the page and pick what it is;
 * the content in it is wrapped in a new tag (or marked as background), also on untagged PDFs.
 */
import { useEffect, useState } from 'react'
import { DndContext, KeyboardSensor, PointerSensor, closestCenter, useSensor, useSensors, type DragEndEvent, type Modifier } from '@dnd-kit/core'
import { SortableContext, arrayMove, sortableKeyboardCoordinates, useSortable, verticalListSortingStrategy } from '@dnd-kit/sortable'
import { CSS } from '@dnd-kit/utilities'
import { ArrowDown, ArrowUp, GripVertical, ListOrdered, RotateCcw, SquareDashedMousePointer, WandSparkles } from 'lucide-react'
import clsx from 'clsx'
import { Button, EmptyState } from '../../../components/ui'
import { REGION_TYPES, inputCls, labelCls, roleColor, useRegionTool, type OrderElement } from './a11yApi'
import { useWorkspace } from './context'
import { ErrorNote, Hint, Loading, NeedsTags, PanelHeading } from './common'
import { useT } from '../../../lib/i18n'

const vertical: Modifier = ({ transform }) => ({ ...transform, x: 0 })

export default function ReadingOrderPanel() {
  const t = useT()
  const ws = useWorkspace()
  const { order, orderError, page } = ws
  const [ids, setIds] = useState<string[]>([])
  const [strategy, setStrategy] = useState<'column' | 'row' | 'ltr-ttb'>('column')
  const [scope, setScope] = useState<'page' | 'all'>('page')
  const sensors = useSensors(useSensor(PointerSensor, { activationConstraint: { distance: 5 } }), useSensor(KeyboardSensor, { coordinateGetter: sortableKeyboardCoordinates }))

  useEffect(() => {
    setIds(order?.elements.map((e) => e.id) ?? [])
  }, [order])

  const { setHighlight, setDraftOrder } = ws
  useEffect(() => () => setHighlight(null), [setHighlight])

  // Share the unsaved order with the page so its overlay numbers follow the list.
  useEffect(() => {
    const original = order?.elements.map((e) => e.id).join('|') ?? ''
    setDraftOrder(order && ids.length && ids.join('|') !== original ? ids : null)
  }, [ids, order, setDraftOrder])
  useEffect(() => () => setDraftOrder(null), [setDraftOrder])

  if (orderError) return <ErrorNote>{orderError}</ErrorNote>
  if (!order) return <Loading label={t('accessibility.readingOrderPanel.readingThePageOrder')} />
  if (!order.tagged)
    return (
      <div className="space-y-4">
        <NeedsTags what={t('accessibility.readingOrderPanel.theReadingOrderTool')} />
        <TagRegionSection />
      </div>
    )

  const byId = new Map(order.elements.map((e) => [e.id, e]))
  const items = ids.map((id) => byId.get(id)).filter((x): x is OrderElement => !!x)
  const original = order.elements.map((e) => e.id)
  const dirty = ids.join('|') !== original.join('|')

  const onDragEnd = (e: DragEndEvent) => {
    if (!e.over || e.active.id === e.over.id) return
    setIds((cur) => arrayMove(cur, cur.indexOf(String(e.active.id)), cur.indexOf(String(e.over!.id))))
  }
  const nudge = (i: number, d: -1 | 1) => setIds((cur) => (i + d < 0 || i + d >= cur.length ? cur : arrayMove(cur, i, i + d)))

  return (
    <div className="space-y-4">
      <section>
        <PanelHeading title={t('accessibility.readingOrderPanel.readingOrderPagePage', { page })}>
          {dirty && (
            <Button size="xs" variant="ghost" leftIcon={<RotateCcw />} onClick={() => setIds(original)}>
              {t('common.reset')}
            </Button>
          )}
        </PanelHeading>
        <Hint>{t('accessibility.readingOrderPanel.theNumbersOnThePage')}</Hint>
        {items.length === 0 ? (
          <EmptyState compact icon={<ListOrdered />} title={t('accessibility.readingOrderPanel.nothingTaggedOnThisPage')} description={t('accessibility.readingOrderPanel.contentOnThisPageIs')} />
        ) : (
          <DndContext sensors={sensors} collisionDetection={closestCenter} modifiers={[vertical]} onDragEnd={onDragEnd}>
            <SortableContext items={ids} strategy={verticalListSortingStrategy}>
              <ol className="mt-2 space-y-1" aria-label={t('accessibility.readingOrderPanel.readingOrderOfPagePage', { page })}>
                {items.map((el, i) => (
                  <SortableItem
                    key={el.id}
                    el={el}
                    index={i}
                    count={items.length}
                    moved={original[i] !== el.id}
                    selected={ws.selectedId === el.id}
                    onNudge={(d) => nudge(i, d)}
                    onSelect={() => ws.select(ws.selectedId === el.id ? null : el.id)}
                    onHover={(on) => ws.setHighlight(on && el.bbox ? { page, bbox: el.bbox } : null)}
                  />
                ))}
              </ol>
            </SortableContext>
          </DndContext>
        )}
        {dirty && (
          <div className="sticky bottom-0 mt-2 flex items-center justify-between gap-2 rounded-xl border border-border bg-surface p-2 shadow-card">
            <span className="text-xs text-muted">{t('accessibility.readingOrderPanel.unsavedOrder')}</span>
            <Button size="sm" disabled={ws.busy} onClick={() => void ws.apply('/api/a11y/reading-order', { page, order: ids }, `Reorder page ${page}`)}>
              {t('accessibility.readingOrderPanel.saveOrder')}
            </Button>
          </div>
        )}
      </section>

      <TagRegionSection />

      <section aria-labelledby="ro-auto" className="rounded-xl border border-border p-3">
        <h3 id="ro-auto" className="mb-2 flex items-center gap-1.5 text-sm font-semibold">
          <WandSparkles size={15} aria-hidden="true" /> {t('accessibility.readingOrderPanel.automaticOrder')}
        </h3>
        <div className="grid grid-cols-2 gap-2">
          <div>
            <label htmlFor="ro-strategy" className={labelCls}>
              {t('accessibility.readingOrderPanel.strategy')}
            </label>
            <select id="ro-strategy" className={inputCls} value={strategy} onChange={(e) => setStrategy(e.target.value as typeof strategy)}>
              <option value="column">{t('accessibility.readingOrderPanel.columns')}</option>
              <option value="row">{t('accessibility.readingOrderPanel.rows')}</option>
              <option value="ltr-ttb">{t('accessibility.readingOrderPanel.leftToRightTopTo')}</option>
            </select>
          </div>
          <div>
            <label htmlFor="ro-scope" className={labelCls}>
              {t('common.pages')}
            </label>
            <select id="ro-scope" className={inputCls} value={scope} onChange={(e) => setScope(e.target.value as typeof scope)}>
              <option value="page">{t('accessibility.readingOrderPanel.thisPage')}</option>
              <option value="all">{t('accessibility.readingOrderPanel.allPages')}</option>
            </select>
          </div>
        </div>
        <div className="mt-2 flex justify-end">
          <Button
            size="sm"
            variant="secondary"
            disabled={ws.busy}
            onClick={() => void ws.apply('/api/a11y/reading-order/auto', { strategy, pages: scope === 'page' ? String(page) : 'all' }, scope === 'page' ? `Auto order page ${page}` : 'Auto order all pages')}
          >
            {t('common.apply')}
          </Button>
        </div>
      </section>
    </div>
  )
}

interface ItemProps {
  el: OrderElement
  index: number
  count: number
  moved: boolean
  selected: boolean
  onNudge: (d: -1 | 1) => void
  onSelect: () => void
  onHover: (on: boolean) => void
}

function SortableItem({ el, index, count, moved, selected, onNudge, onSelect, onHover }: ItemProps) {
  const t = useT()
  const { attributes, listeners, setNodeRef, setActivatorNodeRef, transform, transition, isDragging } = useSortable({ id: el.id })
  const color = roleColor(el.role)
  return (
    <li
      ref={setNodeRef}
      style={{ transform: CSS.Transform.toString(transform), transition }}
      onMouseEnter={() => onHover(true)}
      onMouseLeave={() => onHover(false)}
      className={clsx(
        'flex items-center gap-1.5 rounded-lg border bg-surface p-1.5 text-sm',
        selected ? 'border-[var(--accent)] ring-1 ring-[var(--accent)]' : 'border-border',
        isDragging && 'relative z-10 shadow-lg',
      )}
    >
      <button
        type="button"
        ref={setActivatorNodeRef}
        {...attributes}
        {...listeners}
        aria-label={t('accessibility.readingOrderPanel.reorderItemCountType', { count: index + 1, type: el.type })}
        className="cursor-grab touch-none rounded p-0.5 text-muted hover:text-fg focus-visible:outline-2 focus-visible:outline-brand-500 active:cursor-grabbing"
      >
        <GripVertical size={14} aria-hidden="true" />
      </button>
      <span className={clsx('w-6 shrink-0 text-center text-xs font-semibold tabular', moved ? 'text-[var(--accent)]' : 'text-muted')}>{index + 1}</span>
      <button
        type="button"
        onClick={onSelect}
        onFocus={() => onHover(true)}
        onBlur={() => onHover(false)}
        aria-pressed={selected}
        className="flex min-w-0 flex-1 items-center gap-1.5 rounded text-left focus-visible:outline-2 focus-visible:outline-brand-500"
      >
        <span className="shrink-0 rounded px-1 font-mono text-[11px] font-semibold text-white" style={{ background: color }}>
          {el.type}
        </span>
        <span className="truncate text-xs text-muted">{el.text || t('accessibility.readingOrderPanel.noText')}</span>
      </button>
      <Button size="xs" variant="ghost" aria-label={t('accessibility.readingOrderPanel.moveItemCountUp', { count: index + 1 })} disabled={index === 0} onClick={() => onNudge(-1)} className="px-1!">
        <ArrowUp />
      </Button>
      <Button size="xs" variant="ghost" aria-label={t('accessibility.readingOrderPanel.moveItemCountDown', { count: index + 1 })} disabled={index === count - 1} onClick={() => onNudge(1)} className="px-1!">
        <ArrowDown />
      </Button>
    </li>
  )
}

/** Select a region on the page, then tag it as one of the common types (or mark it as background). */
function TagRegionSection() {
  const t = useT()
  const ws = useWorkspace()
  const rt = useRegionTool()
  const [includeTagged, setIncludeTagged] = useState(false)
  const sel = rt.selection

  const tag = async (type: string, label: string) => {
    if (!sel) return
    const op = { op: 'tag-region', page: sel.page, rect: sel.rect, type, include_tagged: includeTagged }
    const what = type === 'Artifact' ? `Mark region on page ${sel.page} as background` : `Tag region on page ${sel.page} as ${label}`
    if (await ws.apply('/api/a11y/tags/edit', { ops: [op] }, what)) rt.setSelection(null)
  }

  return (
    <section aria-labelledby="ro-region" className="rounded-xl border border-border p-3">
      <h3 id="ro-region" className="mb-1 flex items-center gap-1.5 text-sm font-semibold">
        <SquareDashedMousePointer size={15} aria-hidden="true" /> {t('accessibility.readingOrderPanel.tagARegion')}
      </h3>
      <Hint>{t('accessibility.readingOrderPanel.selectARegionDragA')}</Hint>
      <div className="mt-2 flex flex-wrap items-center gap-2">
        <Button
          size="sm"
          variant={rt.selecting ? 'secondary' : 'primary'}
          aria-pressed={rt.selecting}
          leftIcon={<SquareDashedMousePointer />}
          onClick={() => {
            if (!rt.selecting) ws.setDrawMode(false)
            rt.setSelecting(!rt.selecting)
          }}
        >
          {rt.selecting ? t('accessibility.readingOrderPanel.stopSelecting') : t('common.selectRegion')}
        </Button>
        <span className="text-xs text-muted" aria-live="polite">
          {sel ? t('accessibility.readingOrderPanel.regionSelectedOnPagePage', { page: sel.page }) : t('accessibility.readingOrderPanel.noRegionSelected')}
        </span>
        {sel && (
          <Button size="xs" variant="ghost" onClick={() => rt.setSelection(null)}>
            {t('common.clear')}
          </Button>
        )}
      </div>
      <div role="group" aria-label={t('accessibility.readingOrderPanel.tagTheSelectedRegionAs')} className="mt-2 grid grid-cols-3 gap-1.5">
        {REGION_TYPES.map(([type, label]) => (
          <Button
            key={type}
            size="xs"
            variant="secondary"
            disabled={!sel || ws.busy}
            onClick={() => void tag(type, label)}
            title={type === 'Artifact' ? t('accessibility.readingOrderPanel.markAsBackgroundArtifact') : t('accessibility.readingOrderPanel.tagAsType', { type })}
            className="justify-start"
          >
            <span className="size-2 shrink-0 rounded-full" style={{ background: type === 'Artifact' ? '#94a3b8' : roleColor(type) }} aria-hidden="true" />
            {label}
          </Button>
        ))}
      </div>
      <label className="mt-2 flex items-center gap-2 text-xs text-muted">
        <input type="checkbox" checked={includeTagged} onChange={(e) => setIncludeTagged(e.target.checked)} className="size-4 rounded border-border-strong accent-[var(--accent)]" />
        {t('accessibility.readingOrderPanel.alsoRetagContentThatIs')}
      </label>
    </section>
  )
}
