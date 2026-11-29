/**
 * PDF Portfolio browser (Acrobat's portfolio view) for documents whose catalog has /Collection.
 *
 * Shows the portfolio's folder tree, a sortable details list (name, description, type, size, dates
 * and the custom collection fields) or tiles, from GET /api/portfolio/{file_id}. Member PDFs open
 * in a new tab (extracted first), images and text preview inline, other files download. Files and
 * whole folders can be dropped in (/add), members renamed, described and moved between folders
 * (/update, or dragged onto a folder), folders created and renamed (/folders) and members deleted
 * (/remove). Every change saves a new version, which the tab switches to (runServerChange).
 * "Show cover sheet" swaps the browser for the `cover` the host renders (the normal page view).
 *
 * The host mounts this when `isPortfolio(pdfDoc)` is true.
 */
import clsx from 'clsx'
import { ArrowDown, ArrowUp, Download, ExternalLink, Eye, File as FileIcon, FileText, Folder, FolderInput, FolderOpen, FolderPlus, Image as ImageIcon, LayoutGrid, List, Pencil, Search, Trash2, Upload, X } from 'lucide-react'
import { useCallback, useEffect, useMemo, useRef, useState, type DragEvent, type ReactNode } from 'react'
import { ApiError, downloadUrl, formatBytes, getJson, runTool, uploadFiles, type FileOut } from '../../lib/api'
import { runServerChange, openOutput } from '../docSwap'
import type { PDFDocumentProxy } from '../pdfjs'
import { useViewer } from '../store'
import { btnCls, btnDangerCls, btnPrimaryCls, Dialog, inputCls, Spinner } from './ui'
import { useT } from '../../lib/i18n'

// ---- detection --------------------------------------------------------------------------------

/**
 * True when the document is a PDF Portfolio (catalog /Collection). pdf.js does not expose the
 * collection dictionary, so this checks the page mode AM PDF Editor and Acrobat write for portfolios
 * (UseAttachments with embedded files) and otherwise looks for the /Collection key in the file.
 */
// eslint-disable-next-line react/only-export-components -- tiny detector the host imports alongside the lazy view
export async function isPortfolio(pdfDoc: PDFDocumentProxy | null | undefined): Promise<boolean> {
  if (!pdfDoc) return false
  try {
    const atts = await pdfDoc.getAttachments()
    const count = atts ? (atts instanceof Map ? atts.size : Object.keys(atts as object).length) : 0
    if (!count) return false
    const data = await pdfDoc.getData()
    // /Collection lives in the catalog, which writers keep near the start or the end of the file.
    const dec = new TextDecoder('latin1')
    const head = dec.decode(data.subarray(0, Math.min(data.length, 2_000_000)))
    const tail = data.length > 2_000_000 ? dec.decode(data.subarray(Math.max(0, data.length - 2_000_000))) : ''
    if (/\/Collection\b/.test(head) || /\/Collection\b/.test(tail)) return true
    return (await pdfDoc.getPageMode()) === 'UseAttachments' && /\/Type\s*\/Collection/.test(head + tail)
  } catch {
    return false
  }
}

// ---- data ---------------------------------------------------------------------------------------

export interface PortfolioFile {
  name: string
  folder: string
  type: string
  size: number | null
  size_label: string
  modified: string | null
  created: string | null
  description: string
  key: string
  path: string
  mime: string
  sha256: string | null
  fields: Record<string, string | number | boolean>
}

interface SchemaField {
  key: string
  label: string
  subtype: string
  order: number
  visible: boolean
  editable: boolean
}

export interface PortfolioListing {
  file: string
  is_portfolio: boolean
  count: number
  total_size: number
  total_size_label: string
  cover_pages: number
  title: string
  initial_view?: 'details' | 'tiles' | 'hidden'
  sort_by?: 'name' | 'size' | 'modified' | 'type'
  sort_order?: 'asc' | 'desc'
  folders?: string[]
  schema?: SchemaField[]
  files: PortfolioFile[]
}

type SortKey = 'name' | 'description' | 'type' | 'size' | 'modified' | 'created' | `field:${string}`

const TEXT_EXT = /\.(txt|md|csv|tsv|json|xml|log|ini|yaml|yml|html?|css|js|ts|py)$/i
const IMAGE_EXT = /\.(png|jpe?g|gif|webp|bmp|svg)$/i
const PREVIEW_TEXT_LIMIT = 256 * 1024

function kindOf(f: PortfolioFile): 'pdf' | 'image' | 'text' | 'other' {
  const mime = (f.mime || '').toLowerCase()
  if (mime === 'application/pdf' || /\.pdf$/i.test(f.name)) return 'pdf'
  if (mime.startsWith('image/') || IMAGE_EXT.test(f.name)) return 'image'
  if (mime.startsWith('text/') || mime === 'application/json' || TEXT_EXT.test(f.name)) return 'text'
  return 'other'
}

function fmtDate(iso: string | null): string {
  if (!iso) return ''
  const d = new Date(iso)
  return Number.isNaN(d.getTime()) ? iso : d.toLocaleString(undefined, { dateStyle: 'medium', timeStyle: 'short' })
}

function errText(e: unknown): string {
  return e instanceof ApiError || e instanceof Error ? e.message : String(e)
}

interface FolderNode {
  path: string
  name: string
  children: FolderNode[]
  count: number
}

function folderTree(folders: string[], files: PortfolioFile[]): FolderNode[] {
  const all = new Set<string>()
  for (const f of [...folders, ...files.map((x) => x.folder)]) {
    if (!f) continue
    const parts = f.split('/')
    for (let i = 1; i <= parts.length; i++) all.add(parts.slice(0, i).join('/'))
  }
  const nodes = new Map<string, FolderNode>()
  for (const p of [...all].sort((a, b) => a.localeCompare(b))) nodes.set(p, { path: p, name: p.split('/').pop() ?? p, children: [], count: 0 })
  for (const f of files) if (f.folder && nodes.has(f.folder)) nodes.get(f.folder)!.count++
  const roots: FolderNode[] = []
  for (const n of nodes.values()) {
    const parent = n.path.includes('/') ? nodes.get(n.path.slice(0, n.path.lastIndexOf('/'))) : undefined
    if (parent) parent.children.push(n)
    else roots.push(n)
  }
  return roots
}

/** Files (with their folder relative to the drop) from a drop of files and/or folders. */
async function droppedFiles(dt: DataTransfer): Promise<{ file: File; folder: string }[]> {
  const out: { file: File; folder: string }[] = []
  const items = Array.from(dt.items ?? [])
  const entries = items.map((it) => (typeof it.webkitGetAsEntry === 'function' ? it.webkitGetAsEntry() : null))
  if (!entries.some(Boolean)) return Array.from(dt.files).map((file) => ({ file, folder: '' }))
  const walk = async (entry: FileSystemEntry, folder: string, depth: number): Promise<void> => {
    if (depth > 32 || out.length > 2000) return
    if (entry.isFile) {
      const file = await new Promise<File>((res, rej) => (entry as FileSystemFileEntry).file(res, rej))
      out.push({ file, folder })
    } else if (entry.isDirectory) {
      const reader = (entry as FileSystemDirectoryEntry).createReader()
      const sub = folder ? `${folder}/${entry.name}` : entry.name
      for (;;) {
        const batch = await new Promise<FileSystemEntry[]>((res, rej) => reader.readEntries(res, rej))
        if (!batch.length) break
        for (const e of batch) await walk(e, sub, depth + 1)
      }
    }
  }
  for (const e of entries) if (e) await walk(e, '', 0)
  return out
}

// ---- component ----------------------------------------------------------------------------------

export default function PortfolioView({ cover }: { cover?: ReactNode }) {
  const t = useT()
  const fileId = useViewer((s) => s.fileId)
  const password = useViewer((s) => s.password)
  const [data, setData] = useState<PortfolioListing | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [folder, setFolder] = useState<string | null>(null) // null = all files
  const [view, setView] = useState<'details' | 'tiles'>('details')
  const [sort, setSort] = useState<{ key: SortKey; asc: boolean }>({ key: 'name', asc: true })
  const [query, setQuery] = useState('')
  const [selected, setSelected] = useState<string | null>(null)
  const [preview, setPreview] = useState<PortfolioFile | null>(null)
  const [editing, setEditing] = useState<PortfolioFile | null>(null)
  const [newFolder, setNewFolder] = useState<{ parent: string } | null>(null)
  const [renameFolder, setRenameFolder] = useState<string | null>(null)
  const [confirmDelete, setConfirmDelete] = useState<PortfolioFile | null>(null)
  const [showCover, setShowCover] = useState(false)
  const [busy, setBusy] = useState<string | null>(null)
  const [dropping, setDropping] = useState(false)
  const extracted = useRef(new Map<string, FileOut>())
  const fileInput = useRef<HTMLInputElement>(null)
  const dirInput = useRef<HTMLInputElement>(null)
  const notify = (kind: 'success' | 'error' | 'info' | 'warning', msg: string) => useViewer.getState().notify(kind, msg)

  const initialised = useRef<string | null>(null)
  const load = useCallback(() => {
    if (!fileId) return
    const q = password ? `?password=${encodeURIComponent(password)}` : ''
    getJson<PortfolioListing>(`/api/portfolio/${encodeURIComponent(fileId)}${q}`)
      .then((d) => {
        // The portfolio's own initial layout and sort, once per document.
        if (initialised.current !== d.file) {
          initialised.current = d.file
          if (d.initial_view === 'tiles') setView('tiles')
          if (d.sort_by) setSort({ key: d.sort_by, asc: d.sort_order !== 'desc' })
        }
        setData(d)
        setError(null)
        extracted.current.clear()
      })
      .catch((e) => setError(errText(e)))
  }, [fileId, password])

  useEffect(() => {
    load()
  }, [load])

  const customFields = useMemo(() => (data?.schema ?? []).filter((f) => ['S', 'N', 'D'].includes(f.subtype) && f.key !== 'FileType' && f.visible !== false), [data])
  const tree = useMemo(() => (data ? folderTree(data.folders ?? [], data.files) : []), [data])
  const allFolders = useMemo(() => {
    const out: string[] = []
    const visit = (ns: FolderNode[]) => ns.forEach((n) => (out.push(n.path), visit(n.children)))
    visit(tree)
    return out
  }, [tree])

  const files = useMemo(() => {
    if (!data) return []
    const q = query.trim().toLowerCase()
    const rows = data.files.filter((f) => (folder === null ? true : f.folder === folder) && (!q || f.name.toLowerCase().includes(q) || f.description.toLowerCase().includes(q) || f.type.toLowerCase().includes(q)))
    const val = (f: PortfolioFile): string | number => {
      if (sort.key.startsWith('field:')) {
        const v = f.fields?.[sort.key.slice(6)]
        return typeof v === 'number' ? v : String(v ?? '').toLowerCase()
      }
      switch (sort.key) {
        case 'size':
          return f.size ?? -1
        case 'modified':
          return f.modified ?? ''
        case 'created':
          return f.created ?? ''
        case 'type':
          return f.type.toLowerCase()
        case 'description':
          return f.description.toLowerCase()
        default:
          return f.name.toLowerCase()
      }
    }
    return rows.slice().sort((a, b) => {
      const x = val(a)
      const y = val(b)
      const c = typeof x === 'number' && typeof y === 'number' ? x - y : String(x).localeCompare(String(y), undefined, { numeric: true })
      return sort.asc ? c : -c
    })
  }, [data, folder, query, sort])

  // ---- actions ------------------------------------------------------------------------------

  const extract = async (f: PortfolioFile): Promise<FileOut> => {
    const hit = extracted.current.get(f.path)
    if (hit) return hit
    const r = await runTool('/api/portfolio/extract', { file_id: fileId, password, names: [f.path] })
    const out = r.outputs[0]
    if (!out) throw new Error(t('viewer.portfolioView.theFileCouldNotBe'))
    extracted.current.set(f.path, out)
    return out
  }

  const openFile = async (f: PortfolioFile) => {
    const kind = kindOf(f)
    if (kind === 'image' || kind === 'text') {
      setPreview(f)
      return
    }
    setBusy(f.path)
    try {
      const out = await extract(f)
      if (kind === 'pdf') window.open(`/view/${out.file_id}`, '_blank', 'noopener')
      else openOutput(downloadUrl(out), true, f.name)
    } catch (e) {
      notify('error', `Could not open ${f.name}: ${errText(e)}`)
    } finally {
      setBusy(null)
    }
  }

  const downloadFile = async (f: PortfolioFile) => {
    setBusy(f.path)
    try {
      openOutput(downloadUrl(await extract(f)), true, f.name)
    } catch (e) {
      notify('error', `Could not download ${f.name}: ${errText(e)}`)
    } finally {
      setBusy(null)
    }
  }

  const change = async (path: string, body: Record<string, unknown>, label: 'at.busy.add' | 'at.busy.update' | 'at.busy.remove', success?: string) => {
    const r = await runServerChange((fid, pw) => runTool(path, { file_id: fid, password: pw, ...body }), { label, success })
    if (r) setData(r.data as unknown as PortfolioListing)
    return r
  }

  const moveTo = (f: PortfolioFile, target: string) => {
    if (f.folder === target) return
    void change('/api/portfolio/update', { name: f.path, folder: target || '/' }, 'at.busy.update', `Moved ${f.name} to ${target || 'the top level'}`)
  }

  const addFiles = async (items: { file: File; folder: string }[]) => {
    if (!items.length) return
    const base = folder ?? ''
    setBusy('upload')
    try {
      const ups = await uploadFiles(items.map((i) => i.file))
      const folders = items.map((i) => [base, i.folder].filter(Boolean).join('/'))
      await change('/api/portfolio/add', { add_file_ids: ups.map((u) => u.file_id), folders, overwrite: false }, 'at.busy.add', `Added ${ups.length} file${ups.length === 1 ? '' : 's'}`)
    } catch (e) {
      notify('error', `Upload failed: ${errText(e)}`)
    } finally {
      setBusy(null)
    }
  }

  const onDrop = async (e: DragEvent) => {
    e.preventDefault()
    setDropping(false)
    if (e.dataTransfer.types.includes('application/x-folio-member')) return
    void addFiles(await droppedFiles(e.dataTransfer))
  }

  const sortBy = (key: SortKey) => setSort((s) => ({ key, asc: s.key === key ? !s.asc : true }))

  // ---- render -------------------------------------------------------------------------------

  if (showCover && cover) {
    return (
      <div className="flex h-full min-h-0 flex-col">
        <CoverBar onBack={() => setShowCover(false)} />
        <div className="min-h-0 flex-1">{cover}</div>
      </div>
    )
  }

  return (
    <div
      className="relative flex h-full min-h-0 flex-col bg-neutral-50 text-neutral-800 dark:bg-neutral-950 dark:text-neutral-100"
      onDragOver={(e) => {
        if (e.dataTransfer.types.includes('Files')) {
          e.preventDefault()
          setDropping(true)
        }
      }}
      onDragLeave={(e) => {
        if (e.currentTarget === e.target) setDropping(false)
      }}
      onDrop={(e) => void onDrop(e)}
    >
      <header className="flex flex-wrap items-center gap-2 border-b border-neutral-200 bg-white px-3 py-2 dark:border-neutral-800 dark:bg-neutral-900">
        <FolderOpen size={18} className="text-brand-600" aria-hidden="true" />
        <div className="min-w-0">
          <h2 className="truncate text-sm font-semibold">{data?.title || data?.file || t('viewer.portfolioView.portfolio')}</h2>
          {data && (
            <p className="text-[11px] text-neutral-500">
              {t('viewer.portfolioView.countFileValueTotalSize', { count: data.count, value: data.count === 1 ? '' : 's', total_size_label: data.total_size_label })}
            </p>
          )}
        </div>
        <span className="flex-1" />
        <div className="relative">
          <Search size={13} className="pointer-events-none absolute left-2 top-1/2 -translate-y-1/2 text-neutral-400" aria-hidden="true" />
          <input type="search" aria-label={t('viewer.portfolioView.filterFiles')} placeholder={t('viewer.portfolioView.filterFiles2')} value={query} onChange={(e) => setQuery(e.target.value)} onKeyDown={(e) => e.stopPropagation()} className={clsx(inputCls, 'h-8 w-44 py-0 pl-7 text-xs')} />
        </div>
        <div role="radiogroup" aria-label={t('common.layout')} className="flex rounded-md border border-neutral-200 p-0.5 dark:border-neutral-700">
          {(['details', 'tiles'] as const).map((v) => (
            <button key={v} type="button" role="radio" aria-checked={view === v} aria-label={v === 'details' ? t('common.details') : t('viewer.portfolioView.tiles')} onClick={() => setView(v)} className={clsx('grid size-7 place-items-center rounded', view === v ? 'bg-neutral-200 dark:bg-neutral-700' : 'hover:bg-neutral-100 dark:hover:bg-neutral-800')}>
              {v === 'details' ? <List size={14} /> : <LayoutGrid size={14} />}
            </button>
          ))}
        </div>
        <button type="button" className={btnCls} onClick={() => fileInput.current?.click()} disabled={busy === 'upload' || !data}>
          {busy === 'upload' ? <Spinner className="h-3.5 w-3.5" /> : <Upload size={14} />} {t('viewer.portfolioView.addFiles')}
        </button>
        <button type="button" className={clsx(btnCls, 'hidden sm:inline-flex')} onClick={() => dirInput.current?.click()} disabled={busy === 'upload' || !data}>
          <FolderInput size={14} /> {t('viewer.portfolioView.addFolder')}
        </button>
        <button type="button" className={btnCls} onClick={() => setNewFolder({ parent: folder ?? '' })} disabled={!data}>
          <FolderPlus size={14} /> <span className="hidden sm:inline">{t('viewer.portfolioView.newFolder')}</span>
        </button>
        <label className={clsx('inline-flex items-center gap-1.5 text-xs', !cover && 'opacity-50')} title={cover ? t('viewer.portfolioView.showThePortfoliosOwnPages') : undefined}>
          <input type="checkbox" checked={showCover} disabled={!cover} onChange={(e) => setShowCover(e.target.checked)} className="accent-brand-600" />
          {t('viewer.portfolioView.showCoverSheet')}
        </label>
        <input
          ref={fileInput}
          type="file"
          multiple
          className="hidden"
          onChange={(e) => {
            const list = Array.from(e.target.files ?? [])
            e.target.value = ''
            void addFiles(list.map((file) => ({ file, folder: '' })))
          }}
        />
        <input
          ref={dirInput}
          type="file"
          multiple
          className="hidden"
          {...({ webkitdirectory: '' } as Record<string, string>)}
          onChange={(e) => {
            const list = Array.from(e.target.files ?? [])
            e.target.value = ''
            void addFiles(list.map((file) => ({ file, folder: (file.webkitRelativePath || '').split('/').slice(0, -1).join('/') })))
          }}
        />
      </header>

      {error ? (
        <div className="m-6 rounded-lg border border-red-200 bg-red-50 p-4 text-sm text-red-800 dark:border-red-900 dark:bg-red-950/40 dark:text-red-200" role="alert">
          {t('viewer.portfolioView.thePortfolioCouldNotBe', { error })}
          <button type="button" className="underline" onClick={load}>
            {t('common.tryAgain')}
          </button>
        </div>
      ) : !data ? (
        <div className="grid flex-1 place-items-center text-sm text-neutral-500">
          <span className="inline-flex items-center gap-2">
            <Spinner className="h-4 w-4" /> {t('viewer.portfolioView.loadingPortfolio')}
          </span>
        </div>
      ) : (
        <div className="flex min-h-0 flex-1">
          <nav aria-label={t('common.folders')} className="hidden w-56 shrink-0 overflow-y-auto border-r border-neutral-200 bg-white py-2 text-sm md:block dark:border-neutral-800 dark:bg-neutral-900">
            <FolderRow name="All files" path={null} count={data.files.length} depth={0} active={folder === null} onSelect={setFolder} onDropMember={(p) => onMemberDrop(p, '')} />
            <FolderRow name="Top level" path="" count={data.files.filter((f) => !f.folder).length} depth={0} active={folder === ''} onSelect={setFolder} onDropMember={(p) => onMemberDrop(p, '')} />
            {tree.map((n) => (
              <FolderBranch key={n.path} node={n} depth={0} active={folder} onSelect={setFolder} onDropMember={onMemberDrop} onRename={setRenameFolder} />
            ))}
          </nav>
          <div className="flex min-w-0 flex-1 flex-col">
            <div className="flex items-center gap-2 border-b border-neutral-200 px-3 py-1.5 md:hidden dark:border-neutral-800">
              <label className="text-xs text-neutral-500" htmlFor="pf-folder">
                {t('viewer.portfolioView.folder')}
              </label>
              <select id="pf-folder" className={clsx(inputCls, 'h-7 py-0 text-xs')} value={folder ?? '*'} onChange={(e) => setFolder(e.target.value === '*' ? null : e.target.value)}>
                <option value="*">{t('common.allFiles')}</option>
                <option value="">{t('viewer.portfolioView.topLevel')}</option>
                {allFolders.map((f) => (
                  <option key={f} value={f}>
                    {f}
                  </option>
                ))}
              </select>
            </div>
            <div className="min-h-0 flex-1 overflow-auto">
              {files.length === 0 ? (
                <div className="grid h-full place-items-center p-8 text-center text-sm text-neutral-500">
                  <div>
                    <Folder size={28} className="mx-auto mb-2 text-neutral-300 dark:text-neutral-600" aria-hidden="true" />
                    <p>{query ? t('viewer.portfolioView.noFilesMatchTheFilter') : t('viewer.portfolioView.thisFolderIsEmpty')}</p>
                    <p className="mt-1 text-xs">{t('viewer.portfolioView.dropFilesOrFoldersHere')}</p>
                  </div>
                </div>
              ) : view === 'details' ? (
                <table className="w-full min-w-[640px] border-collapse text-xs">
                  <thead className="sticky top-0 z-[1] bg-neutral-100 text-left text-neutral-600 dark:bg-neutral-900 dark:text-neutral-300">
                    <tr>
                      <SortHeader label={t('common.name')} k="name" sort={sort} onSort={sortBy} />
                      <SortHeader label={t('common.description')} k="description" sort={sort} onSort={sortBy} />
                      <SortHeader label={t('common.type')} k="type" sort={sort} onSort={sortBy} />
                      <SortHeader label={t('common.size')} k="size" sort={sort} onSort={sortBy} align="right" />
                      <SortHeader label={t('common.modified')} k="modified" sort={sort} onSort={sortBy} />
                      <SortHeader label={t('common.created')} k="created" sort={sort} onSort={sortBy} />
                      {customFields.map((f) => (
                        <SortHeader key={f.key} label={f.label} k={`field:${f.key}`} sort={sort} onSort={sortBy} />
                      ))}
                      <th className="px-2 py-1.5">
                        <span className="sr-only">{t('common.actions')}</span>
                      </th>
                    </tr>
                  </thead>
                  <tbody>
                    {files.map((f) => (
                      <tr
                        key={f.key}
                        draggable
                        onDragStart={(e) => {
                          e.dataTransfer.setData('application/x-folio-member', f.path)
                          e.dataTransfer.effectAllowed = 'move'
                        }}
                        aria-selected={selected === f.key}
                        onClick={() => setSelected(f.key)}
                        onDoubleClick={() => void openFile(f)}
                        className={clsx('border-b border-neutral-100 dark:border-neutral-800', selected === f.key ? 'bg-brand-50 dark:bg-brand-900/30' : 'hover:bg-white dark:hover:bg-neutral-900')}
                      >
                        <td className="max-w-[18rem] px-2 py-1.5">
                          <button type="button" className="flex min-w-0 items-center gap-2 text-left font-medium hover:underline focus-visible:outline-2 focus-visible:outline-brand-500" onClick={() => void openFile(f)} title={f.path}>
                            <TypeIcon f={f} />
                            <span className="truncate">{f.name}</span>
                            {busy === f.path && <Spinner className="h-3 w-3" />}
                          </button>
                          {folder === null && f.folder && <span className="ml-6 block truncate text-[10px] text-neutral-400">{f.folder}</span>}
                        </td>
                        <td className="max-w-[16rem] truncate px-2 py-1.5 text-neutral-600 dark:text-neutral-300" title={f.description}>
                          {f.description}
                        </td>
                        <td className="whitespace-nowrap px-2 py-1.5">{f.type}</td>
                        <td className="whitespace-nowrap px-2 py-1.5 text-right tabular-nums">{f.size != null ? formatBytes(f.size) : f.size_label}</td>
                        <td className="whitespace-nowrap px-2 py-1.5 tabular-nums">{fmtDate(f.modified)}</td>
                        <td className="whitespace-nowrap px-2 py-1.5 tabular-nums">{fmtDate(f.created)}</td>
                        {customFields.map((c) => (
                          <td key={c.key} className="whitespace-nowrap px-2 py-1.5">
                            {c.subtype === 'D' ? fmtDate(String(f.fields?.[c.key] ?? '') || null) : String(f.fields?.[c.key] ?? '')}
                          </td>
                        ))}
                        <td className="whitespace-nowrap px-1 py-1">
                          <RowActions f={f} onOpen={openFile} onDownload={downloadFile} onEdit={setEditing} onDelete={setConfirmDelete} />
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              ) : (
                <ul className="grid grid-cols-[repeat(auto-fill,minmax(150px,1fr))] gap-3 p-3" aria-label={t('viewer.portfolioView.files')}>
                  {files.map((f) => (
                    <li
                      key={f.key}
                      draggable
                      onDragStart={(e) => {
                        e.dataTransfer.setData('application/x-folio-member', f.path)
                        e.dataTransfer.effectAllowed = 'move'
                      }}
                      className={clsx('group flex flex-col rounded-lg border bg-white p-3 text-xs shadow-sm dark:bg-neutral-900', selected === f.key ? 'border-brand-400' : 'border-neutral-200 dark:border-neutral-800')}
                    >
                      <button type="button" onClick={() => setSelected(f.key)} onDoubleClick={() => void openFile(f)} onKeyDown={(e) => e.key === 'Enter' && void openFile(f)} className="flex flex-col items-center gap-2 text-center focus-visible:outline-2 focus-visible:outline-brand-500" title={f.description || f.path}>
                        <span className="grid size-14 place-items-center rounded-lg bg-neutral-100 dark:bg-neutral-800">
                          <TypeIcon f={f} size={26} />
                        </span>
                        <span className="line-clamp-2 break-all font-medium">{f.name}</span>
                        <span className="text-neutral-500">
                          {f.type} · {f.size_label}
                        </span>
                      </button>
                      <div className="mt-2 flex justify-center opacity-70 group-focus-within:opacity-100 group-hover:opacity-100">
                        <RowActions f={f} onOpen={openFile} onDownload={downloadFile} onEdit={setEditing} onDelete={setConfirmDelete} />
                      </div>
                    </li>
                  ))}
                </ul>
              )}
            </div>
          </div>
          {preview && <PreviewPane f={preview} extract={extract} onClose={() => setPreview(null)} onDownload={() => void downloadFile(preview)} />}
        </div>
      )}

      {dropping && (
        <div className="pointer-events-none absolute inset-2 z-20 grid place-items-center rounded-xl border-2 border-dashed border-brand-500 bg-brand-50/80 text-sm font-medium text-brand-700 dark:bg-brand-950/70 dark:text-brand-200">
          {t('viewer.portfolioView.dropFilesOrFoldersTo')}{folder ? t('viewer.portfolioView.toFolder', { folder }) : ''}
        </div>
      )}

      {editing && data && <EditDialog f={editing} folders={allFolders} customFields={customFields} onClose={() => setEditing(null)} onSave={async (body) => (await change('/api/portfolio/update', { name: editing.path, ...body }, 'at.busy.update', 'Saved')) && setEditing(null)} />}
      {newFolder && (
        <NameDialog
          title={t('viewer.portfolioView.newFolder')}
          label={t('viewer.portfolioView.folderName')}
          initial=""
          hint={newFolder.parent ? t('viewer.portfolioView.insideParent', { parent: newFolder.parent }) : t('viewer.portfolioView.atTheTopLevel')}
          onClose={() => setNewFolder(null)}
          onSave={async (name) => {
            const path = [newFolder.parent, name.replace(/\//g, '-')].filter(Boolean).join('/')
            if (await change('/api/portfolio/folders', { action: 'create', path }, 'at.busy.update', `Created ${path}`)) {
              setNewFolder(null)
              setFolder(path)
            }
          }}
        />
      )}
      {renameFolder && (
        <NameDialog
          title={t('viewer.portfolioView.renameFolder')}
          label={t('common.folderPath')}
          initial={renameFolder}
          hint={t('viewer.portfolioView.useToMoveItInto')}
          onClose={() => setRenameFolder(null)}
          onSave={async (to) => {
            if (await change('/api/portfolio/folders', { action: 'rename', path: renameFolder, new_path: to }, 'at.busy.update', `Renamed to ${to}`)) {
              if (folder === renameFolder) setFolder(to)
              setRenameFolder(null)
            }
          }}
        />
      )}
      {confirmDelete && (
        <Dialog
          title={t('viewer.portfolioView.deleteName', { name: confirmDelete.name })}
          onClose={() => setConfirmDelete(null)}
          width="max-w-sm"
          footer={
            <>
              <button type="button" className={btnCls} onClick={() => setConfirmDelete(null)}>
                {t('common.cancel')}
              </button>
              <button
                type="button"
                className={btnDangerCls}
                onClick={() => {
                  const f = confirmDelete
                  setConfirmDelete(null)
                  void change('/api/portfolio/remove', { names: [f.path] }, 'at.busy.remove', `Deleted ${f.name}`)
                }}
              >
                {t('common.delete')}
              </button>
            </>
          }
        >
          <p className="text-sm">{t('viewer.portfolioView.theFileIsRemovedFrom')}</p>
        </Dialog>
      )}
    </div>
  )

  function onMemberDrop(path: string, target: string) {
    const f = data?.files.find((x) => x.path === path)
    if (f) moveTo(f, target)
  }
}

function CoverBar({ onBack }: { onBack: () => void }) {
  const t = useT()
  return (
    <div className="flex items-center gap-2 border-b border-neutral-200 bg-white px-3 py-1.5 text-xs dark:border-neutral-800 dark:bg-neutral-900">
      <FileText size={14} className="text-neutral-500" aria-hidden="true" />
      <span className="font-medium">{t('viewer.portfolioView.coverSheet')}</span>
      <span className="flex-1" />
      <button type="button" className={btnCls} onClick={onBack}>
        <FolderOpen size={14} /> {t('viewer.portfolioView.backToFiles')}
      </button>
    </div>
  )
}

function TypeIcon({ f, size = 15 }: { f: PortfolioFile; size?: number }) {
  const kind = kindOf(f)
  if (kind === 'pdf') return <FileText size={size} className="shrink-0 text-red-500" aria-hidden="true" />
  if (kind === 'image') return <ImageIcon size={size} className="shrink-0 text-emerald-500" aria-hidden="true" />
  if (kind === 'text') return <FileText size={size} className="shrink-0 text-sky-500" aria-hidden="true" />
  return <FileIcon size={size} className="shrink-0 text-neutral-400" aria-hidden="true" />
}

function SortHeader({ label, k, sort, onSort, align }: { label: string; k: SortKey; sort: { key: SortKey; asc: boolean }; onSort: (k: SortKey) => void; align?: 'right' }) {
  const on = sort.key === k
  return (
    <th scope="col" aria-sort={on ? (sort.asc ? 'ascending' : 'descending') : 'none'} className={clsx('whitespace-nowrap px-2 py-1.5 font-medium', align === 'right' && 'text-right')}>
      <button type="button" onClick={() => onSort(k)} className="inline-flex items-center gap-1 rounded hover:text-neutral-900 focus-visible:outline-2 focus-visible:outline-brand-500 dark:hover:text-white">
        {label}
        {on && (sort.asc ? <ArrowUp size={11} aria-hidden="true" /> : <ArrowDown size={11} aria-hidden="true" />)}
      </button>
    </th>
  )
}

function RowActions({ f, onOpen, onDownload, onEdit, onDelete }: { f: PortfolioFile; onOpen: (f: PortfolioFile) => void; onDownload: (f: PortfolioFile) => void; onEdit: (f: PortfolioFile) => void; onDelete: (f: PortfolioFile) => void }) {
  const t = useT()
  const kind = kindOf(f)
  const b = 'grid size-7 place-items-center rounded text-neutral-500 hover:bg-neutral-200 hover:text-neutral-900 focus-visible:outline-2 focus-visible:outline-brand-500 dark:hover:bg-neutral-700 dark:hover:text-white'
  return (
    <span className="inline-flex items-center">
      <button type="button" className={b} aria-label={kind === 'pdf' ? t('viewer.portfolioView.openNameInANew', { name: f.name }) : kind === 'other' ? t('viewer.portfolioView.downloadName', { name: f.name }) : t('viewer.portfolioView.previewName', { name: f.name })} title={kind === 'pdf' ? t('viewer.portfolioView.openInNewTab') : kind === 'other' ? t('common.download') : t('common.preview')} onClick={() => onOpen(f)}>
        {kind === 'pdf' ? <ExternalLink size={13} /> : kind === 'other' ? <Download size={13} /> : <Eye size={13} />}
      </button>
      {kind !== 'other' && (
        <button type="button" className={b} aria-label={t('viewer.portfolioView.downloadName', { name: f.name })} title={t('common.download')} onClick={() => onDownload(f)}>
          <Download size={13} />
        </button>
      )}
      <button type="button" className={b} aria-label={t('viewer.portfolioView.editName', { name: f.name })} title={t('viewer.portfolioView.renameDescribeOrMove')} onClick={() => onEdit(f)}>
        <Pencil size={13} />
      </button>
      <button type="button" className={clsx(b, 'hover:text-red-600')} aria-label={t('viewer.portfolioView.deleteName2', { name: f.name })} title={t('common.delete')} onClick={() => onDelete(f)}>
        <Trash2 size={13} />
      </button>
    </span>
  )
}

function FolderRow({ name, path, count, depth, active, onSelect, onDropMember, onRename }: { name: string; path: string | null; count: number; depth: number; active: boolean; onSelect: (p: string | null) => void; onDropMember: (memberPath: string) => void; onRename?: () => void }) {
  const t = useT()
  const [over, setOver] = useState(false)
  return (
    <div
      className={clsx('group flex items-center gap-1 pr-1', over && 'bg-brand-100 dark:bg-brand-900/40')}
      style={{ paddingLeft: 8 + depth * 14 }}
      onDragOver={(e) => {
        if (e.dataTransfer.types.includes('application/x-folio-member')) {
          e.preventDefault()
          e.dataTransfer.dropEffect = 'move'
          setOver(true)
        }
      }}
      onDragLeave={() => setOver(false)}
      onDrop={(e) => {
        const p = e.dataTransfer.getData('application/x-folio-member')
        setOver(false)
        if (p) {
          e.preventDefault()
          e.stopPropagation()
          onDropMember(p)
        }
      }}
    >
      <button type="button" aria-current={active ? 'true' : undefined} onClick={() => onSelect(path)} className={clsx('flex min-w-0 flex-1 items-center gap-1.5 rounded px-1.5 py-1 text-left focus-visible:outline-2 focus-visible:outline-brand-500', active ? 'bg-brand-50 font-medium text-brand-700 dark:bg-brand-900/30 dark:text-brand-200' : 'hover:bg-neutral-100 dark:hover:bg-neutral-800')}>
        {active ? <FolderOpen size={14} className="shrink-0" aria-hidden="true" /> : <Folder size={14} className="shrink-0 text-neutral-400" aria-hidden="true" />}
        <span className="truncate">{name}</span>
        <span className="ml-auto text-[10px] tabular-nums text-neutral-400">{count}</span>
      </button>
      {onRename && (
        <button type="button" aria-label={t('viewer.portfolioView.renameFolderName', { name })} onClick={onRename} className="grid size-6 shrink-0 place-items-center rounded text-neutral-400 opacity-0 hover:bg-neutral-200 hover:text-neutral-700 focus-visible:opacity-100 group-hover:opacity-100 dark:hover:bg-neutral-700">
          <Pencil size={11} />
        </button>
      )}
    </div>
  )
}

function FolderBranch({ node, depth, active, onSelect, onDropMember, onRename }: { node: FolderNode; depth: number; active: string | null; onSelect: (p: string | null) => void; onDropMember: (memberPath: string, target: string) => void; onRename: (p: string) => void }) {
  return (
    <>
      <FolderRow name={node.name} path={node.path} count={node.count} depth={depth + 1} active={active === node.path} onSelect={onSelect} onDropMember={(p) => onDropMember(p, node.path)} onRename={() => onRename(node.path)} />
      {node.children.map((c) => (
        <FolderBranch key={c.path} node={c} depth={depth + 1} active={active} onSelect={onSelect} onDropMember={onDropMember} onRename={onRename} />
      ))}
    </>
  )
}

function PreviewPane({ f, extract, onClose, onDownload }: { f: PortfolioFile; extract: (f: PortfolioFile) => Promise<FileOut>; onClose: () => void; onDownload: () => void }) {
  const t = useT()
  // Keyed by the file it belongs to, so switching files shows the spinner without resetting state in the effect.
  const [loaded, setLoaded] = useState<{ for: PortfolioFile; url?: string; text?: string; error?: string; truncated?: boolean } | null>(null)
  const state = loaded && loaded.for === f ? loaded : null
  useEffect(() => {
    let alive = true
    extract(f)
      .then(async (out) => {
        const url = downloadUrl(out, true)
        if (kindOf(f) !== 'text') return alive && setLoaded({ for: f, url })
        const res = await fetch(url, { credentials: 'include' })
        const buf = await res.arrayBuffer()
        const slice = buf.byteLength > PREVIEW_TEXT_LIMIT ? buf.slice(0, PREVIEW_TEXT_LIMIT) : buf
        if (alive) setLoaded({ for: f, text: new TextDecoder('utf-8', { fatal: false }).decode(slice), truncated: buf.byteLength > PREVIEW_TEXT_LIMIT })
      })
      .catch((e) => alive && setLoaded({ for: f, error: errText(e) }))
    return () => {
      alive = false
    }
  }, [f, extract])
  return (
    <aside aria-label={t('viewer.portfolioView.previewOfName', { name: f.name })} className="absolute inset-0 z-10 flex flex-col border-l border-neutral-200 bg-white md:static md:w-[24rem] md:shrink-0 dark:border-neutral-800 dark:bg-neutral-900" onKeyDown={(e) => e.key === 'Escape' && onClose()}>
      <div className="flex items-center gap-2 border-b border-neutral-200 px-3 py-2 dark:border-neutral-800">
        <TypeIcon f={f} />
        <span className="min-w-0 flex-1 truncate text-sm font-medium">{f.name}</span>
        <button type="button" aria-label={t('common.download')} className="grid size-7 place-items-center rounded hover:bg-neutral-100 dark:hover:bg-neutral-800" onClick={onDownload}>
          <Download size={14} />
        </button>
        <button type="button" aria-label={t('viewer.portfolioView.closePreview')} autoFocus className="grid size-7 place-items-center rounded hover:bg-neutral-100 dark:hover:bg-neutral-800" onClick={onClose}>
          <X size={14} />
        </button>
      </div>
      <div className="min-h-0 flex-1 overflow-auto p-3">
        {!state ? (
          <span className="inline-flex items-center gap-2 text-sm text-neutral-500">
            <Spinner className="h-4 w-4" /> {t('viewer.portfolioView.loadingPreview')}
          </span>
        ) : state.error ? (
          <p className="text-sm text-red-600 dark:text-red-400">{t('viewer.portfolioView.previewFailedError', { error: state.error })}</p>
        ) : state.url ? (
          <img src={state.url} alt={f.description || f.name} className="mx-auto max-h-full max-w-full rounded border border-neutral-200 dark:border-neutral-700" />
        ) : (
          <>
            <pre className="whitespace-pre-wrap break-words font-mono text-xs leading-relaxed">{state.text}</pre>
            {state.truncated && <p className="mt-2 text-[11px] text-neutral-500">{t('viewer.portfolioView.showingTheFirstBytesDownload', { bytes: formatBytes(PREVIEW_TEXT_LIMIT) })}</p>}
          </>
        )}
        <dl className="mt-4 grid grid-cols-[auto,1fr] gap-x-3 gap-y-1 border-t border-neutral-200 pt-3 text-xs dark:border-neutral-800">
          <dt className="text-neutral-500">{t('common.type')}</dt>
          <dd>{f.type}</dd>
          <dt className="text-neutral-500">{t('common.size')}</dt>
          <dd>{f.size_label}</dd>
          {f.modified && (
            <>
              <dt className="text-neutral-500">{t('common.modified')}</dt>
              <dd>{fmtDate(f.modified)}</dd>
            </>
          )}
          {f.description && (
            <>
              <dt className="text-neutral-500">{t('common.description')}</dt>
              <dd className="break-words">{f.description}</dd>
            </>
          )}
          {Object.entries(f.fields ?? {}).map(([k, v]) => (
            <div key={k} className="contents">
              <dt className="text-neutral-500">{k}</dt>
              <dd className="break-words">{String(v)}</dd>
            </div>
          ))}
        </dl>
      </div>
    </aside>
  )
}

function EditDialog({ f, folders, customFields, onClose, onSave }: { f: PortfolioFile; folders: string[]; customFields: SchemaField[]; onClose: () => void; onSave: (body: Record<string, unknown>) => Promise<unknown> }) {
  const t = useT()
  const [name, setName] = useState(f.name)
  const [description, setDescription] = useState(f.description)
  const [folder, setFolder] = useState(f.folder)
  const [fields, setFields] = useState<Record<string, string>>(() => Object.fromEntries(customFields.map((c) => [c.key, String(f.fields?.[c.key] ?? '')])))
  const [saving, setSaving] = useState(false)
  const submit = async () => {
    const body: Record<string, unknown> = {}
    if (name.trim() && name.trim() !== f.name) body.new_name = name.trim()
    if (description !== f.description) body.description = description
    if (folder !== f.folder) body.folder = folder || '/'
    const changed = Object.fromEntries(Object.entries(fields).filter(([k, v]) => v !== String(f.fields?.[k] ?? '')))
    if (Object.keys(changed).length) {
      body.fields = Object.fromEntries(Object.entries(changed).map(([k, v]) => [k, customFields.find((c) => c.key === k)?.subtype === 'N' && v.trim() ? Number(v) : v]))
    }
    if (!Object.keys(body).length) return onClose()
    setSaving(true)
    try {
      await onSave(body)
    } finally {
      setSaving(false)
    }
  }
  return (
    <Dialog
      title={t('viewer.portfolioView.editName', { name: f.name })}
      onClose={onClose}
      footer={
        <>
          <button type="button" className={btnCls} onClick={onClose}>
            {t('common.cancel')}
          </button>
          <button type="submit" form="pf-edit" className={btnPrimaryCls} disabled={saving || !name.trim()}>
            {saving && <Spinner className="h-3.5 w-3.5 border-white/40 border-t-white" />} {t('common.save')}
          </button>
        </>
      }
    >
      <form
        id="pf-edit"
        className="flex flex-col gap-3"
        onSubmit={(e) => {
          e.preventDefault()
          void submit()
        }}
        onKeyDown={(e) => e.stopPropagation()}
      >
        <label className="flex flex-col gap-1 text-xs font-medium text-neutral-600 dark:text-neutral-400">
          {t('common.name')}
          <input autoFocus value={name} maxLength={255} onChange={(e) => setName(e.target.value)} className={inputCls} />
        </label>
        <label className="flex flex-col gap-1 text-xs font-medium text-neutral-600 dark:text-neutral-400">
          {t('common.description')}
          <textarea value={description} maxLength={4000} rows={3} onChange={(e) => setDescription(e.target.value)} className={clsx(inputCls, 'resize-y')} />
        </label>
        <label className="flex flex-col gap-1 text-xs font-medium text-neutral-600 dark:text-neutral-400">
          {t('viewer.portfolioView.folder')}
          <select value={folder} onChange={(e) => setFolder(e.target.value)} className={inputCls}>
            <option value="">{t('viewer.portfolioView.topLevel')}</option>
            {folders.map((p) => (
              <option key={p} value={p}>
                {p}
              </option>
            ))}
          </select>
        </label>
        {customFields.map((c) => (
          <label key={c.key} className="flex flex-col gap-1 text-xs font-medium text-neutral-600 dark:text-neutral-400">
            {c.label}
            <input type={c.subtype === 'N' ? 'number' : c.subtype === 'D' ? 'datetime-local' : 'text'} value={c.subtype === 'D' ? fields[c.key]?.slice(0, 16) ?? '' : fields[c.key] ?? ''} onChange={(e) => setFields((cur) => ({ ...cur, [c.key]: e.target.value }))} className={inputCls} />
          </label>
        ))}
      </form>
    </Dialog>
  )
}

function NameDialog({ title, label, initial, hint, onClose, onSave }: { title: string; label: string; initial: string; hint?: string; onClose: () => void; onSave: (v: string) => Promise<void> }) {
  const t = useT()
  const [value, setValue] = useState(initial)
  const [saving, setSaving] = useState(false)
  const ok = value.trim().length > 0 && value.trim() !== initial
  return (
    <Dialog
      title={title}
      onClose={onClose}
      width="max-w-sm"
      footer={
        <>
          <button type="button" className={btnCls} onClick={onClose}>
            {t('common.cancel')}
          </button>
          <button type="submit" form="pf-name" className={btnPrimaryCls} disabled={!ok || saving}>
            {saving && <Spinner className="h-3.5 w-3.5 border-white/40 border-t-white" />} {t('common.save')}
          </button>
        </>
      }
    >
      <form
        id="pf-name"
        onSubmit={async (e) => {
          e.preventDefault()
          if (!ok) return
          setSaving(true)
          try {
            await onSave(value.trim())
          } finally {
            setSaving(false)
          }
        }}
        onKeyDown={(e) => e.stopPropagation()}
        className="flex flex-col gap-1"
      >
        <label className="flex flex-col gap-1 text-xs font-medium text-neutral-600 dark:text-neutral-400">
          {label}
          <input autoFocus value={value} maxLength={500} onChange={(e) => setValue(e.target.value)} className={inputCls} />
        </label>
        {hint && <p className="text-[11px] text-neutral-500">{hint}</p>}
      </form>
    </Dialog>
  )
}

