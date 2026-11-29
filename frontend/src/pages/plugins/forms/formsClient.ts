/** Typed client for /api/forms/distributions and the public /api/forms/fill (form_distribution.py). */
import { API_BASE, ApiError, apiFetch, getJson, sendJson } from '../../../lib/api'
import { translate } from '../../../lib/i18n'

export function errorMessage(e: unknown): string {
  if (e instanceof ApiError || e instanceof Error) return e.message
  return String(e)
}

export interface Counts {
  total: number
  responded: number
  opened: number
  pending: number
}

export interface Distribution {
  id: string
  title: string
  message: string
  file_name: string
  file_size: number
  page_count: number
  fields: string[]
  library_doc_id: string | null
  deadline: string | null
  closed: boolean
  closed_at: string | null
  allow_resubmit: boolean
  notify_on_response: boolean
  created_at: string
  updated_at: string
  counts: Counts
}

export interface Recipient {
  id: string
  email: string
  name: string
  status: 'pending' | 'opened' | 'responded'
  link: string
  invited_at: string | null
  opened_at: string | null
  responded_at: string | null
  reminded_at: string | null
  reminders: number
  email_delivered: boolean
}

export interface ResponseRow {
  id: string
  recipient_id: string
  name: string
  email: string
  format: string
  values: Record<string, string | boolean | string[]>
  has_file: boolean
  submissions: number
  submitted_at: string | null
}

export interface Delivery {
  recipient_id: string
  email: string
  link: string
  delivered: boolean
}

export interface Tracker extends Distribution {
  recipients: Recipient[]
  responses: ResponseRow[]
}

export interface RecipientIn {
  email: string
  name?: string
}

export interface CreateBody {
  file_id?: string
  library_doc_id?: string
  title: string
  message: string
  deadline: string | null
  recipients: RecipientIn[]
  allow_resubmit: boolean
  notify_on_response: boolean
}

const P = '/api/forms/distributions'

export async function listDistributions(): Promise<Distribution[]> {
  return (await getJson<{ items: Distribution[] }>(P)).items
}

export function getTracker(id: string): Promise<Tracker> {
  return getJson<Tracker>(`${P}/${encodeURIComponent(id)}`)
}

export function createDistribution(body: CreateBody): Promise<Tracker & { deliveries: Delivery[]; skipped: string[] }> {
  return sendJson('POST', P, body)
}

export function addRecipients(id: string, recipients: RecipientIn[]): Promise<{ recipients: Recipient[]; deliveries: Delivery[]; skipped: string[] }> {
  return sendJson('POST', `${P}/${encodeURIComponent(id)}/recipients`, { recipients })
}

export function remind(id: string, message = '', recipientIds?: string[]): Promise<{ reminded: Delivery[]; skipped: { email: string; reason: string }[] }> {
  return sendJson('POST', `${P}/${encodeURIComponent(id)}/remind`, { message, recipient_ids: recipientIds ?? null })
}

export function closeDistribution(id: string): Promise<Distribution> {
  return sendJson('POST', `${P}/${encodeURIComponent(id)}/close`)
}

export function deleteDistribution(id: string): Promise<{ deleted: boolean }> {
  return sendJson('DELETE', `${P}/${encodeURIComponent(id)}`)
}

/** Fetch with the user's token and save the file (export, response PDFs). */
export async function downloadAuthed(path: string, fallbackName: string): Promise<void> {
  const r = await apiFetch(path)
  if (!r.ok) {
    let msg = translate('forms.formsClient.downloadFailedStatus', { status: r.status })
    try {
      const j = (await r.json()) as { detail?: { message?: string } | string }
      msg = typeof j.detail === 'string' ? j.detail : (j.detail?.message ?? msg)
    } catch {
      // not JSON
    }
    throw new Error(msg)
  }
  const blob = await r.blob()
  const cd = r.headers.get('content-disposition') ?? ''
  const name = /filename="?([^";]+)"?/i.exec(cd)?.[1] ?? fallbackName
  const url = URL.createObjectURL(blob)
  const a = document.createElement('a')
  a.href = url
  a.download = name
  document.body.appendChild(a)
  a.click()
  a.remove()
  window.setTimeout(() => URL.revokeObjectURL(url), 2000)
}

export function exportPath(id: string, format: 'csv' | 'xlsx' | 'json'): string {
  return `${P}/${encodeURIComponent(id)}/export?format=${format}`
}

export function responseFilePath(id: string, responseId: string): string {
  return `${P}/${encodeURIComponent(id)}/responses/${encodeURIComponent(responseId)}/file`
}

/** "Ann Lee <ann@example.com>", "ann@example.com", one per line or separated by commas / semicolons. */
export function parseRecipients(text: string): { ok: RecipientIn[]; bad: string[] } {
  const ok: RecipientIn[] = []
  const bad: string[] = []
  const seen = new Set<string>()
  for (const raw of text.split(/[\n;,]+/)) {
    const part = raw.trim()
    if (!part) continue
    const m = /^(.*?)<\s*([^<>\s]+@[^<>\s]+)\s*>$/.exec(part)
    const email = (m ? m[2] : part).trim().toLowerCase()
    const name = (m ? m[1] : '').trim().replace(/^"|"$/g, '')
    if (!/^[^@\s]+@[^@\s]+\.[^@\s]+$/.test(email)) {
      bad.push(part)
      continue
    }
    if (seen.has(email)) continue
    seen.add(email)
    ok.push({ email, name })
  }
  return { ok, bad }
}

// ---- public fill page --------------------------------------------------------------------------

export interface PublicForm {
  title: string
  message: string
  owner_name: string
  file_name: string
  page_count: number
  fields: string[]
  deadline: string | null
  closed: boolean
  status: 'pending' | 'opened' | 'responded'
  responded_at: string | null
  allow_resubmit: boolean
  can_submit: boolean
  recipient: { name: string; email: string }
  pdf_url: string
  submit_url: string
  opened_url?: string
}

export function getPublicForm(token: string): Promise<PublicForm> {
  return getJson<PublicForm>(`/api/forms/fill/${encodeURIComponent(token)}`)
}

/** Tell the tracker that a person opened the form (GETs never do, so link scanners don't count). */
export async function markPublicOpened(form: PublicForm): Promise<void> {
  if (!form.opened_url) return
  try {
    await fetch(`${API_BASE}${form.opened_url}`, { method: 'POST', credentials: 'omit' })
  } catch {
    /* best effort */
  }
}

export async function getPublicPdf(form: PublicForm): Promise<ArrayBuffer> {
  const r = await fetch(`${API_BASE}${form.pdf_url}`, { credentials: 'omit' })
  if (!r.ok) throw new Error(translate('forms.formsClient.theFormCouldNotBe', { status: r.status }))
  return r.arrayBuffer()
}

export async function submitPublic(form: PublicForm, values: Record<string, string | boolean | string[]>): Promise<{ ok: boolean; submitted_at: string }> {
  const r = await fetch(`${API_BASE}${form.submit_url}`, {
    method: 'POST',
    credentials: 'omit',
    headers: { 'Content-Type': 'application/json', Accept: 'application/json' },
    body: JSON.stringify({ values }),
  })
  const j = (await r.json().catch(() => ({}))) as { detail?: { message?: string } | string; ok?: boolean; submitted_at?: string }
  if (!r.ok) throw new Error(typeof j.detail === 'string' ? j.detail : (j.detail?.message ?? translate('forms.formsClient.theFormCouldNotBe2', { status: r.status })))
  return { ok: !!j.ok, submitted_at: j.submitted_at ?? '' }
}
