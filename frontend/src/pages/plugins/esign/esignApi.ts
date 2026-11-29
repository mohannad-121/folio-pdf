/**
 * Typed client for /api/esign (backend/app/tools/esign.py + backend/app/esign/).
 * Sender calls carry the user's bearer token (apiFetch). Recipient calls are token-gated and may
 * carry an `X-Esign-Session` header obtained from /verify (kept in sessionStorage per link).
 */
import { useEffect, useState } from 'react'
import { ApiError, apiErrorFrom, apiFetch, getJson, sendJson } from '../../../lib/api'

export const P = '/api/esign'

// ---- types ----------------------------------------------------------------------------------------

export type Role = 'signer' | 'approver' | 'acceptor' | 'form_filler' | 'certified_recipient' | 'cc' | 'delegator'
export type AuthMethod = 'email' | 'access_code' | 'email_otp' | 'sms_otp' | 'account'
export type Routing = 'sequential' | 'parallel' | 'hybrid'
export type FieldType =
  | 'signature'
  | 'initials'
  | 'date_signed'
  | 'full_name'
  | 'email'
  | 'company'
  | 'title'
  | 'text'
  | 'checkbox'
  | 'radio'
  | 'dropdown'
  | 'attachment'
  | 'stamp'
export type AgreementStatus = 'draft' | 'out_for_signature' | 'completed' | 'cancelled' | 'expired' | 'declined'
export type ParticipantStatus = 'waiting' | 'notified' | 'viewed' | 'signed' | 'approved' | 'declined' | 'delegated' | 'bounced'

export interface Validation {
  regex?: string
  max_len?: number
  format?: 'email' | 'number' | 'date' | 'phone' | 'zip' | 'none'
  date_format?: 'YYYY-MM-DD' | 'MM/DD/YYYY' | 'DD/MM/YYYY' | 'D MMM YYYY'
}

export interface ImageValue {
  method?: string
  text?: string
  image_url: string
}

export interface Participant {
  id: string
  order: number
  position: number
  label: string
  role: Role
  role_label: string
  email: string
  name: string
  auth_method: AuthMethod
  phone: string
  status: ParticipantStatus
  private_message: string
  can_delegate: boolean
  notified_at: string | null
  viewed_at: string | null
  signed_at: string | null
  last_reminded_at: string | null
  ip: string
  decline_reason: string
  delegated_to_id: string | null
  delegated_from_id: string | null
  current: boolean
}

export interface Field {
  id: string
  participant_id: string | null
  type: FieldType
  name: string
  label: string
  page: number
  rect: [number, number, number, number]
  required: boolean
  read_only: boolean
  options: string[]
  validation: Validation
  conditional: { field_id?: string; equals?: string }
  font_size: number
  anchor: boolean
  filled_at: string | null
  value: string | ImageValue | { name?: string; size?: number } | null
}

export interface AuditEntry {
  seq: number
  event: string
  actor: string
  email: string
  ip: string
  user_agent: string
  at: string
  data: Record<string, unknown>
  hash: string
}

export interface AgreementSummary {
  id: string
  name: string
  status: AgreementStatus
  message: string
  doc_id: string | null
  doc_name: string
  doc_version: number | null
  routing: Routing
  created: string
  updated: string
  sent_at: string | null
  completed_at: string | null
  expires_at: string | null
  reminder_policy: { every_days?: number; until?: string | null; expires_in_days?: number }
  ended_reason: string
  final_doc_id: string | null
  audit_doc_id: string | null
  template_id: string | null
  bulk_parent_id: string | null
  webform_id: string | null
  locale: string
  allow_delegation: boolean
  allow_download: boolean
  page_count: number
  pages: [number, number][]
  sender_name: string
  sender_email: string
  callback_url: string
  participants: Participant[]
  progress: { done: number; total: number }
  waiting_on: string[]
}

export interface AgreementDetail extends AgreementSummary {
  fields: Field[]
  audit: AuditEntry[]
  audit_chain: { valid: boolean; entries: number; broken_at: number | null; head: string }
  original_sha256: string
  signed_sha256: string
  seal_status: string
  downloads: string[]
  emails?: { to: string; kind: string; delivered: boolean; link: string }[]
  warnings?: string[]
}

export interface AgreementList {
  items: AgreementSummary[]
  total: number
  page: number
  page_size: number
  counts: Record<string, number>
}

export interface EsignConfig {
  auth_methods: AuthMethod[]
  roles: { id: Role; label: string }[]
  field_types: FieldType[]
  consent_text: string
  seal_configured: boolean
  accounts_enabled: boolean
  usage: { sent_this_month: number; monthly_limit: number | null; tier: string } | null
  bulk_cap: { pro: number; max: number }
}

export interface InboxItem {
  agreement_id: string
  name: string
  sender_name: string
  sender_email: string
  sent_at: string | null
  expires_at: string | null
  role: Role
  status: ParticipantStatus
  sign_path: string
}

/** What the composer sends for a participant. */
export interface ParticipantIn {
  key: string
  email: string
  name: string
  role: Role
  order: number
  auth_method: AuthMethod
  access_code?: string
  phone?: string
  private_message: string
  label?: string
  can_delegate?: boolean
}

export interface FieldIn {
  key: string
  participant: string // participant key
  type: FieldType
  name?: string
  label: string
  page: number
  rect: [number, number, number, number]
  required: boolean
  read_only: boolean
  options: string[]
  validation: Validation
  conditional: { field: string; equals: string } | null
  font_size: number
  value: string
  anchor?: boolean
}

export interface AgreementIn {
  name: string
  doc_id?: string | null
  file_id?: string | null
  message: string
  participants: ParticipantIn[]
  fields: FieldIn[]
  routing: Routing
  expires_in_days: number | null
  reminders: { every_days: number; until?: string | null } | null
  allow_delegation: boolean
  allow_download: boolean
  callback_url?: string | null
  send?: boolean
}

export interface TemplateParticipant {
  label: string
  role: Role
  order: number
  auth_method: AuthMethod
  email?: string | null
  name?: string
  private_message?: string
}

export interface TemplateField extends Omit<FieldIn, 'participant'> {
  participant: number
}

export interface Template {
  id: string
  name: string
  doc_id: string
  message: string
  routing: Routing
  participants: TemplateParticipant[]
  fields: TemplateField[]
  expires_in_days: number | null
  reminders: { every_days?: number; until?: string | null }
  created: string
  updated: string
  page_count: number | null
  pages?: [number, number][]
  doc_name?: string
}

export interface BulkSend {
  id: string
  name: string
  template_id: string
  csv_name: string
  status: 'processing' | 'completed' | 'failed'
  total: number
  created_count: number
  failed_count: number
  errors: { row: number; email: string; error: string }[]
  created: string
  children: Record<string, number>
  agreements?: AgreementSummary[]
}

export interface WebForm {
  id: string
  name: string
  template_id: string
  active: boolean
  has_password: boolean
  counter_signers: { email: string; name: string; auth_method: string }[]
  max_submissions: number | null
  submissions: number
  created: string
  updated: string
  url: string
  path: string
  embed: string
  agreements?: AgreementSummary[]
}

// ---- recipient types -----------------------------------------------------------------------------

export interface RecipientField {
  id: string
  type: FieldType
  name: string
  label: string
  page: number
  rect: [number, number, number, number]
  required: boolean
  read_only: boolean
  options: string[]
  validation: Validation
  conditional: { field_id?: string; equals?: string }
  font_size: number
  mine: boolean
  filled: boolean
  value: string | ImageValue | { name?: string; size?: number } | null
}

export interface SignAuthRequired {
  auth_required: true
  auth_method: AuthMethod
  agreement: { name: string; sender_name: string; sender_email: string }
  participant: { name: string; email_hint: string; role: Role; role_label: string }
  signed_in_as: string | null
}

export interface SignView {
  auth_required: false
  agreement: {
    id: string
    name: string
    message: string
    status: AgreementStatus
    sender_name: string
    sender_email: string
    document: string
    page_count: number
    pages: [number, number][]
    expires_at: string | null
    allow_delegation: boolean
    locale: string
  }
  participant: {
    id: string
    name: string
    email: string
    role: Role
    role_label: string
    status: ParticipantStatus
    auth_method: AuthMethod
    private_message: string
    can_delegate: boolean
    consented: boolean
  }
  progress: { name: string; role: Role; status: ParticipantStatus; order: number; current: boolean; me: boolean }[]
  consent_text: string
  fields: RecipientField[]
  others: RecipientField[]
}

// ---- helpers -------------------------------------------------------------------------------------

export function errorMessage(e: unknown): string {
  if (e instanceof ApiError || e instanceof Error) return e.message
  return String(e)
}

export const STATUS_LABEL: Record<string, string> = {
  draft: 'Draft',
  out_for_signature: 'Out for signature',
  completed: 'Completed',
  cancelled: 'Cancelled',
  expired: 'Expired',
  declined: 'Declined',
  waiting: 'Waiting',
  notified: 'Sent',
  viewed: 'Viewed',
  signed: 'Signed',
  approved: 'Approved',
  delegated: 'Delegated',
  bounced: 'Email bounced',
}

export const AUTH_LABEL: Record<string, string> = {
  email: 'Email link',
  access_code: 'Access code',
  email_otp: 'Email code',
  sms_otp: 'SMS code',
  account: 'Folio account',
}

export const FIELD_LABEL: Record<FieldType, string> = {
  signature: 'Signature',
  initials: 'Initials',
  date_signed: 'Date signed',
  full_name: 'Full name',
  email: 'Email',
  company: 'Company',
  title: 'Title',
  text: 'Text',
  checkbox: 'Checkbox',
  radio: 'Radio group',
  dropdown: 'Dropdown',
  attachment: 'Attachment',
  stamp: 'Stamp',
}

export const FIELD_SIZE: Record<FieldType, [number, number]> = {
  signature: [170, 42],
  initials: [60, 32],
  date_signed: [110, 20],
  full_name: [170, 20],
  email: [170, 20],
  company: [170, 20],
  title: [170, 20],
  text: [170, 20],
  checkbox: [14, 14],
  radio: [120, 44],
  dropdown: [140, 20],
  attachment: [160, 22],
  stamp: [110, 110],
}

/** One colour per participant (fields on the page use it). */
export const PARTICIPANT_COLORS = ['#2563eb', '#db2777', '#059669', '#d97706', '#7c3aed', '#0891b2', '#dc2626', '#4d7c0f']
export const colorFor = (i: number) => PARTICIPANT_COLORS[((i % PARTICIPANT_COLORS.length) + PARTICIPANT_COLORS.length) % PARTICIPANT_COLORS.length]

export function fmtDate(iso: string | null | undefined, withTime = true): string {
  if (!iso) return '-'
  const d = new Date(iso)
  if (Number.isNaN(d.getTime())) return iso
  return withTime ? d.toLocaleString(undefined, { dateStyle: 'medium', timeStyle: 'short' }) : d.toLocaleDateString(undefined, { dateStyle: 'medium' })
}

export function newKey(prefix = 'k'): string {
  return `${prefix}${Math.random().toString(36).slice(2, 10)}${Date.now().toString(36).slice(-4)}`
}

/** Fetch an image/PDF (with auth headers) as an object URL; revoked on change/unmount. */
export function useBlobUrl(path: string | null, headers?: Record<string, string>): { url: string | null; error: string | null } {
  const [state, setState] = useState<{ url: string | null; error: string | null; path: string | null }>({ url: null, error: null, path: null })
  const headerKey = headers ? JSON.stringify(headers) : ''
  useEffect(() => {
    if (!path) return
    let alive = true
    let made: string | null = null
    apiFetch(path, { headers: headerKey ? (JSON.parse(headerKey) as Record<string, string>) : undefined })
      .then(async (res) => {
        if (!res.ok) {
          let body: unknown = null
          try {
            body = await res.json()
          } catch {
            /* not JSON */
          }
          throw apiErrorFrom(res.status, body, 'Could not load the page')
        }
        return res.blob()
      })
      .then((blob) => {
        if (!alive) return
        made = URL.createObjectURL(blob)
        setState({ url: made, error: null, path })
      })
      .catch((e: unknown) => alive && setState({ url: null, error: errorMessage(e), path }))
    return () => {
      alive = false
      if (made) URL.revokeObjectURL(made)
    }
  }, [path, headerKey])
  return state.path === path ? { url: state.url, error: state.error } : { url: null, error: null }
}

export async function downloadFile(path: string, fallbackName: string, headers?: Record<string, string>): Promise<void> {
  const res = await apiFetch(path, { headers })
  if (!res.ok) {
    let body: unknown = null
    try {
      body = await res.json()
    } catch {
      /* not JSON */
    }
    throw apiErrorFrom(res.status, body, 'Download failed')
  }
  const cd = res.headers.get('content-disposition') ?? ''
  const name = /filename="([^"]+)"/.exec(cd)?.[1] ?? fallbackName
  const blob = await res.blob()
  const url = URL.createObjectURL(blob)
  const a = document.createElement('a')
  a.href = url
  a.download = name
  document.body.appendChild(a)
  a.click()
  a.remove()
  window.setTimeout(() => URL.revokeObjectURL(url), 5000)
}

// ---- sender API ------------------------------------------------------------------------------------

export const getConfig = () => getJson<EsignConfig>(`${P}/config`)
export function listAgreements(p: { status?: string; q?: string; page?: number; pageSize?: number; bulkId?: string } = {}) {
  const q = new URLSearchParams()
  if (p.status) q.set('status', p.status)
  if (p.q) q.set('q', p.q)
  if (p.bulkId) q.set('bulk_id', p.bulkId)
  q.set('page', String(p.page ?? 1))
  q.set('page_size', String(p.pageSize ?? 25))
  return getJson<AgreementList>(`${P}/agreements?${q}`)
}
export const getInbox = () => getJson<{ items: InboxItem[]; email: string | null }>(`${P}/inbox`)
export const getAgreement = (id: string) => getJson<AgreementDetail>(`${P}/agreements/${id}`)
export const createAgreement = (body: AgreementIn) => sendJson<AgreementDetail>('POST', `${P}/agreements`, body)
export const updateAgreement = (id: string, body: Partial<AgreementIn>) => sendJson<AgreementDetail>('PUT', `${P}/agreements/${id}`, body)
export const sendAgreement = (id: string) => sendJson<AgreementDetail>('POST', `${P}/agreements/${id}/send`)
export const deleteAgreement = (id: string) => sendJson<{ deleted: boolean }>('DELETE', `${P}/agreements/${id}`)
export const remindAgreement = (id: string, message = '', participantIds?: string[]) =>
  sendJson<{ reminded: number; emails: { delivered: boolean; to: string; link: string }[] }>('POST', `${P}/agreements/${id}/remind`, {
    message,
    participant_ids: participantIds ?? null,
  })
export const cancelAgreement = (id: string, reason: string) => sendJson<AgreementDetail>('POST', `${P}/agreements/${id}/cancel`, { reason })
export const replaceParticipant = (id: string, participantId: string, email: string, name: string, reason: string) =>
  sendJson<AgreementDetail>('POST', `${P}/agreements/${id}/replace-participant`, { participant_id: participantId, email, name, reason })
export interface DetectProposal {
  type: FieldType
  page: number
  rect: [number, number, number, number]
  participant: number
  source: string
  anchor: boolean
  label: string
}
export const detectFields = (id: string) => sendJson<{ proposals: DetectProposal[]; applied: number }>('POST', `${P}/agreements/${id}/detect-fields`, { apply: false })
export const verifyAudit = (id: string) => getJson<AgreementDetail['audit_chain']>(`${P}/agreements/${id}/audit/verify`)
export const agreementPagePath = (id: string, page: number, scale = 1.5) => `${P}/agreements/${id}/pages/${page}?scale=${scale}`
export const agreementDownloadPath = (id: string, which: string) => `${P}/agreements/${id}/download?which=${which}`

// templates
export const listTemplates = () => getJson<{ items: Template[] }>(`${P}/templates`)
export const getTemplate = (id: string) => getJson<Template>(`${P}/templates/${id}`)
export const createTemplate = (body: unknown) => sendJson<Template>('POST', `${P}/templates`, body)
export const updateTemplate = (id: string, body: unknown) => sendJson<Template>('PUT', `${P}/templates/${id}`, body)
export const deleteTemplate = (id: string) => sendJson<{ deleted: boolean }>('DELETE', `${P}/templates/${id}`)
export const templateFromAgreement = (agreementId: string, name?: string) =>
  sendJson<Template>('POST', `${P}/templates/from-agreement`, { agreement_id: agreementId, name })
export const applyTemplate = (id: string, body: unknown) => sendJson<AgreementDetail>('POST', `${P}/templates/${id}/use`, body)
export const templatePagePath = (id: string, page: number, scale = 1.5) => `${P}/templates/${id}/pages/${page}?scale=${scale}`

// bulk
export const listBulk = () => getJson<{ items: BulkSend[] }>(`${P}/bulk`)
export const getBulk = (id: string) => getJson<BulkSend>(`${P}/bulk/${id}`)
export const startBulk = (body: { template_id: string; file_id: string; name?: string; message?: string | null }) =>
  sendJson<BulkSend & { emails: number; emails_delivered: number }>('POST', `${P}/bulk`, body)

// web forms
export const listWebForms = () => getJson<{ items: WebForm[] }>(`${P}/webforms`)
export const getWebForm = (id: string) => getJson<WebForm>(`${P}/webforms/${id}`)
export const createWebForm = (body: unknown) => sendJson<WebForm>('POST', `${P}/webforms`, body)
export const patchWebForm = (id: string, body: unknown) => sendJson<WebForm>('PATCH', `${P}/webforms/${id}`, body)
export const deleteWebForm = (id: string) => sendJson<{ deleted: boolean }>('DELETE', `${P}/webforms/${id}`)

// ---- recipient API ---------------------------------------------------------------------------------

const SESSION_KEY = (token: string) => `folio-esign-session:${token.slice(0, 24)}`

export function loadSession(token: string): string | null {
  try {
    return sessionStorage.getItem(SESSION_KEY(token))
  } catch {
    return null
  }
}

export function saveSession(token: string, session: string | null): void {
  try {
    if (session) sessionStorage.setItem(SESSION_KEY(token), session)
    else sessionStorage.removeItem(SESSION_KEY(token))
  } catch {
    /* storage unavailable: the session lives in memory only */
  }
}

async function recipientCall<T>(method: 'GET' | 'POST', path: string, session: string | null, body?: unknown): Promise<T> {
  const headers: Record<string, string> = { Accept: 'application/json' }
  if (session) headers['X-Esign-Session'] = session
  if (body !== undefined) headers['Content-Type'] = 'application/json'
  const res = await apiFetch(path, { method, headers, body: body === undefined ? undefined : JSON.stringify(body) })
  const text = await res.text()
  let data: unknown = null
  try {
    data = text ? JSON.parse(text) : null
  } catch {
    data = null
  }
  if (!res.ok) throw apiErrorFrom(res.status, data, res.statusText || `HTTP ${res.status}`)
  return data as T
}

export const signGet = (token: string, s: string | null) => recipientCall<SignView | SignAuthRequired>('GET', `${P}/sign/${token}`, s)
export const signOtp = (token: string) =>
  recipientCall<{ sent: boolean; channel: string; to: string; delivered: boolean; expires_in: number }>('POST', `${P}/sign/${token}/otp`, null)
export const signVerify = (token: string, code: string) =>
  recipientCall<{ session: string; expires_at: string }>('POST', `${P}/sign/${token}/verify`, null, { code })
export const signConsent = (token: string, s: string | null) => recipientCall<{ consented: boolean }>('POST', `${P}/sign/${token}/consent`, s)
export const signSaveFields = (token: string, s: string | null, values: Record<string, unknown>) =>
  recipientCall<{ fields: RecipientField[] }>('POST', `${P}/sign/${token}/fields`, s, { values })
export const signSubmit = (token: string, s: string | null) =>
  recipientCall<{ status: string; agreement_status: AgreementStatus; download_available: boolean }>('POST', `${P}/sign/${token}/submit`, s)
export const signDecline = (token: string, s: string | null, reason: string) =>
  recipientCall<{ status: string }>('POST', `${P}/sign/${token}/decline`, s, { reason })
export const signDelegate = (token: string, s: string | null, email: string, name: string, reason: string) =>
  recipientCall<{ status: string; delivered: boolean }>('POST', `${P}/sign/${token}/delegate`, s, { email, name, reason })
export const signPagePath = (token: string, page: number, scale = 1.5) => `${P}/sign/${token}/pages/${page}?scale=${scale}`
export const signDownloadPath = (token: string, which = 'combined') => `${P}/sign/${token}/download?which=${which}`

export async function signUploadAttachment(token: string, s: string | null, fieldId: string, file: File): Promise<RecipientField> {
  const form = new FormData()
  form.append('file', file, file.name)
  const res = await apiFetch(`${P}/sign/${token}/fields/${fieldId}/attachment`, {
    method: 'POST',
    headers: s ? { 'X-Esign-Session': s } : undefined,
    body: form,
  })
  const data: unknown = await res.json().catch(() => null)
  if (!res.ok) throw apiErrorFrom(res.status, data, 'Upload failed')
  return data as RecipientField
}

// web form (public)
export const formGet = (token: string) =>
  recipientCall<{ name: string; message: string; sender_name: string; needs_password: boolean; role: Role; role_label: string; fields: number; counter_signers: number; consent_text: string }>(
    'GET',
    `${P}/form/${token}`,
    null,
  )
export const formStart = (token: string, email: string, name: string, password?: string) =>
  recipientCall<{ verification_id: string; delivered: boolean; to: string; expires_in: number }>('POST', `${P}/form/${token}/start`, null, {
    email,
    name,
    password: password || null,
  })
export const formVerify = (token: string, verificationId: string, code: string) =>
  recipientCall<{ sign_path: string; token: string; session: string }>('POST', `${P}/form/${token}/verify`, null, {
    verification_id: verificationId,
    code,
  })
