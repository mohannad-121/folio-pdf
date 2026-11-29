/**
 * Client for the AI Assistant / PDF Spaces API (backend/app/tools/ai.py, /api/ai/*).
 * Reused by the viewer (AssistantPanel) and the AI pages.
 */
import { apiErrorFrom, apiFetch, getJson, sendJson, type FileOut, type JobOut } from '../../../lib/api'
import { translate } from '../../../lib/i18n'

// ---- types -----------------------------------------------------------------------------------

export interface AiStatus {
  enabled: boolean
  provider: 'anthropic' | 'ollama' | null
  model: string | null
  fast_model: string | null
  features: Record<string, boolean>
  quota: { month: string; used: number; limit: number | null; tier: string } | null
  setup: string | null
  limits: { max_files: number; context_tokens: number; space_sources: number }
}

export interface Citation {
  index: number
  page: number
  cited_text: string
  rects: number[][]
  file_id: string | null
  source_id: string | null
  document: string
  doc_index: number
  // transcripts (.vtt / .srt / .txt / .md / .docx): the speaker turn instead of a page
  turn?: number
  timestamp?: string | null
  speaker?: string | null
  kind?: 'transcript'
}

/** Files the assistant reads besides PDFs (transcripts and text). */
export const TRANSCRIPT_EXTS = ['.vtt', '.srt', '.txt', '.md', '.docx']
export const isTranscriptName = (name: string) => TRANSCRIPT_EXTS.some((e) => name.toLowerCase().endsWith(e))
/** "p. 3", or "00:01:05 · Ada" for a transcript citation. */
export function citationWhere(c: Pick<Citation, 'page' | 'timestamp' | 'speaker' | 'turn'>): string {
  if (c.turn != null) return [c.timestamp, c.speaker].filter(Boolean).join(' · ') || `turn ${c.turn}`
  return `p. ${c.page}`
}

export interface Segment {
  text: string
  citations: number[]
}

export interface ChatAnswer {
  conversation_id: string
  message_id: string
  answer: string
  segments: Segment[]
  citations: Citation[]
  follow_ups: string[]
  retrieval: { used: boolean; pages_sent: number; total_pages: number; note: string } | null
  truncated: boolean
  stop_reason: string | null
  usage: Record<string, number>
  created: string
}

export interface ChatBody {
  file_id?: string
  file_ids?: string[]
  space_id?: string
  conversation_id?: string | null
  message: string
  selection?: { page: number; text: string } | null
  language?: string | null
  assistant_id?: string | null
}

export interface ConversationSummary {
  id: string
  title: string
  file_sha: string | null
  file_names: string[]
  space_id: string | null
  created: string
  updated: string
}

export interface StoredMessage {
  id: string
  role: 'user' | 'assistant'
  content: string
  citations: Citation[]
  segments: Segment[] | null
  follow_ups: string[]
  selection: { page: number; text: string } | null
  feedback?: Rating
  feedback_note?: string | null
  created: string
}

export type Rating = 1 | -1 | 0

export interface Conversation extends ConversationSummary {
  messages: StoredMessage[]
}

export interface StreamHandlers {
  onMeta?: (m: { conversation_id: string | null; retrieval: ChatAnswer['retrieval']; provider: string }) => void
  onDelta?: (text: string) => void
  signal?: AbortSignal
}

// ---- status / errors ---------------------------------------------------------------------------

export const getStatus = () => getJson<AiStatus>('/api/ai/status')

/** Human message for an error thrown by these helpers. */
export function errorText(e: unknown): string {
  return e instanceof Error ? e.message : String(e)
}

// ---- chat ---------------------------------------------------------------------------------------

export const chat = (body: ChatBody) => sendJson<ChatAnswer>('POST', '/api/ai/chat', body)

/** Parse a text/event-stream body into (event, data) pairs. */
async function readSse(res: Response, onEvent: (event: string, data: unknown) => void): Promise<void> {
  if (!res.body) throw new Error(translate('ai.aiClient.streamingIsNotSupportedBy'))
  const reader = res.body.getReader()
  const decoder = new TextDecoder()
  let buf = ''
  for (;;) {
    const { value, done } = await reader.read()
    if (done) break
    buf += decoder.decode(value, { stream: true })
    let idx: number
    while ((idx = buf.indexOf('\n\n')) >= 0) {
      const raw = buf.slice(0, idx)
      buf = buf.slice(idx + 2)
      let event = 'message'
      const data: string[] = []
      for (const line of raw.split('\n')) {
        if (line.startsWith(':')) continue
        if (line.startsWith('event:')) event = line.slice(6).trim()
        else if (line.startsWith('data:')) data.push(line.slice(5).trimStart())
      }
      if (!data.length) continue
      try {
        onEvent(event, JSON.parse(data.join('\n')))
      } catch {
        /* ignore malformed event */
      }
    }
  }
}

/** Streaming chat: relays deltas, resolves with the final answer (citations, follow-ups). */
export async function streamChat(path: string, body: unknown, h: StreamHandlers = {}): Promise<ChatAnswer> {
  const res = await apiFetch(path, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', Accept: 'text/event-stream' },
    body: JSON.stringify(body),
    signal: h.signal,
  })
  if (!res.ok) {
    let err: unknown = null
    try {
      err = await res.json()
    } catch {
      /* not JSON */
    }
    throw apiErrorFrom(res.status, err, res.statusText || `HTTP ${res.status}`)
  }
  if (!(res.headers.get('content-type') ?? '').includes('text/event-stream')) {
    return (await res.json()) as ChatAnswer
  }
  let final: ChatAnswer | null = null
  let failure: { message?: string; code?: string; status?: number } | null = null
  await readSse(res, (event, data) => {
    if (event === 'delta') h.onDelta?.((data as { text: string }).text)
    else if (event === 'meta') h.onMeta?.(data as Parameters<NonNullable<StreamHandlers['onMeta']>>[0])
    else if (event === 'done') final = data as ChatAnswer
    else if (event === 'error') failure = data as typeof failure
  })
  if (failure) {
    const f = failure as { message?: string; code?: string; status?: number }
    throw apiErrorFrom(f.status ?? 502, { detail: f }, f.message ?? 'The AI request failed')
  }
  if (!final) throw new Error(translate('ai.aiClient.theAnswerStreamEndedUnexpectedly'))
  return final
}

export const streamDocChat = (body: ChatBody, h?: StreamHandlers) => streamChat('/api/ai/chat', body, h)

export const listConversations = (q: { file_id?: string; file_sha?: string; space_id?: string }) => {
  const p = new URLSearchParams()
  for (const [k, v] of Object.entries(q)) if (v) p.set(k, v)
  return getJson<{ conversations: ConversationSummary[]; file_sha: string | null }>(`/api/ai/conversations?${p}`)
}
export const getConversation = (id: string) => getJson<Conversation>(`/api/ai/conversations/${encodeURIComponent(id)}`)
export const deleteConversation = (id: string) => sendJson<{ deleted: boolean }>('DELETE', `/api/ai/conversations/${encodeURIComponent(id)}`)

const M = (cid: string, mid: string, rest: string) => `/api/ai/conversations/${encodeURIComponent(cid)}/messages/${encodeURIComponent(mid)}${rest}`

/** Rate an answer (1 helpful, -1 not helpful, 0 clears) with an optional note. */
export const sendFeedback = (cid: string, mid: string, rating: Rating, note?: string | null) =>
  sendJson<{ message_id: string; feedback: Rating; feedback_note: string | null }>('POST', M(cid, mid, '/feedback'), { rating, note: note || null })
export interface FeedbackStats {
  scope: 'mine' | 'all'
  is_admin: boolean
  answers: number
  rated: number
  up: number
  down: number
  satisfaction: number | null
  recent_negative: { conversation_id: string; message_id: string; conversation: string; note: string | null; excerpt: string; rated_at: string | null }[]
}
export const feedbackStats = (scope: 'mine' | 'all' = 'mine') => getJson<FeedbackStats>(`/api/ai/feedback/stats?scope=${scope}`)

export interface SharedAnswerLink {
  id: string
  token: string
  url: string
  expires_at: string | null
  markdown: string
}
/** Create a public, expiring link to a snapshot of one answer. */
export const shareAnswer = (cid: string, mid: string, expires_in_days?: number | null) =>
  sendJson<SharedAnswerLink>('POST', M(cid, mid, '/share'), { expires_in_days: expires_in_days ?? null })
export const revokeSharedAnswer = (id: string) => sendJson<{ revoked: boolean }>('DELETE', `/api/ai/shares/${encodeURIComponent(id)}`)
export interface SharedAnswer {
  question: string
  answer: string
  citations: Pick<Citation, 'index' | 'page' | 'cited_text' | 'document' | 'turn' | 'timestamp' | 'speaker'>[]
  documents: string[]
  shared_by: string | null
  created: string
  expires_at: string | null
  markdown: string
}
export const getSharedAnswer = (token: string) => getJson<SharedAnswer>(`/api/ai/shared/${encodeURIComponent(token)}`)

/** Markdown export of an answer with its numbered citations (what "Share" copies). */
export function answerMarkdown(question: string, answer: string, citations: Pick<Citation, 'index' | 'page' | 'cited_text' | 'document' | 'turn' | 'timestamp' | 'speaker'>[]): string {
  const lines: string[] = []
  if (question.trim()) lines.push(`> **Question:** ${question.trim()}`, '')
  lines.push(answer.trim(), '')
  if (citations.length) {
    const docs = new Set(citations.map((c) => c.document))
    lines.push('**Sources**', '')
    for (const c of citations) {
      const doc = docs.size > 1 && c.document ? `${c.document}, ` : ''
      const quote = (c.cited_text || '').replace(/\s+/g, ' ').trim().slice(0, 500)
      lines.push(`${c.index}. ${doc}${citationWhere(c)} - \u201c${quote}\u201d`)
    }
  }
  return lines.join('\n').trim() + '\n'
}

// ---- summaries / writing -------------------------------------------------------------------------

export type SummaryKind = 'overview' | 'generative' | 'executive' | 'bullets' | 'obligations-dates' | 'meeting' | 'custom'
export interface PagedItem {
  text: string
  pages: number[]
}
export interface SummaryData {
  title: string
  overview: string
  overview_pages: number[]
  bullets: PagedItem[]
  key_insights: PagedItem[]
  payment_terms: PagedItem[]
  termination: PagedItem[]
  penalties: PagedItem[]
  decisions: PagedItem[]
  discussion: PagedItem[]
  sections: { title: string; summary: string; pages: number[] }[]
  parties: { name: string; role: string; pages: number[] }[]
  dates: { date: string; description: string; pages: number[] }[]
  obligations: { party: string; obligation: string; due: string; pages: number[] }[]
  action_items: { task: string; owner: string; due: string; pages: number[] }[]
  outline: { title: string; page: number | null; level: number }[]
}
export interface SummaryResult {
  kind: SummaryKind
  summary: SummaryData
  file_id: string
  document: string
  page_count: number
  outputs: FileOut[]
  retrieval: ChatAnswer['retrieval']
  /** Set for transcripts: pseudo-page -> first timestamp on it. */
  transcript: { turns: number; page_timestamps: Record<string, string> } | null
}
export const summarize = (body: { file_id: string; kind: SummaryKind; length: 'short' | 'medium' | 'long'; language?: string | null; prompt?: string; format?: 'json' | 'pdf' | 'docx' }) =>
  sendJson<SummaryResult>('POST', '/api/ai/summary', body)

export type RewriteMode = 'rewrite' | 'simplify' | 'professional' | 'formal' | 'casual' | 'shorten' | 'expand' | 'clarify' | 'fix-grammar' | 'translate'
export const rewrite = (body: { text: string; mode: RewriteMode; target_language?: string | null; tone?: string | null; n_alternatives: number; instructions?: string }) =>
  sendJson<{ mode: RewriteMode; alternatives: { text: string; note: string }[]; detected_language: string | null }>('POST', '/api/ai/rewrite', body)

export const translateDocument = (body: { file_id: string; target_language: string; pages?: string; bilingual?: boolean }) =>
  sendJson<JobOut>('POST', '/api/ai/translate-document', body)

// ---- actions ------------------------------------------------------------------------------------

export interface PlanStep {
  id: number
  intent: string
  label: string
  kind: 'tool' | 'suggestion' | 'redact_request'
  endpoint: string | null
  input_mode?: 'each' | 'all'
  options: Record<string, unknown>
  explanation: string
  warnings: string[]
  tier: string | null
}
export interface Plan {
  file_id: string
  file_ids?: string[]
  instruction: string
  steps: PlanStep[]
  message: string | null
  warnings: string[]
}
/** Plan for one document, or several (each step then runs once per document). */
export const planActions = (fileIds: string | string[], instruction: string) =>
  sendJson<Plan>('POST', '/api/ai/actions/plan', { file_ids: Array.isArray(fileIds) ? fileIds : [fileIds], instruction })
export interface ExecuteResult {
  outputs: FileOut[]
  data: { status?: string; steps?: { index: number; step: string; status: string; error: string | null }[] } & Record<string, unknown>
  warnings: string[]
  suggestions: Record<string, unknown>[]
}
export const executeActions = (fileIds: string | string[], plan: PlanStep[]) =>
  sendJson<ExecuteResult>('POST', '/api/ai/actions/execute', { file_ids: Array.isArray(fileIds) ? fileIds : [fileIds], plan })

export interface RedactCandidate {
  id: number
  page: number
  text: string
  rects: number[][]
  reason: string
}
export const redactSuggest = (file_id: string, instruction: string) =>
  sendJson<{ candidates: RedactCandidate[]; dropped: number; regions: { page: number; rects: number[][] }[] }>('POST', '/api/ai/redact-suggest', { file_id, instruction })

// ---- audio / slides --------------------------------------------------------------------------------

export interface ScriptLine {
  speaker: 'A' | 'B'
  text: string
  chapter: number
}
export interface AudioOverview {
  title: string
  summary: string
  style: 'podcast' | 'brief'
  chapters: { title: string; start: number; end: number }[]
  lines: ScriptLine[]
  estimated_seconds: number
  server_tts: boolean
}
export const audioOverview = (body: { file_id?: string; space_id?: string; style: 'podcast' | 'brief'; length: 'short' | 'medium' | 'long'; language?: string | null }) =>
  sendJson<AudioOverview>('POST', '/api/ai/audio-overview', body)
export const renderAudio = (lines: { speaker: 'A' | 'B'; text: string }[], speed: number, title: string) =>
  sendJson<JobOut>('POST', '/api/ai/audio-overview/render', { lines, speed, title })

export type SlideKind = 'section' | 'bullets' | 'chart' | 'quote' | 'closing'
export interface Slide {
  kind: SlideKind
  title: string
  bullets: string[]
  notes: string
  pages: number[]
  chart?: { type: string; title: string; categories: string[]; series: { name: string; values: number[] }[] } | null
}
export interface SlideOutline {
  title: string
  subtitle: string
  title_notes?: string
  slides: Slide[]
}
export type SlideStyle = 'business' | 'pitch' | 'lecture' | 'minimal'
export interface SlideBrand {
  primary_color: string
  font: string
  logo_file_id?: string | null
}
export interface SlidesResult {
  outline: SlideOutline
  slide_count: number
  outputs: FileOut[]
  warnings: string[]
}
/** Rewrite one slide with the model (returns that slide only). */
export const refineSlide = (outline: SlideOutline, index: number, instruction: string, language?: string | null) =>
  sendJson<{ index: number; slide: Slide }>('POST', '/api/ai/slides/refine', { outline, index, instruction, language: language || null })
/** Re-build the .pptx and PDF of an edited outline (no model call). */
export const renderSlides = (b: { outline: SlideOutline; style: SlideStyle; brand: SlideBrand; include_speaker_notes: boolean; name?: string }) =>
  sendJson<SlidesResult>('POST', '/api/ai/slides/render', b)
export const makeSlides = (body: {
  file_id?: string
  space_id?: string
  slide_count: number
  audience: string
  style: 'business' | 'pitch' | 'lecture' | 'minimal'
  brand: { primary_color: string; font: string; logo_file_id?: string | null }
  include_speaker_notes: boolean
  language?: string | null
}) => sendJson<SlidesResult>('POST', '/api/ai/slides', body)

// ---- library (optional) ------------------------------------------------------------------------------

export interface LibraryDoc {
  id: string
  name: string
  is_pdf: boolean
  page_count: number | null
  updated: string | null
}
export async function listLibrary(q: string): Promise<LibraryDoc[] | null> {
  try {
    const p = new URLSearchParams({ page_size: '50', sort: 'updated' })
    if (q.trim()) p.set('q', q.trim())
    const r = await getJson<{ items: LibraryDoc[] }>(`/api/library/documents?${p}`)
    return r.items
  } catch (e) {
    const status = (e as { status?: number }).status
    if (status === 404 || status === 401) return null // no library on this server / signed out
    throw e
  }
}
export const openLibraryDoc = (id: string) => sendJson<FileOut>('POST', `/api/library/documents/${encodeURIComponent(id)}/open`)

// ---- spaces ---------------------------------------------------------------------------------------

export type Role = 'viewer' | 'reviewer' | 'contributor'
export type SpaceRole = Role | 'owner'

export interface SpaceSource {
  id: string
  kind: 'library-doc' | 'upload' | 'url' | 'text' | 'note' | 'connector'
  title: string
  ref: string
  pages: number
  chars: number
  has_pdf: boolean
  added_by: string | null
  created: string
}
export interface OverviewItem {
  id: string
  kind: 'summary' | 'theme' | 'source' | 'questions' | 'text' | 'note' | 'logo' | 'audio'
  title: string
  body: string
  questions: string[]
  source_ids: string[]
  // kind 'audio': the podcast script, and the MP3 stored with the space
  lines?: { speaker: 'A' | 'B'; text: string }[]
  audio_key?: string | null
  /** Upload-store MP3 to attach on save (e.g. a server rendering). */
  audio_file_id?: string | null
  duration_seconds?: number | null
}
export interface OrgShare {
  id: string
  org_id: string
  org_name: string
  role: Role
  created: string
}
export interface Space {
  id: string
  name: string
  description: string
  theme: { color?: string; icon?: string }
  role: SpaceRole
  owner_name: string | null
  owner_email: string | null
  sources: number
  members: number
  shared: boolean
  org_shared?: boolean
  via_org?: string
  created: string
  updated: string
  invited_at?: string
  accepted?: boolean
}
export interface SpaceDetail extends Space {
  source_list: SpaceSource[]
  overview: { items?: OverviewItem[]; generated_at?: string; edited_at?: string; logo?: string | null }
  permissions: { comment: boolean; contribute: boolean; manage: boolean }
}
export interface Note {
  id: string
  title: string
  body: string
  origin: 'user' | 'ai'
  citations: Partial<Citation>[]
  author: string | null
  created: string
  updated: string
}
export interface Assistant {
  id: string
  name: string
  description: string
  instructions: string
}
export interface Member {
  id: string
  email: string | null
  name: string | null
  role: Role
  via: string
  invited_at: string
  accepted_at: string | null
  accepted: boolean
}
export interface ShareLink {
  id: string
  role: Role
  expires_at: string | null
  has_password: boolean
  uses: number
  created: string
  state: 'active' | 'expired' | 'revoked'
  hint: string
  token?: string
  url?: string
}
export interface AccessRequest {
  id: string
  email: string
  name: string | null
  message: string
  role: Role
  status: 'pending' | 'approved' | 'declined'
  created: string
}
export interface SpaceComment {
  id: string
  parent_id: string | null
  target: string
  author: string | null
  mine: boolean
  body: string
  mentions: string[]
  resolved: boolean
  created: string
}
export interface CompareResult {
  title: string
  columns: string[]
  rows: { source_id: string; source: string; cells: string[]; pages: number[] }[]
  summary: string
  markdown: string
}

const S = (id: string, rest = '') => `/api/ai/spaces/${encodeURIComponent(id)}${rest}`

export const spacesApi = {
  list: () => getJson<{ spaces: Space[] }>('/api/ai/spaces'),
  sharedWithMe: () => getJson<{ spaces: Space[] }>('/api/ai/spaces/shared-with-me'),
  create: (b: { name: string; description?: string; theme?: Record<string, string> }) => sendJson<SpaceDetail>('POST', '/api/ai/spaces', b),
  get: (id: string) => getJson<SpaceDetail>(S(id)),
  update: (id: string, b: { name?: string; description?: string; theme?: Record<string, string> }) => sendJson<SpaceDetail>('PUT', S(id), b),
  remove: (id: string) => sendJson<{ deleted: boolean }>('DELETE', S(id)),
  addSource: (id: string, b: { kind: SpaceSource['kind']; file_id?: string; doc_id?: string; url?: string; text?: string; title?: string; provider?: string; item_id?: string }) =>
    sendJson<SpaceSource>('POST', S(id, '/sources'), b),
  renameSource: (id: string, sid: string, title: string) => sendJson<SpaceSource>('PATCH', S(id, `/sources/${sid}`), { title }),
  removeSource: (id: string, sid: string) => sendJson<{ deleted: boolean }>('DELETE', S(id, `/sources/${sid}`)),
  openSource: (id: string, sid: string) => sendJson<FileOut>('POST', S(id, `/sources/${sid}/open`)),
  sourceText: (id: string, sid: string, page = 1) => getJson<{ text: string; page: number; pages: number }>(S(id, `/sources/${sid}/text?page=${page}`)),
  ask: (id: string, b: { message: string; conversation_id?: string | null; assistant_id?: string | null; source_ids?: string[] | null; language?: string | null }, h?: StreamHandlers) =>
    streamChat(S(id, '/ask'), b, h),
  generateOverview: (id: string) => sendJson<{ overview: SpaceDetail['overview'] }>('POST', S(id, '/overview')),
  saveOverview: (id: string, items: OverviewItem[], logo_file_id?: string | null, remove_logo?: boolean) =>
    sendJson<{ overview: SpaceDetail['overview'] }>('PUT', S(id, '/overview'), { items, logo_file_id, remove_logo }),
  logoUrl: (id: string) => S(id, '/logo'),
  audioUrl: (id: string, key: string) => S(id, `/audio/${encodeURIComponent(key)}`),
  duplicate: (id: string, name?: string) => sendJson<SpaceDetail>('POST', S(id, '/duplicate'), { name: name || null }),
  orgShares: (id: string) => getJson<{ shares: OrgShare[]; organizations: { id: string; name: string }[] }>(S(id, '/org-shares')),
  addOrgShare: (id: string, org_id: string, role: Role) => sendJson<OrgShare>('POST', S(id, '/org-shares'), { org_id, role }),
  removeOrgShare: (id: string, shareId: string) => sendJson<{ deleted: boolean }>('DELETE', S(id, `/org-shares/${shareId}`)),
  compare: (id: string, instruction: string) => sendJson<CompareResult>('POST', S(id, '/compare'), { instruction }),
  notes: (id: string) => getJson<{ notes: Note[] }>(S(id, '/notes')),
  addNote: (id: string, b: { title?: string; body: string; origin?: 'user' | 'ai'; citations?: Partial<Citation>[] }) => sendJson<Note>('POST', S(id, '/notes'), b),
  updateNote: (id: string, nid: string, b: { title?: string; body: string }) => sendJson<Note>('PUT', S(id, `/notes/${nid}`), b),
  removeNote: (id: string, nid: string) => sendJson<{ deleted: boolean }>('DELETE', S(id, `/notes/${nid}`)),
  assistants: (id: string) => getJson<{ prebuilt: (Assistant & { id: string })[]; custom: Assistant[] }>(S(id, '/assistants')),
  addAssistant: (id: string, b: { name: string; description?: string; instructions: string }) => sendJson<Assistant>('POST', S(id, '/assistants'), b),
  removeAssistant: (id: string, aid: string) => sendJson<{ deleted: boolean }>('DELETE', S(id, `/assistants/${aid}`)),
  members: (id: string) => getJson<{ owner: { name: string | null; email: string | null }; members: Member[]; your_role: SpaceRole }>(S(id, '/members')),
  invite: (id: string, b: { email: string; role: Role; message?: string }) => sendJson<{ member: Member; link: string; delivered: boolean }>('POST', S(id, '/members'), b),
  changeRole: (id: string, mid: string, role: Role) => sendJson<Member>('PATCH', S(id, `/members/${mid}`), { role }),
  removeMember: (id: string, mid: string) => sendJson<{ deleted: boolean }>('DELETE', S(id, `/members/${mid}`)),
  leave: (id: string) => sendJson<{ left: boolean }>('POST', S(id, '/leave')),
  unshare: (id: string) => sendJson<{ unshared: boolean }>('POST', S(id, '/unshare')),
  links: (id: string) => getJson<{ links: ShareLink[] }>(S(id, '/links')),
  createLink: (id: string, b: { role: Role; expires_in_days?: number | null; password?: string | null }) => sendJson<ShareLink>('POST', S(id, '/links'), b),
  revokeLink: (id: string, lid: string) => sendJson<ShareLink>('DELETE', S(id, `/links/${lid}`)),
  joinPreview: (token: string) => getJson<{ space_name: string; owner_name: string | null; role: Role; needs_password: boolean; needs_login: boolean }>(`/api/ai/spaces/join/${encodeURIComponent(token)}`),
  join: (token: string, password?: string) => sendJson<{ space_id: string; role: SpaceRole }>('POST', `/api/ai/spaces/join/${encodeURIComponent(token)}`, { password: password || null }),
  requestAccess: (id: string, message: string, role: Role = 'viewer') => sendJson<AccessRequest>('POST', S(id, '/access-requests'), { message, role }),
  accessRequests: (id: string) => getJson<{ requests: AccessRequest[] }>(S(id, '/access-requests')),
  approve: (id: string, rid: string, role?: Role) => sendJson<AccessRequest>('POST', S(id, `/access-requests/${rid}/approve`), { role: role ?? null }),
  decline: (id: string, rid: string) => sendJson<AccessRequest>('POST', S(id, `/access-requests/${rid}/decline`)),
  comments: (id: string) => getJson<{ comments: SpaceComment[] }>(S(id, '/comments')),
  addComment: (id: string, b: { body: string; parent_id?: string | null; target?: string }) => sendJson<SpaceComment>('POST', S(id, '/comments'), b),
  editComment: (id: string, cid: string, b: { body?: string; resolved?: boolean }) => sendJson<SpaceComment>('PATCH', S(id, `/comments/${cid}`), b),
  removeComment: (id: string, cid: string) => sendJson<{ deleted: boolean }>('DELETE', S(id, `/comments/${cid}`)),
  stats: (id: string) => getJson<{ totals: { views: number; questions: number }; people: { name: string | null; views: number; questions: number; last_active: string | null; is_owner: boolean }[] }>(S(id, '/stats')),
}

// ---- helpers ---------------------------------------------------------------------------------------

/** Viewer deep link for a citation (the viewer reads ?page= and ?highlight=). */
export function viewerHref(fileId: string, page: number, highlight?: string): string {
  const p = new URLSearchParams({ page: String(page) })
  if (highlight) p.set('highlight', highlight.slice(0, 200))
  return `/view/${encodeURIComponent(fileId)}?${p}`
}
