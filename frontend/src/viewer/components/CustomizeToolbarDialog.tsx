/**
 * "Customize toolbar…": show/hide every toolbar item, drag (or move with the keyboard) to
 * reorder, presets and reset. Hidden items live in the toolbar's "More" menu.
 */
import { DndContext, KeyboardSensor, PointerSensor, closestCenter, useSensor, useSensors, type DragEndEvent } from '@dnd-kit/core'
import { SortableContext, arrayMove, sortableKeyboardCoordinates, useSortable, verticalListSortingStrategy } from '@dnd-kit/sortable'
import { CSS } from '@dnd-kit/utilities'
import clsx from 'clsx'
import { useCallback, useRef } from 'react'
import {
  Bot,
  Cloud,
  LibraryBig,
  Share2,
  FileKey2,
  SquarePen,
  ArrowDown,
  ArrowUp,
  BookmarkPlus,
  Download,
  Eraser,
  MessageSquarePlus,
  Ruler,
  Eye,
  FileSignature,
  FormInput,
  Globe,
  GripVertical,
  Hand,
  Highlighter,
  Image as ImageIcon,
  Info,
  LayoutGrid,
  Link2,
  MoveHorizontal,
  MousePointer2,
  PanelLeft,
  PanelRight,
  Pen,
  Presentation,
  Printer,
  Redo2,
  Scissors,
  Search,
  Shapes,
  Stamp,
  StickyNote,
  TextCursorInput,
  TextInitial,
  Type,
  Undo2,
  Volume2,
  type LucideIcon,
} from 'lucide-react'
import { useT, type MessageKey } from '../../lib/i18n'
import { prefersReducedMotion } from '../prefs'
import { PRESETS, TOOLBAR_META, matchingPreset, useToolbarConfig, type ToolbarItemId } from '../toolbarConfig'
import { restrictToVerticalAxis } from './dndModifiers'
import { Dialog, btnCls, btnPrimaryCls } from './ui'

const ICONS: Record<ToolbarItemId, LucideIcon> = {
  sidebar: PanelLeft,
  select: MousePointer2,
  hand: Hand,
  markup: Highlighter,
  draw: Pen,
  eraser: Eraser,
  shapes: Shapes,
  text: Type,
  'edit-text': TextCursorInput,
  note: StickyNote,
  comment: MessageSquarePlus,
  measure: Ruler,
  image: ImageIcon,
  link: Link2,
  redact: Scissors,
  sign: FileSignature,
  stamp: Stamp,
  forms: FormInput,
  prepare: SquarePen,
  certify: FileKey2,
  organize: LayoutGrid,
  spacer: MoveHorizontal,
  present: Presentation,
  reflow: TextInitial,
  bookmark: BookmarkPlus,
  view: Eye,
  undo: Undo2,
  redo: Redo2,
  search: Search,
  readaloud: Volume2,
  info: Info,
  'open-url': Globe,
  print: Printer,
  download: Download,
  props: PanelRight,
  ai: Bot,
  share: Share2,
  library: LibraryBig,
  cloud: Cloud,
}

/** A translated label, or `fallback` while the locale files do not have `key` yet. */
function tr(t: (k: MessageKey) => string, key: string, fallback: string): string {
  const v = t(key as MessageKey)
  return v === key ? fallback : v
}

export default function CustomizeToolbarDialog({ onClose }: { onClose: () => void }) {
  const t = useT()
  const order = useToolbarConfig((s) => s.order)
  const hidden = useToolbarConfig((s) => s.hidden)
  const showLabels = useToolbarConfig((s) => s.showLabels)
  const cfg = useToolbarConfig.getState
  const sensors = useSensors(useSensor(PointerSensor, { activationConstraint: { distance: 4 } }), useSensor(KeyboardSensor, { coordinateGetter: sortableKeyboardCoordinates }))
  const preset = matchingPreset({ order, hidden })
  const hiddenSet = new Set(hidden)
  const total = order.filter((id) => id !== 'spacer').length
  const shown = order.filter((id) => id !== 'spacer' && !hiddenSet.has(id)).length

  // Escape during a keyboard drag cancels the drag, not the dialog.
  const dragging = useRef(false)
  const closeUnlessDragging = useCallback(() => {
    if (!dragging.current) onClose()
  }, [onClose])

  const onDragEnd = (e: DragEndEvent) => {
    dragging.current = false
    const { active, over } = e
    if (!over || active.id === over.id) return
    const from = order.indexOf(active.id as ToolbarItemId)
    const to = order.indexOf(over.id as ToolbarItemId)
    if (from >= 0 && to >= 0) cfg().setOrder(arrayMove(order, from, to))
  }
  const move = (i: number, d: -1 | 1) => {
    const j = i + d
    if (j < 0 || j >= order.length) return
    cfg().setOrder(arrayMove(order, i, j))
    // Keep focus on the moved row's button so repeated presses keep moving it.
    requestAnimationFrame(() => document.querySelector<HTMLElement>(`[data-cust-row="${order[i]}"] [data-move="${d}"]`)?.focus())
  }

  return (
    <Dialog
      title={t('cust.title')}
      onClose={closeUnlessDragging}
      width="max-w-xl"
      footer={
        <>
          <span className="me-auto text-xs text-neutral-500" aria-live="polite">
            {t('cust.visibleCount', { count: shown, total })}
          </span>
          <button type="button" className={btnCls} onClick={() => cfg().reset()}>
            {t('cust.reset')}
          </button>
          <button type="button" className={btnPrimaryCls} onClick={onClose}>
            {t('common.done')}
          </button>
        </>
      }
    >
      <p className="mb-3 text-sm text-neutral-600 dark:text-neutral-400">{t('cust.desc')}</p>
      <div className="mb-4">
        <h3 className="mb-1.5 text-[11px] font-semibold uppercase tracking-wide text-neutral-400">{t('cust.presets')}</h3>
        <div role="radiogroup" aria-label={t('cust.presets')} className="flex flex-wrap gap-1.5">
          {PRESETS.map((p) => (
            <button
              key={p.id}
              type="button"
              role="radio"
              aria-checked={preset === p.id}
              onClick={() => cfg().applyPreset(p.id)}
              className={clsx(
                'rounded-full border px-3 py-1 text-xs font-medium transition',
                preset === p.id ? 'border-brand-500 bg-brand-50 text-brand-700 dark:border-brand-400 dark:bg-brand-900/40 dark:text-brand-200' : 'border-neutral-200 text-neutral-700 hover:bg-neutral-50 dark:border-neutral-700 dark:text-neutral-300 dark:hover:bg-neutral-800',
              )}
            >
              {t(p.label)}
            </button>
          ))}
        </div>
      </div>
      <label className="mb-4 flex cursor-pointer items-center gap-2 rounded-lg border border-neutral-200 px-3 py-2 text-sm dark:border-neutral-700">
        <input type="checkbox" checked={showLabels} onChange={(e) => cfg().setShowLabels(e.target.checked)} className="accent-brand-600" />
        <span className="flex-1">
          <span className="block font-medium">{tr(t, 'cust.showLabels', 'Show labels')}</span>
          <span className="block text-xs text-neutral-500">{tr(t, 'cust.showLabelsDesc', 'Small text names under the toolbar icons.')}</span>
        </span>
      </label>
      <p className="mb-2 text-xs text-neutral-500">{t('cust.dragHint')}</p>
      <DndContext sensors={sensors} collisionDetection={closestCenter} modifiers={[restrictToVerticalAxis]} onDragStart={() => (dragging.current = true)} onDragCancel={() => (dragging.current = false)} onDragEnd={onDragEnd} autoScroll={!prefersReducedMotion()}>
        <SortableContext items={order} strategy={verticalListSortingStrategy}>
          <ul className="flex flex-col gap-1" aria-label={t('cust.title')}>
            {order.map((id, i) => (
              <Row key={id} id={id} index={i} last={i === order.length - 1} visible={!hiddenSet.has(id)} onMove={move} />
            ))}
          </ul>
        </SortableContext>
      </DndContext>
    </Dialog>
  )
}

function Row({ id, index, last, visible, onMove }: { id: ToolbarItemId; index: number; last: boolean; visible: boolean; onMove: (i: number, d: -1 | 1) => void }) {
  const t = useT()
  const { attributes, listeners, setNodeRef, transform, transition, isDragging } = useSortable({ id })
  const name = t(TOOLBAR_META[id].label)
  const Icon = ICONS[id]
  const cb = `cust-${id}`
  return (
    <li
      ref={setNodeRef}
      data-cust-row={id}
      style={{ transform: CSS.Transform.toString(transform), transition: prefersReducedMotion() ? undefined : transition }}
      className={clsx(
        'flex items-center gap-2 rounded-lg border bg-white px-2 py-1.5 text-sm dark:bg-neutral-900',
        isDragging ? 'z-10 border-brand-400 shadow-lg' : 'border-neutral-200 dark:border-neutral-700',
        !visible && 'opacity-60',
      )}
    >
      <button type="button" aria-label={t('cust.reorder', { name })} className="grid size-7 shrink-0 cursor-grab touch-none place-items-center rounded text-neutral-400 hover:text-neutral-700 active:cursor-grabbing dark:hover:text-neutral-200" {...attributes} {...listeners}>
        <GripVertical size={15} />
      </button>
      <input id={cb} type="checkbox" checked={visible} onChange={(e) => useToolbarConfig.getState().setVisible(id, e.target.checked)} className="size-4 accent-brand-600" aria-label={t('cust.show', { name })} />
      <label htmlFor={cb} className="flex min-w-0 flex-1 cursor-pointer items-center gap-2">
        <Icon size={16} className="shrink-0 text-neutral-500" aria-hidden />
        <span className="truncate">{name}</span>
      </label>
      <button type="button" data-move={-1} disabled={index === 0} onClick={() => onMove(index, -1)} aria-label={`${t('cust.moveUp')}: ${name}`} className="grid size-7 place-items-center rounded text-neutral-500 hover:bg-neutral-100 disabled:opacity-30 dark:hover:bg-neutral-800">
        <ArrowUp size={14} />
      </button>
      <button type="button" data-move={1} disabled={last} onClick={() => onMove(index, 1)} aria-label={`${t('cust.moveDown')}: ${name}`} className="grid size-7 place-items-center rounded text-neutral-500 hover:bg-neutral-100 disabled:opacity-30 dark:hover:bg-neutral-800">
        <ArrowDown size={14} />
      </button>
    </li>
  )
}
