/**
 * API client. This is the ONLY place that knows about HTTP; the desktop wrapper
 * (Tauri/Electron) can swap `API_BASE` to point at a sidecar backend.
 *
 * Every request carries the Supabase access token (`Authorization: Bearer <jwt>`) when the user
 * is signed in. A 403 `mfa_required` opens the authenticator-code dialog and retries once (403
 * `mfa_enrollment_required` opens the organization's authenticator set-up gate); a 401
 * `invalid_token` refreshes the session and retries once.
 *
 * Every request also carries the free-trial device signals (`X-AM-Device`, `X-AM-FP`, see
 * lib/device.ts), and a 403 `trial_used` / `trial_other_document` / `trial_unavailable` opens the
 * "create a free account" gate (lib/trial.ts registers the handler).
 */
import { getAccessToken, refreshAccessToken } from './supabase'
import { requestMfa, requestMfaEnrollment } from './mfa'
import { deviceHeaders, noteDeviceHeader } from './device'

export const API_BASE: string = (import.meta.env.VITE_API_BASE as string | undefined) ?? ''

export interface FileOut {
  file_id: string
  name: string
  size: number
  content_type: string
  download_url: string
  page_count: number | null
}

export interface ToolResult {
  outputs: FileOut[]
  data: Record<string, unknown>
  warnings: string[]
}

export type JobState = 'queued' | 'running' | 'done' | 'error'

export interface JobOut {
  job_id: string
  state: JobState
  progress: number
  message: string
  result: ToolResult | null
  error: string | null
}

export interface PdfPageInfo {
  index: number
  width: number
  height: number
  rotation: number
}

export interface PdfInfo {
  file: FileOut
  page_count: number
  encrypted: boolean
  metadata: Record<string, string | null>
  pages: PdfPageInfo[]
  outline: { level: number; title: string; page: number }[]
  has_forms: boolean
  has_text: boolean
}

/** Gating / error codes the backend puts in `detail.code`. */
export type ApiErrorCode = 'upgrade_required' | 'file_too_large' | 'daily_limit' | 'login_required' | 'mfa_required' | 'mfa_enrollment_required' | 'invalid_token' | (string & {})

export class ApiError extends Error {
  status: number
  /** Machine-readable code from an object `detail` (e.g. "upgrade_required"). */
  code?: ApiErrorCode
  /** The whole object `detail` (e.g. { required_plan, max_mb, reset_at, … }). */
  data?: Record<string, unknown>
  constructor(status: number, message: string, code?: string, data?: Record<string, unknown>) {
    super(message)
    this.name = 'ApiError'
    this.status = status
    this.code = code
    this.data = data
  }
}

/** Build an ApiError from a parsed error body (`{detail: string | object | array}`). */
export function apiErrorFrom(status: number, body: unknown, fallback: string): ApiError {
  const detail = body && typeof body === 'object' && 'detail' in body ? (body as { detail: unknown }).detail : body
  if (typeof detail === 'string' && detail) return new ApiError(status, detail)
  if (detail && typeof detail === 'object' && !Array.isArray(detail)) {
    const d = detail as Record<string, unknown>
    const message = typeof d.message === 'string' && d.message ? d.message : typeof d.code === 'string' ? d.code.replace(/_/g, ' ') : JSON.stringify(d)
    return new ApiError(status, message, typeof d.code === 'string' ? d.code : undefined, d)
  }
  if (Array.isArray(detail)) {
    // FastAPI validation errors: [{loc, msg, type}]
    // Name the field ("find: Field required"), and keep the missing keys so a form can say
    // "Please fill in: Find text" with its own labels.
    const items = detail.filter((x): x is { loc?: unknown[]; msg?: unknown; type?: unknown } => !!x && typeof x === 'object')
    const field = (x: { loc?: unknown[] }) => (Array.isArray(x.loc) ? String(x.loc.filter((p) => p !== 'body').slice(-1)[0] ?? '') : '')
    const missing = items.filter((x) => x.type === 'missing').map(field).filter(Boolean)
    const msgs = items.map((x) => {
      const f = field(x)
      const m = String(x.msg ?? '')
      return f ? `${f.replace(/_/g, ' ')}: ${m}` : m
    })
    return new ApiError(status, [...new Set(msgs)].join('; ') || fallback, 'validation_error', { missing })
  }
  return new ApiError(status, fallback)
}

/** True when the response is JSON (an SPA fallback returns HTML for unknown /api routes). */
function isJsonResponse(res: Response): boolean {
  return (res.headers.get('content-type') ?? '').includes('json')
}

async function handle<T>(res: Response): Promise<T> {
  if (!res.ok) {
    let body: unknown = null
    try {
      body = await res.json()
    } catch {
      /* not JSON */
    }
    throw apiErrorFrom(res.status, body, res.statusText || `HTTP ${res.status}`)
  }
  if (res.status === 204) return undefined as T
  const text = await res.text()
  if (!text) return undefined as T
  if (!isJsonResponse(res) && /^\s*</.test(text)) {
    // An HTML page where JSON was expected: the endpoint does not exist on this server.
    throw new ApiError(404, 'This server does not provide that endpoint.', 'not_implemented')
  }
  return JSON.parse(text) as T
}

async function errorCode(res: Response): Promise<string | undefined> {
  if (!(res.headers.get('content-type') ?? '').includes('json')) return undefined
  try {
    const body = (await res.clone().json()) as { detail?: { code?: unknown } }
    return typeof body?.detail?.code === 'string' ? body.detail.code : undefined
  } catch {
    return undefined
  }
}

async function withAuth(init: RequestInit, token: string | null): Promise<RequestInit> {
  const headers = new Headers(init.headers)
  if (token && !headers.has('Authorization')) headers.set('Authorization', `Bearer ${token}`)
  for (const [k, v] of Object.entries(await deviceHeaders(!!token))) if (!headers.has(k)) headers.set(k, v)
  return { credentials: 'include', ...init, headers }
}

const TRIAL_CODES = new Set(['trial_used', 'trial_other_document', 'trial_unavailable'])
type TrialRefusalHandler = (code: string, detail: Record<string, unknown> | undefined) => void
let trialRefusal: TrialRefusalHandler | null = null

/** lib/trial.ts registers the free-trial gate here (keeps this module free of UI state). */
export function setTrialRefusalHandler(fn: TrialRefusalHandler): void {
  trialRefusal = fn
}

/** Open the free-trial gate when an error body is a trial refusal. */
export function noteTrialRefusal(code: string | undefined, detail?: Record<string, unknown>): void {
  if (code && TRIAL_CODES.has(code)) trialRefusal?.(code, detail)
}

async function errorDetail(res: Response): Promise<Record<string, unknown> | undefined> {
  try {
    const body = (await res.clone().json()) as { detail?: unknown }
    return body?.detail && typeof body.detail === 'object' ? (body.detail as Record<string, unknown>) : undefined
  } catch {
    return undefined
  }
}

/** Fetch an API path with the user's bearer token, handling MFA step-up and token refresh. */
export async function apiFetch(path: string, init: RequestInit = {}): Promise<Response> {
  const url = `${API_BASE}${path}`
  const send = async (token: string | null) => {
    const r = await fetch(url, await withAuth(init, token))
    noteDeviceHeader(r)
    return r
  }
  let res = await send(await getAccessToken())
  if (res.status === 401 && (await errorCode(res)) === 'invalid_token') {
    const fresh = await refreshAccessToken()
    if (fresh) res = await send(fresh)
  }
  if (res.status === 403) {
    const code = await errorCode(res)
    if (code === 'mfa_required') {
      if (await requestMfa()) res = await send(await getAccessToken())
    } else if (code === 'mfa_enrollment_required') {
      // The organization requires an authenticator the user has not set up yet: open the enrolment
      // gate. The original 403 is returned; the user retries once the factor is verified.
      requestMfaEnrollment()
    } else if (code && TRIAL_CODES.has(code)) {
      noteTrialRefusal(code, await errorDetail(res))
    }
  }
  return res
}

/** GET JSON from an API path (e.g. "/api/plans"). */
export async function getJson<T>(path: string): Promise<T> {
  return handle<T>(await apiFetch(path, { headers: { Accept: 'application/json' } }))
}

/** Send JSON with any method. `body` is omitted when undefined. */
export async function sendJson<T>(method: 'POST' | 'PUT' | 'PATCH' | 'DELETE', path: string, body?: unknown): Promise<T> {
  return handle<T>(
    await apiFetch(path, {
      method,
      headers: body === undefined ? { Accept: 'application/json' } : { 'Content-Type': 'application/json', Accept: 'application/json' },
      body: body === undefined ? undefined : JSON.stringify(body),
    }),
  )
}

export function downloadUrl(f: FileOut | string, inline = false): string {
  const id = typeof f === 'string' ? f : f.file_id
  return `${API_BASE}/api/files/${id}/download${inline ? '?inline=1' : ''}`
}

export function renderUrl(fileId: string, page: number, scale = 1.5, password?: string): string {
  const q = new URLSearchParams({ scale: String(scale) })
  if (password) q.set('password', password)
  return `${API_BASE}/api/files/${fileId}/pages/${page}/render?${q}`
}

export async function uploadFiles(files: File[], onProgress?: (frac: number) => void): Promise<FileOut[]> {
  const token = await getAccessToken()
  const extra = await deviceHeaders(!!token)
  // XHR so we get upload progress.
  return new Promise((resolve, reject) => {
    const form = new FormData()
    for (const f of files) form.append('files', f, f.name)
    const xhr = new XMLHttpRequest()
    xhr.open('POST', `${API_BASE}/api/files`)
    xhr.withCredentials = true
    if (token) xhr.setRequestHeader('Authorization', `Bearer ${token}`)
    for (const [k, v] of Object.entries(extra)) xhr.setRequestHeader(k, v)
    xhr.upload.onprogress = (e) => {
      if (e.lengthComputable && onProgress) onProgress(e.loaded / e.total)
    }
    xhr.onload = () => {
      noteDeviceHeader(xhr)
      if (xhr.status >= 200 && xhr.status < 300) {
        resolve(JSON.parse(xhr.responseText) as FileOut[])
      } else {
        let body: unknown = null
        try {
          body = JSON.parse(xhr.responseText)
        } catch {
          /* not JSON */
        }
        reject(apiErrorFrom(xhr.status, body, xhr.statusText || 'Upload failed'))
      }
    }
    xhr.onerror = () => reject(new ApiError(0, 'Could not reach the server. Check your connection and try again.'))
    // A server that never answers (asleep, restarting) must not leave "Opening… 0%" forever.
    xhr.timeout = 180_000
    xhr.ontimeout = () => reject(new ApiError(0, 'The server took too long to answer. Please try again.'))
    xhr.send(form)
  })
}

export async function getFile(fileId: string): Promise<FileOut> {
  return handle(await apiFetch(`/api/files/${fileId}`))
}

export async function getPdfInfo(fileId: string, password?: string): Promise<PdfInfo> {
  const q = password ? `?password=${encodeURIComponent(password)}` : ''
  return handle(await apiFetch(`/api/files/${fileId}/pdf-info${q}`))
}

export async function getThumbnails(fileId: string, width = 160): Promise<string[]> {
  return handle(await apiFetch(`/api/files/${fileId}/thumbnails?width=${width}`))
}

export async function searchPdf(fileId: string, q: string) {
  return handle<{ query: string; count: number; hits: { page: number; x0: number; y0: number; x1: number; y1: number }[] }>(
    await apiFetch(`/api/files/${fileId}/search?q=${encodeURIComponent(q)}`),
  )
}

export async function deleteFile(fileId: string): Promise<void> {
  await handle<void>(await apiFetch(`/api/files/${fileId}`, { method: 'DELETE' }))
}

/** POST JSON to a tool endpoint. Returns either a ToolResult or a JobOut. */
export async function postJson<T = ToolResult | JobOut>(path: string, body: unknown): Promise<T> {
  return sendJson<T>('POST', path, body)
}

export async function getJob(jobId: string): Promise<JobOut> {
  return handle(await apiFetch(`/api/jobs/${jobId}`))
}

export function isJob(x: unknown): x is JobOut {
  return !!x && typeof x === 'object' && 'job_id' in (x as object) && 'state' in (x as object)
}

/**
 * Run a tool: POST, and if the server returned a job, poll it until done.
 * Resolves with the final ToolResult.
 */
export async function runTool(
  path: string,
  body: unknown,
  onProgress?: (frac: number, message: string) => void,
): Promise<ToolResult> {
  const res = await postJson(path, body)
  if (!isJob(res)) return res
  let job = res
  while (job.state === 'queued' || job.state === 'running') {
    onProgress?.(job.progress, job.message)
    await new Promise((r) => setTimeout(r, 500))
    job = await getJob(job.job_id)
  }
  if (job.state === 'error') {
    // Jobs may fail with a structured gating error (serialised as JSON in `error`).
    const raw = job.error ?? 'Job failed'
    if (raw.trim().startsWith('{')) {
      try {
        const parsed = JSON.parse(raw) as Record<string, unknown>
        const code = typeof parsed.code === 'string' ? parsed.code : undefined
        const status = code === 'daily_limit' ? 429 : code === 'file_too_large' ? 413 : code === 'upgrade_required' ? 402 : code && TRIAL_CODES.has(code) ? 403 : 500
        noteTrialRefusal(code, parsed)
        throw apiErrorFrom(status, { detail: parsed }, raw)
      } catch (e) {
        if (e instanceof ApiError) throw e
      }
    }
    throw new ApiError(500, raw)
  }
  onProgress?.(1, 'Done')
  return job.result!
}

export async function health() {
  return handle<{ status: string; libreoffice: boolean; tesseract: boolean; pymupdf: string }>(
    await apiFetch('/api/health'),
  )
}

export function formatBytes(n: number): string {
  if (n < 1024) return `${n} B`
  if (n < 1024 * 1024) return `${(n / 1024).toFixed(1)} KB`
  if (n < 1024 * 1024 * 1024) return `${(n / 1024 / 1024).toFixed(1)} MB`
  return `${(n / 1024 / 1024 / 1024).toFixed(2)} GB`
}
