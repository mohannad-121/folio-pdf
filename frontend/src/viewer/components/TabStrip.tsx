/**
 * Document tabs above the toolbar: one per open file. Click to switch, middle-click or × to close,
 * drag to reorder, arrow keys to move between tabs. Home goes back to the start page and
 * "Create" opens another file or makes a new one (blank, combined, scanned, converted).
 */
import clsx from 'clsx'
import { DndContext, KeyboardSensor, PointerSensor, closestCenter, useSensor, useSensors, type DragEndEvent } from '@dnd-kit/core'
import { SortableContext, horizontalListSortingStrategy, sortableKeyboardCoordinates, useSortable } from '@dnd-kit/sortable'
import { CSS } from '@dnd-kit/utilities'
import { AlertCircle, Combine, FilePlus, FileText, FolderOpen, Globe, House, Images, LayoutTemplate, Plus, ScanLine, X } from 'lucide-react'
import { Link, useNavigate } from 'react-router-dom'
import { useW } from '../workspace/text'
import { useEffect, useRef, useState } from 'react'
import { isDesktop } from '../desktop'
import { useOpenDocuments } from '../hooks/useOpenDocuments'
import { useTabActions } from '../hooks/useTabActions'
import { useShell, type TabInfo } from '../shell'
import { restrictToHorizontalAxis } from './dndModifiers'
import { Spinner } from './ui'
import { useT } from '../../lib/i18n'
import { useHeaderSlot } from '../workspace/headerSlot'
import DraftsMenu from '../../components/drafts/DraftsMenu'
import ThemeToggle from '../../components/ThemeToggle'
import UserMenu from '../../components/UserMenu'

/** Browsers keep Ctrl+W for their own tabs; the desktop app hands it to the viewer. */
const CLOSE_TAB_KEY = isDesktop() ? 'Ctrl+W' : 'Alt+W'

export default function TabStrip() {
  const tr = useT()
  const tabs = useShell((s) => s.tabs)
  const activeId = useShell((s) => s.activeId)
  const { switchTab, closeTab } = useTabActions()
  const sensors = useSensors(useSensor(PointerSensor, { activationConstraint: { distance: 6 } }), useSensor(KeyboardSensor, { coordinateGetter: sortableKeyboardCoordinates }))
  const listRef = useRef<HTMLDivElement>(null)
  const setHeaderSlot = useHeaderSlot((s) => s.setEl)

  useEffect(() => {
    listRef.current?.querySelector<HTMLElement>(`[data-tab="${activeId}"]`)?.scrollIntoView({ block: 'nearest', inline: 'nearest' })
  }, [activeId])

  const onDragEnd = (e: DragEndEvent) => {
    const { active, over } = e
    if (!over || active.id === over.id) return
    const ids = useShell.getState().tabs.map((t) => t.fileId)
    useShell.getState().moveTab(ids.indexOf(String(active.id)), ids.indexOf(String(over.id)))
  }

  const onKeyDown = (e: React.KeyboardEvent, i: number) => {
    let to = -1
    if (e.key === 'ArrowRight') to = (i + 1) % tabs.length
    else if (e.key === 'ArrowLeft') to = (i - 1 + tabs.length) % tabs.length
    else if (e.key === 'Home') to = 0
    else if (e.key === 'End') to = tabs.length - 1
    else if (e.key === 'Delete') {
      e.preventDefault()
      closeTab(tabs[i].fileId)
      return
    } else return
    e.preventDefault()
    switchTab(tabs[to].fileId)
    requestAnimationFrame(() => listRef.current?.querySelector<HTMLElement>(`[data-tab="${tabs[to].fileId}"]`)?.focus())
  }

  return (
    <div className="v-tabstrip flex h-9 shrink-0 items-end gap-1 border-b border-neutral-200 bg-neutral-100 px-1.5 pt-1 dark:border-neutral-800 dark:bg-neutral-900">
      <HomeButton />
      <div ref={listRef} role="tablist" aria-label={tr('viewer.tabStrip.openDocuments')} className="flex min-w-0 flex-1 items-end gap-0.5 overflow-x-auto [scrollbar-width:none]">
        <DndContext sensors={sensors} collisionDetection={closestCenter} modifiers={[restrictToHorizontalAxis]} onDragEnd={onDragEnd}>
          <SortableContext items={tabs.map((t) => t.fileId)} strategy={horizontalListSortingStrategy}>
            {tabs.map((t, i) => (
              <Tab key={t.fileId} tab={t} active={t.fileId === activeId} onSelect={() => switchTab(t.fileId)} onClose={() => closeTab(t.fileId)} onKeyDown={(e) => onKeyDown(e, i)} />
            ))}
          </SortableContext>
        </DndContext>
      </div>
      <NewTabMenu />
      {/* The workspace header (mode tabs, Find, Share) is portalled in here: one row, more page. */}
      <div ref={setHeaderSlot} className="flex min-w-0 shrink items-center gap-1.5 self-center border-s border-neutral-200 ps-2 empty:hidden dark:border-neutral-800" />
      {/* The site header is hidden in the viewer, so its essentials live here (sized to the strip). */}
      <div className="flex shrink-0 items-center gap-0.5 self-center ps-1 [&_.h-8]:h-7 [&_.h-9]:h-7 [&_.size-9]:size-7">
        <DraftsMenu />
        <ThemeToggle compact />
        <UserMenu />
      </div>
    </div>
  )
}

function Tab({ tab, active, onSelect, onClose, onKeyDown }: { tab: TabInfo; active: boolean; onSelect: () => void; onClose: () => void; onKeyDown: (e: React.KeyboardEvent) => void }) {
  const tr = useT()
  const { attributes, listeners, setNodeRef, transform, transition, isDragging } = useSortable({ id: tab.fileId })
  return (
    <div
      ref={setNodeRef}
      style={{ transform: CSS.Translate.toString(transform), transition }}
      className={clsx(
        'group relative flex h-8 min-w-[7.5rem] max-w-[14rem] shrink-0 items-center rounded-t-md border border-b-0 text-xs transition-colors',
        active ? 'border-neutral-200 bg-white text-neutral-900 dark:border-neutral-700 dark:bg-neutral-950 dark:text-white' : 'border-transparent text-neutral-600 hover:bg-neutral-200/70 dark:text-neutral-400 dark:hover:bg-neutral-800',
        isDragging && 'z-10 shadow-lg',
      )}
      onMouseDown={(e) => {
        if (e.button === 1) e.preventDefault() // no autoscroll cursor on middle-click
      }}
      onAuxClick={(e) => {
        if (e.button === 1) {
          e.preventDefault()
          onClose()
        }
      }}
    >
      <button
        type="button"
        {...attributes}
        {...listeners}
        role="tab"
        data-tab={tab.fileId}
        aria-selected={active}
        aria-roledescription={tr('viewer.tabStrip.documentTabDraggable')}
        tabIndex={active ? 0 : -1}
        title={tab.title}
        onClick={onSelect}
        onKeyDown={(e) => {
          onKeyDown(e)
          if (!e.defaultPrevented) listeners?.onKeyDown?.(e)
        }}
        className="flex h-full min-w-0 flex-1 items-center gap-1.5 rounded-t-md pl-2.5 pr-1 text-left outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-brand-500"
      >
        {tab.error ? <AlertCircle size={13} className="shrink-0 text-red-500" aria-hidden /> : <FileText size={13} className={clsx('shrink-0', active ? 'text-brand-600 dark:text-brand-300' : 'text-neutral-400')} aria-hidden />}
        <span className="truncate">{tab.title}</span>
        {tab.dirty && (
          <span className="size-1.5 shrink-0 rounded-full bg-amber-500" aria-label={tr('viewer.tabStrip.unsavedChanges')} title={tr('viewer.tabStrip.unsavedChanges2')} />
        )}
      </button>
      <button
        type="button"
        aria-label={tr('viewer.tabStrip.closeTitle', { title: tab.title })}
        title={tr('viewer.tabStrip.closeTabCloseTabKey', { CLOSE_TAB_KEY })}
        tabIndex={active ? 0 : -1}
        onClick={(e) => {
          e.stopPropagation()
          onClose()
        }}
        className={clsx('mr-1 grid size-5 shrink-0 place-items-center rounded text-neutral-400 hover:bg-neutral-200 hover:text-neutral-800 focus-visible:opacity-100 dark:hover:bg-neutral-700 dark:hover:text-white', active ? 'opacity-100' : 'opacity-0 group-hover:opacity-100')}
      >
        <X size={12} />
      </button>
    </div>
  )
}

function HomeButton() {
  const w = useW()
  const label = w('ws.home', 'Home')
  return (
    <Link
      to="/"
      aria-label={label}
      data-tip={label}
      data-tip-desc={w('ws.homeDesc', 'All tools and your recent files. Open documents stay in their tabs.')}
      data-tip-side="bottom"
      className="v-tip relative mb-0.5 inline-flex h-7 shrink-0 items-center gap-1.5 rounded-md px-2 text-xs font-medium text-neutral-600 hover:bg-neutral-200 hover:text-neutral-900 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand-500 dark:text-neutral-300 dark:hover:bg-neutral-800 dark:hover:text-white"
    >
      <House size={15} />
      <span className="hidden sm:inline">{label}</span>
    </Link>
  )
}

function NewTabMenu() {
  const tr = useT()
  const [open, setOpen] = useState(false)
  const ref = useRef<HTMLDivElement>(null)
  const inputRef = useRef<HTMLInputElement>(null)
  const { openFiles, busy, progress } = useOpenDocuments()
  const navigate = useNavigate()
  const w = useW()
  const go = (to: string) => {
    setOpen(false)
    navigate(to)
  }

  useEffect(() => {
    if (!open) return
    const onDown = (e: PointerEvent) => {
      if (!ref.current?.contains(e.target as Node)) setOpen(false)
    }
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') setOpen(false)
    }
    window.addEventListener('pointerdown', onDown)
    window.addEventListener('keydown', onKey)
    requestAnimationFrame(() => ref.current?.querySelector<HTMLElement>('[role="menuitem"]')?.focus())
    return () => {
      window.removeEventListener('pointerdown', onDown)
      window.removeEventListener('keydown', onKey)
    }
  }, [open])

  const item = 'flex w-full items-center gap-2 px-3 py-1.5 text-left text-sm hover:bg-neutral-100 focus:bg-neutral-100 focus:outline-none dark:hover:bg-neutral-800 dark:focus:bg-neutral-800'
  return (
    <div ref={ref} className="relative mb-0.5 shrink-0">
      <button
        type="button"
        aria-label={w('ws.create', 'Create')}
        aria-haspopup="menu"
        aria-expanded={open}
        data-tip={w('ws.create', 'Create')}
        data-tip-desc={w('ws.createDesc', 'Open another file, or make a new PDF: blank, combined, scanned or converted.')}
        data-tip-side="bottom"
        onClick={() => setOpen((o) => !o)}
        className="v-tip relative inline-flex h-7 items-center gap-1 rounded-md px-2 text-xs font-medium text-neutral-600 hover:bg-neutral-200 hover:text-neutral-900 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand-500 dark:text-neutral-300 dark:hover:bg-neutral-800 dark:hover:text-white"
      >
        {busy ? <Spinner className="h-3.5 w-3.5" /> : <Plus size={16} />}
        <span className="hidden sm:inline">{w('ws.create', 'Create')}</span>
      </button>
      {busy && <span className="sr-only" aria-live="polite">{tr('viewer.tabStrip.uploadingRound', { round: Math.round(progress * 100) })}</span>}
      {open && (
        <div
          role="menu"
          aria-label={w('ws.create', 'Create')}
          onKeyDown={(e) => {
            if (e.key !== 'ArrowDown' && e.key !== 'ArrowUp') return
            e.preventDefault()
            const rows = Array.from(e.currentTarget.querySelectorAll<HTMLElement>('[role="menuitem"]'))
            const i = rows.indexOf(document.activeElement as HTMLElement)
            rows[(i + (e.key === 'ArrowDown' ? 1 : -1) + rows.length) % rows.length]?.focus()
          }}
          className="v-fade-in absolute end-0 top-full z-50 mt-1 w-60 rounded-lg border border-neutral-200 bg-white py-1 shadow-xl dark:border-neutral-700 dark:bg-neutral-900"
        >
          <button
            type="button"
            role="menuitem"
            className={item}
            onClick={() => {
              setOpen(false)
              inputRef.current?.click()
            }}
          >
            <FolderOpen size={15} /> {tr('viewer.tabStrip.openFile')}
          </button>
          <button
            type="button"
            role="menuitem"
            className={item}
            onClick={() => {
              setOpen(false)
              useShell.getState().setUrlDialog({ initial: '' })
            }}
          >
            <Globe size={15} /> {tr('viewer.tabStrip.openFromUrl')}
          </button>
          <div className="my-1 h-px bg-neutral-100 dark:bg-neutral-800" role="separator" />
          <div className="px-3 pb-0.5 pt-1 text-[10px] font-semibold uppercase tracking-wide text-neutral-400">{w('ws.createNew', 'Create a PDF')}</div>
          <button type="button" role="menuitem" className={item} onClick={() => go('/tools/blank-pdf')}>
            <FilePlus size={15} /> {w('ws.blankPdf', 'Blank PDF')}
          </button>
          <button type="button" role="menuitem" className={item} onClick={() => go('/tools/merge')}>
            <Combine size={15} /> {w('ws.combineFiles', 'Combine files')}
          </button>
          <button type="button" role="menuitem" className={item} onClick={() => go('/tools/scan-to-pdf')}>
            <ScanLine size={15} /> {w('ws.scan', 'Scan to PDF')}
          </button>
          <button type="button" role="menuitem" className={item} onClick={() => go('/tools/word-to-pdf')}>
            <FileText size={15} /> {w('ws.fromOffice', 'From Word, Excel or PowerPoint')}
          </button>
          <button type="button" role="menuitem" className={item} onClick={() => go('/tools/images-to-pdf')}>
            <Images size={15} /> {w('ws.fromImages', 'From images')}
          </button>
          <button type="button" role="menuitem" className={item} onClick={() => go('/tools/pdf-templates')}>
            <LayoutTemplate size={15} /> {w('ws.fromTemplate', 'From a template')}
          </button>
        </div>
      )}
      <input
        ref={inputRef}
        id="v-open-input"
        type="file"
        aria-label={tr('viewer.tabStrip.openPdfFiles')}
        accept="application/pdf,.pdf"
        multiple
        className="hidden"
        onChange={(e) => {
          const files = Array.from(e.target.files ?? [])
          e.target.value = ''
          void openFiles(files).catch(() => undefined)
        }}
      />
    </div>
  )
}
