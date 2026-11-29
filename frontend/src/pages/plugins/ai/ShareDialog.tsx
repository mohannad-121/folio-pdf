/**
 * Share a space: invite people with roles, share links (role / expiry / password), "Everyone in my
 * organization" (a role for every member of one of your teams), access requests, and making a
 * private copy of the space (sources, overview and notes; no members or links).
 */
import { useCallback, useEffect, useState, type FormEvent } from 'react'
import { useNavigate } from 'react-router-dom'
import { Building, Copy, CopyPlus, Link as LinkIcon, Mail, Trash, UserPlus } from 'lucide-react'
import { Badge, Button, Dialog, Segmented, toast } from '../../../components/ui'
import { errorText, spacesApi, type AccessRequest, type Member, type OrgShare, type Role, type ShareLink } from './aiClient'
import { ErrorNote, inputCls, labelCls } from './ui'
import { translate, useT } from '../../../lib/i18n'

const ROLES: { value: Role; label: string; hint: string }[] = [
  { value: 'viewer', get label() { return translate('ai.shareDialog.viewer') }, get hint() { return translate('ai.shareDialog.readAndAskQuestions') } },
  { value: 'reviewer', get label() { return translate('ai.shareDialog.reviewer') }, get hint() { return translate('ai.shareDialog.viewerComment') } },
  { value: 'contributor', get label() { return translate('ai.shareDialog.contributor') }, get hint() { return translate('ai.shareDialog.reviewerAddSourcesNotesOverview') } },
]

function RoleSelect({ value, onChange, label }: { value: Role; onChange: (r: Role) => void; label: string }) {
  return (
    <select aria-label={label} value={value} onChange={(e) => onChange(e.target.value as Role)} className="h-9 rounded-lg border border-border-strong bg-surface px-2 text-sm">
      {ROLES.map((r) => (
        <option key={r.value} value={r.value} title={r.hint}>
          {r.label}
        </option>
      ))}
    </select>
  )
}

async function copyText(text: string) {
  try {
    await navigator.clipboard.writeText(text)
    toast.success(translate('common.linkCopied'))
  } catch {
    toast.error(translate('common.copyFailed'), text)
  }
}

export default function ShareDialog({ spaceId, open, onClose, onChanged }: { spaceId: string; open: boolean; onClose: () => void; onChanged?: () => void }) {
  const t = useT()
  const navigate = useNavigate()
  const [tab, setTab] = useState<'people' | 'org' | 'links' | 'requests'>('people')
  const [orgShares, setOrgShares] = useState<OrgShare[]>([])
  const [orgs, setOrgs] = useState<{ id: string; name: string }[] | null>(null)
  const [orgId, setOrgId] = useState('')
  const [orgRole, setOrgRole] = useState<Role>('viewer')
  const [copying, setCopying] = useState(false)
  const [members, setMembers] = useState<Member[]>([])
  const [links, setLinks] = useState<ShareLink[]>([])
  const [requests, setRequests] = useState<AccessRequest[]>([])
  const [error, setError] = useState<string | null>(null)
  const [email, setEmail] = useState('')
  const [role, setRole] = useState<Role>('viewer')
  const [message, setMessage] = useState('')
  const [busy, setBusy] = useState(false)
  const [lastInvite, setLastInvite] = useState<{ link: string; delivered: boolean; email: string } | null>(null)
  const [linkRole, setLinkRole] = useState<Role>('viewer')
  const [days, setDays] = useState('')
  const [password, setPassword] = useState('')
  const [newLink, setNewLink] = useState<ShareLink | null>(null)

  const load = useCallback(async () => {
    try {
      const [m, l, r, o] = await Promise.all([
        spacesApi.members(spaceId),
        spacesApi.links(spaceId),
        spacesApi.accessRequests(spaceId),
        spacesApi.orgShares(spaceId).catch(() => ({ shares: [] as OrgShare[], organizations: [] })),
      ])
      setMembers(m.members)
      setLinks(l.links)
      setRequests(r.requests)
      setOrgShares(o.shares)
      setOrgs(o.organizations)
      setOrgId((cur) => cur || o.organizations.find((x) => !o.shares.some((sh) => sh.org_id === x.id))?.id || o.organizations[0]?.id || '')
      setError(null)
    } catch (e) {
      setError(errorText(e))
    }
  }, [spaceId])

  useEffect(() => {
    if (open) void load()
  }, [open, load])

  const act = async (fn: () => Promise<unknown>, ok?: string) => {
    try {
      await fn()
      if (ok) toast.success(ok)
      await load()
      onChanged?.()
    } catch (e) {
      toast.error(t('common.somethingWentWrong'), errorText(e))
    }
  }

  const invite = async (e: FormEvent) => {
    e.preventDefault()
    setBusy(true)
    try {
      const r = await spacesApi.invite(spaceId, { email, role, message })
      setLastInvite({ link: r.link, delivered: r.delivered, email })
      setEmail('')
      setMessage('')
      await load()
      onChanged?.()
    } catch (err) {
      toast.error(t('ai.shareDialog.couldNotInvite'), errorText(err))
    } finally {
      setBusy(false)
    }
  }

  const createLink = async () => {
    setBusy(true)
    try {
      const l = await spacesApi.createLink(spaceId, { role: linkRole, expires_in_days: days ? Number(days) : null, password: password || null })
      setNewLink(l)
      setPassword('')
      await load()
    } catch (e) {
      toast.error(t('ai.shareDialog.couldNotCreateTheLink'), errorText(e))
    } finally {
      setBusy(false)
    }
  }

  const pending = requests.filter((r) => r.status === 'pending')

  const duplicate = async () => {
    setCopying(true)
    try {
      const copy = await spacesApi.duplicate(spaceId)
      toast.success(t('common.copyCreated'), copy.name)
      onClose()
      navigate(`/spaces/${copy.id}`)
    } catch (e) {
      toast.error(t('ai.shareDialog.couldNotCopyTheSpace'), errorText(e))
    } finally {
      setCopying(false)
    }
  }

  return (
    <Dialog open={open} onClose={onClose} title={t('ai.shareDialog.shareThisSpace')} size="lg">
      <Segmented
        value={tab}
        onChange={setTab}
        aria-label={t('ai.shareDialog.sharing')}
        size="sm"
        className="mb-4"
        options={[
          { value: 'people', label: t('ai.shareDialog.people') },
          { value: 'org', label: orgShares.length ? t('ai.shareDialog.organizationLength', { length: orgShares.length }) : t('common.organization') },
          { value: 'links', label: t('ai.shareDialog.links') },
          { value: 'requests', label: pending.length ? t('ai.shareDialog.requestsLength', { length: pending.length }) : t('ai.shareDialog.requests') },
        ]}
      />
      {error && <ErrorNote className="mb-3">{error}</ErrorNote>}

      {tab === 'people' && (
        <div className="space-y-4">
          <form onSubmit={(e) => void invite(e)} className="space-y-2">
            <div className="flex flex-wrap gap-2">
              <input type="email" required value={email} onChange={(e) => setEmail(e.target.value)} placeholder="name@example.com" aria-label={t('ai.shareDialog.eMailAddress')} className={`${inputCls} min-w-0 flex-1`} />
              <RoleSelect value={role} onChange={setRole} label={t('ai.shareDialog.roleForTheInvitation')} />
              <Button type="submit" leftIcon={<UserPlus />} loading={busy}>
                {t('ai.shareDialog.invite')}
              </Button>
            </div>
            <input value={message} onChange={(e) => setMessage(e.target.value)} maxLength={2000} placeholder={t('ai.shareDialog.addAMessageOptional')} aria-label={t('common.message')} className={inputCls} />
          </form>
          {lastInvite && (
            <div className="flex flex-wrap items-center gap-2 rounded-lg bg-surface-2 p-2 text-xs">
              <Mail size={14} aria-hidden="true" />
              <span className="min-w-0 flex-1">{lastInvite.delivered ? t('ai.shareDialog.invitationEMailedToEmail', { email: lastInvite.email }) : t('ai.shareDialog.eMailIsNotSet', { email: lastInvite.email })}</span>
              {!lastInvite.delivered && (
                <Button size="xs" variant="secondary" leftIcon={<Copy />} onClick={() => void copyText(lastInvite.link)}>
                  {t('common.copyLink')}
                </Button>
              )}
            </div>
          )}
          <ul className="divide-y divide-border rounded-xl border border-border">
            {members.length === 0 && <li className="p-3 text-sm text-muted">{t('ai.shareDialog.onlyYouHaveAccess')}</li>}
            {members.map((m) => (
              <li key={m.id} className="flex flex-wrap items-center gap-2 p-2.5">
                <div className="min-w-0 flex-1">
                  <p className="truncate text-sm font-medium">{m.name || m.email}</p>
                  <p className="truncate text-xs text-muted">
                    {m.name ? m.email : ''} {m.accepted ? '' : t('ai.shareDialog.invited')} {m.via !== 'invite' ? t('ai.shareDialog.viaVia', { via: m.via }) : ''}
                  </p>
                </div>
                <RoleSelect value={m.role} onChange={(r) => void act(() => spacesApi.changeRole(spaceId, m.id, r), 'Role updated')} label={t('ai.shareDialog.roleOfEmail', { email: String(m.email) })} />
                <Button size="sm" variant="ghost" aria-label={t('ai.shareDialog.removeEmail', { email: String(m.email) })} onClick={() => void act(() => spacesApi.removeMember(spaceId, m.id), 'Removed')}>
                  <Trash size={14} />
                </Button>
              </li>
            ))}
          </ul>
          {members.length > 0 && (
            <Button
              size="sm"
              variant="danger"
              onClick={() => {
                if (window.confirm(t('ai.shareDialog.removeEveryoneAndRevokeAll'))) void act(() => spacesApi.unshare(spaceId), 'The space is private again')
              }}
            >
              {t('common.stopSharing')}
            </Button>
          )}
        </div>
      )}

      {tab === 'org' && (
        <div className="space-y-4">
          <p className="text-sm text-muted">{t('ai.shareDialog.giveEveryoneInOneOf')}</p>
          {orgs === null ? (
            <p className="text-sm text-muted" aria-live="polite">
              {t('ai.shareDialog.loadingYourOrganizations')}
            </p>
          ) : orgs.length === 0 ? (
            <p className="rounded-xl border border-dashed border-border p-3 text-sm text-muted">
              {t('ai.shareDialog.youAreNotInAn')}
              <a href="/teams" className="text-brand-700 underline dark:text-brand-300">
                {t('ai.shareDialog.createOrJoinATeam')}
              </a> {t('ai.shareDialog.toShareWithEveryoneIn')}
            </p>
          ) : (
            <form
              className="flex flex-wrap items-end gap-2"
              onSubmit={(e) => {
                e.preventDefault()
                if (orgId) void act(() => spacesApi.addOrgShare(spaceId, orgId, orgRole), 'Shared with the organization')
              }}
            >
              <label className="min-w-0 flex-1">
                <span className={labelCls}>{t('ai.shareDialog.everyoneIn')}</span>
                <select value={orgId} onChange={(e) => setOrgId(e.target.value)} className="h-9 w-full rounded-lg border border-border-strong bg-surface px-2 text-sm">
                  {orgs.map((o) => (
                    <option key={o.id} value={o.id}>
                      {o.name}
                    </option>
                  ))}
                </select>
              </label>
              <label>
                <span className={labelCls}>{t('common.role')}</span>
                <RoleSelect value={orgRole} onChange={setOrgRole} label={t('ai.shareDialog.roleForTheOrganization')} />
              </label>
              <Button type="submit" leftIcon={<Building />} disabled={!orgId}>
                {orgShares.some((sh) => sh.org_id === orgId) ? t('ai.shareDialog.update') : t('common.share')}
              </Button>
            </form>
          )}
          <ul className="divide-y divide-border rounded-xl border border-border">
            {orgShares.length === 0 && <li className="p-3 text-sm text-muted">{t('ai.shareDialog.notSharedWithAnOrganization')}</li>}
            {orgShares.map((sh) => (
              <li key={sh.id} className="flex flex-wrap items-center gap-2 p-2.5">
                <Building size={15} className="shrink-0 text-muted" aria-hidden="true" />
                <span className="min-w-0 flex-1 truncate text-sm font-medium">{t('ai.shareDialog.everyoneInOrgName', { org_name: sh.org_name })}</span>
                <RoleSelect value={sh.role} onChange={(r) => void act(() => spacesApi.addOrgShare(spaceId, sh.org_id, r), 'Role updated')} label={t('ai.shareDialog.roleForOrgName', { org_name: sh.org_name })} />
                <Button size="sm" variant="ghost" aria-label={t('ai.shareDialog.stopSharingWithOrgName', { org_name: sh.org_name })} onClick={() => void act(() => spacesApi.removeOrgShare(spaceId, sh.id), 'No longer shared with the organization')}>
                  <Trash size={14} />
                </Button>
              </li>
            ))}
          </ul>
        </div>
      )}

      {tab === 'links' && (
        <div className="space-y-4">
          <div className="grid gap-2 sm:grid-cols-[auto_1fr_1fr_auto] sm:items-end">
            <label>
              <span className={labelCls}>{t('common.role')}</span>
              <RoleSelect value={linkRole} onChange={setLinkRole} label={t('ai.shareDialog.roleForLink')} />
            </label>
            <label>
              <span className={labelCls}>{t('common.expiresAfterDays')}</span>
              <input type="number" min={1} max={365} value={days} onChange={(e) => setDays(e.target.value)} placeholder={t('common.never')} className={inputCls} />
            </label>
            <label>
              <span className={labelCls}>{t('ai.shareDialog.passwordOptional')}</span>
              <input type="password" autoComplete="new-password" minLength={4} value={password} onChange={(e) => setPassword(e.target.value)} className={inputCls} />
            </label>
            <Button leftIcon={<LinkIcon />} onClick={() => void createLink()} loading={busy} disabled={password.length > 0 && password.length < 4}>
              {t('ai.shareDialog.createLink')}
            </Button>
          </div>
          {newLink?.url && (
            <div className="flex flex-wrap items-center gap-2 rounded-lg bg-emerald-50 p-2 text-xs dark:bg-emerald-500/10">
              <code className="min-w-0 flex-1 truncate">{newLink.url}</code>
              <Button size="xs" variant="secondary" leftIcon={<Copy />} onClick={() => void copyText(newLink.url!)}>
                {t('common.copy')}
              </Button>
              <span className="w-full text-muted">{t('ai.shareDialog.copyItNowForSecurity')}</span>
            </div>
          )}
          <ul className="divide-y divide-border rounded-xl border border-border">
            {links.length === 0 && <li className="p-3 text-sm text-muted">{t('ai.shareDialog.noShareLinks')}</li>}
            {links.map((l) => (
              <li key={l.id} className="flex flex-wrap items-center gap-2 p-2.5 text-sm">
                <code className="text-xs text-muted">{l.hint}…</code>
                <Badge tone={l.state === 'active' ? 'success' : 'neutral'}>{l.state}</Badge>
                <span className="text-xs text-muted">
                  {t('ai.shareDialog.roleUsesJoinValue', { role: l.role, uses: l.uses, value: l.uses === 1 ? '' : 's' })}
                  {l.expires_at ? t('ai.shareDialog.expiresLocaledatestring', { localeDateString: new Date(l.expires_at).toLocaleDateString() }) : ''}
                  {l.has_password ? t('ai.shareDialog.password') : ''}
                </span>
                {l.state === 'active' && (
                  <Button size="xs" variant="ghost" className="ms-auto" onClick={() => void act(() => spacesApi.revokeLink(spaceId, l.id), 'Link revoked')}>
                    {t('common.revoke')}
                  </Button>
                )}
              </li>
            ))}
          </ul>
        </div>
      )}

      {tab === 'requests' && (
        <ul className="divide-y divide-border rounded-xl border border-border">
          {requests.length === 0 && <li className="p-3 text-sm text-muted">{t('ai.shareDialog.noAccessRequests')}</li>}
          {requests.map((r) => (
            <li key={r.id} className="flex flex-wrap items-center gap-2 p-2.5">
              <div className="min-w-0 flex-1">
                <p className="text-sm font-medium">{r.name || r.email}</p>
                <p className="text-xs text-muted">
                  {t('ai.shareDialog.emailWantsRoleValue', { email: r.email, role: r.role, value: r.message ? ` · “${r.message}”` : '' })}
                </p>
              </div>
              {r.status === 'pending' ? (
                <>
                  <Button size="xs" onClick={() => void act(() => spacesApi.approve(spaceId, r.id), 'Approved')}>
                    {t('ai.shareDialog.approve')}
                  </Button>
                  <Button size="xs" variant="ghost" onClick={() => void act(() => spacesApi.decline(spaceId, r.id), 'Declined')}>
                    {t('ai.shareDialog.decline')}
                  </Button>
                </>
              ) : (
                <Badge tone={r.status === 'approved' ? 'success' : 'neutral'}>{r.status}</Badge>
              )}
            </li>
          ))}
        </ul>
      )}

      <div className="mt-5 flex flex-wrap items-center gap-2 border-t border-border pt-3">
        <p className="min-w-0 flex-1 text-xs text-muted">{t('ai.shareDialog.makeAPrivateCopyWith')}</p>
        <Button size="sm" variant="secondary" leftIcon={<CopyPlus />} onClick={() => void duplicate()} loading={copying}>
          {t('ai.shareDialog.duplicateSpace')}
        </Button>
      </div>
    </Dialog>
  )
}
