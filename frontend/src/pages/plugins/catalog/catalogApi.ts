/** Typed client for /api/catalog (see backend/app/tools/catalog.py). */
import { ApiError, getJson, runTool, sendJson, type FileOut, type ToolResult } from '../../../lib/api'
import { translate } from '../../../lib/i18n'

export function errorMessage(e: unknown): string {
  if (e instanceof ApiError || e instanceof Error) return e.message
  return String(e)
}

export type Scope = 'text' | 'comments' | 'bookmarks' | 'fields' | 'metadata' | 'attachments' | 'tags' | 'signatures' | 'custom' | 'xmp'

export const SCOPES: { value: Scope; label: string }[] = [
  { value: 'text', get label() { return translate('catalog.catalogApi.pageText') } },
  { value: 'comments', get label() { return translate('common.comments') } },
  { value: 'bookmarks', get label() { return translate('common.bookmarks') } },
  { value: 'fields', get label() { return translate('catalog.catalogApi.formFields') } },
  { value: 'metadata', get label() { return translate('common.metadata') } },
  { value: 'attachments', get label() { return translate('common.attachments') } },
  { value: 'tags', get label() { return translate('catalog.catalogApi.tagsAltText') } },
  { value: 'signatures', get label() { return translate('common.signatures') } },
  { value: 'custom', get label() { return translate('catalog.catalogApi.customImageMetadata') } },
  { value: 'xmp', label: 'XMP' },
]

export interface IndexOptions {
  include_comments: boolean
  include_bookmarks: boolean
  include_form_fields: boolean
  include_metadata: boolean
  include_attachments_names: boolean
  include_tags: boolean
  include_signatures: boolean
  include_custom_metadata: boolean
  include_xmp: boolean
  stemming: 'porter' | 'none'
  stop_words: boolean
  ocr_missing_text: boolean
}

export const DEFAULT_OPTIONS: IndexOptions = {
  include_comments: true,
  include_bookmarks: true,
  include_form_fields: true,
  include_metadata: true,
  include_attachments_names: true,
  include_tags: true,
  include_signatures: true,
  include_custom_metadata: true,
  include_xmp: true,
  stemming: 'porter',
  stop_words: false,
  ocr_missing_text: false,
}

export interface CatalogIndex {
  id: string
  name: string
  description: string
  options: IndexOptions
  doc_count: number
  page_count: number
  deleted_count: number
  size_bytes: number
  needs_rebuild: boolean
  created: string | null
  updated: string | null
  built: string | null
}

export interface CatalogDoc {
  doc_id: string
  name: string
  pages: number
  size: number
  title: string | null
  author: string | null
  created: string | null
  modified: string | null
  added: string | null
  indexed: string | null
  segments: number
  text_pages: number
  encrypted: boolean
  status: 'ok' | 'removed' | 'needs_password' | 'error' | (string & {})
  note: string
  checksum: string
}

export interface IndexStats {
  index: CatalogIndex
  segments: Record<Scope, number>
  database_bytes: number
  documents: CatalogDoc[]
}

export interface SearchHit {
  page: number | null
  scope: Scope
  snippet: string
  author: string | null
  score: number
}

export interface SearchResultDoc {
  doc_id: string
  index_id: string
  index_name: string
  name: string
  title: string | null
  author: string | null
  modified: string | null
  pages: number
  score: number
  relevance: number
  total_hits: number
  hits: SearchHit[]
}

export interface SearchResponse {
  results: SearchResultDoc[]
  total_docs: number
  total_hits: number
  page: number
  page_size: number
  pages: number
  query: string
  warnings: string[]
  took_ms: number
  indexes_searched: number
}

export interface SearchFilters {
  author?: string
  modified_after?: string
  modified_before?: string
  title_contains?: string
}

export interface SearchBody {
  index_ids: string[] | 'all'
  q: string
  scope: Scope[]
  filters: SearchFilters
  match_case: boolean
  whole_words: boolean
  proximity: number
  page: number
  page_size: number
  sort: 'relevance' | 'name' | 'modified'
}

export interface OpenDocResponse {
  file: FileOut
  doc_id: string
  name: string
  page: number
  viewer_url: string
}

const BASE = '/api/catalog'

export const listIndexes = () => getJson<{ indexes: CatalogIndex[] }>(`${BASE}/indexes`).then((r) => r.indexes)
export const getIndex = (id: string) => getJson<IndexStats>(`${BASE}/indexes/${id}`)
export const createIndex = (body: { name: string; description: string; options: IndexOptions }) =>
  sendJson<{ index: CatalogIndex }>('POST', `${BASE}/indexes`, body).then((r) => r.index)
export const updateIndex = (id: string, body: { name?: string; description?: string; options?: IndexOptions }) =>
  sendJson<{ index: CatalogIndex; warnings: string[] }>('PUT', `${BASE}/indexes/${id}`, body)
export const deleteIndex = (id: string) => sendJson<{ deleted: string }>('DELETE', `${BASE}/indexes/${id}`)
export const removeDocs = (id: string, docIds: string[]) =>
  sendJson<{ index: CatalogIndex; removed: number }>('POST', `${BASE}/indexes/${id}/remove`, { doc_ids: docIds })
export const purgeIndex = (id: string) =>
  sendJson<{ index: CatalogIndex; purged: number; database_bytes_before: number; database_bytes_after: number }>('POST', `${BASE}/indexes/${id}/purge`)

type Progress = (frac: number, message: string) => void

export const addFiles = (id: string, fileIds: string[], password: string | undefined, onProgress?: Progress): Promise<ToolResult> =>
  runTool(`${BASE}/indexes/${id}/add`, { file_ids: fileIds, password: password || undefined }, onProgress)
export const updateFiles = (id: string, fileIds: string[], password: string | undefined, onProgress?: Progress): Promise<ToolResult> =>
  runTool(`${BASE}/indexes/${id}/update`, { file_ids: fileIds, password: password || undefined }, onProgress)
export const rebuildIndex = (id: string, password: string | undefined, onProgress?: Progress): Promise<ToolResult> =>
  runTool(`${BASE}/indexes/${id}/rebuild`, { password: password || undefined }, onProgress)

export const search = (body: SearchBody) => sendJson<SearchResponse>('POST', `${BASE}/search`, body)
export const exportSearch = (body: SearchBody) => runTool(`${BASE}/search/export`, body)
export const openDocument = (docId: string, page: number | null) =>
  getJson<OpenDocResponse>(`${BASE}/documents/${docId}/download${page ? `?page=${page}` : ''}`)
