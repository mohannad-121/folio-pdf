/**
 * "My bookmarks": personal page bookmarks kept in this browser (not written into the PDF), keyed
 * by a fingerprint of the file so they come back when the same document is opened again.
 *
 * The filter box narrows the list (case-insensitive, title and note) and also searches the
 * document's own outline, opening the outline tree down to every matching entry.
 */
import clsx from 'clsx'
import { DndContext, KeyboardSensor, PointerSensor, closestCenter, useSensor, useSensors, type DragEndEvent } from '@dnd-kit/core'
import { SortableContext, sortableKeyboardCoordinates, useSortable, verticalListSortingStrategy } from '@dnd-kit/sortable'
import { CSS } from '@dnd-kit/utilities'
import { ArrowDown, ArrowUp, BookmarkPlus, ChevronDown, ChevronRight, Download, GripVertical, ListTree, Pencil, Search, Trash2, Upload, X } from 'lucide-react'
import { useMemo, useRef, useState } from 'react'
import { bookmarkMatches, exportBookmarks, filterOutline, mergeBookmarks, parseBookmarksImport, type OutlineNode } from '../bookmarks'
import { pageLabelText } from '../pageLabels'
import { useViewer } from '../store'
import type { Bookmark } from '../types'
import { restrictToVerticalAxis } from './dndModifiers'
import { btnCls, btnPrimaryCls, Dialog, inputCls } from './ui'
import { useT } from '../../lib/i18n'

export default function BookmarksPanel() {
  const t = useT()
  const bookmarks = useViewer((s) => s.bookmarks)
  const currentPage = useViewer((s) => s.currentPage)
  const labels = useViewer((s) => s.pageLabels)
  const fingerprint = useViewer((s) => s.fingerprint)
  const [editing, setEditing] = useState<string | null>(null)
  const fileRef = useRef<HTMLInputElement>(null)
  const outline = useViewer((s) => s.info?.outline)
  const [filter, setFilter] = useState('')
  const filtering = filter.trim().length > 0
  const shown = useMemo(() => (filtering ? bookmarks.filter((b) => bookmarkMatches(b, filter)) : bookmarks), [bookmarks, filter, filtering])
  const outlineHits = useMemo(() => (filtering ? filterOutline(outline ?? [], filter) : []), [outline, filter, filtering])
  const sensors = useSensors(useSensor(PointerSensor, { activationConstraint: { distance: 5 } }), useSensor(KeyboardSensor, { coordinateGetter: sortableKeyboardCoordinates }))
  const s = useViewer.getState

  const onDragEnd = (e: DragEndEvent) => {
    const { active, over } = e
    if (!over || active.id === over.id) return
    const ids = s().bookmarks.map((b) => b.id)
    s().moveBookmark(ids.indexOf(String(active.id)), ids.indexOf(String(over.id)))
  }

  const doExport = () => {
    const st = s()
    if (!st.fingerprint) return
    const name = st.info?.file.name ?? 'document.pdf'
    const blob = new Blob([exportBookmarks(st.fingerprint, name, st.bookmarks)], { type: 'application/json' })
    const a = document.createElement('a')
    a.href = URL.createObjectURL(blob)
    a.download = `${name.replace(/\.pdf$/i, '')}.bookmarks.json`
    a.click()
    setTimeout(() => URL.revokeObjectURL(a.href), 1000)
  }

  const doImport = async (file: File | undefined) => {
    if (!file) return
    const st = s()
    try {
      const imported = parseBookmarksImport(await file.text(), st.info?.page_count ?? 0)
      const merged = mergeBookmarks(st.bookmarks, imported)
      st.setBookmarks(merged)
      st.notify('success', `Imported ${merged.length - st.bookmarks.length} bookmark${merged.length - st.bookmarks.length === 1 ? '' : 's'}`)
    } catch (e) {
      st.notify('error', `Import failed: ${(e as Error).message}`)
    }
  }

  return (
    <div className="flex h-full flex-col">
      <div className="flex items-center gap-1 border-b border-neutral-100 p-2 dark:border-neutral-800">
        <button type="button" onClick={() => s().setDialog('bookmark')} className="inline-flex flex-1 items-center justify-center gap-1.5 rounded-md bg-brand-600 px-2 py-1 text-xs font-medium text-white hover:bg-brand-700" title={t('viewer.bookmarksPanel.bookmarkThisPageCtrlD')}>
          <BookmarkPlus size={14} /> {t('viewer.bookmarksPanel.addPagePagelabeltext', { pageLabelText: pageLabelText(currentPage, labels) })}
        </button>
        <button type="button" aria-label={t('viewer.bookmarksPanel.exportBookmarksAsJson')} title={t('viewer.bookmarksPanel.exportJson')} disabled={!bookmarks.length || !fingerprint} onClick={doExport} className="grid size-7 place-items-center rounded-md text-neutral-500 hover:bg-neutral-100 hover:text-neutral-900 disabled:opacity-40 dark:hover:bg-neutral-800 dark:hover:text-white">
          <Download size={14} />
        </button>
        <button type="button" aria-label={t('viewer.bookmarksPanel.importBookmarksFromJson')} title={t('viewer.bookmarksPanel.importJson')} onClick={() => fileRef.current?.click()} className="grid size-7 place-items-center rounded-md text-neutral-500 hover:bg-neutral-100 hover:text-neutral-900 dark:hover:bg-neutral-800 dark:hover:text-white">
          <Upload size={14} />
        </button>
        <input
          ref={fileRef}
          type="file"
          accept="application/json,.json"
          className="hidden"
          onChange={(e) => {
            const f = e.target.files?.[0]
            e.target.value = ''
            void doImport(f)
          }}
        />
      </div>
      {(bookmarks.length > 0 || (outline?.length ?? 0) > 0) && (
        <div className="border-b border-neutral-100 p-2 dark:border-neutral-800">
          <div className="relative">
            <Search size={13} className="pointer-events-none absolute left-2 top-1/2 -translate-y-1/2 text-neutral-400" aria-hidden="true" />
            <input
              type="search"
              aria-label={t('viewer.bookmarksPanel.filterBookmarks')}
              value={filter}
              onChange={(e) => setFilter(e.target.value)}
              onKeyDown={(e) => {
                e.stopPropagation()
                if (e.key === 'Escape') setFilter('')
              }}
              placeholder={t('viewer.bookmarksPanel.filterBookmarks2')}
              className={clsx(inputCls, 'h-7 py-0 pl-7 pr-6 text-xs')}
            />
            {filter && (
              <button type="button" aria-label={t('viewer.bookmarksPanel.clearFilter')} onClick={() => setFilter('')} className="absolute right-1 top-1/2 -translate-y-1/2 rounded p-0.5 text-neutral-400 hover:text-neutral-700 dark:hover:text-neutral-200">
                <X size={12} />
              </button>
            )}
          </div>
        </div>
      )}
      {filtering ? (
        <div className="min-h-0 flex-1 overflow-auto py-1 text-sm" aria-live="polite">
          {shown.length === 0 && outlineHits.length === 0 && <p className="p-6 text-center text-xs text-neutral-500">{t('viewer.bookmarksPanel.noBookmarksMatchFilter', { filter: filter.trim() })}</p>}
          {shown.length > 0 && (
            <ul aria-label={t('viewer.bookmarksPanel.matchingBookmarks')}>
              {shown.map((b) => (
                <li key={b.id}>
                  <button type="button" className={clsx('flex w-full items-start gap-2 px-3 py-1 text-left hover:bg-neutral-100 focus-visible:bg-neutral-100 focus-visible:outline-none dark:hover:bg-neutral-800 dark:focus-visible:bg-neutral-800', b.page === currentPage && 'bg-brand-50 dark:bg-brand-900/30')} onClick={() => s().scrollToPage(b.page)} title={b.note || b.title}>
                    <span className="min-w-0 flex-1">
                      <span className="block truncate">
                        <Highlight text={b.title} q={filter} />
                      </span>
                      {b.note && (
                        <span className="block truncate text-xs text-neutral-500">
                          <Highlight text={b.note} q={filter} />
                        </span>
                      )}
                    </span>
                    <span className="mt-0.5 shrink-0 text-xs tabular-nums text-neutral-400">p.{pageLabelText(b.page, labels)}</span>
                  </button>
                </li>
              ))}
            </ul>
          )}
          {outlineHits.length > 0 && <OutlineMatches nodes={outlineHits} q={filter} labels={labels} />}
        </div>
      ) : !bookmarks.length ? (
        <div className="p-6 text-center text-xs text-neutral-500">
          <p>{t('viewer.bookmarksPanel.noBookmarksYet')}</p>
          <p className="mt-1">{t('viewer.bookmarksPanel.pressCtrlDToBookmark')}</p>
        </div>
      ) : (
        <DndContext sensors={sensors} collisionDetection={closestCenter} modifiers={[restrictToVerticalAxis]} onDragEnd={onDragEnd}>
          <SortableContext items={bookmarks.map((b) => b.id)} strategy={verticalListSortingStrategy}>
            <ul className="min-h-0 flex-1 overflow-auto py-1 text-sm" aria-label={t('viewer.bookmarksPanel.myBookmarks')}>
              {bookmarks.map((b, i) => (
                <BookmarkRow key={b.id} b={b} index={i} count={bookmarks.length} current={b.page === currentPage} labels={labels} editing={editing === b.id} onEdit={(on) => setEditing(on ? b.id : null)} />
              ))}
            </ul>
          </SortableContext>
        </DndContext>
      )}
    </div>
  )
}

function BookmarkRow({ b, index, count, current, labels, editing, onEdit }: { b: Bookmark; index: number; count: number; current: boolean; labels: string[] | null; editing: boolean; onEdit: (on: boolean) => void }) {
  const t = useT()
  const { attributes, listeners, setNodeRef, transform, transition, isDragging } = useSortable({ id: b.id })
  const [title, setTitle] = useState(b.title)
  const [note, setNote] = useState(b.note)
  const s = useViewer.getState
  const iconBtn = 'grid size-6 place-items-center rounded text-neutral-400 hover:bg-neutral-200 hover:text-neutral-800 disabled:opacity-30 dark:hover:bg-neutral-700 dark:hover:text-white'

  if (editing) {
    return (
      <li ref={setNodeRef} className="mx-2 my-1 rounded-md border border-brand-300 bg-brand-50/50 p-2 dark:border-brand-800 dark:bg-brand-950/30">
        <form
          onSubmit={(e) => {
            e.preventDefault()
            s().updateBookmark(b.id, { title: title.trim() || b.title, note: note.trim() })
            onEdit(false)
          }}
          onKeyDown={(e) => {
            e.stopPropagation()
            if (e.key === 'Escape') onEdit(false)
          }}
          className="flex flex-col gap-1.5"
        >
          <input autoFocus aria-label={t('viewer.bookmarksPanel.bookmarkTitle')} value={title} maxLength={200} onChange={(e) => setTitle(e.target.value)} className={clsx(inputCls, 'h-7 py-0 text-xs')} />
          <textarea aria-label={t('common.note')} value={note} maxLength={2000} onChange={(e) => setNote(e.target.value)} placeholder={t('viewer.bookmarksPanel.noteOptional')} rows={2} className={clsx(inputCls, 'resize-y text-xs')} />
          <div className="flex justify-end gap-1">
            <button type="button" className="rounded px-2 py-0.5 text-xs hover:bg-neutral-100 dark:hover:bg-neutral-800" onClick={() => onEdit(false)}>
              {t('common.cancel')}
            </button>
            <button type="submit" className="rounded bg-brand-600 px-2 py-0.5 text-xs font-medium text-white hover:bg-brand-700">
              {t('common.save')}
            </button>
          </div>
        </form>
      </li>
    )
  }

  return (
    <li ref={setNodeRef} style={{ transform: CSS.Translate.toString(transform), transition }} className={clsx('group relative flex items-start gap-1 px-2 py-1 hover:bg-neutral-100 dark:hover:bg-neutral-800', current && 'bg-brand-50 dark:bg-brand-900/30', isDragging && 'z-10 bg-white shadow-lg dark:bg-neutral-800')}>
      <button type="button" aria-label={t('viewer.bookmarksPanel.reorderTitle', { title: b.title })} className="mt-0.5 grid size-6 shrink-0 cursor-grab touch-none place-items-center rounded text-neutral-300 hover:text-neutral-600 active:cursor-grabbing dark:text-neutral-600 dark:hover:text-neutral-300" {...attributes} {...listeners}>
        <GripVertical size={13} />
      </button>
      <button type="button" className="min-w-0 flex-1 py-0.5 text-left" onClick={() => s().scrollToPage(b.page)} onDoubleClick={() => onEdit(true)} title={b.note || b.title}>
        <span className="block truncate">{b.title}</span>
        {b.note && <span className="block truncate text-xs text-neutral-500">{b.note}</span>}
      </button>
      <span className="mt-1 shrink-0 text-xs tabular-nums text-neutral-400">p.{pageLabelText(b.page, labels)}</span>
      <div className="flex shrink-0 items-center opacity-0 group-focus-within:opacity-100 group-hover:opacity-100">
        <button type="button" aria-label={t('common.moveUp')} disabled={index === 0} onClick={() => s().moveBookmark(index, index - 1)} className={iconBtn}>
          <ArrowUp size={12} />
        </button>
        <button type="button" aria-label={t('common.moveDown')} disabled={index === count - 1} onClick={() => s().moveBookmark(index, index + 1)} className={iconBtn}>
          <ArrowDown size={12} />
        </button>
        <button
          type="button"
          aria-label={t('common.edit')}
          onClick={() => {
            setTitle(b.title)
            setNote(b.note)
            onEdit(true)
          }}
          className={iconBtn}
        >
          <Pencil size={12} />
        </button>
        <button type="button" aria-label={t('viewer.bookmarksPanel.removeBookmark')} onClick={() => s().removeBookmark(b.id)} className={clsx(iconBtn, 'hover:text-red-600')}>
          <Trash2 size={12} />
        </button>
      </div>
    </li>
  )
}

/** Ctrl+D: bookmark the current page with an editable title and optional note. */
export function BookmarkDialog({ onClose }: { onClose: () => void }) {
  const t = useT()
  const page = useViewer((s) => s.currentPage)
  const labels = useViewer((s) => s.pageLabels)
  const existing = useViewer((s) => s.bookmarks.find((b) => b.page === s.currentPage))
  const outline = useViewer((s) => s.info?.outline)
  // Suggest the nearest outline entry at or before this page as the title.
  const suggestion = (() => {
    let best: string | null = null
    for (const o of outline ?? []) if (o.page <= page && o.page > 0) best = o.title
    return best
  })()
  const [title, setTitle] = useState(existing?.title ?? (suggestion ? `${suggestion} · p.${pageLabelText(page, labels)}` : `Page ${pageLabelText(page, labels)}`))
  const [note, setNote] = useState(existing?.note ?? '')
  const submit = () => {
    const s = useViewer.getState()
    if (existing) s.updateBookmark(existing.id, { title: title.trim() || existing.title, note: note.trim() })
    else s.addBookmark(page, title, note.trim())
    s.setSidebar(true, 'bookmarks')
    s.notify('success', existing ? 'Bookmark updated' : `Bookmarked page ${pageLabelText(page, labels)}`)
    onClose()
  }
  return (
    <Dialog
      title={existing ? t('viewer.bookmarksPanel.editBookmark') : t('viewer.bookmarksPanel.addBookmark')}
      onClose={onClose}
      width="max-w-sm"
      footer={
        <>
          {existing && (
            <button
              type="button"
              className={clsx(btnCls, 'mr-auto text-red-600 dark:text-red-400')}
              onClick={() => {
                useViewer.getState().removeBookmark(existing.id)
                onClose()
              }}
            >
              {t('common.remove')}
            </button>
          )}
          <button type="button" className={btnCls} onClick={onClose}>
            {t('common.cancel')}
          </button>
          <button type="submit" form="v-bookmark-form" className={btnPrimaryCls}>
            {existing ? t('common.save') : t('viewer.bookmarksPanel.addBookmark')}
          </button>
        </>
      }
    >
      <form
        id="v-bookmark-form"
        className="flex flex-col gap-3"
        onSubmit={(e) => {
          e.preventDefault()
          submit()
        }}
        onKeyDown={(e) => e.stopPropagation()}
      >
        <label className="flex flex-col gap-1 text-xs font-medium text-neutral-600 dark:text-neutral-400">
          {t('common.title')}
          <input autoFocus value={title} maxLength={200} onChange={(e) => setTitle(e.target.value)} onFocus={(e) => e.target.select()} className={inputCls} />
        </label>
        <label className="flex flex-col gap-1 text-xs font-medium text-neutral-600 dark:text-neutral-400">
          {t('common.note')} <span className="font-normal text-neutral-400">{t('viewer.bookmarksPanel.optional')}</span>
          <textarea value={note} maxLength={2000} rows={3} onChange={(e) => setNote(e.target.value)} className={clsx(inputCls, 'resize-y')} />
        </label>
        <p className="text-[11px] text-neutral-500">{t('viewer.bookmarksPanel.pagePagelabeltextSavedInThis', { pageLabelText: pageLabelText(page, labels) })}</p>
      </form>
    </Dialog>
  )
}

function Highlight({ text, q }: { text: string; q: string }) {
  const needle = q.trim().toLocaleLowerCase()
  const i = needle ? text.toLocaleLowerCase().indexOf(needle) : -1
  if (i < 0) return <>{text}</>
  return (
    <>
      {text.slice(0, i)}
      <mark className="rounded bg-yellow-200 px-0.5 text-inherit dark:bg-yellow-700/60">{text.slice(i, i + needle.length)}</mark>
      {text.slice(i + needle.length)}
    </>
  )
}

/** Outline entries matching the filter, with their ancestors expanded (each can be collapsed). */
function OutlineMatches({ nodes, q, labels }: { nodes: OutlineNode[]; q: string; labels: string[] | null }) {
  const t = useT()
  const [collapsed, setCollapsed] = useState<Set<number>>(() => new Set())
  const visible: OutlineNode[] = []
  let hideBelow = Infinity
  for (const n of nodes) {
    if (n.depth > hideBelow) continue
    hideBelow = collapsed.has(n.index) ? n.depth : Infinity
    visible.push(n)
  }
  const toggle = (i: number) =>
    setCollapsed((cur) => {
      const next = new Set(cur)
      if (next.has(i)) next.delete(i)
      else next.add(i)
      return next
    })
  return (
    <div className="mt-1 border-t border-neutral-100 pt-1 dark:border-neutral-800">
      <p className="flex items-center gap-1 px-3 pb-0.5 pt-1 text-[10px] font-semibold uppercase tracking-wide text-neutral-400">
        <ListTree size={11} aria-hidden="true" /> {t('viewer.bookmarksPanel.documentOutline')} {nodes.filter((n) => n.match).length}
      </p>
      <ul role="tree" aria-label={t('viewer.bookmarksPanel.matchingOutlineEntries')}>
        {visible.map((n) => (
          <li key={n.index} role="treeitem" aria-level={n.depth + 1} aria-expanded={n.hasChildren ? !collapsed.has(n.index) : undefined} aria-selected={false} className="flex items-center" style={{ paddingLeft: 8 + n.depth * 14 }}>
            {n.hasChildren ? (
              <button type="button" aria-label={collapsed.has(n.index) ? t('viewer.bookmarksPanel.expandTitle', { title: n.title }) : t('viewer.bookmarksPanel.collapseTitle', { title: n.title })} onClick={() => toggle(n.index)} className="grid size-5 shrink-0 place-items-center rounded text-neutral-400 hover:bg-neutral-200 hover:text-neutral-700 dark:hover:bg-neutral-700 dark:hover:text-neutral-200">
                {collapsed.has(n.index) ? <ChevronRight size={12} /> : <ChevronDown size={12} />}
              </button>
            ) : (
              <span className="size-5 shrink-0" aria-hidden="true" />
            )}
            <button type="button" disabled={n.page < 1} onClick={() => useViewer.getState().scrollToPage(n.page)} className={clsx('flex min-w-0 flex-1 items-center gap-2 rounded px-1 py-0.5 text-left hover:bg-neutral-100 focus-visible:bg-neutral-100 focus-visible:outline-none disabled:cursor-default dark:hover:bg-neutral-800 dark:focus-visible:bg-neutral-800', !n.match && 'text-neutral-500')}>
              <span className="min-w-0 flex-1 truncate">{n.match ? <Highlight text={n.title} q={q} /> : n.title}</span>
              {n.page > 0 && <span className="shrink-0 text-xs tabular-nums text-neutral-400">p.{pageLabelText(n.page, labels)}</span>}
            </button>
          </li>
        ))}
      </ul>
    </div>
  )
}
