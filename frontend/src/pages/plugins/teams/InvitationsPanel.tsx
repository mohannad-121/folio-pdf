import { useCallback, useEffect, useId, useState, type FormEvent } from 'react'
import { Copy, Mail, RefreshCw, Send, UserPlus, X } from 'lucide-react'
import { Badge, Button, Card, Dialog, EmptyState, Segmented, Skeleton, toast, type BadgeTone } from '../../../components/ui'
import { ErrorNote } from './TeamsPage'
import {
  copyText,
  errorMessage,
  fmtDate,
  listInvitations,
  resendInvitation,
  revokeInvitation,
  ROLE_HELP,
  ROLE_LABELS,
  sendInvitations,
  type Invitation,
  type InviteResult,
  type InviteRole,
  type InviteStatus,
  type Org,
} from './teamsApi'
import { translate, useT } from '../../../lib/i18n'

const STATUS_TONE: Record<InviteStatus, BadgeTone> = { pending: 'info', expired: 'warning', accepted: 'success', revoked: 'neutral' }

export function InvitationsPanel({ org }: { org: Org }) {
  const t = useT()
  const [view, setView] = useState<'pending' | 'all'>('pending')
  const [items, setItems] = useState<Invitation[] | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [inviting, setInviting] = useState(false)
  const [busy, setBusy] = useState<string | null>(null)

  const load = useCallback(
    () =>
      listInvitations(org.id, view).then(
        (list) => {
          setItems(list)
          setError(null)
        },
        (e: unknown) => setError(errorMessage(e)),
      ),
    [org.id, view],
  )
  useEffect(() => {
    void load()
  }, [load])

  const resend = async (inv: Invitation, email: boolean) => {
    setBusy(inv.id)
    try {
      const r = await resendInvitation(org.id, inv.id, email)
      if (!email || !r.delivered) {
        const ok = await copyText(r.link)
        if (email) toast.info(t('teams.invitationsPanel.emailNotSentMailIs'), ok ? t('teams.invitationsPanel.aFreshLinkWasCopied') : r.link)
        else if (ok) toast.success(t('teams.invitationsPanel.invitationLinkCopied'), t('teams.invitationsPanel.earlierLinksForThisInvitation'))
        else toast.info(t('teams.invitationsPanel.copyThisLink'), r.link)
      } else toast.success(t('teams.invitationsPanel.invitationSentAgain'), inv.email)
      await load()
    } catch (e) {
      toast.error(t('teams.invitationsPanel.couldNotUpdateTheInvitation'), errorMessage(e))
    } finally {
      setBusy(null)
    }
  }

  const revoke = async (inv: Invitation) => {
    setBusy(inv.id)
    try {
      await revokeInvitation(org.id, inv.id)
      toast.success(t('teams.invitationsPanel.invitationRevoked'), inv.email)
      await load()
    } catch (e) {
      toast.error(t('common.couldNotRevoke'), errorMessage(e))
    } finally {
      setBusy(null)
    }
  }

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <Segmented
          size="sm"
          value={view}
          onChange={setView}
          options={[
            { value: 'pending', label: t('teams.invitationsPanel.pending') },
            { value: 'all', label: t('common.all') },
          ]}
          aria-label={t('teams.invitationsPanel.whichInvitations')}
        />
        <Button leftIcon={<UserPlus />} onClick={() => setInviting(true)}>
          {t('teams.invitationsPanel.invitePeople')}
        </Button>
      </div>
      {error && <ErrorNote message={error} onRetry={() => void load()} />}
      <Card padding="none">
        {items === null ? (
          <div className="space-y-2 p-4" aria-busy="true">
            <Skeleton className="h-10" />
            <Skeleton className="h-10" />
          </div>
        ) : items.length === 0 ? (
          <EmptyState
            icon={<Mail />}
            title={view === 'pending' ? t('teams.invitationsPanel.noPendingInvitations') : t('teams.invitationsPanel.noInvitationsYet')}
            description={t('teams.invitationsPanel.inviteColleaguesByEmailThey')}
            action={
              <Button size="sm" variant="secondary" leftIcon={<UserPlus />} onClick={() => setInviting(true)}>
                {t('teams.invitationsPanel.invitePeople')}
              </Button>
            }
          />
        ) : (
          <ul className="divide-y divide-border">
            {items.map((inv) => {
              const open = inv.status === 'pending' || inv.status === 'expired'
              return (
                <li key={inv.id} className="flex flex-wrap items-center gap-3 px-4 py-3">
                  <div className="min-w-0 flex-1">
                    <div className="flex flex-wrap items-center gap-2">
                      <span className="truncate font-medium text-fg">{inv.email}</span>
                      <Badge tone={STATUS_TONE[inv.status]}>{inv.status}</Badge>
                      <Badge>{ROLE_LABELS[inv.role]}</Badge>
                    </div>
                    <div className="mt-0.5 text-xs text-muted">
                      {t('teams.invitationsPanel.invitedDate', { date: fmtDate(inv.created_at) })}
                      {inv.invited_by.email ? t('teams.invitationsPanel.byName', { name: inv.invited_by.name || inv.invited_by.email }) : ''}
                      {inv.status === 'pending' && t('teams.invitationsPanel.expiresDate', { date: fmtDate(inv.expires_at) })}
                      {inv.send_count > 1 && t('teams.invitationsPanel.sentSendCountTimes', { send_count: inv.send_count })}
                      {open && !inv.delivered && t('teams.invitationsPanel.emailNotDelivered')}
                      {inv.accepted_at && t('teams.invitationsPanel.acceptedDate', { date: fmtDate(inv.accepted_at) })}
                    </div>
                  </div>
                  {open && (
                    <div className="flex flex-wrap gap-1.5">
                      <Button size="xs" variant="secondary" leftIcon={<RefreshCw />} loading={busy === inv.id} onClick={() => void resend(inv, true)}>
                        {t('teams.invitationsPanel.resend')}
                      </Button>
                      <Button size="xs" variant="secondary" leftIcon={<Copy />} disabled={busy === inv.id} onClick={() => void resend(inv, false)} title={t('teams.invitationsPanel.createsAFreshLinkAnd')}>
                        {t('common.copyLink')}
                      </Button>
                      <Button size="xs" variant="ghost" leftIcon={<X />} disabled={busy === inv.id} onClick={() => void revoke(inv)} aria-label={t('teams.invitationsPanel.revokeInvitationForEmail', { email: inv.email })}>
                        {t('common.revoke')}
                      </Button>
                    </div>
                  )}
                </li>
              )
            })}
          </ul>
        )}
      </Card>
      <InviteDialog open={inviting} org={org} onClose={() => setInviting(false)} onSent={() => void load()} />
    </div>
  )
}

const RESULT_TEXT: Record<InviteResult['status'], string> = {
  get invited() { return translate('teams.invitationsPanel.invited') },
  get invalid() { return translate('teams.invitationsPanel.invalidAddress') },
  get domain_not_allowed() { return translate('teams.invitationsPanel.domainNotAllowed') },
  get already_member() { return translate('teams.invitationsPanel.alreadyAMember') },
  get limit() { return translate('teams.invitationsPanel.limitReached') },
}

function InviteDialog({ open, org, onClose, onSent }: { open: boolean; org: Org; onClose: () => void; onSent: () => void }) {
  const t = useT()
  const emailsId = useId()
  const roleId = useId()
  const [emails, setEmails] = useState('')
  const [role, setRole] = useState<InviteRole>('member')
  const [busy, setBusy] = useState(false)
  const [results, setResults] = useState<InviteResult[] | null>(null)
  const [mailConfigured, setMailConfigured] = useState(true)
  const parsed = emails
    .split(/[\s,;]+/)
    .map((x) => x.trim())
    .filter(Boolean)
  const domains = org.settings?.allowed_email_domains ?? []

  const close = () => {
    onClose()
    window.setTimeout(() => {
      setResults(null)
      setEmails('')
    }, 200)
  }

  const submit = async (e: FormEvent) => {
    e.preventDefault()
    if (!parsed.length) return
    setBusy(true)
    try {
      const r = await sendInvitations(org.id, parsed, role)
      setResults(r.results)
      setMailConfigured(r.mail_configured)
      const n = r.results.filter((x) => x.status === 'invited').length
      if (n) toast.success(t('teams.invitationsPanel.nInvitationValueCreated', { n, value: n === 1 ? '' : 's' }))
      onSent()
    } catch (err) {
      toast.error(t('teams.invitationsPanel.couldNotSendInvitations'), errorMessage(err))
    } finally {
      setBusy(false)
    }
  }

  return (
    <Dialog open={open} onClose={close} title={results ? t('teams.invitationsPanel.invitations') : t('teams.invitationsPanel.invitePeopleToName', { name: org.name })} description={results ? undefined : t('teams.invitationsPanel.theyJoinWhenTheySign')} size="md">
      {results ? (
        <div className="space-y-4">
          {!mailConfigured && (
            <p className="rounded-xl bg-amber-50 px-3 py-2 text-sm text-amber-800 ring-1 ring-amber-200 dark:bg-amber-500/10 dark:text-amber-300 dark:ring-amber-500/30">
              {t('teams.invitationsPanel.emailIsntConfiguredOnThis')}
            </p>
          )}
          <ul className="max-h-80 divide-y divide-border overflow-y-auto rounded-xl ring-1 ring-border">
            {results.map((r) => (
              <li key={r.email} className="flex flex-wrap items-center gap-2 px-3 py-2.5 text-sm">
                <span className="min-w-0 flex-1 truncate text-fg">{r.email}</span>
                <Badge tone={r.status === 'invited' ? 'success' : r.status === 'already_member' ? 'neutral' : 'danger'}>{RESULT_TEXT[r.status]}</Badge>
                {r.link && (
                  <Button
                    size="xs"
                    variant="secondary"
                    leftIcon={<Copy />}
                    onClick={() => void copyText(r.link!).then((ok) => (ok ? toast.success(t('common.linkCopied')) : toast.info(t('teams.invitationsPanel.copyThisLink'), r.link)))}
                    aria-label={t('teams.invitationsPanel.copyInvitationLinkForEmail', { email: r.email })}
                  >
                    {r.delivered ? t('common.copyLink') : t('teams.invitationsPanel.copyLinkNotEmailed')}
                  </Button>
                )}
              </li>
            ))}
          </ul>
          <div className="flex justify-end gap-2">
            <Button variant="secondary" onClick={() => setResults(null)}>
              {t('teams.invitationsPanel.inviteMore')}
            </Button>
            <Button onClick={close}>{t('common.done')}</Button>
          </div>
        </div>
      ) : (
        <form onSubmit={submit} className="space-y-4">
          <div>
            <label htmlFor={emailsId} className="mb-1.5 block text-sm font-medium text-fg">
              {t('teams.invitationsPanel.emailAddresses')}
            </label>
            <textarea
              id={emailsId}
              className="field min-h-28 py-2"
              placeholder={t('teams.invitationsPanel.adaExampleComGraceExample')}
              value={emails}
              onChange={(e) => setEmails(e.target.value)}
              data-autofocus
              aria-describedby={`${emailsId}-help`}
            />
            <p id={`${emailsId}-help`} className="mt-1 text-xs text-muted">
              {t('teams.invitationsPanel.lengthAddress', { length: parsed.length })}{parsed.length === 1 ? '' : 'es'}
              {domains.length ? t('teams.invitationsPanel.allowedDomainsDomains', { domains: domains.join(', ') }) : ''}
            </p>
          </div>
          <div>
            <label htmlFor={roleId} className="mb-1.5 block text-sm font-medium text-fg">
              {t('common.role')}
            </label>
            <select id={roleId} className="field h-10" value={role} onChange={(e) => setRole(e.target.value as InviteRole)}>
              {(['member', 'admin', 'billing'] as InviteRole[]).map((r) => (
                <option key={r} value={r}>
                  {ROLE_LABELS[r]} — {ROLE_HELP[r]}
                </option>
              ))}
            </select>
          </div>
          <div className="flex justify-end gap-2">
            <Button variant="secondary" onClick={close}>
              {t('common.cancel')}
            </Button>
            <Button type="submit" leftIcon={<Send />} loading={busy} disabled={!parsed.length}>
              {t('teams.invitationsPanel.sendInvitations')}
            </Button>
          </div>
        </form>
      )}
    </Dialog>
  )
}
