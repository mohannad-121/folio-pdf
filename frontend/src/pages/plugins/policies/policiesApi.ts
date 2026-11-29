/**
 * Types and calls for the security-policy and redaction-code pages.
 * Backend: app/tools/policies.py (/api/policies/*) and the trust store in app/tools/certificates.py.
 */
import { ApiError, apiFetch, getJson, runTool, sendJson, type FileOut, type ToolResult } from '../../../lib/api'
import { translate } from '../../../lib/i18n'

/* ------------------------------------------------------------------ policies */

export type PrintLevel = 'none' | 'low' | 'high'
export type ModifyLevel = 'none' | 'assembly' | 'forms' | 'annotations' | 'all'
export type EncryptionAlg = 'aes-256' | 'aes-128' | 'rc4-128'
export type PolicyKind = 'password' | 'certificate' | 'folio'

export interface Permissions {
  print: PrintLevel
  modify: ModifyLevel
  copy: boolean
  accessibility: boolean
}

export interface Recipient {
  subject: string
  issuer: string
  serial: string
  fingerprint: string
  not_after: string
}

export interface Policy {
  id: string
  name: string
  description: string
  kind: PolicyKind
  builtin: boolean
  settings: {
    has_user_password: boolean
    has_owner_password: boolean
    permissions: Permissions
    encryption: EncryptionAlg
    encrypt_metadata: boolean
    recipients: Recipient[]
    /** AM PDF Editor-managed policies: checked by AM PDF Editor readers every time the document is opened. */
    expires_at?: string | null
    allowed_users?: string[]
    expiry_action?: ExpiryAction
  }
  /** Shared with one of your organizations: usable, not editable (duplicate it to change it). */
  readonly?: boolean
  shared?: SharedInfo
  applied_count: number
  last_applied_at: string | null
  created_at: string | null
  updated_at: string | null
}

/** A recipient reference sent to the API: a stored entry (by fingerprint), an uploaded file id or a trust-store id. */
export type RecipientRef = Recipient | string

export interface PolicyBody {
  name: string
  description: string
  kind: PolicyKind
  settings: {
    user_password?: string | null
    owner_password?: string | null
    permissions: Permissions
    encryption: EncryptionAlg
    encrypt_metadata: boolean
    recipients?: RecipientRef[]
  }
}

export interface PolicySaved {
  policy: Policy
  warnings: string[]
}

export type ExpiryAction = 'block' | 'read_only'

export interface SharedInfo {
  org_id: string
  org_name: string
  shared_by: string
}

export type DocState = 'ok' | 'expired' | 'revoked' | 'forbidden'

/** A document protected with an AM PDF Editor-managed policy (the registry behind revocation). */
export interface RegistryDocument {
  doc_id: string
  policy_id: string
  document: string
  sha256: string
  recipients: string[]
  expires_at: string | null
  effective_expires_at: string | null
  revoked_at: string | null
  revoked_reason: string
  state: DocState
  check_count: number
  last_checked_at: string | null
  created_at: string | null
  /** Policy name (only on /documents/issued). */
  policy?: string | null
}

export interface PolicyEvent {
  doc_id: string
  action: 'issued' | 'revoked' | 'unrevoked' | 'denied' | string
  actor: string
  detail: string
  at: string | null
}

export interface AccessBody {
  expires_at?: string | null
  allowed_users?: string[]
  expiry_action?: ExpiryAction
}

export interface AuditEntry {
  document: string
  sha256: string
  applied_at: string | null
}

const enc = encodeURIComponent

export const listPolicies = () => getJson<{ policies: Policy[] }>('/api/policies').then((r) => r.policies)
export const createPolicy = (body: PolicyBody) => sendJson<PolicySaved>('POST', '/api/policies', body)
export const updatePolicy = (id: string, body: PolicyBody) => sendJson<PolicySaved>('PUT', `/api/policies/${enc(id)}`, body)
export const deletePolicy = (id: string) => sendJson<{ deleted: string }>('DELETE', `/api/policies/${enc(id)}`)
export const policyAudit = (id: string) => getJson<{ policy: string; applications: AuditEntry[]; events?: PolicyEvent[] }>(`/api/policies/${enc(id)}/audit?limit=200`)
export const policyDocuments = (id: string) => getJson<{ policy: string; kind: PolicyKind; documents: RegistryDocument[] }>(`/api/policies/${enc(id)}/documents?limit=500`)
/** Documents the caller issued under policies shared with their organization (owner and issuer may revoke). */
export const issuedDocuments = () => getJson<{ documents: RegistryDocument[] }>('/api/policies/documents/issued?limit=500')
export const revokeDocument = (docId: string, reason = '') => sendJson<{ document: RegistryDocument }>('POST', `/api/policies/documents/${enc(docId)}/revoke`, { reason })
export const unrevokeDocument = (docId: string) => sendJson<{ document: RegistryDocument }>('POST', `/api/policies/documents/${enc(docId)}/unrevoke`)
export const updatePolicyAccess = (id: string, body: AccessBody) => sendJson<{ policy: Policy }>('PATCH', `/api/policies/${enc(id)}/access`, body)
/** Server-side copy into your own policies (works for built-in, own and org-shared policies). */
export const duplicateToMine = (id: string, name?: string) => sendJson<PolicySaved>('POST', `/api/policies/${enc(id)}/duplicate`, name ? { name } : {})
export const exportPolicy = (policy_id: string, include_passwords: boolean) =>
  sendJson<ToolResult>('POST', '/api/policies/export', { policy_id, include_passwords })
export const importPolicy = (body: { policy: Record<string, unknown>; name?: string; owner_password?: string; user_password?: string }) =>
  sendJson<PolicySaved>('POST', '/api/policies/import', body)

export interface ApplyBody {
  file_ids: string[]
  policy_id: string
  user_password?: string
  owner_password?: string
  recipient_cert_file_ids?: string[]
  recipient_ids?: string[]
  ignore_key_usage?: boolean
  password?: string
  /** AM PDF Editor-managed policies: who this copy is for (emails) and an earlier expiry for it alone. */
  document_recipients?: string[]
  document_expires_at?: string
}

export const applyPolicy = (body: ApplyBody, onProgress?: (frac: number, message: string) => void) =>
  runTool('/api/policies/apply', body, onProgress)

/** Read a stored file's text (an exported JSON file). */
export async function fileText(f: FileOut | string): Promise<string> {
  const id = typeof f === 'string' ? f : f.file_id
  const res = await apiFetch(`/api/files/${enc(id)}/download`)
  if (!res.ok) throw new ApiError(res.status, 'Could not read the exported file')
  return res.text()
}

/**
 * Duplicate a policy, passwords and recipients included, by exporting it with its secrets and
 * importing the result under a new name (the list endpoint never returns passwords).
 */
export async function duplicatePolicy(p: Policy, existingNames: Set<string>): Promise<PolicySaved> {
  const exported = await exportPolicy(p.id, true)
  const file = exported.outputs[0]
  if (!file) throw new Error(translate('policies.policiesApi.theExportReturnedNoFile'))
  const payload = JSON.parse(await fileText(file)) as Record<string, unknown>
  const base = `Copy of ${p.name}`.slice(0, 110)
  let name = base
  for (let i = 2; existingNames.has(name.toLowerCase()) && i < 100; i++) name = `${base} (${i})`
  return importPolicy({ policy: payload, name })
}

/** Trust-store certificates (the sibling certificates feature; empty when it is unavailable). */
export interface TrustedCert {
  id: string
  subject: string
  common_name: string | null
  issuer: string
  serial: string
  not_after: string | null
  expired: boolean
  fingerprint: string
  is_ca: boolean
}

export async function listTrusted(): Promise<TrustedCert[]> {
  try {
    const r = await getJson<{ certificates: TrustedCert[] }>('/api/certs/trust')
    return r.certificates ?? []
  } catch (e) {
    if (e instanceof ApiError && (e.status === 404 || e.code === 'not_implemented')) return []
    throw e
  }
}

/* ------------------------------------------------------------------- encryption report */

export interface EnvelopeRecipient {
  subject?: string | null
  issuer?: string
  serial?: string
  key_id?: string
  key_algorithm?: string
  envelope_algorithm?: string
  error?: string
}

export interface EncryptionReport {
  file: string
  encrypted: boolean
  handler: string | null
  filter?: string
  sub_filter?: string
  method: string | null
  key_length?: number
  version?: number
  revision?: number
  encrypt_metadata?: boolean
  permissions?: Record<string, boolean> | null
  needs_password?: boolean | null
  needs_certificate?: boolean
  recipients?: EnvelopeRecipient[]
  note?: string
  page_count?: number | null
}

export const encryptionReport = (file_id: string) =>
  runTool('/api/policies/encryption-report', { file_id }).then((r) => r.data as unknown as EncryptionReport)

/* ------------------------------------------------------------------- redaction code sets */

export interface Code {
  code: string
  description: string
}

export interface CodeSet {
  id: string
  name: string
  description: string
  builtin: boolean
  codes: Code[]
  created_at?: string | null
  updated_at?: string | null
  /** Shared with one of your organizations (read-only). */
  readonly?: boolean
  shared?: SharedInfo
}

export interface CodeSetBody {
  name: string
  description: string
  codes: Code[]
}

export const listCodeSets = () => getJson<{ sets: CodeSet[] }>('/api/policies/redaction-codes').then((r) => r.sets)
export const createCodeSet = (body: CodeSetBody) => sendJson<{ set: CodeSet }>('POST', '/api/policies/redaction-codes', body)
export const updateCodeSet = (id: string, body: CodeSetBody) => sendJson<{ set: CodeSet }>('PUT', `/api/policies/redaction-codes/${enc(id)}`, body)
export const deleteCodeSet = (id: string) => sendJson<{ deleted: string }>('DELETE', `/api/policies/redaction-codes/${enc(id)}`)
export const duplicateCodeSet = (id: string, name?: string) => sendJson<{ set: CodeSet }>('POST', `/api/policies/redaction-codes/${enc(id)}/duplicate`, name ? { name } : {})
export const exportCodeSet = (set_id: string) => sendJson<ToolResult>('POST', '/api/policies/redaction-codes/export', { set_id })

/* ------------------------------------------------------------------- redaction */

export interface SearchBody {
  file_id: string
  password?: string
  terms?: string
  regex?: string
  emails?: boolean
  phones?: boolean
  ssn?: boolean
  credit_cards?: boolean
  iban?: boolean
  case_sensitive?: boolean
  whole_words?: boolean
  pages?: string
}

export interface Occurrence {
  id: string
  page: number
  rect: [number, number, number, number]
  kind: string
  match: string
  text: string
  context: string
}

export const redactSearch = (body: SearchBody) =>
  runTool('/api/policies/redact-search', body).then((r) => r.data as unknown as { count: number; per_page: Record<string, number>; occurrences: Occurrence[] })

export interface PendingMark {
  page: number
  rect: number[]
  codes: string[]
  reason: string
  kind: string
  overlay_text: string
  author: string
}

export async function redactPending(file_id: string, password?: string): Promise<PendingMark[]> {
  const q = password ? `?password=${enc(password)}` : ''
  return getJson<{ count: number; marks: PendingMark[] }>(`/api/policies/redact-pending/${enc(file_id)}${q}`).then((r) => r.marks)
}

export interface RedactItem {
  page: number
  rects?: number[][]
  whole_page?: boolean
  codes?: string[]
  reason?: string
}

export interface Appearance {
  fill: string
  overlay_text: 'codes' | 'custom' | 'none'
  custom_text?: string
  text_color: string
  font_size: number
  use_code_descriptions: boolean
}

export interface RedactBody {
  file_id: string
  password?: string
  items: RedactItem[]
  code_set?: string
  custom_code_set_id?: string
  reason?: string
  author?: string
  appearance: Appearance
  add_log_page?: boolean
  export_log?: boolean
}

export interface LogEntry {
  n: number
  page: number
  codes: string
  descriptions: string
  reason: string
  kind: string
  author: string
  overlay_text: string
  rect: number[]
}

export const redactCoded = (body: RedactBody, onProgress?: (frac: number, message: string) => void) => runTool('/api/policies/redact-coded', body, onProgress)
export const redactMarks = (body: RedactBody, onProgress?: (frac: number, message: string) => void) => runTool('/api/policies/redact-marks', body, onProgress)
export const redactApply = (
  body: { file_id: string; password?: string; code_set?: string; custom_code_set_id?: string; add_log_page?: boolean; export_log?: boolean },
  onProgress?: (frac: number, message: string) => void,
) => runTool('/api/policies/redact-apply', body, onProgress)
