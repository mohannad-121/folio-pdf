/**
 * Document Library (Acrobat Home): persistent storage with folders, stars, versions and trash.
 * Routes: /library, /library/folder/:folderId, /library/recent, /library/starred, /library/trash,
 * /library/s/:sectionId (sections registered by other features through registerLibrarySection).
 */
import { useCallback, useEffect, useMemo, useRef, useState, type DragEvent, type KeyboardEvent as ReactKeyboardEvent, type MouseEvent as ReactMouseEvent } from 'react'
import { Link, useLocation, useNavigate, useParams } from 'react-router-dom'
import {
  ArrowUpDown,
  Check,
  Clock,
  CloudUpload,
  Copy,
  Download,
  EllipsisVertical,
  ExternalLink,
  FileClock,
  Folder,
  FolderInput,
  FolderPlus,
  HardDrive,
  LayoutGrid,
  LibraryBig,
  List,
  Pencil,
  RotateCcw,
  Search,
  Star,
  StarOff,
  Trash,
  X,
} from 'lucide-react'
import clsx from 'clsx'
import { Button, Card, EmptyState, ProgressBar, Segmented, Skeleton, toast } from '../../../components/ui'
import { useCheckout } from '../../../lib/paddle'
import type { FileOut } from '../../../lib/api'
import {
  bulkDocuments,
  copyDocument,
  createFolder,
  deleteDocumentPermanently,
  deleteFolderPermanently,
  downloadDocument,
  emptyTrash,
  errorMessage,
  folderPath,
  getUsage,
  listDocuments,
  listFolders,
  listRecent,
  openDocument,
  patchDocument,
  patchFolder,
  restoreDocument,
  restoreFolder,
  trashDocument,
  trashFolder,
  uploadToLibrary,
  useLibrarySections,
  viewerPath,
  type LibraryDoc,
  type LibraryFolder,
  type LibraryUsage,
  type SortKey,
} from '../../../lib/libraryClient'
import { useLibraryAccess } from './access'
import ContextMenu, { type MenuItem } from './ContextMenu'
import DocThumb from './DocThumb'
import { Breadcrumbs, ConfirmDialog, MoveDialog, NameDialog, VersionsDialog } from './dialogs'
import { formatBytes, formatDate } from './format'
import { useT } from '../../../lib/i18n'
import { useLibrarySync, useSyncAvailable } from '../../../lib/librarySync'
import SyncStatus from './SyncStatus'

type View = { kind: 'files'; folderId: string | null } | { kind: 'recent' } | { kind: 'starred' } | { kind: 'trash' } | { kind: 'section'; id: string }
type Layout = 'grid' | 'list'

const PAGE_SIZE = 60
const DRAG_TYPE = 'application/x-folio-library-docs'
const PREFS_KEY = 'folio.library.prefs'

function loadPrefs(): { layout: Layout; sort: SortKey; order: 'asc' | 'desc' } {
  try {
    const p = JSON.parse(localStorage.getItem(PREFS_KEY) ?? '{}') as Partial<{ layout: Layout; sort: SortKey; order: 'asc' | 'desc' }>
    return { layout: p.layout === 'list' ? 'list' : 'grid', sort: p.sort ?? 'updated', order: p.order ?? 'desc' }
  } catch {
    return { layout: 'grid', sort: 'updated', order: 'desc' }
  }
}

function useView(): View {
  const { pathname } = useLocation()
  const { folderId, sectionId } = useParams()
  if (pathname.startsWith('/library/trash')) return { kind: 'trash' }
  if (pathname.startsWith('/library/recent')) return { kind: 'recent' }
  if (pathname.startsWith('/library/starred')) return { kind: 'starred' }
  if (sectionId) return { kind: 'section', id: sectionId }
  return { kind: 'files', folderId: folderId ?? null }
}

const viewKey = (v: View) => (v.kind === 'files' ? `files:${v.folderId ?? ''}` : v.kind === 'section' ? `s:${v.id}` : v.kind)

type Dialogs =
  | { kind: 'none' }
  | { kind: 'new-folder' }
  | { kind: 'rename-doc'; doc: LibraryDoc }
  | { kind: 'rename-folder'; folder: LibraryFolder }
  | { kind: 'move'; docIds: string[]; folderIds: string[]; current: string | null }
  | { kind: 'confirm'; title: string; description: string; confirmLabel: string; action: () => Promise<void> }

export default function LibraryPage() {
  const tr = useT()
  const access = useLibraryAccess()
  const openAuth = useCheckout((s) => s.openAuth)

  if (access === 'loading') {
    return (
      <div className="mx-auto max-w-7xl px-4 py-10">
        <Skeleton className="mb-6 h-10 w-64 rounded-xl" />
        <Skeleton className="h-72 rounded-2xl" />
      </div>
    )
  }
  if (access === 'signin') {
    return (
      <div className="mx-auto max-w-xl px-4 py-16">
        <Card>
          <EmptyState
            icon={<LibraryBig />}
            title={tr('library.libraryPage.signInToUseYour')}
            description={tr('library.libraryPage.storeDocumentsInFolioOrganise')}
            action={<Button onClick={() => openAuth('signin')}>{tr('common.signIn')}</Button>}
          />
        </Card>
      </div>
    )
  }
  return <Library />
}

function Library() {
  const tr = useT()
  const view = useView()
  const navigate = useNavigate()
  const syncAvailable = useSyncAvailable()
  const syncChanges = useLibrarySync((s) => s.changes)
  const allSections = useLibrarySections()
  // The account sync replaces the old manual "AM PDF Editor server" connection in official desktop builds.
  const sections = useMemo(() => (syncAvailable ? allSections.filter((s) => s.id !== 'folio-server') : allSections), [allSections, syncAvailable])
  const [prefs, setPrefs] = useState(loadPrefs)
  const [query, setQuery] = useState('')
  const [q, setQ] = useState('')
  const [docs, setDocs] = useState<LibraryDoc[] | null>(null)
  const [total, setTotal] = useState(0)
  const [page, setPage] = useState(1)
  const [folders, setFolders] = useState<LibraryFolder[]>([])
  const [trail, setTrail] = useState<{ id: string | null; name: string }[]>([])
  const [error, setError] = useState<string | null>(null)
  const [loadingMore, setLoadingMore] = useState(false)
  const [selected, setSelected] = useState<Set<string>>(new Set())
  const [usage, setUsage] = useState<LibraryUsage | null>(null)
  const [dialog, setDialog] = useState<Dialogs>({ kind: 'none' })
  const [versionsOf, setVersionsOf] = useState<LibraryDoc | null>(null)
  const [menu, setMenu] = useState<{ x: number; y: number; items: MenuItem[]; label: string } | null>(null)
  const [dragUpload, setDragUpload] = useState(false)
  const [upload, setUpload] = useState<{ count: number; progress: number } | null>(null)
  const [dropTarget, setDropTarget] = useState<string | null>(null)
  const fileInput = useRef<HTMLInputElement>(null)
  const lastClicked = useRef<string | null>(null)
  const reqSeq = useRef(0)

  const key = viewKey(view)
  const folderId = view.kind === 'files' ? view.folderId : null
  const searching = q.length > 0

  useEffect(() => {
    try {
      localStorage.setItem(PREFS_KEY, JSON.stringify(prefs))
    } catch {
      /* storage unavailable */
    }
  }, [prefs])

  useEffect(() => {
    const t = window.setTimeout(() => setQ(query.trim()), 250)
    return () => window.clearTimeout(t)
  }, [query])

  const refreshUsage = useCallback(() => {
    getUsage().then(setUsage, () => undefined)
  }, [])

  const load = useCallback(
    async (nextPage = 1) => {
      const seq = ++reqSeq.current
      if (nextPage === 1) setError(null)
      try {
        let items: LibraryDoc[] = []
        let count = 0
        let fl: LibraryFolder[] = []
        const common = { q: q || undefined, sort: prefs.sort, order: prefs.order, page: nextPage, pageSize: PAGE_SIZE }
        if (view.kind === 'recent') {
          items = await listRecent(50)
          if (q) items = items.filter((d) => d.name.toLowerCase().includes(q.toLowerCase()))
          count = items.length
        } else if (view.kind === 'section') {
          return
        } else {
          const params =
            view.kind === 'trash'
              ? { ...common, trashed: true }
              : view.kind === 'starred'
                ? { ...common, starred: true }
                : { ...common, folderId: q ? undefined : (view.folderId ?? 'root') }
          const [res, f] = await Promise.all([
            listDocuments(params),
            nextPage === 1 && !q && (view.kind === 'files' || view.kind === 'trash')
              ? listFolders(view.kind === 'trash' ? { trashed: true } : { parentId: view.folderId ?? 'root' })
              : Promise.resolve<LibraryFolder[] | null>(null),
          ])
          items = res.items
          count = res.total
          if (f) fl = f
        }
        if (seq !== reqSeq.current) return
        setDocs((cur) => (nextPage === 1 || !cur ? items : [...cur, ...items.filter((d) => !cur.some((c) => c.id === d.id))]))
        setTotal(count)
        setPage(nextPage)
        if (nextPage === 1) setFolders(fl)
      } catch (e) {
        if (seq !== reqSeq.current) return
        if (nextPage === 1) {
          setDocs([])
          setFolders([])
        }
        setError(errorMessage(e))
      }
    },
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [key, q, prefs.sort, prefs.order],
  )

  useEffect(() => {
    setDocs(null)
    setSelected(new Set())
    void load(1)
  }, [load])

  useEffect(() => {
    refreshUsage()
  }, [refreshUsage])

  useEffect(() => {
    setQuery('')
    setQ('')
  }, [key])

  useEffect(() => {
    if (view.kind !== 'files' || !folderId) {
      setTrail([])
      return
    }
    let alive = true
    folderPath(folderId).then(
      (p) => alive && setTrail(p),
      () => alive && setTrail([]),
    )
    return () => {
      alive = false
    }
  }, [view.kind, folderId])

  const reload = useCallback(() => {
    void load(1)
    refreshUsage()
  }, [load, refreshUsage])

  // A sync brought documents or changes down from the account: show them.
  const seenSync = useRef(syncChanges)
  useEffect(() => {
    if (syncChanges === seenSync.current) return
    seenSync.current = syncChanges
    reload()
  }, [syncChanges, reload])

  // ---- actions ---------------------------------------------------------------------------------

  const updateDoc = (doc: LibraryDoc) => setDocs((cur) => cur?.map((d) => (d.id === doc.id ? doc : d)) ?? cur)
  const dropDocs = (ids: string[]) => {
    setDocs((cur) => cur?.filter((d) => !ids.includes(d.id)) ?? cur)
    setTotal((t) => Math.max(0, t - ids.length))
    setSelected((s) => {
      const n = new Set(s)
      ids.forEach((i) => n.delete(i))
      return n
    })
  }
  const fail = (title: string) => (e: unknown) => toast.error(title, errorMessage(e))

  const openFile = useCallback((f: FileOut, docId?: string) => navigate(docId ? viewerPath(f, docId) : `/view/${f.file_id}`), [navigate])

  const openDoc = async (doc: LibraryDoc, version?: number) => {
    try {
      const f = await openDocument(doc.id, { version })
      openFile(f, doc.id)
    } catch (e) {
      fail(tr('library.libraryPage.couldNotOpenTheDocument'))(e)
    }
  }

  const openFolder = (id: string | null) => navigate(id ? `/library/folder/${id}` : '/library')

  const toggleStar = (doc: LibraryDoc) =>
    patchDocument(doc.id, { starred: !doc.starred }).then((d) => {
      if (view.kind === 'starred' && !d.starred) dropDocs([d.id])
      else updateDoc(d)
    }, fail(tr('library.libraryPage.couldNotUpdateTheStar')))

  const copy = (doc: LibraryDoc) =>
    copyDocument(doc.id).then((d) => {
      toast.success(tr('common.copyCreated'), d.name)
      reload()
    }, fail(tr('common.couldNotCopy')))

  const trashDocs = async (ids: string[]) => {
    try {
      if (ids.length === 1) await trashDocument(ids[0])
      else await bulkDocuments(ids, 'trash')
      dropDocs(ids)
      toast.success(ids.length === 1 ? tr('library.libraryPage.movedToTrash') : tr('library.libraryPage.lengthDocumentsMovedToTrash', { length: ids.length }), tr('library.libraryPage.itemsInTheTrashAre'))
    } catch (e) {
      fail(tr('library.libraryPage.couldNotMoveToTrash'))(e)
    }
  }

  const restoreDocs = async (ids: string[]) => {
    try {
      if (ids.length === 1) await restoreDocument(ids[0])
      else await bulkDocuments(ids, 'restore')
      dropDocs(ids)
      toast.success(ids.length === 1 ? tr('library.libraryPage.restored') : tr('library.libraryPage.lengthDocumentsRestored', { length: ids.length }))
    } catch (e) {
      fail(tr('library.libraryPage.couldNotRestore'))(e)
    }
  }

  const deleteForever = (ids: string[]) =>
    setDialog({
      kind: 'confirm',
      title: ids.length === 1 ? tr('library.libraryPage.deleteForever') : tr('library.libraryPage.deleteLengthDocumentsForever', { length: ids.length }),
      description: tr('library.libraryPage.thisRemovesEveryVersionAnd'),
      confirmLabel: tr('common.deleteForever'),
      action: async () => {
        if (ids.length === 1) await deleteDocumentPermanently(ids[0])
        else await bulkDocuments(ids, 'delete')
        dropDocs(ids)
        refreshUsage()
      },
    })

  const starMany = (ids: string[], star: boolean) =>
    bulkDocuments(ids, star ? 'star' : 'unstar').then(() => {
      setDocs((cur) => cur?.map((d) => (ids.includes(d.id) ? { ...d, starred: star } : d)) ?? cur)
      if (view.kind === 'starred' && !star) dropDocs(ids)
    }, fail(tr('library.libraryPage.couldNotUpdateStars')))

  const moveTo = async (docIds: string[], folderIds: string[], target: string | null) => {
    if (docIds.length) await bulkDocuments(docIds, 'move', target)
    for (const id of folderIds) await patchFolder(id, { parent_id: target })
    const n = docIds.length + folderIds.length
    toast.success(n === 1 ? tr('library.libraryPage.moved') : tr('library.libraryPage.nItemsMoved', { n }))
    setSelected(new Set())
    reload()
  }

  const startUpload = async (files: File[]) => {
    if (!files.length) return
    setUpload({ count: files.length, progress: 0 })
    try {
      const docsAdded = await uploadToLibrary(files, view.kind === 'files' ? folderId : null, (p) => setUpload({ count: files.length, progress: p }))
      toast.success(docsAdded.length === 1 ? tr('library.libraryPage.addedToYourLibrary') : tr('library.libraryPage.lengthDocumentsAdded', { length: docsAdded.length }), docsAdded.length === 1 ? docsAdded[0].name : undefined)
      if (view.kind !== 'files' && view.kind !== 'recent') navigate('/library')
      else reload()
    } catch (e) {
      fail(tr('common.uploadFailed'))(e)
      refreshUsage()
    } finally {
      setUpload(null)
    }
  }

  // ---- selection ----------------------------------------------------------------------------

  const toggleSelect = (id: string, range = false) => {
    setSelected((cur) => {
      const n = new Set(cur)
      if (range && lastClicked.current && docs) {
        const a = docs.findIndex((d) => d.id === lastClicked.current)
        const b = docs.findIndex((d) => d.id === id)
        if (a >= 0 && b >= 0) {
          for (const d of docs.slice(Math.min(a, b), Math.max(a, b) + 1)) n.add(d.id)
          return n
        }
      }
      if (n.has(id)) n.delete(id)
      else n.add(id)
      return n
    })
    lastClicked.current = id
  }

  const selectedIds = useMemo(() => [...selected], [selected])
  const allSelected = !!docs?.length && docs.every((d) => selected.has(d.id))

  // ---- menus --------------------------------------------------------------------------------

  const docMenu = (doc: LibraryDoc): MenuItem[] =>
    view.kind === 'trash'
      ? [
          { id: 'restore', label: tr('common.restore'), icon: <RotateCcw />, onSelect: () => void restoreDocs([doc.id]) },
          { id: 'delete', label: tr('common.deleteForever'), icon: <Trash />, danger: true, separator: true, onSelect: () => deleteForever([doc.id]) },
        ]
      : [
          { id: 'open', label: tr('common.openInViewer'), icon: <ExternalLink />, onSelect: () => void openDoc(doc) },
          { id: 'rename', label: tr('library.libraryPage.rename'), icon: <Pencil />, separator: true, onSelect: () => setDialog({ kind: 'rename-doc', doc }) },
          { id: 'move', label: tr('library.libraryPage.moveTo'), icon: <FolderInput />, onSelect: () => setDialog({ kind: 'move', docIds: [doc.id], folderIds: [], current: doc.folder_id }) },
          { id: 'copy', label: tr('library.libraryPage.makeACopy'), icon: <Copy />, onSelect: () => void copy(doc) },
          { id: 'star', label: doc.starred ? tr('library.libraryPage.removeStar') : tr('library.libraryPage.star'), icon: doc.starred ? <StarOff /> : <Star />, onSelect: () => void toggleStar(doc) },
          { id: 'versions', label: tr('library.libraryPage.versionHistory'), icon: <FileClock />, separator: true, onSelect: () => setVersionsOf(doc) },
          { id: 'download', label: tr('common.download'), icon: <Download />, onSelect: () => void downloadDocument(doc).catch(fail(tr('common.downloadFailed'))) },
          { id: 'trash', label: tr('library.libraryPage.moveToTrash'), icon: <Trash />, danger: true, separator: true, onSelect: () => void trashDocs([doc.id]) },
        ]

  const folderMenu = (f: LibraryFolder): MenuItem[] =>
    view.kind === 'trash'
      ? [
          {
            id: 'restore',
            label: tr('library.libraryPage.restoreFolder'),
            icon: <RotateCcw />,
            onSelect: () =>
              void restoreFolder(f.id).then(() => {
                toast.success(tr('library.libraryPage.folderRestored'), f.name)
                reload()
              }, fail(tr('library.libraryPage.couldNotRestore'))),
          },
          {
            id: 'delete',
            label: tr('common.deleteForever'),
            icon: <Trash />,
            danger: true,
            separator: true,
            onSelect: () =>
              setDialog({
                kind: 'confirm',
                title: tr('library.libraryPage.deleteNameForever', { name: f.name }),
                description: tr('library.libraryPage.theFolderAndEveryDocument'),
                confirmLabel: tr('common.deleteForever'),
                action: async () => {
                  await deleteFolderPermanently(f.id)
                  reload()
                },
              }),
          },
        ]
      : [
          { id: 'open', label: tr('library.libraryPage.openFolder'), icon: <Folder />, onSelect: () => openFolder(f.id) },
          { id: 'rename', label: tr('library.libraryPage.rename'), icon: <Pencil />, separator: true, onSelect: () => setDialog({ kind: 'rename-folder', folder: f }) },
          { id: 'move', label: tr('library.libraryPage.moveTo'), icon: <FolderInput />, onSelect: () => setDialog({ kind: 'move', docIds: [], folderIds: [f.id], current: f.parent_id }) },
          {
            id: 'trash',
            label: tr('library.libraryPage.moveToTrash'),
            icon: <Trash />,
            danger: true,
            separator: true,
            onSelect: () =>
              void trashFolder(f.id).then((r) => {
                toast.success(tr('library.libraryPage.folderMovedToTrash'), r.documents ? tr('library.libraryPage.documentsDocumentValueInsideWent', { documents: r.documents, value: r.documents === 1 ? '' : 's' }) : undefined)
                reload()
              }, fail(tr('library.libraryPage.couldNotMoveToTrash'))),
          },
        ]

  const showMenu = (e: ReactMouseEvent | { clientX: number; clientY: number }, items: MenuItem[], label: string) => {
    if ('preventDefault' in e) e.preventDefault()
    setMenu({ x: e.clientX, y: e.clientY, items, label })
  }
  const menuFromButton = (el: HTMLElement, items: MenuItem[], label: string) => {
    const r = el.getBoundingClientRect()
    setMenu({ x: r.right - 200, y: r.bottom + 4, items, label })
  }

  const onItemKey = (e: ReactKeyboardEvent, items: () => MenuItem[], label: string) => {
    if (e.key === 'ContextMenu' || (e.shiftKey && e.key === 'F10')) {
      e.preventDefault()
      menuFromButton(e.currentTarget as HTMLElement, items(), label)
    }
  }

  // Page-level shortcuts: Delete, Ctrl/Cmd+A, Escape.
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      const t = e.target as HTMLElement | null
      if (t && (t.tagName === 'INPUT' || t.tagName === 'TEXTAREA' || t.isContentEditable)) return
      if (document.querySelector('[role="dialog"],[role="menu"]')) return
      if (e.key === 'Escape' && selected.size) setSelected(new Set())
      else if ((e.key === 'a' || e.key === 'A') && (e.ctrlKey || e.metaKey) && docs?.length) {
        e.preventDefault()
        setSelected(new Set(docs.map((d) => d.id)))
      } else if (e.key === 'Delete' && selected.size) {
        e.preventDefault()
        if (view.kind === 'trash') deleteForever([...selected])
        else void trashDocs([...selected])
      }
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  })

  // ---- drag and drop ------------------------------------------------------------------------

  const onDragOver = (e: DragEvent) => {
    if (view.kind === 'trash' || view.kind === 'section') return
    if (e.dataTransfer.types.includes('Files')) {
      e.preventDefault()
      e.dataTransfer.dropEffect = 'copy'
      setDragUpload(true)
    }
  }
  const onDrop = (e: DragEvent) => {
    if (!e.dataTransfer.types.includes('Files')) return
    e.preventDefault()
    setDragUpload(false)
    void startUpload(Array.from(e.dataTransfer.files))
  }
  const onDocDragStart = (e: DragEvent, doc: LibraryDoc) => {
    const ids = selected.has(doc.id) ? selectedIds : [doc.id]
    e.dataTransfer.setData(DRAG_TYPE, JSON.stringify(ids))
    e.dataTransfer.effectAllowed = 'move'
  }
  const folderDrop = (target: string | null) => ({
    onDragOver: (e: DragEvent) => {
      if (!e.dataTransfer.types.includes(DRAG_TYPE)) return
      e.preventDefault()
      e.stopPropagation()
      e.dataTransfer.dropEffect = 'move'
      setDropTarget(target ?? 'root')
    },
    onDragLeave: () => setDropTarget((cur) => (cur === (target ?? 'root') ? null : cur)),
    onDrop: (e: DragEvent) => {
      const raw = e.dataTransfer.getData(DRAG_TYPE)
      setDropTarget(null)
      if (!raw) return
      e.preventDefault()
      e.stopPropagation()
      try {
        const ids = JSON.parse(raw) as string[]
        void moveTo(ids, [], target).catch(fail(tr('library.libraryPage.couldNotMove')))
      } catch {
        /* not ours */
      }
    },
  })

  // ---- render -------------------------------------------------------------------------------

  const section = view.kind === 'section' ? sections.find((s) => s.id === view.id) : undefined
  const title =
    view.kind === 'trash'
      ? tr('library.libraryPage.trash')
      : view.kind === 'recent'
        ? tr('library.libraryPage.recent')
        : view.kind === 'starred'
          ? tr('library.libraryPage.starred')
          : view.kind === 'section'
            ? (section?.label ?? tr('common.library'))
            : searching
              ? tr('library.libraryPage.resultsForQ', { q })
              : (trail[trail.length - 1]?.name ?? tr('common.allFiles'))

  const navItems: { to: string; label: string; icon: React.ReactNode; active: boolean; drop?: boolean }[] = [
    { to: '/library', label: tr('common.allFiles'), icon: <LibraryBig />, active: view.kind === 'files', drop: true },
    { to: '/library/recent', label: tr('library.libraryPage.recent'), icon: <Clock />, active: view.kind === 'recent' },
    { to: '/library/starred', label: tr('library.libraryPage.starred'), icon: <Star />, active: view.kind === 'starred' },
    ...sections.map((s) => ({ to: `/library/s/${s.id}`, label: s.label, icon: <s.icon size={16} />, active: view.kind === 'section' && view.id === s.id })),
    { to: '/library/trash', label: tr('library.libraryPage.trash'), icon: <Trash />, active: view.kind === 'trash' },
  ]

  const showFolders = (view.kind === 'files' || view.kind === 'trash') && !searching && folders.length > 0
  const empty = docs !== null && docs.length === 0 && !showFolders

  return (
    <div className="mx-auto max-w-7xl px-4 py-6 sm:py-8" onDragOver={onDragOver} onDragLeave={(e) => e.currentTarget === e.target && setDragUpload(false)} onDrop={onDrop}>
      <div className="grid gap-6 lg:grid-cols-[15rem_minmax(0,1fr)]">
        {/* Sidebar */}
        <aside aria-label={tr('common.library')} className="space-y-4 lg:sticky lg:top-20 lg:self-start">
          <div className="flex gap-2 lg:flex-col">
            <Button leftIcon={<CloudUpload />} onClick={() => fileInput.current?.click()} loading={!!upload} className="flex-1 lg:flex-none" disabled={view.kind === 'trash'}>
              {tr('common.upload')}
            </Button>
            <Button variant="secondary" leftIcon={<FolderPlus />} onClick={() => setDialog({ kind: 'new-folder' })} className="flex-1 lg:flex-none" disabled={view.kind !== 'files'}>
              {tr('library.libraryPage.newFolder')}
            </Button>
          </div>
          <nav aria-label={tr('library.libraryPage.librarySections')}>
            <ul className="-mx-1 flex gap-1 overflow-x-auto pb-1 lg:mx-0 lg:flex-col lg:overflow-visible lg:pb-0">
              {navItems.map((n) => (
                <li key={n.to} className="shrink-0">
                  <Link
                    to={n.to}
                    aria-current={n.active ? 'page' : undefined}
                    {...(n.drop ? folderDrop(null) : {})}
                    className={clsx(
                      'flex items-center gap-2.5 rounded-lg px-3 py-2 text-sm font-medium transition-colors [&_svg]:size-4',
                      n.active ? 'bg-brand-50 text-brand-700 dark:bg-brand-500/15 dark:text-brand-200' : 'text-muted hover:bg-surface-2 hover:text-fg',
                      n.drop && dropTarget === 'root' && 'ring-2 ring-brand-500',
                    )}
                  >
                    {n.icon}
                    {n.label}
                  </Link>
                </li>
              ))}
            </ul>
          </nav>
          {syncAvailable && <SyncStatus />}
          {usage && (
            <div className="hidden rounded-xl border border-border bg-surface p-3 lg:block">
              <div className="mb-2 flex items-center gap-2 text-xs font-medium text-muted">
                <HardDrive size={14} aria-hidden="true" /> {tr('library.libraryPage.storage')}
              </div>
              <ProgressBar
                value={usage.quota_bytes ? usage.bytes_used / usage.quota_bytes : 0}
                label={tr('library.libraryPage.libraryStorageUsed')}
                barClassName={usage.bytes_used / Math.max(1, usage.quota_bytes) > 0.9 ? 'bg-red-500' : undefined}
              />
              <div className="mt-2 text-xs text-muted tabular">
                {tr('library.libraryPage.bytesOfBytes2Used', { bytes: formatBytes(usage.bytes_used), bytes2: formatBytes(usage.quota_bytes) })}
              </div>
              <div className="text-xs text-muted">
                {tr('library.libraryPage.documentsDocumentValue', { documents: usage.documents, value: usage.documents === 1 ? '' : 's' })}
                {usage.trashed_documents ? tr('library.libraryPage.trashedDocumentsInTrash', { trashed_documents: usage.trashed_documents }) : ''}
              </div>
            </div>
          )}
        </aside>

        {/* Main */}
        <section className="relative min-w-0" aria-label={title}>
          <header className="mb-4 flex flex-wrap items-center gap-3">
            <div className="min-w-0 flex-1">
              <div className="text-eyebrow mb-0.5 text-brand-600 dark:text-brand-300">{tr('common.library')}</div>
              {view.kind === 'files' && folderId && !searching ? (
                <Breadcrumbs trail={[{ id: null, name: 'All files' }, ...trail]} onNavigate={openFolder} />
              ) : (
                <h1 className="text-title truncate text-xl sm:text-2xl">{title}</h1>
              )}
            </div>
            {view.kind !== 'section' && (
              <div className="flex w-full flex-wrap items-center gap-2 sm:w-auto">
                <label className="relative min-w-0 flex-1 sm:w-64 sm:flex-none">
                  <span className="sr-only">{tr('library.libraryPage.searchTheLibrary')}</span>
                  <Search size={16} className="pointer-events-none absolute start-3 top-1/2 -translate-y-1/2 text-muted" aria-hidden="true" />
                  <input
                    type="search"
                    value={query}
                    onChange={(e) => setQuery(e.target.value)}
                    placeholder={view.kind === 'trash' ? tr('library.libraryPage.searchTheTrash') : tr('library.libraryPage.searchNamesAndTags')}
                    className="h-9 w-full rounded-lg border border-border-strong bg-surface ps-9 pe-3 text-sm outline-none focus:border-brand-500 focus:ring-2 focus:ring-brand-500/30"
                  />
                </label>
                {view.kind !== 'recent' && (
                  <div className="flex items-center gap-1">
                    <label className="sr-only" htmlFor="library-sort">
                      {tr('library.libraryPage.sortBy')}
                    </label>
                    <select
                      id="library-sort"
                      value={prefs.sort}
                      onChange={(e) => {
                        const sort = e.target.value as SortKey
                        setPrefs((p) => ({ ...p, sort, order: sort === 'name' ? 'asc' : 'desc' }))
                      }}
                      className="h-9 rounded-lg border border-border-strong bg-surface px-2 text-sm outline-none focus:border-brand-500"
                    >
                      <option value="updated">{tr('library.libraryPage.lastModified')}</option>
                      <option value="opened">{tr('library.libraryPage.lastOpened')}</option>
                      <option value="name">{tr('common.name')}</option>
                      <option value="size">{tr('common.size')}</option>
                      <option value="created">{tr('library.libraryPage.dateAdded')}</option>
                    </select>
                    <Button
                      variant="ghost"
                      size="sm"
                      aria-label={prefs.order === 'asc' ? tr('library.libraryPage.ascendingOrderSwitchToDescending') : tr('library.libraryPage.descendingOrderSwitchToAscending')}
                      title={prefs.order === 'asc' ? tr('library.libraryPage.ascending') : tr('library.libraryPage.descending')}
                      onClick={() => setPrefs((p) => ({ ...p, order: p.order === 'asc' ? 'desc' : 'asc' }))}
                      className="px-2"
                    >
                      <ArrowUpDown className={clsx(prefs.order === 'asc' && 'rotate-180')} />
                    </Button>
                  </div>
                )}
                <Segmented<Layout>
                  size="sm"
                  value={prefs.layout}
                  onChange={(layout) => setPrefs((p) => ({ ...p, layout }))}
                  aria-label={tr('common.layout')}
                  options={[
                    { value: 'grid', label: <span className="sr-only">{tr('common.grid')}</span>, icon: <LayoutGrid size={14} /> },
                    { value: 'list', label: <span className="sr-only">{tr('library.libraryPage.list')}</span>, icon: <List size={14} /> },
                  ]}
                />
                {view.kind === 'trash' && (docs?.length || folders.length) ? (
                  <Button
                    variant="danger"
                    size="sm"
                    leftIcon={<Trash />}
                    onClick={() =>
                      setDialog({
                        kind: 'confirm',
                        title: tr('library.libraryPage.emptyTheTrash'),
                        description: tr('library.libraryPage.everythingInTheTrashIs'),
                        confirmLabel: tr('library.libraryPage.emptyTrash'),
                        action: async () => {
                          const r = await emptyTrash()
                          toast.success(tr('library.libraryPage.trashEmptied'), tr('library.libraryPage.deletedDocumentValueDeleted', { deleted: r.deleted, value: r.deleted === 1 ? '' : 's' }))
                          reload()
                        },
                      })
                    }
                  >
                    {tr('library.libraryPage.emptyTrash')}
                  </Button>
                ) : null}
              </div>
            )}
          </header>

          {upload && (
            <div className="mb-4 rounded-xl border border-border bg-surface p-3">
              <div className="mb-2 text-sm">
                {tr('library.libraryPage.uploadingCountFileValue', { count: upload.count, value: upload.count === 1 ? '' : 's' })}
              </div>
              <ProgressBar value={upload.progress >= 1 ? null : upload.progress} showValue label={tr('library.libraryPage.uploadProgress')} />
            </div>
          )}

          {selected.size > 0 && (
            <div role="toolbar" aria-label={tr('library.libraryPage.selectionActions')} className="sticky top-16 z-20 mb-4 flex flex-wrap items-center gap-2 rounded-xl border border-brand-500/40 bg-surface/95 p-2 shadow-card backdrop-blur">
              <Button variant="ghost" size="sm" leftIcon={<X />} onClick={() => setSelected(new Set())} aria-label={tr('common.clearSelection')}>
                {tr('library.libraryPage.sizeSelected', { size: selected.size })}
              </Button>
              <span className="mx-1 h-5 w-px bg-border" aria-hidden="true" />
              {view.kind === 'trash' ? (
                <>
                  <Button size="sm" variant="secondary" leftIcon={<RotateCcw />} onClick={() => void restoreDocs(selectedIds)}>
                    {tr('common.restore')}
                  </Button>
                  <Button size="sm" variant="danger" leftIcon={<Trash />} onClick={() => deleteForever(selectedIds)}>
                    {tr('common.deleteForever')}
                  </Button>
                </>
              ) : (
                <>
                  <Button size="sm" variant="secondary" leftIcon={<FolderInput />} onClick={() => setDialog({ kind: 'move', docIds: selectedIds, folderIds: [], current: folderId })}>
                    {tr('library.libraryPage.move')}
                  </Button>
                  <Button size="sm" variant="secondary" leftIcon={<Star />} onClick={() => void starMany(selectedIds, true)}>
                    {tr('library.libraryPage.star')}
                  </Button>
                  <Button size="sm" variant="secondary" leftIcon={<StarOff />} onClick={() => void starMany(selectedIds, false)}>
                    {tr('library.libraryPage.unstar')}
                  </Button>
                  <Button size="sm" variant="danger" leftIcon={<Trash />} onClick={() => void trashDocs(selectedIds)}>
                    {tr('library.libraryPage.moveToTrash')}
                  </Button>
                </>
              )}
              {docs && !allSelected && (
                <Button size="sm" variant="ghost" className="ms-auto" onClick={() => setSelected(new Set(docs.map((d) => d.id)))}>
                  {tr('library.libraryPage.selectAllLength', { length: docs.length })}
                </Button>
              )}
            </div>
          )}

          {view.kind === 'section' ? (
            section ? (
              <section.Component openFile={openFile} />
            ) : (
              <Card>
                <EmptyState icon={<LibraryBig />} title={tr('library.libraryPage.thisSectionIsNotAvailable')} description={tr('library.libraryPage.theFeatureThatProvidesIt')} />
              </Card>
            )
          ) : docs === null ? (
            <div className={prefs.layout === 'grid' ? 'grid grid-cols-2 gap-3 sm:grid-cols-3 xl:grid-cols-4' : 'space-y-2'}>
              {Array.from({ length: 8 }, (_, i) => (
                <Skeleton key={i} className={prefs.layout === 'grid' ? 'aspect-[4/5] rounded-2xl' : 'h-14 rounded-xl'} />
              ))}
            </div>
          ) : error && empty ? (
            <Card>
              <EmptyState
                icon={<LibraryBig />}
                title={tr('library.libraryPage.couldNotLoadYourLibrary')}
                description={error}
                action={
                  <Button variant="secondary" onClick={reload}>
                    {tr('common.tryAgain')}
                  </Button>
                }
              />
            </Card>
          ) : empty ? (
            <Card>
              <EmptyStateFor view={view} searching={searching} onUpload={() => fileInput.current?.click()} />
            </Card>
          ) : (
            <>
              {showFolders && (
                <div className="mb-6">
                  <h2 className="mb-2 text-xs font-semibold uppercase tracking-wide text-muted">{tr('common.folders')}</h2>
                  <ul className={prefs.layout === 'grid' ? 'grid grid-cols-2 gap-3 sm:grid-cols-3 xl:grid-cols-4' : 'divide-y divide-border rounded-xl border border-border bg-surface'}>
                    {folders.map((f) => {
                      const items = () => folderMenu(f)
                      return (
                        <li
                          key={f.id}
                          {...(view.kind === 'files' ? folderDrop(f.id) : {})}
                          onContextMenu={(e) => showMenu(e, items(), `${f.name} actions`)}
                          className={clsx(
                            'group relative flex items-center gap-3 transition-colors',
                            prefs.layout === 'grid' ? 'rounded-xl border border-border bg-surface p-3 hover:border-border-strong' : 'px-3 py-2 hover:bg-surface-2',
                            dropTarget === f.id && 'ring-2 ring-brand-500',
                          )}
                        >
                          <Folder className="size-5 shrink-0 text-brand-600 dark:text-brand-300" aria-hidden="true" />
                          <button
                            type="button"
                            onClick={() => view.kind === 'files' && openFolder(f.id)}
                            onKeyDown={(e) => onItemKey(e, items, `${f.name} actions`)}
                            className="min-w-0 flex-1 text-left after:absolute after:inset-0 focus-visible:outline-none [&:focus-visible]:after:rounded-xl [&:focus-visible]:after:ring-2 [&:focus-visible]:after:ring-brand-500"
                          >
                            <div className="truncate text-sm font-medium">{f.name}</div>
                            <div className="text-xs text-muted">
                              {view.kind === 'trash'
                                ? tr('library.libraryPage.trashedDate', { date: formatDate(f.trashed_at) })
                                : tr('library.libraryPage.documentCountFileValueValue2', { document_count: f.document_count, value: f.document_count === 1 ? '' : 's', value2: f.folder_count ? tr('library.libraryPage.folderCountFolderValue', { folder_count: f.folder_count, value: f.folder_count === 1 ? '' : 's' }) : '' })}
                            </div>
                          </button>
                          <button
                            type="button"
                            aria-label={tr('library.libraryPage.moreActionsForName', { name: f.name })}
                            aria-haspopup="menu"
                            onClick={(e) => menuFromButton(e.currentTarget, items(), `${f.name} actions`)}
                            className="relative z-10 rounded-md p-1 text-muted hover:bg-surface-3 hover:text-fg"
                          >
                            <EllipsisVertical size={16} />
                          </button>
                        </li>
                      )
                    })}
                  </ul>
                </div>
              )}

              {docs.length > 0 && (
                <>
                  {showFolders && <h2 className="mb-2 text-xs font-semibold uppercase tracking-wide text-muted">{tr('library.libraryPage.files')}</h2>}
                  {prefs.layout === 'grid' ? (
                    <ul className="grid grid-cols-2 gap-3 sm:grid-cols-3 xl:grid-cols-4">
                      {docs.map((d) => (
                        <DocItem
                          key={d.id}
                          doc={d}
                          layout="grid"
                          trash={view.kind === 'trash'}
                          selected={selected.has(d.id)}
                          selecting={selected.size > 0}
                          onToggle={(range) => toggleSelect(d.id, range)}
                          onOpen={() => (view.kind === 'trash' ? undefined : void openDoc(d))}
                          onStar={() => void toggleStar(d)}
                          onMenu={(el) => menuFromButton(el, docMenu(d), `${d.name} actions`)}
                          onContextMenu={(e) => showMenu(e, docMenu(d), `${d.name} actions`)}
                          onKeyMenu={(e) => onItemKey(e, () => docMenu(d), `${d.name} actions`)}
                          onDragStart={(e) => onDocDragStart(e, d)}
                        />
                      ))}
                    </ul>
                  ) : (
                    <div className="overflow-hidden rounded-xl border border-border bg-surface">
                      <div className="hidden grid-cols-[2rem_minmax(0,1fr)_7rem_8rem_2.5rem] items-center gap-3 border-b border-border px-3 py-2 text-xs font-medium text-muted sm:grid">
                        <input
                          type="checkbox"
                          className="size-4 accent-brand-600"
                          checked={allSelected}
                          onChange={() => setSelected(allSelected ? new Set() : new Set(docs.map((d) => d.id)))}
                          aria-label={tr('common.selectAll')}
                        />
                        <span>{tr('common.name')}</span>
                        <span>{tr('common.size')}</span>
                        <span>{view.kind === 'trash' ? tr('library.libraryPage.trashed') : view.kind === 'recent' ? tr('common.opened') : tr('common.modified')}</span>
                        <span />
                      </div>
                      <ul className="divide-y divide-border">
                        {docs.map((d) => (
                          <DocItem
                            key={d.id}
                            doc={d}
                            layout="list"
                            dateField={view.kind === 'trash' ? 'trashed_at' : view.kind === 'recent' ? 'last_opened' : 'updated'}
                            trash={view.kind === 'trash'}
                            selected={selected.has(d.id)}
                            selecting={selected.size > 0}
                            onToggle={(range) => toggleSelect(d.id, range)}
                            onOpen={() => (view.kind === 'trash' ? undefined : void openDoc(d))}
                            onStar={() => void toggleStar(d)}
                            onMenu={(el) => menuFromButton(el, docMenu(d), `${d.name} actions`)}
                            onContextMenu={(e) => showMenu(e, docMenu(d), `${d.name} actions`)}
                            onKeyMenu={(e) => onItemKey(e, () => docMenu(d), `${d.name} actions`)}
                            onDragStart={(e) => onDocDragStart(e, d)}
                          />
                        ))}
                      </ul>
                    </div>
                  )}
                  {docs.length < total && (
                    <div className="mt-6 flex justify-center">
                      <Button
                        variant="secondary"
                        loading={loadingMore}
                        onClick={async () => {
                          setLoadingMore(true)
                          await load(page + 1)
                          setLoadingMore(false)
                        }}
                      >
                        {tr('library.libraryPage.loadMoreCountRemaining', { count: total - docs.length })}
                      </Button>
                    </div>
                  )}
                </>
              )}
              {error && <p role="alert" className="mt-4 text-sm text-red-600 dark:text-red-400">{error}</p>}
            </>
          )}

          {dragUpload && (
            <div className="pointer-events-none absolute inset-0 z-30 grid place-items-center rounded-2xl border-2 border-dashed border-brand-500 bg-brand-50/80 dark:bg-brand-500/10" aria-hidden="true">
              <div className="flex flex-col items-center gap-2 text-brand-700 dark:text-brand-200">
                <CloudUpload className="size-10" />
                <div className="text-sm font-semibold">{tr('library.libraryPage.dropFilesToAddThem')} {folderId ? tr('library.libraryPage.toName', { name: trail[trail.length - 1]?.name ?? tr('library.libraryPage.thisFolder') }) : tr('library.libraryPage.toYourLibrary')}</div>
              </div>
            </div>
          )}
        </section>
      </div>

      <input
        ref={fileInput}
        type="file"
        multiple
        hidden
        onChange={(e) => {
          const files = Array.from(e.target.files ?? [])
          e.target.value = ''
          void startUpload(files)
        }}
      />

      {menu && <ContextMenu x={menu.x} y={menu.y} items={menu.items} label={menu.label} onClose={() => setMenu(null)} />}

      <NameDialog
        open={dialog.kind === 'new-folder'}
        title={tr('library.libraryPage.newFolder')}
        label={tr('library.libraryPage.folderName')}
        initial="Untitled folder"
        confirmLabel={tr('common.create')}
        onClose={() => setDialog({ kind: 'none' })}
        onSubmit={async (name) => {
          await createFolder(name, folderId)
          reload()
        }}
      />
      <NameDialog
        open={dialog.kind === 'rename-doc' || dialog.kind === 'rename-folder'}
        title={dialog.kind === 'rename-folder' ? tr('library.libraryPage.renameFolder') : tr('library.libraryPage.renameDocument')}
        label={tr('common.name')}
        initial={dialog.kind === 'rename-doc' ? dialog.doc.name : dialog.kind === 'rename-folder' ? dialog.folder.name : ''}
        confirmLabel={tr('library.libraryPage.rename')}
        onClose={() => setDialog({ kind: 'none' })}
        onSubmit={async (name) => {
          if (dialog.kind === 'rename-doc') updateDoc(await patchDocument(dialog.doc.id, { name }))
          else if (dialog.kind === 'rename-folder') {
            const f = await patchFolder(dialog.folder.id, { name })
            setFolders((cur) => cur.map((x) => (x.id === f.id ? f : x)))
          }
        }}
      />
      <MoveDialog
        open={dialog.kind === 'move'}
        title={dialog.kind === 'move' && dialog.docIds.length + dialog.folderIds.length > 1 ? tr('library.libraryPage.moveCountItems', { count: dialog.docIds.length + dialog.folderIds.length }) : tr('library.libraryPage.moveToFolder')}
        currentFolderId={dialog.kind === 'move' ? dialog.current : null}
        excludeFolderIds={dialog.kind === 'move' ? dialog.folderIds : undefined}
        onClose={() => setDialog({ kind: 'none' })}
        onSubmit={(target) => (dialog.kind === 'move' ? moveTo(dialog.docIds, dialog.folderIds, target) : Promise.resolve())}
      />
      <ConfirmDialog
        open={dialog.kind === 'confirm'}
        title={dialog.kind === 'confirm' ? dialog.title : ''}
        description={dialog.kind === 'confirm' ? dialog.description : ''}
        confirmLabel={dialog.kind === 'confirm' ? dialog.confirmLabel : 'OK'}
        danger
        onClose={() => setDialog({ kind: 'none' })}
        onConfirm={() => (dialog.kind === 'confirm' ? dialog.action() : Promise.resolve())}
      />
      <VersionsDialog
        doc={versionsOf}
        onClose={() => setVersionsOf(null)}
        onRestored={(d) => {
          updateDoc(d)
          setVersionsOf(d)
          refreshUsage()
        }}
        onOpenVersion={(d, v) => {
          setVersionsOf(null)
          void openDoc(d, v)
        }}
      />
    </div>
  )
}

function EmptyStateFor({ view, searching, onUpload }: { view: View; searching: boolean; onUpload: () => void }) {
  const tr = useT()
  if (searching) return <EmptyState icon={<Search />} title={tr('common.noMatches')} description={tr('library.libraryPage.tryAnotherNameOrTag')} />
  if (view.kind === 'trash') return <EmptyState icon={<Trash />} title={tr('library.libraryPage.theTrashIsEmpty')} description={tr('library.libraryPage.deletedDocumentsStayHereFor')} />
  if (view.kind === 'recent') return <EmptyState icon={<Clock />} title={tr('library.libraryPage.nothingOpenedYet')} description={tr('library.libraryPage.documentsYouOpenFromThe')} />
  if (view.kind === 'starred') return <EmptyState icon={<Star />} title={tr('library.libraryPage.noStarredDocuments')} description={tr('library.libraryPage.starTheDocumentsYouUse')} />
  return (
    <EmptyState
      icon={<CloudUpload />}
      title={view.kind === 'files' && view.folderId ? tr('library.libraryPage.thisFolderIsEmpty') : tr('library.libraryPage.yourLibraryIsEmpty')}
      description={tr('library.libraryPage.dragFilesHereOrUpload')}
      action={
        <Button leftIcon={<CloudUpload />} onClick={onUpload}>
          {tr('library.libraryPage.uploadFiles')}
        </Button>
      }
    />
  )
}

interface DocItemProps {
  doc: LibraryDoc
  layout: Layout
  trash: boolean
  selected: boolean
  selecting: boolean
  dateField?: 'updated' | 'trashed_at' | 'last_opened'
  onToggle: (range: boolean) => void
  onOpen: () => void
  onStar: () => void
  onMenu: (el: HTMLElement) => void
  onContextMenu: (e: ReactMouseEvent) => void
  onKeyMenu: (e: ReactKeyboardEvent) => void
  onDragStart: (e: DragEvent) => void
}

function DocItem({ doc, layout, trash, selected, selecting, dateField = 'updated', onToggle, onOpen, onStar, onMenu, onContextMenu, onKeyMenu, onDragStart }: DocItemProps) {
  const tr = useT()
  const click = (e: ReactMouseEvent) => {
    if (e.ctrlKey || e.metaKey || e.shiftKey || selecting || trash) {
      e.preventDefault()
      onToggle(e.shiftKey)
    } else onOpen()
  }
  const unavailable = doc.available === false
  const meta = [
    unavailable ? tr('library.sync.unavailable') : null,
    doc.page_count ? `${doc.page_count} page${doc.page_count === 1 ? '' : 's'}` : null,
    formatBytes(doc.size),
    doc.current_version > 1 ? `v${doc.current_version}` : null,
  ]
    .filter(Boolean)
    .join(' · ')
  const checkbox = (
    <input
      type="checkbox"
      checked={selected}
      onChange={() => onToggle(false)}
      onClick={(e) => {
        e.stopPropagation()
        if (e.shiftKey) {
          e.preventDefault()
          onToggle(true)
        }
      }}
      aria-label={tr('library.libraryPage.selectName', { name: doc.name })}
      className="size-4 accent-brand-600"
    />
  )
  const star = !trash && (
    <button
      type="button"
      onClick={onStar}
      aria-pressed={doc.starred}
      aria-label={doc.starred ? tr('library.libraryPage.removeStarFromName', { name: doc.name }) : tr('library.libraryPage.starName', { name: doc.name })}
      className={clsx('relative z-10 rounded-md p-1 transition-colors hover:bg-surface-3', doc.starred ? 'text-amber-500' : 'text-muted opacity-0 group-hover:opacity-100 focus-visible:opacity-100')}
    >
      <Star size={16} fill={doc.starred ? 'currentColor' : 'none'} />
    </button>
  )
  const more = (
    <button
      type="button"
      aria-label={tr('library.libraryPage.moreActionsForName', { name: doc.name })}
      aria-haspopup="menu"
      onClick={(e) => onMenu(e.currentTarget)}
      className="relative z-10 rounded-md p-1 text-muted hover:bg-surface-3 hover:text-fg"
    >
      <EllipsisVertical size={16} />
    </button>
  )
  const main = (
    <button
      type="button"
      onClick={click}
      onKeyDown={onKeyMenu}
      title={unavailable ? `${doc.name}
${tr('library.sync.unavailableHint')}` : doc.name}
      className="min-w-0 flex-1 text-left after:absolute after:inset-0 focus-visible:outline-none [&:focus-visible]:after:rounded-[inherit] [&:focus-visible]:after:ring-2 [&:focus-visible]:after:ring-brand-500"
    >
      <div className="truncate text-sm font-medium">{doc.name}</div>
      <div className={clsx('truncate text-xs', unavailable ? 'text-red-600 dark:text-red-400' : 'text-muted')}>{layout === 'grid' ? meta || formatDate(doc.updated) : meta}</div>
    </button>
  )

  if (layout === 'list') {
    return (
      <li
        draggable={!trash}
        onDragStart={onDragStart}
        onContextMenu={onContextMenu}
        className={clsx('group relative grid grid-cols-[2rem_minmax(0,1fr)_2.5rem] items-center gap-3 px-3 py-2 transition-colors sm:grid-cols-[2rem_minmax(0,1fr)_7rem_8rem_2.5rem]', selected ? 'bg-brand-50/70 dark:bg-brand-500/10' : 'hover:bg-surface-2')}
      >
        <span className="relative z-10 flex">{checkbox}</span>
        <div className="flex min-w-0 items-center gap-3">
          <DocThumb doc={doc} className="h-10 w-8 shrink-0 rounded border border-border" />
          {main}
          {star}
        </div>
        <span className="hidden text-sm text-muted tabular sm:block">{formatBytes(doc.size)}</span>
        <span className="hidden text-sm text-muted sm:block">{formatDate(doc[dateField])}</span>
        {more}
      </li>
    )
  }

  return (
    <li
      draggable={!trash}
      onDragStart={onDragStart}
      onContextMenu={onContextMenu}
      className={clsx(
        'group relative flex flex-col overflow-hidden rounded-2xl border bg-surface transition-[border-color,box-shadow] hover:shadow-card',
        selected ? 'border-brand-500 ring-1 ring-brand-500/40' : 'border-border hover:border-border-strong',
      )}
    >
      <DocThumb doc={doc} className="aspect-[4/3] w-full border-b border-border" />
      <span className={clsx('absolute start-2 top-2 z-10 flex rounded-md bg-surface/90 p-1 shadow-sm transition-opacity', selected || selecting ? 'opacity-100' : 'opacity-0 group-hover:opacity-100 focus-within:opacity-100')}>
        {checkbox}
      </span>
      {selected && (
        <span className="pointer-events-none absolute end-2 top-2 z-10 grid size-6 place-items-center rounded-full bg-brand-600 text-white" aria-hidden="true">
          <Check size={14} />
        </span>
      )}
      <div className="flex items-start gap-1 p-3">
        {main}
        {star}
        {more}
      </div>
    </li>
  )
}
