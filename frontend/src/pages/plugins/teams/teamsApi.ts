/** Typed client for /api/teams (see backend/app/tools/teams.py). */
import { ApiError, apiErrorFrom, apiFetch, getJson, sendJson } from '../../../lib/api'
import { translate } from '../../../lib/i18n'

export type Role = 'owner' | 'admin' | 'member' | 'billing'
export type InviteRole = Exclude<Role, 'owner'>
export type ShareKind = 'template' | 'stamp' | 'action' | 'policy' | 'redaction-codes' | 'esign-template'

export const ROLE_LABELS: Record<Role, string> = { get owner() { return translate('common.owner') }, get admin() { return translate('teams.teamsApi.admin') }, get member() { return translate('teams.teamsApi.member') }, get billing() { return translate('teams.teamsApi.billing') } }
export const ROLE_HELP: Record<Role, string> = {
  get owner() { return translate('teams.teamsApi.fullControlIncludingDeletingThe') },
  get admin() { return translate('teams.teamsApi.manageMembersInvitationsSettingsSso') },
  get billing() { return translate('teams.teamsApi.assignSeatsAndSeeMembers') },
  get member() { return translate('teams.teamsApi.useSharedResourcesAndSee') },
}
export const SHARE_KINDS: { value: ShareKind; label: string }[] = [
  { value: 'template', get label() { return translate('common.template') } },
  { value: 'stamp', get label() { return translate('common.stamp') } },
  { value: 'action', get label() { return translate('common.action') } },
  { value: 'policy', get label() { return translate('teams.teamsApi.securityPolicy') } },
  { value: 'redaction-codes', get label() { return translate('common.redactionCodes') } },
  { value: 'esign-template', get label() { return translate('teams.teamsApi.eSignTemplates') } },
]

export interface Seats {
  used: number
  total: number
  /** Seat holders in this org (the pool above is shared by every org the owner bills). */
  in_org?: number
}

export interface TxtRecord {
  type: 'TXT'
  name: string
  value: string
}

export interface SsoConfig {
  domain: string
  provider_id: string | null
  enforce: boolean
  verified: boolean
  verified_at: string | null
  last_checked_at: string | null
  last_error: string | null
  /** Whether the Supabase project has a SAML provider for the domain ('unknown' = AM PDF Editor can't ask). */
  provider_status?: 'registered' | 'missing' | 'unknown'
  provider_error?: string | null
  txt_record: TxtRecord | null
}

export interface Org {
  id: string
  name: string
  slug: string
  owner_user_id: string
  created: string
  member_count: number
  seats: Seats
  require_mfa: boolean
  sso_enabled: boolean
  role?: Role
  seat_assigned?: boolean
  settings?: { require_mfa: boolean; allowed_email_domains: string[]; sso: SsoConfig | null }
}

export interface Member {
  id: string
  user_id: string
  email: string | null
  name: string | null
  role: Role
  seat_assigned: boolean
  joined_at: string
}

export interface MembersResponse {
  members: Member[]
  seats: Seats
  my_role: Role
  owner_user_id: string
}

export interface PersonRef {
  id: string
  email?: string | null
  name?: string | null
}

export type InviteStatus = 'pending' | 'expired' | 'accepted' | 'revoked'

export interface Invitation {
  id: string
  email: string
  role: InviteRole
  status: InviteStatus
  created_at: string
  expires_at: string
  last_sent_at: string | null
  send_count: number
  delivered: boolean
  invited_by: PersonRef
  accepted_at: string | null
  revoked_at: string | null
}

export interface InviteResult {
  email: string
  status: 'invited' | 'invalid' | 'domain_not_allowed' | 'already_member' | 'limit'
  message?: string
  invitation?: Invitation
  link?: string
  delivered?: boolean
}

export interface AuditEvent {
  id: number
  action: string
  target: string | null
  data: Record<string, unknown>
  ip: string | null
  created: string
  actor: PersonRef | null
}

export interface AuditFilters {
  action?: string
  actor?: string
  since?: string
  until?: string
}

export interface SharedItem {
  id: string
  kind: ShareKind
  ref_id: string
  label: string | null
  shared_by: PersonRef
  created: string
}

export interface InvitePreview {
  org: { id: string; name: string }
  email: string
  role: InviteRole
  status: InviteStatus
  expires_at: string
  invited_by: string | null
  sso: boolean
}

const P = '/api/teams'
const enc = encodeURIComponent

export function errorMessage(e: unknown): string {
  if (e instanceof ApiError || e instanceof Error) return e.message
  return String(e)
}

export function errorCode(e: unknown): string | undefined {
  return e instanceof ApiError ? e.code : undefined
}

export const listMyOrgs = () => getJson<Org[]>(`${P}/orgs/mine`)
export const getOrg = (id: string) => getJson<Org>(`${P}/orgs/${enc(id)}`)
export const createOrg = (name: string, slug?: string) => sendJson<Org>('POST', `${P}/orgs`, slug ? { name, slug } : { name })
export const updateOrg = (id: string, body: { name?: string; settings?: { require_mfa?: boolean; allowed_email_domains?: string[] } }) =>
  sendJson<Org>('PATCH', `${P}/orgs/${enc(id)}`, body)
export const deleteOrg = (id: string) => sendJson<void>('DELETE', `${P}/orgs/${enc(id)}`)

export const listMembers = (id: string) => getJson<MembersResponse>(`${P}/orgs/${enc(id)}/members`)
export const setMemberRole = (id: string, uid: string, role: Role) => sendJson<Member>('PATCH', `${P}/orgs/${enc(id)}/members/${enc(uid)}`, { role })
export const removeMember = (id: string, uid: string) => sendJson<void>('DELETE', `${P}/orgs/${enc(id)}/members/${enc(uid)}`)
export const setSeat = (id: string, uid: string, assigned: boolean) =>
  sendJson<Member & { seats: Seats }>('POST', `${P}/orgs/${enc(id)}/members/${enc(uid)}/seat`, { assigned })

export const listInvitations = (id: string, status: 'pending' | 'all' = 'pending') => getJson<Invitation[]>(`${P}/orgs/${enc(id)}/invitations?status=${status}`)
export const sendInvitations = (id: string, emails: string[], role: InviteRole) =>
  sendJson<{ results: InviteResult[]; mail_configured: boolean }>('POST', `${P}/orgs/${enc(id)}/invitations`, { emails, role })
export const revokeInvitation = (id: string, invId: string) => sendJson<void>('DELETE', `${P}/orgs/${enc(id)}/invitations/${enc(invId)}`)
export const resendInvitation = (id: string, invId: string, sendEmail: boolean) =>
  sendJson<{ invitation: Invitation; link: string; delivered: boolean }>('POST', `${P}/orgs/${enc(id)}/invitations/${enc(invId)}/resend`, { send_email: sendEmail })

export const previewInvitation = (token: string) => sendJson<InvitePreview>('POST', `${P}/invitations/preview`, { token })
export const acceptInvitation = (token: string) => sendJson<{ org: Org; already_member: boolean }>('POST', `${P}/invitations/accept`, { token })

function auditQuery(f: AuditFilters, extra: Record<string, string> = {}): string {
  const q = new URLSearchParams()
  if (f.action) q.set('action', f.action)
  if (f.actor) q.set('actor', f.actor)
  if (f.since) q.set('since', f.since)
  if (f.until) q.set('until', f.until)
  for (const [k, v] of Object.entries(extra)) q.set(k, v)
  const s = q.toString()
  return s ? `?${s}` : ''
}

export const listAudit = (id: string, f: AuditFilters, before?: number) =>
  getJson<{ events: AuditEvent[]; next_before: number | null; actions: string[] }>(
    `${P}/orgs/${enc(id)}/audit${auditQuery(f, before ? { before: String(before), limit: '100' } : { limit: '100' })}`,
  )

/** Download the filtered audit log as CSV (needs the bearer token, so not a plain link). */
export async function downloadAuditCsv(id: string, f: AuditFilters, filename: string): Promise<void> {
  const res = await apiFetch(`${P}/orgs/${enc(id)}/audit/export${auditQuery(f)}`)
  if (!res.ok) {
    let body: unknown = null
    try {
      body = await res.json()
    } catch {
      /* not JSON */
    }
    throw apiErrorFrom(res.status, body, 'Export failed')
  }
  const blob = await res.blob()
  const url = URL.createObjectURL(blob)
  const a = document.createElement('a')
  a.href = url
  a.download = filename
  document.body.appendChild(a)
  a.click()
  a.remove()
  window.setTimeout(() => URL.revokeObjectURL(url), 1000)
}

export const listShared = (id: string) => getJson<SharedItem[]>(`${P}/orgs/${enc(id)}/shared`)
export const addShared = (id: string, kind: ShareKind, refId: string, label?: string) =>
  sendJson<SharedItem>('POST', `${P}/orgs/${enc(id)}/shared`, { kind, ref_id: refId, label: label || undefined })
export interface ShareableItem {
  ref_id: string
  label: string
  shared: boolean
}
export interface ShareableResponse {
  kind: ShareKind
  /** False when the module that owns this kind isn't installed on the server. */
  available: boolean
  items: ShareableItem[]
}
export const listShareable = (id: string, kind: ShareKind) =>
  getJson<ShareableResponse>(`${P}/orgs/${enc(id)}/shareable?kind=${enc(kind)}`)
export const removeShared = (id: string, shareId: string) => sendJson<void>('DELETE', `${P}/orgs/${enc(id)}/shared/${enc(shareId)}`)

export const getSso = (id: string) => getJson<SsoConfig | null>(`${P}/orgs/${enc(id)}/sso`)
export const configureSso = (id: string, body: { domain: string; provider_id?: string | null; enforce: boolean }) =>
  sendJson<SsoConfig>('POST', `${P}/orgs/${enc(id)}/sso`, body)
export const verifySso = (id: string) => sendJson<SsoConfig>('POST', `${P}/orgs/${enc(id)}/sso/verify`)
export const removeSso = (id: string) => sendJson<void>('DELETE', `${P}/orgs/${enc(id)}/sso`)
export const ssoLookup = (email: string) => getJson<{ sso: boolean; domain: string | null; enforce?: boolean }>(`${P}/sso/lookup?email=${enc(email)}`)

export const fmtDate = (iso: string | null | undefined, withTime = false) => {
  if (!iso) return '—'
  const d = new Date(iso)
  if (Number.isNaN(d.getTime())) return '—'
  return withTime
    ? d.toLocaleString(undefined, { year: 'numeric', month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit' })
    : d.toLocaleDateString(undefined, { year: 'numeric', month: 'short', day: 'numeric' })
}

export async function copyText(text: string): Promise<boolean> {
  try {
    await navigator.clipboard.writeText(text)
    return true
  } catch {
    return false
  }
}

export const isAdmin = (r?: Role) => r === 'owner' || r === 'admin'
export const canManageSeats = (r?: Role) => r === 'owner' || r === 'admin' || r === 'billing'
