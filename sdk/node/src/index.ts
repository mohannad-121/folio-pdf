/**
 * AM PDF Editor - small, hand-written TypeScript helpers for the REST API (Node 18+, Deno, Bun, browsers).
 *
 *   import { FolioClient, verifyWebhookSignature } from '@folio-pdf/sdk'
 *
 *   const folio = new FolioClient({ baseUrl: 'https://folio.example.com', apiKey: process.env.FOLIO_API_KEY })
 *   const [doc] = await folio.upload([{ name: 'scan.pdf', data: await readFile('scan.pdf') }])
 *   const result = await folio.runTool('/api/ocr/pdf', { file_id: doc.file_id, language: 'eng' })
 *   const files = await folio.downloadOutputs(result)      // [{ name, data: Uint8Array }]
 *
 * Tools answer with a result ({ outputs, data, warnings }) or a job ({ job_id, state }); runTool()
 * waits for jobs. For a generated client covering every endpoint see sdk/README.md.
 */

export const VERSION = '1.0.0'
export const SIGNATURE_HEADER = 'X-Folio-Signature'

export interface FileOut {
  file_id: string
  name: string
  size: number
  content_type: string
  download_url: string
  page_count?: number | null
  [k: string]: unknown
}

export interface ToolResult {
  outputs: FileOut[]
  data?: unknown
  warnings?: string[]
}

export interface Job {
  job_id: string
  state: 'queued' | 'running' | 'done' | 'error'
  progress: number
  message?: string | null
  result?: ToolResult | null
  error?: string | null
}

export class FolioError extends Error {
  readonly status: number
  readonly detail: unknown
  constructor(message: string, status: number, detail?: unknown) {
    super(message)
    this.name = 'FolioError'
    this.status = status
    this.detail = detail
  }
  get code(): string | undefined {
    const d = this.detail as { code?: unknown } | null
    return d && typeof d.code === 'string' ? d.code : undefined
  }
}

export class JobFailedError extends FolioError {
  readonly job: Job
  constructor(job: Job) {
    super(`Job ${job.job_id} failed: ${job.error ?? 'unknown error'}`, 200, job)
    this.name = 'JobFailedError'
    this.job = job
  }
}

export interface ClientOptions {
  baseUrl: string
  /** An AM PDF Editor API key (folio_...). Omit on a server without accounts. */
  apiKey?: string
  /** Custom fetch (tests, proxies). Defaults to globalThis.fetch. */
  fetch?: typeof fetch
}

export interface UploadInput {
  name: string
  data: Blob | ArrayBuffer | Uint8Array
  type?: string
}

export interface WaitOptions {
  timeoutMs?: number
  initialDelayMs?: number
  maxDelayMs?: number
  signal?: AbortSignal
  onProgress?: (job: Job) => void
}

const isJob = (x: unknown): x is Job => !!x && typeof x === 'object' && 'job_id' in x && 'state' in x

function sleep(ms: number, signal?: AbortSignal): Promise<void> {
  return new Promise((resolve, reject) => {
    if (signal?.aborted) return reject(signal.reason ?? new Error('aborted'))
    const t = setTimeout(resolve, ms)
    signal?.addEventListener(
      'abort',
      () => {
        clearTimeout(t)
        reject(signal.reason ?? new Error('aborted'))
      },
      { once: true },
    )
  })
}

export class FolioClient {
  readonly baseUrl: string
  private readonly apiKey?: string
  private readonly fetchImpl: typeof fetch

  constructor(opts: ClientOptions) {
    const base = opts.baseUrl.replace(/\/+$/, '')
    if (!/^https?:\/\//i.test(base)) throw new Error('baseUrl must be an http(s) URL')
    this.baseUrl = base
    this.apiKey = opts.apiKey
    const f = opts.fetch ?? globalThis.fetch
    if (!f) throw new Error('No fetch implementation available (Node 18+ required)')
    this.fetchImpl = f.bind(globalThis)
  }

  private headers(extra: Record<string, string> = {}): Record<string, string> {
    return { Accept: 'application/json', ...(this.apiKey ? { Authorization: `Bearer ${this.apiKey}` } : {}), ...extra }
  }

  private async check<T>(res: Response): Promise<T> {
    if (!res.ok) {
      let detail: unknown = null
      try {
        detail = ((await res.json()) as { detail?: unknown }).detail
      } catch {
        /* not JSON */
      }
      const msg = typeof detail === 'string' ? detail : (detail as { message?: string } | null)?.message
      throw new FolioError(`HTTP ${res.status}: ${msg ?? res.statusText}`, res.status, detail)
    }
    if (res.status === 204) return undefined as T
    return (await res.json()) as T
  }

  async get<T = unknown>(path: string): Promise<T> {
    return this.check<T>(await this.fetchImpl(this.baseUrl + path, { headers: this.headers() }))
  }

  async post<T = unknown>(path: string, body: unknown): Promise<T> {
    return this.check<T>(
      await this.fetchImpl(this.baseUrl + path, {
        method: 'POST',
        headers: this.headers({ 'Content-Type': 'application/json' }),
        body: JSON.stringify(body ?? {}),
      }),
    )
  }

  /** Upload one or more files; returns a FileOut per file. */
  async upload(files: UploadInput[]): Promise<FileOut[]> {
    const form = new FormData()
    for (const f of files) {
      const blob = f.data instanceof Blob ? f.data : new Blob([f.data as BlobPart], { type: f.type ?? 'application/octet-stream' })
      form.append('files', blob, f.name)
    }
    return this.check<FileOut[]>(await this.fetchImpl(`${this.baseUrl}/api/files`, { method: 'POST', headers: this.headers(), body: form }))
  }

  /** POST a tool endpoint; jobs are awaited (unless wait is false) and their result returned. */
  async runTool(path: string, body: Record<string, unknown>, opts: WaitOptions & { wait?: boolean } = {}): Promise<ToolResult> {
    const p = path.startsWith('/') ? path : `/api/${path}`
    const out = await this.post<ToolResult | Job>(p, body)
    if (isJob(out)) {
      if (opts.wait === false) return { outputs: [], data: out }
      const job = await this.waitForJob(out.job_id, opts)
      return job.result ?? { outputs: [] }
    }
    return out
  }

  /** Poll GET /api/jobs/{id} with exponential backoff (and jitter) until done or error. */
  async waitForJob(jobId: string, opts: WaitOptions = {}): Promise<Job> {
    const deadline = Date.now() + (opts.timeoutMs ?? 600_000)
    let delay = opts.initialDelayMs ?? 500
    const max = opts.maxDelayMs ?? 5000
    for (;;) {
      const job = await this.get<Job>(`/api/jobs/${encodeURIComponent(jobId)}`)
      opts.onProgress?.(job)
      if (job.state === 'done') return job
      if (job.state === 'error') throw new JobFailedError(job)
      if (Date.now() + delay > deadline) throw new Error(`Job ${jobId} did not finish in time (last state: ${job.state})`)
      await sleep(delay * (0.8 + Math.random() * 0.4), opts.signal)
      delay = Math.min(max, delay * 1.6)
    }
  }

  /** Download one file's bytes. */
  async download(file: FileOut | string): Promise<{ name: string; data: Uint8Array; type: string }> {
    const id = typeof file === 'string' ? file : file.file_id
    const res = await this.fetchImpl(`${this.baseUrl}/api/files/${encodeURIComponent(id)}/download`, { headers: this.headers({ Accept: '*/*' }) })
    if (!res.ok) await this.check(res)
    const data = new Uint8Array(await res.arrayBuffer())
    return { name: typeof file === 'string' ? id : file.name, data, type: res.headers.get('content-type') ?? 'application/octet-stream' }
  }

  /** Download every output of a tool result (or a finished job). */
  async downloadOutputs(result: ToolResult | Job): Promise<{ name: string; data: Uint8Array; type: string }[]> {
    const res = isJob(result) ? result.result : result
    const out = []
    for (const f of res?.outputs ?? []) out.push(await this.download(f))
    return out
  }
}

// ---- webhooks ---------------------------------------------------------------------------------

function toBytes(x: string | ArrayBuffer | Uint8Array): Uint8Array {
  if (typeof x === 'string') return new TextEncoder().encode(x)
  return x instanceof Uint8Array ? x : new Uint8Array(x)
}

function hex(buf: ArrayBuffer): string {
  return Array.from(new Uint8Array(buf), (b) => b.toString(16).padStart(2, '0')).join('')
}

/** Constant-time comparison of two strings (length is not secret). */
export function timingSafeEqual(a: string, b: string): boolean {
  const x = toBytes(a)
  const y = toBytes(b)
  let diff = x.length ^ y.length
  const n = Math.max(x.length, y.length)
  for (let i = 0; i < n; i++) diff |= (x[i] ?? 0) ^ (y[i] ?? 0)
  return diff === 0
}

async function hmacHex(secret: string, data: Uint8Array): Promise<string> {
  const subtle = globalThis.crypto?.subtle
  if (!subtle) throw new Error('Web Crypto is not available (Node 18+ required)')
  const key = await subtle.importKey('raw', toBytes(secret) as BufferSource, { name: 'HMAC', hash: 'SHA-256' }, false, ['sign'])
  return hex(await subtle.sign('HMAC', key, data as BufferSource))
}

/** The legacy X-Folio-Signature value for a body: `sha256=<hex HMAC-SHA256>` (body only). */
export async function signWebhookBody(secret: string, body: string | ArrayBuffer | Uint8Array): Promise<string> {
  return `sha256=${await hmacHex(secret, toBytes(body))}`
}

/** The X-Folio-Signature-V2 value: `t=<timestamp>,v1=<hex HMAC-SHA256 of "<timestamp>.<body>">`. */
export async function signWebhookV2(secret: string, timestamp: string | number, body: string | ArrayBuffer | Uint8Array): Promise<string> {
  const t = String(timestamp)
  const prefix = toBytes(`${t}.`)
  const raw = toBytes(body)
  const data = new Uint8Array(prefix.length + raw.length)
  data.set(prefix)
  data.set(raw, prefix.length)
  return `t=${t},v1=${await hmacHex(secret, data)}`
}

export interface VerifyOptions {
  /** The X-Folio-Timestamp header, used with the legacy signature only (V2 signs its own `t`). */
  timestamp?: string | number | null
  /** Reject deliveries older than this many seconds (replay protection). */
  toleranceSeconds?: number
}

/**
 * Verify a webhook delivery. `body` must be the raw request body (e.g. express.raw()). `signature`
 * is the X-Folio-Signature-V2 header (recommended: it also signs the timestamp, so a replay with a
 * rewritten timestamp fails) or the legacy X-Folio-Signature header. Returns false on any mismatch.
 */
export async function verifyWebhookSignature(body: string | ArrayBuffer | Uint8Array, signature: string | null | undefined, secret: string, opts: VerifyOptions = {}): Promise<boolean> {
  if (!secret || !signature) return false
  const sig = signature.trim()
  let timestamp = opts.timestamp
  if (sig.startsWith('t=')) {
    const parts = Object.fromEntries(sig.split(',').map((p) => [p.slice(0, p.indexOf('=')), p.slice(p.indexOf('=') + 1)]))
    const t = parts.t ?? ''
    if (!/^\d+$/.test(t) || !parts.v1) return false
    if (!timingSafeEqual(await signWebhookV2(secret, t, body), `t=${t},v1=${parts.v1}`)) return false
    timestamp = t
  } else if (!timingSafeEqual(await signWebhookBody(secret, body), sig)) {
    return false
  }
  if (opts.toleranceSeconds !== undefined) {
    const ts = Number(timestamp)
    if (!Number.isFinite(ts) || Math.abs(Date.now() / 1000 - ts) > opts.toleranceSeconds) return false
  }
  return true
}
