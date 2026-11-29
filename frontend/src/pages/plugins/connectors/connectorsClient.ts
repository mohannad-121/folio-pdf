/**
 * Client for the cloud storage connectors API (backend/app/tools/connectors.py, prefix /api/connectors).
 * Tokens never reach the browser: every call goes through the AM PDF Editor backend.
 */
import { ApiError, getJson, sendJson, type FileOut } from '../../../lib/api'
import { translate } from '../../../lib/i18n'

export type ProviderId = 'google' | 'dropbox' | 'onedrive' | 'box'

export interface CloudProvider {
  id: ProviderId
  name: string
  configured: boolean
  connected: boolean
  needs_reconnect: boolean
  account_email: string | null
  account_name: string | null
  connected_at: string | null
  redirect_uri: string
  env_vars: string[]
  console_url: string
}

export interface ProvidersResponse {
  login_required: boolean
  providers: CloudProvider[]
}

export type CloudItemIcon = 'folder' | 'pdf' | 'doc' | 'sheet' | 'slides' | 'image' | 'text' | 'file' | 'site' | 'drive'

export interface CloudItem {
  id: string
  name: string
  kind: 'folder' | 'file'
  mime: string | null
  size: number | null
  modified: string | null
  path: string | null
  icon: CloudItemIcon | string
  web_url: string | null
  /** A native Google Doc/Sheet/Slides file: imported as PDF. */
  exportable: boolean
}

export interface CloudListing {
  folder_id: string
  folder: CloudItem | null
  items: CloudItem[]
  next_page_token: string | null
}

export interface ImportResult {
  files: FileOut[]
  errors: { item_id: string; message: string }[]
  library: { saved: boolean; count: number; documents: string[]; reason: string | null } | null
}

export interface ExportResult {
  provider: ProviderId
  item: CloudItem
}

export type ListFilter = 'pdf' | 'all'
export type ConflictMode = 'rename' | 'overwrite'

const BASE = '/api/connectors'

export function listProviders(): Promise<ProvidersResponse> {
  return getJson<ProvidersResponse>(`${BASE}/providers`)
}

/**
 * Start the OAuth flow. Returns the provider's consent URL; navigate the current window there
 * (the state cookie is bound to this browser). `returnPath` is where the callback lands afterwards.
 */
export async function authorizeUrl(provider: ProviderId, returnPath = '/connectors'): Promise<string> {
  const q = new URLSearchParams({ return_to: window.location.origin, return_path: returnPath })
  const res = await getJson<{ url: string }>(`${BASE}/${provider}/authorize?${q}`)
  return res.url
}

/**
 * Start the OAuth flow for a consent screen shown in another browser (the desktop app opens the
 * system browser). Poll `flowStatus` with the returned `flowId` until it is no longer pending.
 */
export async function authorizeExternal(provider: ProviderId): Promise<{ url: string; flowId: string }> {
  const res = await getJson<{ url: string; flow_id: string }>(`${BASE}/${provider}/authorize?mode=external`)
  return { url: res.url, flowId: res.flow_id }
}

export interface FlowStatus {
  status: 'pending' | 'connected' | 'error'
  error: string | null
}

export function flowStatus(provider: ProviderId, flowId: string): Promise<FlowStatus> {
  return getJson<FlowStatus>(`${BASE}/${provider}/flow/${encodeURIComponent(flowId)}`)
}

/** Files the viewer can open directly: PDFs, and Google Docs/Sheets/Slides (imported as PDF). */
export function opensInViewer(item: CloudItem): boolean {
  if (item.kind !== 'file') return false
  if (item.exportable) return true
  return item.icon === 'pdf' || item.mime === 'application/pdf' || /\.pdf$/i.test(item.name)
}

/** The tool that turns an imported non-PDF file into a PDF, by extension. */
export function conversionToolFor(name: string): string | null {
  const ext = name.toLowerCase().split('.').pop() ?? ''
  if (['doc', 'docx', 'odt', 'rtf'].includes(ext)) return 'word-to-pdf'
  if (['xls', 'xlsx', 'ods', 'csv'].includes(ext)) return 'excel-to-pdf'
  if (['ppt', 'pptx', 'odp'].includes(ext)) return 'powerpoint-to-pdf'
  if (['png', 'jpg', 'jpeg', 'gif', 'bmp', 'tif', 'tiff', 'webp', 'heic'].includes(ext)) return 'images-to-pdf'
  if (['html', 'htm'].includes(ext)) return 'html-to-pdf'
  if (['txt', 'md'].includes(ext)) return 'text-to-pdf'
  return null
}

export function disconnect(provider: ProviderId): Promise<{ ok: boolean; revoked: boolean }> {
  return sendJson('DELETE', `${BASE}/${provider}`)
}

export function listFolder(
  provider: ProviderId,
  opts: { folderId?: string; q?: string; pageToken?: string | null; filter?: ListFilter } = {},
): Promise<CloudListing> {
  const q = new URLSearchParams()
  if (opts.folderId) q.set('folder_id', opts.folderId)
  if (opts.q) q.set('q', opts.q)
  if (opts.pageToken) q.set('page_token', opts.pageToken)
  q.set('filter', opts.filter ?? 'pdf')
  return getJson<CloudListing>(`${BASE}/${provider}/list?${q}`)
}

export function importItems(provider: ProviderId, itemIds: string[], saveToLibrary = false): Promise<ImportResult> {
  return sendJson('POST', `${BASE}/${provider}/import`, { item_ids: itemIds, save_to_library: saveToLibrary })
}

export function exportFile(
  provider: ProviderId,
  body: { file_id: string; folder_id: string; name?: string; conflict?: ConflictMode },
): Promise<ExportResult> {
  return sendJson('POST', `${BASE}/${provider}/export`, body)
}

/** Readable message for any thrown value. */
export function errorMessage(e: unknown): string {
  if (e instanceof ApiError) return e.message
  if (e instanceof Error) return e.message
  return String(e)
}

export function errorCode(e: unknown): string | undefined {
  return e instanceof ApiError ? e.code : undefined
}

/** Messages for the `?error=` the OAuth callback redirects back with. */
export function callbackErrorMessage(code: string): string {
  switch (code) {
    case 'access_denied':
      return translate('connectors.connectorsClient.accessWasNotGrantedConnect')
    case 'exchange_failed':
      return translate('connectors.connectorsClient.theProviderDidNotAccept')
    case 'not_configured':
      return translate('connectors.connectorsClient.thisProviderIsNotConfigured')
    case 'missing_code':
      return translate('connectors.connectorsClient.theSignInDidNot')
    default:
      return translate('connectors.connectorsClient.theProviderReportedAnError', { slice: code.replace(/[^a-z0-9_ -]/gi, '').slice(0, 40) })
  }
}

export function formatBytes(n: number | null | undefined): string {
  if (n == null) return ''
  if (n < 1024) return `${n} B`
  if (n < 1024 * 1024) return `${(n / 1024).toFixed(n < 10 * 1024 ? 1 : 0)} KB`
  if (n < 1024 * 1024 * 1024) return `${(n / (1024 * 1024)).toFixed(1)} MB`
  return `${(n / (1024 * 1024 * 1024)).toFixed(1)} GB`
}

export function formatDate(iso: string | null | undefined): string {
  if (!iso) return ''
  const d = new Date(iso)
  if (Number.isNaN(d.getTime())) return ''
  return d.toLocaleDateString(undefined, { year: 'numeric', month: 'short', day: 'numeric' })
}
