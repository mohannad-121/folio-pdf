/**
 * Typed client for the Document Library (/api/library, see backend/app/tools/library.py).
 *
 * Other features import the small, stable helpers at the top:
 *
 *   saveToLibrary(fileId, opts)   copy a store file (upload / tool output) into the library
 *   saveVersion(docId, fileId)    save an edited store file as a new version of a library document
 *   listRecent()                  the last opened documents
 *   openDocument(docId)           materialise a document into the store -> FileOut (viewer / tools)
 *   viewerPath(fileOut, docId)    '/view/<file_id>?library=<docId>'
 *   registerLibrarySection(...)   add a sidebar section to the Library page (e.g. "Shared with me")
 *
 * Remote server (optional): when the desktop app is connected to an AM PDF Editor server (File > Connect to
 * AM PDF Editor server…), or a page calls setRemoteLibrary({ baseUrl, token }), the remote* helpers at the
 * bottom read that server's library. Every other helper keeps talking to this app's own server, so
 * with no server configured nothing changes. On the desktop the Library page also gets a "AM PDF Editor
 * server" section (sync status, Sync now, Connect/Disconnect and the server's documents).
 */
import { createElement, useEffect, useState, useSyncExternalStore, type ChangeEvent, type ComponentType } from 'react'
import { FileText, Plug, RefreshCw, Server, Unplug } from 'lucide-react'
import { ApiError, apiFetch, getJson, sendJson, uploadFiles, type FileOut } from './api'
import Button from '../components/ui/Button'
import { desktopBridge, type DesktopServerInfo, type DesktopSyncStatus } from '../viewer/desktop'
import { translate, useT } from './i18n'

const P = '/api/library'

// ---- types -----------------------------------------------------------------------------------

export interface LibraryDoc {
  id: string
  name: string
  folder_id: string | null
  mime: string
  is_pdf: boolean
  size: number
  page_count: number | null
  current_version: number
  starred: boolean
  tags: string[]
  created: string
  updated: string
  last_opened: string | null
  trashed_at: string | null
  sha256: string
  /** False when the stored file was lost (kept on a server's ephemeral disk before cloud storage). */
  available?: boolean
  /** Only on import / upload responses. */
  deduplicated?: boolean
}

export interface LibraryFolder {
  id: string
  name: string
  parent_id: string | null
  created: string
  trashed_at: string | null
  document_count: number
  folder_count: number
}

export interface LibraryVersion {
  version: number
  size: number
  sha256: string
  created: string
  note: string
  source: string
  current: boolean
}

export interface LibraryUsage {
  bytes_used: number
  quota_bytes: number
  documents: number
  trashed_documents: number
  tier: string
}

export interface DocPage {
  items: LibraryDoc[]
  total: number
  page: number
  page_size: number
}

export type SortKey = 'name' | 'updated' | 'size' | 'opened' | 'created'
export type BulkAction = 'move' | 'star' | 'unstar' | 'trash' | 'restore' | 'delete'

export interface SaveOptions {
  folderId?: string | null
  name?: string
  note?: string
  tags?: string[]
  /** Return the existing document when identical bytes are already in the library. */
  dedupe?: boolean
  /** 'upload' (default), 'tool:<id>', 'share', 'esign' ... */
  source?: string
}

export function errorMessage(e: unknown): string {
  if (e instanceof ApiError || e instanceof Error) return e.message
  return String(e)
}

// ---- stable helpers for other features ----------------------------------------------------------

export function saveToLibrary(fileId: string, opts: SaveOptions = {}): Promise<LibraryDoc> {
  return sendJson<LibraryDoc>('POST', `${P}/documents/import`, {
    file_id: fileId,
    folder_id: opts.folderId ?? null,
    name: opts.name,
    note: opts.note ?? '',
    tags: opts.tags ?? [],
    dedupe: opts.dedupe ?? false,
    source: opts.source ?? 'upload',
  })
}

export function saveVersion(docId: string, fileId: string, note = '', source = 'save') {
  return sendJson<{ version: LibraryVersion; document: LibraryDoc }>('POST', `${P}/documents/${docId}/versions`, { file_id: fileId, note, source })
}

export function listRecent(limit = 20): Promise<LibraryDoc[]> {
  return getJson<LibraryDoc[]>(`${P}/recent?limit=${limit}`)
}

/** Copy a document version into the upload store. `track: false` keeps it out of Recent (thumbnails). */
export function openDocument(docId: string, opts: { version?: number; track?: boolean } = {}): Promise<FileOut> {
  const q = new URLSearchParams()
  if (opts.version) q.set('version', String(opts.version))
  if (opts.track === false) q.set('track', 'false')
  const qs = q.toString()
  return sendJson<FileOut>('POST', `${P}/documents/${docId}/open${qs ? `?${qs}` : ''}`)
}

export function viewerPath(file: FileOut | string, docId: string): string {
  const id = typeof file === 'string' ? file : file.file_id
  return `/view/${id}?library=${encodeURIComponent(docId)}`
}

// ---- documents ----------------------------------------------------------------------------------

export interface ListParams {
  folderId?: string | null // 'root' for the top level, undefined for everything
  q?: string
  starred?: boolean
  trashed?: boolean
  sort?: SortKey
  order?: 'asc' | 'desc'
  page?: number
  pageSize?: number
}

function listQuery(p: ListParams): URLSearchParams {
  const q = new URLSearchParams()
  if (p.folderId) q.set('folder_id', p.folderId)
  if (p.q) q.set('q', p.q)
  if (p.starred !== undefined) q.set('starred', String(p.starred))
  if (p.trashed) q.set('trashed', 'true')
  if (p.sort) q.set('sort', p.sort)
  if (p.order) q.set('order', p.order)
  q.set('page', String(p.page ?? 1))
  q.set('page_size', String(p.pageSize ?? 60))
  return q
}

export function listDocuments(p: ListParams = {}): Promise<DocPage> {
  return getJson<DocPage>(`${P}/documents?${listQuery(p)}`)
}

export const getDocument = (id: string) => getJson<LibraryDoc>(`${P}/documents/${id}`)
export const patchDocument = (id: string, body: Partial<Pick<LibraryDoc, 'name' | 'folder_id' | 'starred' | 'tags'>>) =>
  sendJson<LibraryDoc>('PATCH', `${P}/documents/${id}`, body)
export const copyDocument = (id: string, folderId?: string | null) =>
  sendJson<LibraryDoc>('POST', `${P}/documents/${id}/copy`, folderId === undefined ? {} : { folder_id: folderId })
export const trashDocument = (id: string) => sendJson<LibraryDoc>('DELETE', `${P}/documents/${id}`)
export const restoreDocument = (id: string) => sendJson<LibraryDoc>('POST', `${P}/documents/${id}/restore`)
export const deleteDocumentPermanently = (id: string) => sendJson<{ deleted: boolean }>('DELETE', `${P}/documents/${id}/permanent`)
export const bulkDocuments = (ids: string[], action: BulkAction, folderId?: string | null) =>
  sendJson<{ updated: number; ids: string[]; missing: string[] }>('POST', `${P}/documents/bulk`, { ids, action, folder_id: folderId ?? null })
export const emptyTrash = () => sendJson<{ deleted: number }>('POST', `${P}/trash/empty`)
export const getUsage = () => getJson<LibraryUsage>(`${P}/usage`)
export const listVersions = (id: string) => getJson<LibraryVersion[]>(`${P}/documents/${id}/versions`)
export const restoreVersion = (id: string, version: number) =>
  sendJson<{ version: LibraryVersion; document: LibraryDoc }>('POST', `${P}/documents/${id}/versions/${version}/restore`)

/** Upload local files straight into the library (through the store, so progress is reported). */
export async function uploadToLibrary(files: File[], folderId: string | null, onProgress?: (frac: number) => void): Promise<LibraryDoc[]> {
  const stored = await uploadFiles(files, onProgress)
  const out: LibraryDoc[] = []
  for (const f of stored) out.push(await saveToLibrary(f.file_id, { folderId, source: 'upload' }))
  return out
}

/** Download a version with the bearer token (a plain link would not carry it). */
export async function downloadDocument(doc: Pick<LibraryDoc, 'id' | 'name'>, version?: number): Promise<void> {
  const res = await apiFetch(`${P}/documents/${doc.id}/download${version ? `?version=${version}` : ''}`)
  if (!res.ok) {
    let body: unknown = null
    try {
      body = await res.json()
    } catch {
      /* not JSON */
    }
    const detail = body && typeof body === 'object' && 'detail' in body ? (body as { detail: unknown }).detail : null
    const msg = typeof detail === 'string' ? detail : detail && typeof detail === 'object' && 'message' in detail ? String((detail as { message: unknown }).message) : translate('lib.libraryClient.downloadFailedStatus', { status: res.status })
    throw new ApiError(res.status, msg)
  }
  const blob = await res.blob()
  const url = URL.createObjectURL(blob)
  const a = document.createElement('a')
  a.href = url
  const cd = res.headers.get('content-disposition') ?? ''
  const m = /filename\*=UTF-8''([^;]+)|filename="?([^";]+)"?/i.exec(cd)
  a.download = m ? decodeURIComponent(m[1] ?? m[2]) : doc.name
  document.body.appendChild(a)
  a.click()
  a.remove()
  window.setTimeout(() => URL.revokeObjectURL(url), 10_000)
}

// ---- folders ------------------------------------------------------------------------------------

export function listFolders(opts: { parentId?: string | null; trashed?: boolean } = {}): Promise<LibraryFolder[]> {
  const q = new URLSearchParams()
  if (opts.parentId) q.set('parent_id', opts.parentId)
  if (opts.trashed) q.set('trashed', 'true')
  const qs = q.toString()
  return getJson<LibraryFolder[]>(`${P}/folders${qs ? `?${qs}` : ''}`)
}
export const createFolder = (name: string, parentId: string | null) => sendJson<LibraryFolder>('POST', `${P}/folders`, { name, parent_id: parentId })
export const patchFolder = (id: string, body: { name?: string; parent_id?: string | null }) => sendJson<LibraryFolder>('PATCH', `${P}/folders/${id}`, body)
export const trashFolder = (id: string) => sendJson<{ documents: number }>('DELETE', `${P}/folders/${id}`)
export const restoreFolder = (id: string) => sendJson<LibraryFolder>('POST', `${P}/folders/${id}/restore`)
export const deleteFolderPermanently = (id: string) => sendJson<{ deleted: boolean }>('DELETE', `${P}/folders/${id}/permanent`)
export const folderPath = (id: string) => getJson<{ id: string; name: string }[]>(`${P}/folders/${id}/path`)

// ---- sidebar section registry -------------------------------------------------------------------

export interface LibrarySectionProps {
  /** Open a store file in the viewer (optionally tied to a library document). */
  openFile: (file: FileOut, docId?: string) => void
}

export interface LibrarySection {
  id: string
  label: string
  icon: ComponentType<{ size?: number | string; className?: string }>
  Component: ComponentType<LibrarySectionProps>
  /** Lower comes first (default 100). */
  order?: number
}

let sections: LibrarySection[] = []
const listeners = new Set<() => void>()

/** Add (or replace, by id) a sidebar section on the Library page. Returns an unregister function. */
export function registerLibrarySection(section: LibrarySection): () => void {
  sections = [...sections.filter((s) => s.id !== section.id), section].sort((a, b) => (a.order ?? 100) - (b.order ?? 100))
  listeners.forEach((l) => l())
  return () => {
    sections = sections.filter((s) => s !== section)
    listeners.forEach((l) => l())
  }
}

export function useLibrarySections(): LibrarySection[] {
  return useSyncExternalStore(
    (cb) => {
      listeners.add(cb)
      return () => listeners.delete(cb)
    },
    () => sections,
    () => sections,
  )
}

/** Render a registered section's icon (helper for non-JSX callers). */
export function sectionIcon(section: LibrarySection, size = 16) {
  return createElement(section.icon, { size })
}


// ---- remote AM PDF Editor server ------------------------------------------------------------------------

export interface RemoteLibrary {
  /** Origin (and optional path prefix) of the other AM PDF Editor server, e.g. https://folio.example.com */
  baseUrl: string
  /** Bearer token (an API key) for that server; omit for a server without accounts. */
  token?: string
  /** 'desktop' when the desktop app holds the connection (the token stays in the main process). */
  via?: 'desktop' | 'direct'
  user?: DesktopServerInfo['user']
}

let remote: RemoteLibrary | null = null
const remoteListeners = new Set<() => void>()

function emitRemote() {
  remoteListeners.forEach((l) => l())
}

/** Use another server's library for the remote* helpers (null = none). http(s) only. */
export function setRemoteLibrary(r: RemoteLibrary | null): void {
  if (r) {
    const u = new URL(r.baseUrl)
    if (u.protocol !== 'https:' && u.protocol !== 'http:') throw new Error(translate('lib.libraryClient.onlyHttpSServersAre'))
    remote = { ...r, baseUrl: `${u.origin}${u.pathname.replace(/\/+$/, '')}`, via: r.via ?? 'direct' }
  } else {
    remote = null
  }
  emitRemote()
}

export function getRemoteLibrary(): RemoteLibrary | null {
  return remote
}

let desktopWatch: (() => void) | null = null

/**
 * Ask the desktop app whether it is connected to a server and keep following it. Resolves the
 * remote library (or null). Safe to call in the browser: it does nothing there.
 */
export async function detectRemoteLibrary(): Promise<RemoteLibrary | null> {
  const b = desktopBridge()
  if (!b?.server) return remote
  const apply = (info: DesktopServerInfo | null) => {
    if (info?.connected && info.url) setRemoteLibrary({ baseUrl: info.url, via: 'desktop', user: info.user })
    else if (remote?.via === 'desktop') setRemoteLibrary(null)
  }
  try {
    apply(await b.server.info())
  } catch {
    /* older desktop build */
  }
  if (!desktopWatch) desktopWatch = b.server.onChange((info) => apply(info))
  return remote
}

export function useRemoteLibrary(): RemoteLibrary | null {
  return useSyncExternalStore(
    (cb) => {
      remoteListeners.add(cb)
      return () => remoteListeners.delete(cb)
    },
    () => remote,
    () => remote,
  )
}

async function remoteGet<T>(path: string): Promise<T> {
  const r = remote
  if (!r) throw new ApiError(400, 'No AM PDF Editor server is connected.')
  if (r.via === 'desktop') {
    const b = desktopBridge()
    if (!b?.server) throw new ApiError(400, 'The desktop connection is not available.')
    return b.server.request<T>(path)
  }
  const res = await fetch(`${r.baseUrl}${path}`, {
    headers: { Accept: 'application/json', ...(r.token ? { Authorization: `Bearer ${r.token}` } : {}) },
    credentials: 'omit',
    redirect: 'error',
  })
  if (!res.ok) {
    let msg = translate('lib.libraryClient.httpStatus', { status: res.status })
    try {
      const body = (await res.json()) as { detail?: unknown }
      const d = body.detail
      msg = typeof d === 'string' ? d : d && typeof d === 'object' && 'message' in d ? String((d as { message: unknown }).message) : msg
    } catch {
      /* not JSON */
    }
    throw new ApiError(res.status, msg)
  }
  return (await res.json()) as T
}

/** List the remote server's library (same parameters as listDocuments). */
export function listRemoteDocuments(p: ListParams = {}): Promise<DocPage> {
  return remoteGet<DocPage>(`${P}/documents?${listQuery(p)}`)
}

/** Copy a remote library document into this app's store, ready for the viewer and tools. */
export async function openRemoteDocument(docId: string): Promise<FileOut> {
  const r = remote
  if (!r) throw new ApiError(400, 'No AM PDF Editor server is connected.')
  if (r.via === 'desktop') {
    const b = desktopBridge()
    if (!b?.server) throw new ApiError(400, 'The desktop connection is not available.')
    return (await b.server.openDocument(docId)) as unknown as FileOut
  }
  const meta = await remoteGet<LibraryDoc>(`${P}/documents/${encodeURIComponent(docId)}`)
  const res = await fetch(`${r.baseUrl}${P}/documents/${encodeURIComponent(docId)}/download`, {
    headers: r.token ? { Authorization: `Bearer ${r.token}` } : {},
    credentials: 'omit',
    redirect: 'error',
  })
  if (!res.ok) throw new ApiError(res.status, `Download failed (${res.status})`)
  const blob = await res.blob()
  const [out] = await uploadFiles([new File([blob], meta.name, { type: meta.mime })])
  return out
}

// ---- "AM PDF Editor server" Library section (desktop only) ----------------------------------------------
//
// When the desktop app has a server bridge, the Library page gets a "AM PDF Editor server" section: the
// connection, the sync status with a "Sync now" button, Connect/Disconnect, and the connected
// server's documents (opened through openRemoteDocument). In the browser nothing is registered.

const h = createElement

function fmtWhen(iso: string | null | undefined): string {
  if (!iso) return 'never'
  const d = new Date(iso)
  return Number.isNaN(d.getTime()) ? 'never' : d.toLocaleString()
}

/** One line describing the desktop's library sync (exported for tests). */
export function syncSummary(s: DesktopSyncStatus | null | undefined): string {
  if (!s) return ''
  if (s.state === 'running') return s.message || translate('lib.libraryClient.syncing')
  if (s.state === 'error') return translate('lib.libraryClient.lastSyncFailedMessage', { message: s.message ?? translate('lib.libraryClient.unknownError') })
  const r = s.lastResult
  if (!r) return s.lastRun ? translate('lib.libraryClient.lastSyncedWhen', { when: fmtWhen(s.lastRun) }) : translate('lib.libraryClient.notSyncedYet')
  const parts = [
    r.upload ? `${r.upload} uploaded` : '',
    r.version ? `${r.version} new version${r.version === 1 ? '' : 's'}` : '',
    r.conflict ? `${r.conflict} conflict${r.conflict === 1 ? '' : 's'} (both copies kept)` : '',
  ].filter(Boolean)
  const failed = r.errors.length ? `, ${r.errors.length} failed` : ''
  return translate('lib.libraryClient.lastSyncedWhenValueFailed', { when: fmtWhen(s.lastRun), value: parts.length ? parts.join(', ') : translate('lib.libraryClient.everythingUpToDate'), failed })
}

function ServerSection({ openFile }: LibrarySectionProps) {
  const tr = useT()
  const remoteLib = useRemoteLibrary()
  const [info, setInfo] = useState<DesktopServerInfo | null>(null)
  const [sync, setSync] = useState<DesktopSyncStatus | null>(null)
  const [docs, setDocs] = useState<DocPage | null>(null)
  const [q, setQ] = useState('')
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState<string | null>(null)
  const bridge = desktopBridge()

  useEffect(() => {
    let alive = true
    void detectRemoteLibrary()
    bridge?.server?.info().then(
      (i) => {
        if (!alive) return
        setInfo(i)
        setSync(i.sync)
      },
      () => undefined,
    )
    const offInfo = bridge?.server?.onChange((i) => {
      setInfo(i)
      setSync(i.sync)
    })
    const offSync = bridge?.sync?.onStatus((s) => setSync(s))
    return () => {
      alive = false
      offInfo?.()
      offSync?.()
    }
  }, [bridge])

  const connected = !!info?.connected && !!remoteLib
  const lastRun = sync?.lastRun

  useEffect(() => {
    if (!connected) return
    let alive = true
    const t = setTimeout(
      () => {
        setLoading(true)
        setError(null)
        listRemoteDocuments({ q: q.trim() || undefined, sort: 'updated', pageSize: 100 })
          .then((d) => {
            if (alive) setDocs(d)
          })
          .catch((e) => {
            if (alive) setError(errorMessage(e))
          })
          .finally(() => {
            if (alive) setLoading(false)
          })
      },
      q ? 250 : 0,
    )
    return () => {
      alive = false
      clearTimeout(t)
    }
  }, [connected, q, lastRun])

  const run = async (key: string, fn: () => Promise<unknown>) => {
    setBusy(key)
    setError(null)
    try {
      await fn()
    } catch (e) {
      setError(errorMessage(e))
    } finally {
      setBusy(null)
    }
  }

  const card = 'rounded-xl border border-border bg-surface p-4'
  const actions = connected
    ? [
        h(
          Button,
          {
            key: 'sync',
            size: 'sm',
            loading: busy === 'sync' || sync?.state === 'running',
            disabled: !bridge?.sync,
            onClick: () => run('sync', async () => bridge?.sync?.run()),
          },
          h(RefreshCw, { 'aria-hidden': true }),
          'Sync now',
        ),
        h(
          Button,
          { key: 'disc', size: 'sm', variant: 'secondary', loading: busy === 'disc', onClick: () => run('disc', async () => bridge?.server?.disconnect()) },
          h(Unplug, { 'aria-hidden': true }),
          'Disconnect',
        ),
      ]
    : [
        h(
          Button,
          { key: 'conn', size: 'sm', onClick: () => run('conn', async () => bridge?.server?.openConnectWindow()) },
          h(Plug, { 'aria-hidden': true }),
          'Connect to AM PDF Editor server…',
        ),
      ]

  const header = h(
    'div',
    { className: `${card} flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between` },
    h(
      'div',
      { className: 'flex min-w-0 items-start gap-3' },
      h(Server, { size: 20, className: 'mt-0.5 shrink-0 text-muted', 'aria-hidden': true }),
      h(
        'div',
        { className: 'min-w-0' },
        h('p', { className: 'font-medium text-fg' }, connected ? 'Connected to an AM PDF Editor server' : 'Not connected'),
        h(
          'p',
          { className: 'truncate text-sm text-muted', title: info?.url ?? undefined },
          connected
            ? `${info?.url ?? ''}${info?.user ? ` · ${info.user.name || info.user.email}` : ''}`
            : 'Connect this app to your AM PDF Editor server to sync your library across devices.',
        ),
        connected ? h('p', { className: 'mt-1 text-sm text-muted', role: 'status', 'aria-live': 'polite' }, syncSummary(sync)) : null,
      ),
    ),
    h('div', { className: 'flex shrink-0 flex-wrap gap-2' }, ...actions),
  )

  const errorBox = error
    ? h(
        'p',
        {
          role: 'alert',
          className:
            'rounded-lg border border-red-300 bg-red-50 px-3 py-2 text-sm text-red-800 dark:border-red-800 dark:bg-red-950/40 dark:text-red-200',
        },
        error,
      )
    : null

  let body = null
  if (connected) {
    const items = docs?.items ?? []
    const list =
      loading && !docs
        ? h('p', { className: 'py-6 text-center text-sm text-muted' }, 'Loading…')
        : items.length === 0
          ? h(
              'p',
              { className: 'py-6 text-center text-sm text-muted' },
              q ? 'No documents match your search.' : 'The server library is empty. Sync to upload your local documents.',
            )
          : h(
              'ul',
              { className: 'divide-y divide-border' },
              ...items.map((d) =>
                h(
                  'li',
                  { key: d.id, className: 'flex items-center gap-3 py-2' },
                  h(FileText, { size: 16, className: 'shrink-0 text-muted', 'aria-hidden': true }),
                  h('span', { className: 'min-w-0 flex-1 truncate text-sm text-fg', title: d.name }, d.name),
                  h('span', { className: 'hidden shrink-0 text-xs text-muted sm:inline' }, fmtWhen(d.updated)),
                  h(
                    Button,
                    {
                      size: 'xs',
                      variant: 'ghost',
                      loading: busy === `open:${d.id}`,
                      'aria-label': `Open ${d.name}`,
                      onClick: () => run(`open:${d.id}`, async () => openFile(await openRemoteDocument(d.id))),
                    },
                    'Open',
                  ),
                ),
              ),
            )
    body = h(
      'div',
      { className: card },
      h(
        'div',
        { className: 'mb-3 flex flex-wrap items-center justify-between gap-3' },
        h('h2', { className: 'text-sm font-semibold text-fg' }, docs ? `On the server (${docs.total})` : 'On the server'),
        h('input', {
          type: 'search',
          value: q,
          onChange: (e: ChangeEvent<HTMLInputElement>) => setQ(e.target.value),
          placeholder: tr('lib.libraryClient.searchTheServerLibrary'),
          'aria-label': 'Search the server library',
          className:
            'h-8 w-56 max-w-full rounded-lg border border-border bg-surface px-2.5 text-sm text-fg placeholder:text-muted focus:outline-none focus-visible:ring-2 focus-visible:ring-brand-500',
        }),
      ),
      list,
    )
  }
  return h('div', { className: 'flex flex-col gap-4' }, header, errorBox, body)
}

if (desktopBridge()?.server) {
  registerLibrarySection({ id: 'folio-server', get label() { return translate('lib.libraryClient.folioServer') }, icon: Server, Component: ServerSection, order: 90 })
  void detectRemoteLibrary()
}
