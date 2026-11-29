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

// ---- LDAP directory servers ---------------------------------------------------------------------

export interface CertDirectory {
  id: string
  name: string
  host: string
  port: number
  base_dn: string
  bind_dn: string | null
  has_password: boolean
  use_ssl: boolean
  created_at: string | null
  updated_at: string | null
}

export interface DirectoryBody {
  id?: string
  name: string
  host: string
  port?: number | null
  base_dn: string
  bind_dn?: string | null
  /** Omit (undefined/null) to keep the stored password, '' to clear it. */
  bind_password?: string | null
  use_ssl: boolean
}

export interface DirectoryCert {
  subject: string
  common_name: string | null
  email: string | null
  issuer: string
  serial: string
  not_before: string | null
  not_after: string | null
  expired: boolean
  fingerprint: string
  key_usage: string[]
  trusted: boolean
  pem: string
}

export interface DirectoryResult {
  dn: string | null
  cn: string | null
  mail: string | null
  certificate: DirectoryCert | null
}

const dirPath = (id: string) => `/api/certs/directories/${encodeURIComponent(id)}`

export const listDirectories = () => getJson<{ directories: CertDirectory[]; count: number; allow_private: boolean }>('/api/certs/directories')
export const saveDirectory = (body: DirectoryBody) => sendJson<ToolResult>('POST', '/api/certs/directories', body)
export const deleteDirectory = (id: string) => sendJson<{ deleted: string }>('DELETE', dirPath(id))
export const searchDirectory = (id: string, query: string, limit = 20) => sendJson<ToolResult>('POST', `${dirPath(id)}/search`, { query, limit })
export const importFromDirectory = (id: string, fingerprint: string, trust?: TrustFlags) =>
  sendJson<ToolResult>('POST', `${dirPath(id)}/import`, { fingerprint, ...(trust ? { trust } : {}) })

/** The results array of a search response. */
export const directoryResults = (res: ToolResult): DirectoryResult[] => (Array.isArray(res.data.results) ? (res.data.results as DirectoryResult[]) : [])

/** A directory certificate as a .pem File (e.g. an encryption recipient). */
export const certFile = (c: DirectoryCert, fallback = 'certificate'): File =>
  new File([c.pem], `${(c.common_name || c.email || fallback).replace(/[^\w.@-]+/g, '_').slice(0, 80)}.pem`, { type: 'application/x-pem-file' })
