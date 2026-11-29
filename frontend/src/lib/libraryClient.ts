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
 */
import { createElement, useSyncExternalStore, type ComponentType } from 'react'
import { ApiError, apiFetch, getJson, sendJson, uploadFiles, type FileOut } from './api'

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

export function listDocuments(p: ListParams = {}): Promise<DocPage> {
  const q = new URLSearchParams()
  if (p.folderId) q.set('folder_id', p.folderId)
  if (p.q) q.set('q', p.q)
  if (p.starred !== undefined) q.set('starred', String(p.starred))
  if (p.trashed) q.set('trashed', 'true')
  if (p.sort) q.set('sort', p.sort)
  if (p.order) q.set('order', p.order)
  q.set('page', String(p.page ?? 1))
  q.set('page_size', String(p.pageSize ?? 60))
  return getJson<DocPage>(`${P}/documents?${q}`)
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
    const msg = typeof detail === 'string' ? detail : detail && typeof detail === 'object' && 'message' in detail ? String((detail as { message: unknown }).message) : `Download failed (${res.status})`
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
