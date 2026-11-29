import clsx from 'clsx'
import { DndContext, PointerSensor, closestCenter, useSensor, useSensors, type DragEndEvent } from '@dnd-kit/core'
import { SortableContext, rectSortingStrategy, useSortable } from '@dnd-kit/sortable'
import { CSS } from '@dnd-kit/utilities'
import { ArrowDown, ArrowUp, Bookmark, Braces, BookmarkPlus, ChevronsDown, ChevronsUp, Clapperboard, FilePlus2, FormInput, GripVertical, Images, Layers, List, MessageSquare, Newspaper, Paperclip, PencilRuler, RotateCcw, RotateCw, Ruler, Search, ShieldCheck, Signpost, SpellCheck, Trash2, X } from 'lucide-react'
import { lazy, Suspense, useEffect, useMemo, useRef, useState } from 'react'
import { renderUrl } from '../../lib/api'
import { useInView, useLayerThumbnail } from '../pdfjs'
import { usePageOrder, useViewer } from '../store'
import type { SidebarTab } from '../types'
import { focusFieldKey, useFillFields, useFillValues } from '../fillForm'
import { useT, type MessageKey } from '../../lib/i18n'
import ArticlesPanel from './ArticlesPanel'
import AttachmentsPanel from './AttachmentsPanel'
import { MediaPanel } from './MediaLayer'
import { PanelLoading } from './panelUi'
import BookmarksPanel from './BookmarksPanel'
import CommentsPanel from './CommentsPanel'
import DestinationsPanel from './DestinationsPanel'
import LayersPanel from './LayersPanel'
import MeasurementsPanel from './MeasurementsPanel'
import SearchPanel from './SearchPanel'
import SignaturesPanel from './SignaturesPanel'
import SpellingPanel from './SpellingPanel'

type Tab = SidebarTab

/** Heavier panels load on first use. */
const ContentPanel = lazy(() => import('./ContentPanel'))
const JsConsolePanel = lazy(() => import('./JsConsolePanel'))


const TABS: { id: Tab; label: MessageKey; icon: React.ReactNode }[] = [
  { id: 'thumbnails', label: 'sb.pages', icon: <Images size={16} /> },
  { id: 'outline', label: 'sb.outline', icon: <List size={16} /> },
  { id: 'bookmarks', label: 'sb.bookmarks', icon: <Bookmark size={16} /> },
  { id: 'annotations', label: 'sb.comments', icon: <MessageSquare size={16} /> },
  { id: 'attachments', label: 'sb.attachments', icon: <Paperclip size={16} /> },
  { id: 'layers', label: 'sb.layers', icon: <Layers size={16} /> },
  { id: 'destinations', label: 'sb.destinations', icon: <Signpost size={16} /> },
  { id: 'articles', label: 'viewer.sidebar.articles', icon: <Newspaper size={16} /> },
  { id: 'media', label: 'viewer.sidebar.media', icon: <Clapperboard size={16} /> },
  { id: 'content', label: 'viewer.sidebar.content', icon: <PencilRuler size={16} /> },
  { id: 'measurements', label: 'sb.measurements', icon: <Ruler size={16} /> },
  { id: 'search', label: 'sb.search', icon: <Search size={16} /> },
  { id: 'spelling', label: 'sb.spelling', icon: <SpellCheck size={16} /> },
  { id: 'forms', label: 'sb.fields', icon: <FormInput size={16} /> },
  { id: 'signatures', label: 'sg.title', icon: <ShieldCheck size={16} /> },
  { id: 'javascript', label: 'viewer.sidebar.javascript', icon: <Braces size={16} /> },
]

export default function Sidebar() {
  const t = useT()
  const tab = useViewer((s) => s.sidebarTab)
  const setSidebarRaw = useViewer((s) => s.setSidebar)
  const setSidebar = (open: boolean, id?: Tab) => setSidebarRaw(open, id)
  const unsavedComments = useViewer((s) => s.ops.length > 0)
  return (
    <aside aria-label={t('sb.panels')} className="v-sidebar flex h-full w-72 max-w-[85vw] shrink-0 flex-col border-s border-neutral-200 bg-white dark:border-neutral-800 dark:bg-neutral-950">
      <div className="flex items-start border-b border-neutral-200 dark:border-neutral-800">
        <div role="tablist" aria-label={t('sb.panels')} className="grid flex-1 grid-cols-9">
          {TABS.map((tb) => (
            <button
              key={tb.id}
              type="button"
              role="tab"
              data-tip={t(tb.label)}
              data-tip-side="bottom"
              aria-label={t(tb.label)}
              aria-selected={tab === tb.id}
              onClick={() => setSidebar(true, tb.id)}
              className={clsx('v-tip relative flex h-9 items-center justify-center border-b-2 transition', tab === tb.id ? 'border-brand-600 text-brand-700 dark:text-brand-300' : 'border-transparent text-neutral-500 hover:text-neutral-900 dark:hover:text-white')}
            >
              {tb.icon}
              {tb.id === 'annotations' && unsavedComments && <span className="absolute end-2 top-1.5 size-1.5 rounded-full bg-amber-500" aria-hidden />}
            </button>
          ))}
        </div>
        <button type="button" aria-label={t('sb.close')} onClick={() => setSidebar(false)} className="grid h-9 w-8 shrink-0 place-items-center text-neutral-400 hover:text-neutral-700 dark:hover:text-white">
          <X size={14} />
        </button>
      </div>
      <div className="min-h-0 flex-1 overflow-auto">
        {tab === 'thumbnails' && <ThumbnailsPanel />}
        {tab === 'outline' && <OutlinePanel />}
        {tab === 'bookmarks' && <BookmarksPanel />}
        {tab === 'annotations' && <CommentsPanel />}
        {tab === 'attachments' && <AttachmentsPanel />}
        {tab === 'layers' && <LayersPanel />}
        {tab === 'destinations' && <DestinationsPanel />}
        {tab === 'articles' && <ArticlesPanel />}
        {tab === 'media' && <MediaPanel />}
        {tab === 'content' && (
          <Suspense fallback={<PanelLoading />}>
            <ContentPanel />
          </Suspense>
        )}
        {tab === 'measurements' && <MeasurementsPanel />}
        {tab === 'search' && <SearchPanel />}
        {tab === 'spelling' && <SpellingPanel />}
        {tab === 'forms' && <FormsPanel />}
        {tab === 'signatures' && <SignaturesPanel />}
        {tab === 'javascript' && (
          <Suspense fallback={<PanelLoading />}>
            <JsConsolePanel />
          </Suspense>
        )}
      </div>
    </aside>
  )
}

// ---- Thumbnails ------------------------------------------------------------------

function ThumbnailsPanel() {
  const tr = useT()
  const info = useViewer((s) => s.info)
  const fileId = useViewer((s) => s.fileId)
  const password = useViewer((s) => s.password)
  const currentPage = useViewer((s) => s.currentPage)
  const ops = useViewer((s) => s.ops)
  const bookmarks = useViewer((s) => s.bookmarks)
  const labels = useViewer((s) => s.pageLabels)
  const bookmarked = useMemo(() => new Set(bookmarks.map((b) => b.page)), [bookmarks])
  const order = usePageOrder()
  const [menu, setMenu] = useState<{ page: number; x: number; y: number } | null>(null)
  const [dragging, setDragging] = useState<number | null>(null)
  const listRef = useRef<HTMLDivElement>(null)
  const sensors = useSensors(useSensor(PointerSensor, { activationConstraint: { distance: 6 } }))

  useEffect(() => {
    const el = listRef.current?.querySelector<HTMLElement>(`[data-thumb="${currentPage}"]`)
    el?.scrollIntoView({ block: 'nearest' })
  }, [currentPage])

  useEffect(() => {
    if (!menu) return
    const close = () => setMenu(null)
    window.addEventListener('click', close)
    window.addEventListener('keydown', close)
    return () => {
      window.removeEventListener('click', close)
      window.removeEventListener('keydown', close)
    }
  }, [menu])

  const pageState = useMemo(() => {
    const m = new Map<number, { deleted: boolean; rotate: number }>()
    for (const p of ops) {
      if (!('page' in p.op)) continue
      const cur = m.get(p.op.page) ?? { deleted: false, rotate: 0 }
      if (p.op.type === 'delete_page') cur.deleted = true
      if (p.op.type === 'rotate_page') cur.rotate += p.op.angle
      m.set(p.op.page, cur)
    }
    return m
  }, [ops])

  if (!info || !fileId) return null
  const s = useViewer.getState()
  const reorderOp = ops.find((p) => p.op.type === 'reorder_pages')
  // Inserted blank pages shift the numbering, so reordering waits until they are saved (and vice versa).
  const blankPending = ops.some((p) => p.op.type === 'insert_blank_page')
  const canReorder = info.page_count > 1 && !blankPending

  const onDragEnd = (e: DragEndEvent) => {
    setDragging(null)
    const { active, over } = e
    if (!over || active.id === over.id) return
    s.movePage(order.indexOf(Number(active.id)), order.indexOf(Number(over.id)))
  }
  const moveTo = (page: number, to: number) => {
    s.movePage(order.indexOf(page), Math.max(0, Math.min(order.length - 1, to)))
    setMenu(null)
  }
  const menuPos = menu ? order.indexOf(menu.page) : -1

  return (
    <div ref={listRef}>
      <div className="flex items-center gap-1.5 px-3 pt-3 text-[11px] text-neutral-500 dark:text-neutral-400">
        <GripVertical size={12} aria-hidden="true" />
        <span className="flex-1">{blankPending ? tr('viewer.sidebar.saveTheNewBlankPage') : tr('viewer.sidebar.dragPagesToChangeTheir')}</span>
        {reorderOp && (
          <button type="button" onClick={() => s.removeOp(reorderOp.id)} className="rounded px-1.5 py-0.5 font-medium text-brand-700 hover:bg-brand-50 dark:text-brand-300 dark:hover:bg-brand-900/30">
            {tr('viewer.sidebar.resetOrder')}
          </button>
        )}
      </div>
      <DndContext sensors={sensors} collisionDetection={closestCenter} onDragStart={(e) => setDragging(Number(e.active.id))} onDragEnd={onDragEnd} onDragCancel={() => setDragging(null)}>
        <SortableContext items={order} strategy={rectSortingStrategy}>
          <div className="grid grid-cols-2 gap-3 p-3">
            {order.map((n, i) => (
              <PageThumb
                key={n}
                page={n}
                position={i + 1}
                aspect={info.pages[n - 1].height / Math.max(1, info.pages[n - 1].width)}
                src={renderUrl(fileId, n, 0.25, password)}
                state={pageState.get(n)}
                current={currentPage === n}
                bookmarked={bookmarked.has(n)}
                label={labels?.[n - 1]}
                draggable={canReorder}
                lifted={dragging === n}
                onOpen={() => s.scrollToPage(n)}
                onMenu={(x, y) => setMenu({ page: n, x, y })}
              />
            ))}
          </div>
        </SortableContext>
      </DndContext>
      {menu && (
        <div className="fixed z-50 w-52 rounded-lg border border-neutral-200 bg-white py-1 text-sm shadow-xl dark:border-neutral-700 dark:bg-neutral-900" style={{ left: Math.min(menu.x, window.innerWidth - 216), top: Math.min(menu.y, window.innerHeight - 300) }} onClick={(e) => e.stopPropagation()}>
          <div className="px-3 py-1 text-xs font-medium text-neutral-500">
            {tr('viewer.sidebar.pageCount', { count: menuPos + 1 })}
            {menu.page !== menuPos + 1 && tr('viewer.sidebar.originallyPage', { page: menu.page })}
          </div>
          <MenuItem icon={<ChevronsUp size={14} />} label={tr('viewer.sidebar.moveToFirst')} disabled={!canReorder || menuPos <= 0} onClick={() => moveTo(menu.page, 0)} />
          <MenuItem icon={<ArrowUp size={14} />} label={tr('viewer.sidebar.moveEarlier')} disabled={!canReorder || menuPos <= 0} onClick={() => moveTo(menu.page, menuPos - 1)} />
          <MenuItem icon={<ArrowDown size={14} />} label={tr('viewer.sidebar.moveLater')} disabled={!canReorder || menuPos >= order.length - 1} onClick={() => moveTo(menu.page, menuPos + 1)} />
          <MenuItem icon={<ChevronsDown size={14} />} label={tr('viewer.sidebar.moveToLast')} disabled={!canReorder || menuPos >= order.length - 1} onClick={() => moveTo(menu.page, order.length - 1)} />
          <div className="my-1 h-px bg-neutral-100 dark:bg-neutral-800" />
          <MenuItem
            icon={<BookmarkPlus size={14} />}
            label={bookmarked.has(menu.page) ? tr('viewer.sidebar.removeBookmark') : tr('viewer.sidebar.addToMyBookmarks')}
            onClick={() => {
              const b = s.bookmarks.find((x) => x.page === menu.page)
              if (b) s.removeBookmark(b.id)
              else s.addBookmark(menu.page)
              setMenu(null)
            }}
          />
          <MenuItem icon={<RotateCcw size={14} />} label={tr('common.rotateLeft')} onClick={() => (s.addOp({ type: 'rotate_page', page: menu.page, angle: -90 }, false), setMenu(null))} />
          <MenuItem icon={<RotateCw size={14} />} label={tr('common.rotateRight')} onClick={() => (s.addOp({ type: 'rotate_page', page: menu.page, angle: 90 }, false), setMenu(null))} />
          <MenuItem icon={<FilePlus2 size={14} />} label={tr('viewer.sidebar.insertBlankPageAfter')} disabled={!!reorderOp} onClick={() => (s.addOp({ type: 'insert_blank_page', page: menu.page, after_page: menu.page }, false), setMenu(null))} />
          <MenuItem icon={<Trash2 size={14} />} label={tr('viewer.sidebar.deletePage')} danger disabled={info.page_count <= 1} onClick={() => (s.addOp({ type: 'delete_page', page: menu.page }, false), setMenu(null))} />
        </div>
      )}
    </div>
  )
}

function PageThumb({
  page,
  position,
  aspect,
  src,
  state,
  current,
  bookmarked,
  label,
  draggable,
  lifted,
  onOpen,
  onMenu,
}: {
  page: number
  position: number
  aspect: number
  src: string
  state?: { deleted: boolean; rotate: number }
  current: boolean
  bookmarked?: boolean
  label?: string
  draggable: boolean
  lifted: boolean
  onOpen: () => void
  onMenu: (x: number, y: number) => void
}) {
  const tr = useT()
  const { attributes, listeners, setNodeRef, transform, transition } = useSortable({ id: page, disabled: !draggable })
  const moved = page !== position
  // Session-only layer visibility: render this thumbnail with pdf.js (only while it is on screen).
  const doc = useViewer((s) => s.doc)
  const layerVisibility = useViewer((s) => s.layerVisibility)
  const boxRef = useRef<HTMLDivElement>(null)
  const inView = useInView(boxRef)
  const layered = useLayerThumbnail(doc, inView ? page : null, 0.25, layerVisibility)
  const shown = layered ?? src
  return (
    <button
      ref={setNodeRef}
      type="button"
      data-thumb={page}
      {...attributes}
      {...listeners}
      aria-label={tr('viewer.sidebar.pagePositionValueValue2Value3', { position, value: label && label !== String(position) ? ` (${label})` : '', value2: moved ? tr('viewer.sidebar.originallyPagePage', { page }) : '', value3: bookmarked ? tr('viewer.sidebar.bookmarked') : '' })}
      aria-roledescription={draggable ? tr('viewer.sidebar.draggablePage') : undefined}
      onClick={onOpen}
      onContextMenu={(e) => {
        e.preventDefault()
        onMenu(e.clientX, e.clientY)
      }}
      style={{ transform: CSS.Transform.toString(transform), transition }}
      className={clsx(
        'group relative flex touch-none flex-col items-center gap-1 rounded-md p-1.5 text-xs transition-[background-color,box-shadow]',
        draggable && 'cursor-grab active:cursor-grabbing',
        current ? 'bg-brand-50 ring-2 ring-brand-500 dark:bg-brand-900/30' : 'hover:bg-neutral-100 dark:hover:bg-neutral-800',
        lifted && 'z-10 bg-white shadow-2xl ring-2 ring-brand-500 dark:bg-neutral-800',
      )}
    >
      <div ref={boxRef} className="relative w-full overflow-hidden rounded bg-white shadow" style={{ aspectRatio: `1 / ${aspect}` }}>
        <img src={shown} alt="" draggable={false} loading="lazy" decoding="async" className={clsx('pointer-events-none h-full w-full object-contain transition-transform', state?.deleted && 'opacity-40 grayscale')} style={state?.rotate ? { transform: `rotate(${state.rotate}deg)` } : undefined} />
        {bookmarked && (
          <span className="absolute right-1 top-0 text-brand-600 drop-shadow dark:text-brand-400" aria-hidden="true" title={tr('viewer.sidebar.bookmarked2')}>
            <Bookmark size={14} fill="currentColor" />
          </span>
        )}
        {state?.deleted && <span className="absolute inset-x-0 bottom-1 mx-auto w-max rounded bg-red-600 px-1 text-[10px] text-white">{tr('viewer.sidebar.deleted')}</span>}
        {!!state?.rotate && !state.deleted && <span className="absolute right-1 top-1 rounded bg-neutral-900/80 px-1 text-[10px] text-white">{((state.rotate % 360) + 360) % 360}°</span>}
        {draggable && (
          <span className="absolute left-1 top-1 grid size-5 place-items-center rounded bg-white/90 text-neutral-500 opacity-0 shadow-sm transition-opacity group-hover:opacity-100 dark:bg-neutral-900/90" aria-hidden="true">
            <GripVertical size={12} />
          </span>
        )}
      </div>
      <span className={clsx('tabular-nums', current ? 'font-semibold text-brand-700 dark:text-brand-200' : 'text-neutral-500')}>
        {position}
        {label && label !== String(position) && <span className="ml-1 text-neutral-400">({label})</span>}
        {moved && <span className="ml-1 rounded bg-amber-100 px-1 text-[10px] font-medium text-amber-800 dark:bg-amber-900/40 dark:text-amber-200">{tr('viewer.sidebar.wasPage', { page })}</span>}
      </span>
    </button>
  )
}

function MenuItem({ icon, label, onClick, danger, disabled }: { icon: React.ReactNode; label: string; onClick: () => void; danger?: boolean; disabled?: boolean }) {
  return (
    <button type="button" disabled={disabled} onClick={onClick} className={clsx('flex w-full items-center gap-2 px-3 py-1.5 text-left hover:bg-neutral-100 disabled:opacity-40 dark:hover:bg-neutral-800', danger && 'text-red-600 dark:text-red-400')}>
      {icon} {label}
    </button>
  )
}

// ---- Outline -------------------------------------------------------------------------

function OutlinePanel() {
  const tr = useT()
  const outline = useViewer((s) => s.info?.outline ?? [])
  if (!outline.length) return <Empty text={tr('viewer.sidebar.thisDocumentHasNoOutline')} />
  return (
    <ul className="py-2 text-sm">
      {outline.map((o, i) => (
        <li key={i}>
          <button type="button" onClick={() => useViewer.getState().scrollToPage(o.page)} className="flex w-full items-start justify-between gap-2 px-3 py-1 text-left hover:bg-neutral-100 dark:hover:bg-neutral-800" style={{ paddingLeft: 12 + Math.max(0, o.level - 1) * 14 }}>
            <span className="truncate">{o.title}</span>
            <span className="shrink-0 text-xs tabular-nums text-neutral-400">{o.page}</span>
          </button>
        </li>
      ))}
    </ul>
  )
}

// ---- Forms ---------------------------------------------------------------------------

function FormsPanel() {
  const t = useT()
  const all = useFillFields()
  const values = useFillValues(all)
  const newCount = useViewer((st) => st.ops.filter((p) => p.op.type === 'add_field').length)
  const hasForms = useViewer((st) => st.info?.has_forms)
  const loading = useViewer((st) => st.fieldDetails.status === 'loading')
  const selection = useViewer((st) => st.selection)
  const s = useViewer.getState()
  // One row per field (radio groups and fields repeated on several pages share their value).
  const fields = all.filter((f, i) => all.findIndex((x) => x.name === f.name) === i)
  if (!fields.length) {
    return (
      <Empty text={hasForms && loading ? t('pn.loading') : t('ff.noFields')}>
        <button type="button" className="mt-2 rounded-md bg-brand-600 px-3 py-1.5 text-xs font-medium text-white hover:bg-brand-700" onClick={() => s.setMode('prepare')}>
          {t('v.prepareForm')}
        </button>
      </Empty>
    )
  }
  const shown = (v: string | boolean | undefined) => (v === true ? '✓' : v === false || v == null ? '' : String(v))
  return (
    <div className="py-2 text-sm">
      <div className="flex items-center gap-2 px-3 pb-2 text-[11px] text-neutral-500">
        <span className="flex-1">{t('ff.count', { count: fields.length })}</span>
        <button type="button" className="rounded px-1.5 py-0.5 text-brand-700 hover:bg-brand-50 dark:text-brand-300 dark:hover:bg-brand-950/40" onClick={() => s.setMode('prepare')}>
          {t('v.prepareForm')}
        </button>
      </div>
      {fields.map((f) => {
        const v = shown(values[f.name])
        const empty = f.required && !v && f.type !== 'button'
        return (
          <button
            key={f.key}
            type="button"
            aria-current={selection?.kind === 'field' && selection.name === f.name ? 'true' : undefined}
            onClick={() => {
              if (s.mode !== 'forms') s.setMode('forms')
              focusFieldKey(f)
            }}
            className="flex w-full items-center gap-2 px-3 py-1 text-start hover:bg-neutral-100 aria-[current=true]:bg-brand-50 dark:hover:bg-neutral-800 dark:aria-[current=true]:bg-brand-950/40"
          >
            <span className="min-w-0 flex-1">
              <span className="block truncate">
                {f.tooltip || f.name}
                {f.required && <span className={empty ? 'ms-0.5 text-red-600' : 'ms-0.5 text-neutral-400'}>*</span>}
              </span>
              <span className="block truncate text-xs text-neutral-500">
                {f.type}
                {v ? ` · ${v}` : ''}
              </span>
            </span>
            <span className="text-xs tabular-nums text-neutral-400">p.{f.page}</span>
          </button>
        )
      })}
      {newCount > 0 && <p className="px-3 pt-3 text-[11px] text-neutral-500">{t('fd.summaryNew', { count: newCount })}</p>}
    </div>
  )
}

function Empty({ text, children }: { text: string; children?: React.ReactNode }) {
  return (
    <div className="flex flex-col items-center p-6 text-center text-xs text-neutral-500">
      <p>{text}</p>
      {children}
    </div>
  )
}
