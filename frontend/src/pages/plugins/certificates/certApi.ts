/** Types and calls for the digital ID / trusted identity pages (backend: app/tools/certificates.py). */
import { getJson, sendJson, type ToolResult } from '../../../lib/api'

export interface DigitalId {
  id: string
  name: string
  subject: string
  common_name: string | null
  email: string | null
  issuer: string
  serial: string
  not_before: string | null
  not_after: string | null
  expired: boolean
  key_type: string
  key_usage: string[]
  fingerprint: string
  self_signed: boolean
  chain_length: number
  source: string
  is_default: boolean
  created_at: string | null
  last_used_at: string | null
}

export interface IdListing {
  ids: DigitalId[]
  default: string | null
  store_key: 'env' | 'file'
  store_warning: string | null
}

export interface TrustedCert {
  id: string
  subject: string
  common_name: string | null
  issuer: string
  serial: string
  not_before: string | null
  not_after: string | null
  expired: boolean
  fingerprint: string
  is_ca: boolean
  trust_signatures: boolean
  trust_certified_documents: boolean
  trust_dynamic_content: boolean
  trust_javascript: boolean
  source: string
  created_at: string | null
}

export interface TrustFlags {
  signatures: boolean
  certified_documents: boolean
  dynamic_content: boolean
  javascript: boolean
}

export interface GenerateBody {
  name?: string
  common_name: string
  org?: string
  org_unit?: string
  email?: string
  country?: string
  days: number
  key: 'rsa-2048' | 'rsa-3072' | 'ec-p256'
  with_ca: boolean
  password: string
  make_default: boolean
}

export const listIds = () => getJson<IdListing>('/api/certs/ids')
export const generateId = (body: GenerateBody) => sendJson<ToolResult>('POST', '/api/certs/ids/generate', body)
export const importId = (body: { p12_file_id: string; name?: string; password: string; make_default: boolean }) =>
  sendJson<ToolResult>('POST', '/api/certs/ids', body)
export const setDefaultId = (id: string) => sendJson<ToolResult>('POST', '/api/certs/ids/default', { id })
export const deleteId = (id: string) => sendJson<{ deleted: string }>('DELETE', `/api/certs/ids/${encodeURIComponent(id)}`)
export const exportId = (body: { id: string; password: string; format: 'p12' | 'cer' | 'pem'; new_password?: string }) =>
  sendJson<ToolResult>('POST', '/api/certs/ids/export', body)
export const changeIdPassword = (body: { id: string; password: string; new_password: string }) =>
  sendJson<ToolResult>('POST', '/api/certs/ids/change-password', body)

export const listTrusted = () => getJson<{ certificates: TrustedCert[]; count: number }>('/api/certs/trust')
export const importTrusted = (body: { file_id: string; include_chain: boolean; password?: string; trust: TrustFlags }) =>
  sendJson<ToolResult>('POST', '/api/certs/trust', body)
export const updateTrust = (id: string, trust: TrustFlags) => sendJson<ToolResult>('POST', '/api/certs/trust/update', { id, trust })
export const deleteTrusted = (id: string) => sendJson<{ deleted: string }>('DELETE', `/api/certs/trust/${encodeURIComponent(id)}`)
export const exportTrusted = (ids?: string[]) => sendJson<ToolResult>('POST', '/api/certs/trust/export', { ids: ids ?? null })

export const flagsOf = (c: TrustedCert): TrustFlags => ({
  signatures: c.trust_signatures,
  certified_documents: c.trust_certified_documents,
  dynamic_content: c.trust_dynamic_content,
  javascript: c.trust_javascript,
})
