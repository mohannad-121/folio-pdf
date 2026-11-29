/**
 * Comments panel helpers: /api/comments calls, the reviewer name, local read state, filtering /
 * sorting / grouping of threads, and recording sound comments (MediaRecorder -> WAV).
 */
import { getJson, runTool, type ToolResult } from '../lib/api'
import { useAuth } from '../lib/auth'
import { hasMessage, type TFunction, translate } from '../lib/i18n'
import { loadPref, savePref } from './prefs'
import type { CommentItem, CommentTool, PointT, RectT, ReviewState } from './types'

// ---- API ---------------------------------------------------------------------------------------

export interface CommentsList {
  page_count: number
  comments: CommentItem[]
  totals: { comments: number; replies: number; unread: number }
}

function qs(password?: string): string {
  return password ? `?password=${encodeURIComponent(password)}` : ''
}

export function fetchComments(fileId: string, password?: string): Promise<CommentsList> {
  return getJson<CommentsList>(`/api/comments/${fileId}${qs(password)}`)
}

type Body = Record<string, unknown>
const post = (path: string) => (fileId: string, password: string | undefined, body: Body) => runTool(`/api/comments/${path}`, { file_id: fileId, password, ...body })

export const commentApi = {
  reply: post('reply'),
  update: post('update'),
  remove: post('delete'),
  state: post('state'),
  readState: post('read-state'),
  group: post('group'),
  ungroup: post('ungroup'),
  add: post('add'),
  importXfdf: post('import'),
  exportXfdf: post('export'),
  summary: post('summary'),
}

export type CommentAddBody = Body & { kind: 'callout' | 'cloud' | 'insert-text' | 'replace-text' | 'file' | 'sound' }

// ---- reviewer name -------------------------------------------------------------------------------

const AUTHOR_KEY = 'folio.viewer.author'

/** The name written into new comments: the one set in the panel, else the signed-in user's. */
export function reviewerName(): string {
  const saved = loadPref<string>(AUTHOR_KEY, '')
  if (typeof saved === 'string' && saved.trim()) return saved.trim()
  const u = useAuth.getState().me?.user
  return (u?.name || u?.email?.split('@')[0] || 'Guest').trim()
}

export function setReviewerName(name: string): void {
  savePref(AUTHOR_KEY, name.trim())
}

export function isOwn(author: string, me = reviewerName()): boolean {
  return !author.trim() || author.trim().toLowerCase() === me.toLowerCase()
}

// ---- local read state ------------------------------------------------------------------------------

const SEEN_KEY = 'folio.viewer.commentsSeen'
const SEEN_MAX = 5000

/** Comments are identified by their /NM (kept across saves and re-imports), else by xref. */
export function commentKey(c: Pick<CommentItem, 'name' | 'xref'>): string {
  return c.name || `x${c.xref}`
}

let seenCache: Set<string> | null = null
function seenSet(): Set<string> {
  if (!seenCache) {
    const raw = loadPref<unknown>(SEEN_KEY, [])
    seenCache = new Set(Array.isArray(raw) ? raw.filter((x): x is string => typeof x === 'string') : [])
  }
  return seenCache
}

export function isSeen(c: CommentItem): boolean {
  return seenSet().has(commentKey(c))
}

export function markSeen(items: CommentItem[], seen = true): void {
  const set = seenSet()
  for (const c of items) {
    if (seen) set.add(commentKey(c))
    else set.delete(commentKey(c))
  }
  const list = Array.from(set)
  savePref(SEEN_KEY, list.slice(Math.max(0, list.length - SEEN_MAX)))
}

/** Unread: flagged unread in the PDF, or never opened in this browser. */
export function isUnread(c: CommentItem): boolean {
  return c.unread || !isSeen(c)
}

// ---- filtering / sorting ------------------------------------------------------------------------

export type CommentSort = 'page' | 'date' | 'author' | 'type'
export type StateFilter = 'all' | ReviewState | 'marked' | 'unmarked'

export interface CommentFilter {
  q: string
  author: string
  type: string
  state: StateFilter
  unreadOnly: boolean
}

export const EMPTY_FILTER: CommentFilter = { q: '', author: '', type: '', state: 'all', unreadOnly: false }

export function filterActive(f: CommentFilter): boolean {
  return !!(f.q.trim() || f.author || f.type || f.state !== 'all' || f.unreadOnly)
}

function haystack(c: CommentItem): string {
  return [c.contents, c.subject, c.author, c.quoted_text ?? '', ...c.replies.map(haystack)].join(' ').toLowerCase()
}

export function matchesFilter(c: CommentItem, f: CommentFilter): boolean {
  if (f.author && c.author !== f.author) return false
  if (f.type && c.type !== f.type) return false
  if (f.state === 'marked' && !c.state.marked) return false
  if (f.state === 'unmarked' && c.state.marked) return false
  if (f.state !== 'all' && f.state !== 'marked' && f.state !== 'unmarked' && c.state.review !== f.state) return false
  if (f.unreadOnly && !isUnread(c) && !c.replies.some(isUnread)) return false
  const q = f.q.trim().toLowerCase()
  if (q && !haystack(c).includes(q)) return false
  return true
}

function when(c: CommentItem): number {
  const t = Date.parse(c.modified || c.created || '')
  return Number.isFinite(t) ? t : 0
}

export function sortComments(items: CommentItem[], sort: CommentSort): CommentItem[] {
  const top = (c: CommentItem) => c.rect?.[1] ?? 0
  const out = items.slice()
  out.sort((a, b) => {
    switch (sort) {
      case 'date':
        return when(b) - when(a)
      case 'author':
        return a.author.localeCompare(b.author) || a.page - b.page || top(a) - top(b)
      case 'type':
        return a.type.localeCompare(b.type) || a.page - b.page || top(a) - top(b)
      default:
        return a.page - b.page || top(a) - top(b) || (a.rect?.[0] ?? 0) - (b.rect?.[0] ?? 0)
    }
  })
  return out
}

/** Group heading for a comment under the current sort. */
export function groupKey(c: CommentItem, sort: CommentSort): string {
  if (sort === 'author') return c.author || '—'
  if (sort === 'type') return c.type
  if (sort === 'date') {
    const t = when(c)
    return t ? new Date(t).toLocaleDateString(undefined, { year: 'numeric', month: 'long', day: 'numeric' }) : '—'
  }
  return String(c.page)
}

/** Root comments: replies and group members are shown inside their leader. */
export function rootsOf(items: CommentItem[]): CommentItem[] {
  return items.filter((c) => c.group == null)
}

export function findComment(items: CommentItem[], xref: number): CommentItem | undefined {
  for (const c of items) {
    if (c.xref === xref) return c
    const r = findComment(c.replies, xref)
    if (r) return r
  }
  return undefined
}

/** Return a copy of the tree with `xref` changed by `fn` (null removes it). */
export function mapComment(items: CommentItem[], xref: number, fn: (c: CommentItem) => CommentItem | null): CommentItem[] {
  const out: CommentItem[] = []
  for (const c of items) {
    if (c.xref === xref) {
      const n = fn(c)
      if (n) out.push(n)
      continue
    }
    out.push(c.replies.length ? { ...c, replies: mapComment(c.replies, xref, fn) } : c)
  }
  return out
}

export function formatWhen(iso: string | null): string {
  if (!iso) return ''
  const t = Date.parse(iso)
  if (!Number.isFinite(t)) return ''
  const d = new Date(t)
  const sameDay = new Date().toDateString() === d.toDateString()
  return sameDay ? d.toLocaleTimeString(undefined, { hour: '2-digit', minute: '2-digit' }) : d.toLocaleDateString(undefined, { year: 'numeric', month: 'short', day: 'numeric' })
}

export const REVIEW_STATES: ReviewState[] = ['None', 'Accepted', 'Rejected', 'Cancelled', 'Completed']

// ---- comment tools -------------------------------------------------------------------------------

export const COMMENT_TOOLS: CommentTool[] = ['callout', 'cloud', 'cloud-polygon', 'insert', 'replace', 'file', 'sound']

/** Request body for a placed comment tool. Rects/points are displayed-page points. */
export function addBody(tool: CommentTool, page: number, geo: { rect?: RectT; point?: PointT; points?: PointT[]; text?: string; color: string; fileId?: string; author: string }): Body {
  const base: Body = { page, author: geo.author, color: geo.color }
  switch (tool) {
    case 'callout':
      return { ...base, kind: 'callout', rect: geo.rect, points: geo.points, text: geo.text, text_color: '#111111' }
    case 'cloud':
      return { ...base, kind: 'cloud', rect: geo.rect, contents: geo.text ?? '' }
    case 'cloud-polygon':
      return { ...base, kind: 'cloud', points: geo.points, contents: geo.text ?? '' }
    case 'insert':
      return { ...base, kind: 'insert-text', point: geo.point, text: geo.text ?? '' }
    case 'replace':
      return { ...base, kind: 'replace-text', rect: geo.rect, text: geo.text ?? '' }
    case 'file':
      return { ...base, kind: 'file', point: geo.point, attachment_file_id: geo.fileId, contents: geo.text ?? '' }
    case 'sound':
      return { ...base, kind: 'sound', point: geo.point, attachment_file_id: geo.fileId, contents: geo.text ?? '' }
  }
}

let optimisticXref = -1_000_000
/**
 * A placeholder list item for a comment-tool annotation that is still being added (shown in the
 * Comments panel straight away; the server's list replaces it once the new version is loaded).
 */
export function optimisticComment(tool: CommentTool, page: number, geo: { rect?: RectT; point?: PointT; points?: PointT[]; text?: string; color: string; author: string; fileName?: string }): CommentItem {
  optimisticXref -= 1
  const type = { callout: 'callout', cloud: 'cloud', 'cloud-polygon': 'cloud', insert: 'insert-text', replace: 'replace-text', file: 'file', sound: 'sound' }[tool]
  const pts = geo.points ?? (geo.point ? [geo.point] : [])
  const rect: RectT | null = geo.rect ?? (pts.length ? [Math.min(...pts.map((p) => p[0])), Math.min(...pts.map((p) => p[1])), Math.max(...pts.map((p) => p[0])), Math.max(...pts.map((p) => p[1]))] : null)
  const now = new Date().toISOString()
  return {
    xref: optimisticXref,
    name: null,
    page,
    type,
    subtype: '',
    author: geo.author,
    subject: '',
    contents: geo.text ?? '',
    created: now,
    modified: now,
    rect,
    color: geo.color,
    opacity: 1,
    state: { review: 'None', marked: false },
    unread: false,
    in_reply_to: null,
    group: null,
    replies: [],
    ...(geo.fileName ? { file: { name: geo.fileName } } : {}),
    pending: true,
  }
}

export function resultXref(r: ToolResult): number | null {
  const x = r.data?.xref
  return typeof x === 'number' ? x : null
}

// ---- sound comments --------------------------------------------------------------------------------

/** 16-bit PCM WAV from decoded audio (mono mix-down, at most 22.05 kHz to keep files small). */
export function encodeWav(buf: AudioBuffer): Blob {
  const rate = Math.min(22050, buf.sampleRate)
  const ratio = buf.sampleRate / rate
  const n = Math.floor(buf.length / ratio)
  const chans = Array.from({ length: buf.numberOfChannels }, (_, i) => buf.getChannelData(i))
  const out = new DataView(new ArrayBuffer(44 + n * 2))
  const str = (o: number, s: string) => [...s].forEach((ch, i) => out.setUint8(o + i, ch.charCodeAt(0)))
  str(0, 'RIFF')
  out.setUint32(4, 36 + n * 2, true)
  str(8, 'WAVE')
  str(12, 'fmt ')
  out.setUint32(16, 16, true)
  out.setUint16(20, 1, true)
  out.setUint16(22, 1, true)
  out.setUint32(24, rate, true)
  out.setUint32(28, rate * 2, true)
  out.setUint16(32, 2, true)
  out.setUint16(34, 16, true)
  str(36, 'data')
  out.setUint32(40, n * 2, true)
  for (let i = 0; i < n; i++) {
    const at = Math.floor(i * ratio)
    let v = 0
    for (const c of chans) v += c[at] ?? 0
    v = Math.max(-1, Math.min(1, v / Math.max(1, chans.length)))
    out.setInt16(44 + i * 2, v < 0 ? v * 0x8000 : v * 0x7fff, true)
  }
  return new Blob([out.buffer], { type: 'audio/wav' })
}

/** Convert a MediaRecorder recording (WebM/Ogg/MP4) to WAV, which PDF sound objects can hold. */
export async function recordingToWav(blob: Blob): Promise<Blob> {
  const Ctx = window.AudioContext ?? (window as unknown as { webkitAudioContext?: typeof AudioContext }).webkitAudioContext
  if (!Ctx) throw new Error(translate('viewer.comments.thisBrowserCannotDecodeAudio'))
  const ctx = new Ctx()
  try {
    const audio = await ctx.decodeAudioData(await blob.arrayBuffer())
    return encodeWav(audio)
  } finally {
    void ctx.close().catch(() => undefined)
  }
}

export function recordingSupported(): boolean {
  return typeof window !== 'undefined' && typeof window.MediaRecorder !== 'undefined' && !!navigator.mediaDevices?.getUserMedia
}

/** Localised name of a comment type ("callout", "replace-text"...), else the raw type. */
export function typeLabel(t: TFunction, type: string): string {
  const k = `cm.type.${type}`
  return hasMessage(k) ? t(k) : type
}
