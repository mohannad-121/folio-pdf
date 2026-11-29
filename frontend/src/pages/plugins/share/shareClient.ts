/**
 * Typed client for Sharing & shared review (/api/share, see backend/app/tools/share.py).
 *
 * Owner helpers (createLink, listLinks, patchLink, revokeLink, remind, linkActivity, ownerComments,
 * resolveComment, ownerReply, mergeComments, qrUrl, sharedWithMe) and the public reviewer client
 * (publicMeta, unlock, identify, listComments, addComment, ...). Public calls carry the unlock
 * session (X-Share-Session) and reviewer token (X-Share-Reviewer) from browser storage as headers
 * in addition to the cookies the server sets, so they also work where third-party cookies do not.
 */
import { API_BASE, ApiError, apiErrorFrom, apiFetch, getJson, sendJson, type FileOut } from '../../../lib/api'
import type { LibraryDoc } from '../../../lib/libraryClient'
import { translate } from '../../../lib/i18n'

const P = '/api/share'

export type Access = 'view' | 'comment' | 'edit-copy'
export type Audience = 'anyone-with-link' | 'invited-only' | 'signed-in'
export type CommentType = 'note' | 'highlight' | 'strikeout' | 'underline' | 'freetext' | 'ink'
export type ReviewerStatus = 'invited' | 'opened' | 'commented' | 'completed' | 'removed'

export interface Invite {
  id: string
  email: string
  url: string
  status: ReviewerStatus
  invited_at: string
  first_opened_at: string | null
  last_opened_at: string | null
  completed_at: string | null
  reminded_at: string | null
  reminders: number
  email_delivered: boolean
}

export interface LinkStats {
  opens: number
  viewers: number
  downloads: number
  prints: number
  comments: number
  open_comments: number
  reviewers: number
  completed: number
  last_activity: string | null
}

export interface ShareLink {
  id: string
  doc_id: string
  name: string
  document: LibraryDoc | null
  token: string
  url: string
  access: Access
  audience: Audience
  allow_download: boolean
  allow_print: boolean
  expires_at: string | null
  due_date: string | null
  has_password: boolean
  message: string
  notify_on_activity: boolean
  created: string
  updated: string
  revoked_at: string | null
  merged_at: string | null
  merged_version: number | null
  status: 'active' | 'expired' | 'revoked'
  invites: Invite[]
  stats: LinkStats
  /** Only on create / patch: the invitations sent by this call. */
  invitations?: { email: string; url: string; delivered: boolean }[]
  email_enabled?: boolean
}

export interface LinkInput {
  doc_id?: string
  file_id?: string
  access: Access
  allow_download: boolean
  allow_print: boolean
  expires_at: string | null
  password: string | null
  audience: Audience
  invitees: string[]
  message: string
  due_date: string | null
  notify_on_activity: boolean
}

export type LinkPatch = Partial<Omit<LinkInput, 'doc_id' | 'file_id' | 'invitees'>> & { add_invitees?: string[]; remove_invitees?: string[] }

export interface Geometry {
  rect?: [number, number, number, number]
  point?: [number, number]
  quads?: [number, number, number, number][]
  ink?: [number, number][][]
  width?: number
  text?: string
}

export interface ReviewComment {
  id: string
  parent_id: string | null
  page: number
  type: CommentType
  geometry: Geometry
  contents: string
  color: string
  author: string
  is_owner: boolean
  created: string
  updated: string
  resolved: boolean
  deleted: boolean
  mine: boolean
  email?: string
  /** PDF version this comment was merged into (null while pending). */
  merged_version?: number | null
  /** Owner views only: the author's email came from an invite or a signed-in account. */
  verified?: boolean
}

export interface ShareEvent {
  id: number
  kind: string
  actor: string
  email: string
  created: string
  data: Record<string, unknown>
}

export interface ReviewerRow {
  email: string
  name: string | null
  invited: boolean
  /** False when the reviewer only typed this email (not proven by an invite or an account). */
  verified: boolean
  invite_id: string | null
  reviewer_ids: string[]
  invited_at: string | null
  first_opened_at: string | null
  last_seen: string | null
  completed_at: string | null
  comments: number
  reminders: number
  status: ReviewerStatus
}

export interface Activity {
  link: ShareLink
  events: ShareEvent[]
  reviewers: ReviewerRow[]
}

export interface SharedWithMeItem {
  link_id: string
  name: string
  owner_name: string
  access: Access
  page_count: number | null
  due_date: string | null
  expires_at: string | null
  shared_at: string | null
  via: 'invited' | 'opened'
  url: string
  path: string
  completed: boolean
  updated: string | null
}

// ---- owner ---------------------------------------------------------------------------------------

export const createLink = (body: Partial<LinkInput>) => sendJson<ShareLink>('POST', `${P}/links`, body)
export function listLinks(opts: { docId?: string; fileId?: string } = {}): Promise<ShareLink[]> {
  const q = new URLSearchParams()
  if (opts.docId) q.set('doc_id', opts.docId)
  if (opts.fileId) q.set('file_id', opts.fileId)
  const qs = q.toString()
  return getJson<ShareLink[]>(`${P}/links${qs ? `?${qs}` : ''}`)
}
export const getLink = (id: string) => getJson<ShareLink>(`${P}/links/${id}`)
export const patchLink = (id: string, body: LinkPatch) => sendJson<ShareLink>('PATCH', `${P}/links/${id}`, body)
export const revokeLink = (id: string) => sendJson<{ revoked: boolean }>('DELETE', `${P}/links/${id}`)
export const remindReviewers = (id: string, message = '') =>
  sendJson<{ sent: number; results: { email: string; sent: boolean; delivered?: boolean; url: string; reason?: string }[]; email_enabled: boolean }>('POST', `${P}/links/${id}/remind`, { message })
export const linkActivity = (id: string) => getJson<Activity>(`${P}/links/${id}/activity`)
export const ownerComments = (id: string) => getJson<{ comments: ReviewComment[]; server_time: string }>(`${P}/links/${id}/comments`)
export const resolveComment = (id: string, cid: string, resolved = true) => sendJson<ReviewComment>('POST', `${P}/links/${id}/comments/${cid}/resolve`, { resolved })
export const ownerReply = (id: string, parentId: string, contents: string) => sendJson<ReviewComment>('POST', `${P}/links/${id}/comments`, { parent_id: parentId, contents })
export const mergeComments = (id: string) => sendJson<{ version: number; merged: number; skipped: number; document: LibraryDoc }>('POST', `${P}/links/${id}/merge`, {})
export const sharedWithMe = () => getJson<SharedWithMeItem[]>(`${P}/shared-with-me`)

/** QR code SVG as an object URL (the endpoint needs the bearer token, so it cannot be an <img src>). */
export async function qrObjectUrl(id: string, inviteId?: string): Promise<string> {
  const res = await apiFetch(`${P}/links/${id}/qr.svg${inviteId ? `?invite_id=${encodeURIComponent(inviteId)}` : ''}`)
  if (!res.ok) throw new ApiError(res.status, 'Could not create the QR code')
  return URL.createObjectURL(await res.blob())
}

// ---- public (reviewers) --------------------------------------------------------------------------

export interface PublicMeta {
  name: string
  owner_name: string
  access: Access
  audience: Audience
  permissions: { download: boolean; print: boolean; comment: boolean }
  comments_enabled: boolean
  due_date: string | null
  expires_at: string | null
  message: string
  page_count: number
  pages: { width: number; height: number }[]
  version: number
  updated: string
  reviewer: Reviewer | null
  identity: { email: string | null; name?: string; locked: boolean } | null
  completed: boolean
  is_owner: boolean
  has_password: boolean
}

export interface Reviewer {
  id: string
  name: string
  email: string
  verified?: boolean
  completed_at: string | null
}

export interface CommentInput {
  page: number
  type: CommentType
  rect?: number[]
  point?: number[]
  quads?: number[][]
  ink?: number[][][]
  width?: number
  contents?: string
  color?: string
  parent_id?: string
  name?: string
  email?: string
}

const store = {
  get(kind: 'session' | 'reviewer', token: string): string | null {
    try {
      return (kind === 'session' ? sessionStorage : localStorage).getItem(`folio.share.${kind}.${token}`)
    } catch {
      return null
    }
  },
  set(kind: 'session' | 'reviewer', token: string, value: string | null) {
    try {
      const s = kind === 'session' ? sessionStorage : localStorage
      if (value) s.setItem(`folio.share.${kind}.${token}`, value)
      else s.removeItem(`folio.share.${kind}.${token}`)
    } catch {
      /* storage blocked: cookies still work */
    }
  },
}

export function publicHeaders(token: string): Record<string, string> {
  const h: Record<string, string> = {}
  const s = store.get('session', token)
  const r = store.get('reviewer', token)
  if (s) h['X-Share-Session'] = s
  if (r) h['X-Share-Reviewer'] = r
  return h
}

async function pub<T>(token: string, method: 'GET' | 'POST' | 'PATCH' | 'DELETE', path: string, body?: unknown): Promise<T> {
  const headers: Record<string, string> = { Accept: 'application/json', ...publicHeaders(token) }
  if (body !== undefined) headers['Content-Type'] = 'application/json'
  const res = await apiFetch(`${P}/public/${encodeURIComponent(token)}${path}`, {
    method,
    headers,
    body: body === undefined ? undefined : JSON.stringify(body),
  })
  if (!res.ok) {
    let data: unknown = null
    try {
      data = await res.json()
    } catch {
      /* not JSON */
    }
    throw apiErrorFrom(res.status, data, res.statusText || `HTTP ${res.status}`)
  }
  return (await res.json()) as T
}

export const publicMeta = (token: string) => pub<PublicMeta>(token, 'GET', '')

/**
 * Copy the shared PDF into the visitor's own temporary files so it opens in the Folio editor
 * (needs download permission). The copy is marked origin 'share', so Protected View applies.
 */
export const openPublicCopy = (token: string) => pub<{ file: FileOut; origin: 'share' }>(token, 'POST', '/open')

export async function unlock(token: string, password: string): Promise<void> {
  const r = await pub<{ session: string | null }>(token, 'POST', '/unlock', { password })
  store.set('session', token, r.session)
}

export async function identify(token: string, name: string, email: string): Promise<Reviewer> {
  const r = await pub<{ reviewer: Reviewer; reviewer_token: string }>(token, 'POST', '/reviewers/me', { name, email })
  store.set('reviewer', token, r.reviewer_token)
  return r.reviewer
}

export const completeReview = (token: string) => pub<{ reviewer: Reviewer; completed: boolean }>(token, 'POST', '/reviewers/me/complete', {})

export interface CommentsPage {
  comments: ReviewComment[]
  server_time: string
  reviewers: { name: string; completed: boolean }[]
  version: number
}

export const listComments = (token: string, since?: string) => pub<CommentsPage>(token, 'GET', `/comments${since ? `?since=${encodeURIComponent(since)}` : ''}`)

export async function addComment(token: string, body: CommentInput): Promise<ReviewComment> {
  const r = await pub<ReviewComment & { reviewer_token?: string }>(token, 'POST', '/comments', body)
  if (r.reviewer_token) store.set('reviewer', token, r.reviewer_token)
  return r
}

export const editComment = (token: string, id: string, body: { contents?: string; color?: string }) => pub<ReviewComment>(token, 'PATCH', `/comments/${id}`, body)
export const deleteComment = (token: string, id: string) => pub<{ deleted: boolean }>(token, 'DELETE', `/comments/${id}`)
export const recordEvent = (token: string, kind: 'printed' | 'downloaded') => pub<{ recorded: boolean }>(token, 'POST', '/events', { kind })

/** Fetch a page render as an object URL (headers carry the unlock session). */
export async function pageImage(token: string, page: number, width: number, signal?: AbortSignal): Promise<string> {
  const res = await apiFetch(`${P}/public/${encodeURIComponent(token)}/pages/${page}/render?width=${Math.round(width)}`, { headers: publicHeaders(token), signal })
  if (!res.ok) throw new ApiError(res.status, 'This page could not be displayed')
  return URL.createObjectURL(await res.blob())
}

/** Fetch the current version as a Blob (for download / print). */
export async function fileBlob(token: string, download: boolean): Promise<{ blob: Blob; name: string }> {
  const res = await apiFetch(`${P}/public/${encodeURIComponent(token)}/file${download ? '?download=1' : ''}`, { headers: publicHeaders(token) })
  if (!res.ok) {
    let data: unknown = null
    try {
      data = await res.json()
    } catch {
      /* ignore */
    }
    throw apiErrorFrom(res.status, data, 'Download failed')
  }
  const cd = res.headers.get('content-disposition') ?? ''
  const m = /filename\*=UTF-8''([^;]+)|filename="?([^";]+)"?/i.exec(cd)
  return { blob: await res.blob(), name: m ? decodeURIComponent(m[1] ?? m[2]) : 'document.pdf' }
}

export const publicFileUrl = (token: string) => `${API_BASE}${P}/public/${encodeURIComponent(token)}/file`

// ---- formatting ----------------------------------------------------------------------------------

export function errorMessage(e: unknown): string {
  if (e instanceof ApiError || e instanceof Error) return e.message
  return String(e)
}

export function errorCode(e: unknown): string | undefined {
  return e instanceof ApiError ? e.code : undefined
}

export function fmtDate(iso: string | null | undefined, withTime = false): string {
  if (!iso) return ''
  const d = new Date(iso)
  if (Number.isNaN(d.getTime())) return ''
  return withTime ? d.toLocaleString(undefined, { dateStyle: 'medium', timeStyle: 'short' }) : d.toLocaleDateString(undefined, { dateStyle: 'medium' })
}

export function timeAgo(iso: string | null | undefined): string {
  if (!iso) return ''
  const s = (Date.now() - new Date(iso).getTime()) / 1000
  if (s < 45) return 'just now'
  if (s < 3600) return `${Math.round(s / 60)} min ago`
  if (s < 86400) return `${Math.round(s / 3600)} h ago`
  if (s < 86400 * 30) return `${Math.round(s / 86400)} d ago`
  return fmtDate(iso)
}

export const ACCESS_LABELS: Record<Access, string> = {
  get view() { return translate('share.shareClient.canView') },
  get comment() { return translate('share.shareClient.canComment') },
  get 'edit-copy'() { return translate('share.shareClient.canDownloadACopyTo') },
}

export const AUDIENCE_LABELS: Record<Audience, string> = {
  get 'anyone-with-link'() { return translate('share.shareClient.anyoneWithTheLink') },
  get 'invited-only'() { return translate('share.shareClient.onlyInvitedPeople') },
  get 'signed-in'() { return translate('share.shareClient.anyoneSignedIn') },
}

export const STATUS_LABELS: Record<ReviewerStatus, string> = {
  get invited() { return translate('share.shareClient.notOpened') },
  get opened() { return translate('common.opened') },
  get commented() { return translate('share.shareClient.commented') },
  get completed() { return translate('common.completed') },
  get removed() { return translate('share.shareClient.removed') },
}

export const EVENT_LABELS: Record<string, string> = {
  get shared() { return translate('share.shareClient.sharedTheDocument') },
  get opened() { return translate('share.shareClient.openedTheDocument') },
  get downloaded() { return translate('share.shareClient.downloadedACopy') },
  get printed() { return translate('share.shareClient.printed') },
  get commented() { return translate('share.shareClient.commented') },
  get completed() { return translate('share.shareClient.markedTheReviewComplete') },
  get reminded() { return translate('share.shareClient.sentAReminder') },
  get merged() { return translate('share.shareClient.mergedCommentsIntoThePdf') },
  get revoked() { return translate('share.shareClient.stoppedSharing') },
  get locked() { return translate('share.shareClient.linkLockedAfterWrongPasswords') },
}

/** `<input type="datetime-local">` value -> ISO (UTC), or null. */
export function localToIso(v: string): string | null {
  if (!v) return null
  const d = new Date(v)
  return Number.isNaN(d.getTime()) ? null : d.toISOString()
}

/** ISO -> `<input type="datetime-local">` value in local time. */
export function isoToLocal(iso: string | null | undefined): string {
  if (!iso) return ''
  const d = new Date(iso)
  if (Number.isNaN(d.getTime())) return ''
  const pad = (n: number) => String(n).padStart(2, '0')
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}T${pad(d.getHours())}:${pad(d.getMinutes())}`
}

export async function copyText(text: string): Promise<boolean> {
  try {
    await navigator.clipboard.writeText(text)
    return true
  } catch {
    return false
  }
}
