/**
 * "My bookmarks": personal page bookmarks kept in this browser (not written into the PDF), keyed
 * by a fingerprint of the file so they come back when the same document is opened again.
 */
import clsx from 'clsx'
import { DndContext, KeyboardSensor, PointerSensor, closestCenter, useSensor, useSensors, type DragEndEvent } from '@dnd-kit/core'
import { SortableContext, sortableKeyboardCoordinates, useSortable, verticalListSortingStrategy } from '@dnd-kit/sortable'
import { CSS } from '@dnd-kit/utilities'
import { ArrowDown, ArrowUp, BookmarkPlus, Download, GripVertical, Pencil, Trash2, Upload } from 'lucide-react'
import { useRef, useState } from 'react'
import { exportBookmarks, mergeBookmarks, parseBookmarksImport } from '../bookmarks'
import { pageLabelText } from '../pageLabels'
import { useViewer } from '../store'
import type { Bookmark } from '../types'
import { restrictToVerticalAxis } from './dndModifiers'
import { btnCls, btnPrimaryCls, Dialog, inputCls } from './ui'

export default function BookmarksPanel() {
  const bookmarks = useViewer((s) => s.bookmarks)
  const currentPage = useViewer((s) => s.currentPage)
  const labels = useViewer((s) => s.pageLabels)
  const fingerprint = useViewer((s) => s.fingerprint)
  const [editing, setEditing] = useState<string | null>(null)
  const fileRef = useRef<HTMLInputElement>(null)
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
        <button type="button" onClick={() => s().setDialog('bookmark')} className="inline-flex flex-1 items-center justify-center gap-1.5 rounded-md bg-brand-600 px-2 py-1 text-xs font-medium text-white hover:bg-brand-700" title="Bookmark this page (Ctrl+D)">
          <BookmarkPlus size={14} /> Add page {pageLabelText(currentPage, labels)}
        </button>
        <button type="button" aria-label="Export bookmarks as JSON" title="Export (JSON)" disabled={!bookmarks.length || !fingerprint} onClick={doExport} className="grid size-7 place-items-center rounded-md text-neutral-500 hover:bg-neutral-100 hover:text-neutral-900 disabled:opacity-40 dark:hover:bg-neutral-800 dark:hover:text-white">
          <Download size={14} />
        </button>
        <button type="button" aria-label="Import bookmarks from JSON" title="Import (JSON)" onClick={() => fileRef.current?.click()} className="grid size-7 place-items-center rounded-md text-neutral-500 hover:bg-neutral-100 hover:text-neutral-900 dark:hover:bg-neutral-800 dark:hover:text-white">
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
      {!bookmarks.length ? (
        <div className="p-6 text-center text-xs text-neutral-500">
          <p>No bookmarks yet.</p>
          <p className="mt-1">Press Ctrl+D to bookmark the page you are reading. Bookmarks stay in this browser and come back whenever you open this document.</p>
        </div>
      ) : (
        <DndContext sensors={sensors} collisionDetection={closestCenter} modifiers={[restrictToVerticalAxis]} onDragEnd={onDragEnd}>
          <SortableContext items={bookmarks.map((b) => b.id)} strategy={verticalListSortingStrategy}>
            <ul className="min-h-0 flex-1 overflow-auto py-1 text-sm" aria-label="My bookmarks">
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
          <input autoFocus aria-label="Bookmark title" value={title} maxLength={200} onChange={(e) => setTitle(e.target.value)} className={clsx(inputCls, 'h-7 py-0 text-xs')} />
          <textarea aria-label="Note" value={note} maxLength={2000} onChange={(e) => setNote(e.target.value)} placeholder="Note (optional)" rows={2} className={clsx(inputCls, 'resize-y text-xs')} />
          <div className="flex justify-end gap-1">
            <button type="button" className="rounded px-2 py-0.5 text-xs hover:bg-neutral-100 dark:hover:bg-neutral-800" onClick={() => onEdit(false)}>
              Cancel
            </button>
            <button type="submit" className="rounded bg-brand-600 px-2 py-0.5 text-xs font-medium text-white hover:bg-brand-700">
              Save
            </button>
          </div>
        </form>
      </li>
    )
  }

  return (
    <li ref={setNodeRef} style={{ transform: CSS.Translate.toString(transform), transition }} className={clsx('group relative flex items-start gap-1 px-2 py-1 hover:bg-neutral-100 dark:hover:bg-neutral-800', current && 'bg-brand-50 dark:bg-brand-900/30', isDragging && 'z-10 bg-white shadow-lg dark:bg-neutral-800')}>
      <button type="button" aria-label={`Reorder ${b.title}`} className="mt-0.5 grid size-6 shrink-0 cursor-grab touch-none place-items-center rounded text-neutral-300 hover:text-neutral-600 active:cursor-grabbing dark:text-neutral-600 dark:hover:text-neutral-300" {...attributes} {...listeners}>
        <GripVertical size={13} />
      </button>
      <button type="button" className="min-w-0 flex-1 py-0.5 text-left" onClick={() => s().scrollToPage(b.page)} onDoubleClick={() => onEdit(true)} title={b.note || b.title}>
        <span className="block truncate">{b.title}</span>
        {b.note && <span className="block truncate text-xs text-neutral-500">{b.note}</span>}
      </button>
      <span className="mt-1 shrink-0 text-xs tabular-nums text-neutral-400">p.{pageLabelText(b.page, labels)}</span>
      <div className="flex shrink-0 items-center opacity-0 group-focus-within:opacity-100 group-hover:opacity-100">
        <button type="button" aria-label="Move up" disabled={index === 0} onClick={() => s().moveBookmark(index, index - 1)} className={iconBtn}>
          <ArrowUp size={12} />
        </button>
        <button type="button" aria-label="Move down" disabled={index === count - 1} onClick={() => s().moveBookmark(index, index + 1)} className={iconBtn}>
          <ArrowDown size={12} />
        </button>
        <button
          type="button"
          aria-label="Edit"
          onClick={() => {
            setTitle(b.title)
            setNote(b.note)
            onEdit(true)
          }}
          className={iconBtn}
        >
          <Pencil size={12} />
        </button>
        <button type="button" aria-label="Remove bookmark" onClick={() => s().removeBookmark(b.id)} className={clsx(iconBtn, 'hover:text-red-600')}>
          <Trash2 size={12} />
        </button>
      </div>
    </li>
  )
}

/** Ctrl+D: bookmark the current page with an editable title and optional note. */
export function BookmarkDialog({ onClose }: { onClose: () => void }) {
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
      title={existing ? 'Edit bookmark' : 'Add bookmark'}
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
              Remove
            </button>
          )}
          <button type="button" className={btnCls} onClick={onClose}>
            Cancel
          </button>
          <button type="submit" form="v-bookmark-form" className={btnPrimaryCls}>
            {existing ? 'Save' : 'Add bookmark'}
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
          Title
          <input autoFocus value={title} maxLength={200} onChange={(e) => setTitle(e.target.value)} onFocus={(e) => e.target.select()} className={inputCls} />
        </label>
        <label className="flex flex-col gap-1 text-xs font-medium text-neutral-600 dark:text-neutral-400">
          Note <span className="font-normal text-neutral-400">(optional)</span>
          <textarea value={note} maxLength={2000} rows={3} onChange={(e) => setNote(e.target.value)} className={clsx(inputCls, 'resize-y')} />
        </label>
        <p className="text-[11px] text-neutral-500">Page {pageLabelText(page, labels)}. Saved in this browser only, not in the PDF.</p>
      </form>
    </Dialog>
  )
}
