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

const STATUS_TONE: Record<InviteStatus, BadgeTone> = { pending: 'info', expired: 'warning', accepted: 'success', revoked: 'neutral' }

export function InvitationsPanel({ org }: { org: Org }) {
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
        if (email) toast.info('Email not sent (mail is not configured)', ok ? 'A fresh link was copied instead.' : r.link)
        else if (ok) toast.success('Invitation link copied', 'Earlier links for this invitation no longer work.')
        else toast.info('Copy this link', r.link)
      } else toast.success('Invitation sent again', inv.email)
      await load()
    } catch (e) {
      toast.error('Could not update the invitation', errorMessage(e))
    } finally {
      setBusy(null)
    }
  }

  const revoke = async (inv: Invitation) => {
    setBusy(inv.id)
    try {
      await revokeInvitation(org.id, inv.id)
      toast.success('Invitation revoked', inv.email)
      await load()
    } catch (e) {
      toast.error('Could not revoke', errorMessage(e))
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
            { value: 'pending', label: 'Pending' },
            { value: 'all', label: 'All' },
          ]}
          aria-label="Which invitations"
        />
        <Button leftIcon={<UserPlus />} onClick={() => setInviting(true)}>
          Invite people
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
            title={view === 'pending' ? 'No pending invitations' : 'No invitations yet'}
            description="Invite colleagues by email. They join when they sign in with the invited address."
            action={
              <Button size="sm" variant="secondary" leftIcon={<UserPlus />} onClick={() => setInviting(true)}>
                Invite people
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
                      Invited {fmtDate(inv.created_at)}
                      {inv.invited_by.email ? ` by ${inv.invited_by.name || inv.invited_by.email}` : ''}
                      {inv.status === 'pending' && ` · expires ${fmtDate(inv.expires_at)}`}
                      {inv.send_count > 1 && ` · sent ${inv.send_count} times`}
                      {open && !inv.delivered && ' · email not delivered'}
                      {inv.accepted_at && ` · accepted ${fmtDate(inv.accepted_at)}`}
                    </div>
                  </div>
                  {open && (
                    <div className="flex flex-wrap gap-1.5">
                      <Button size="xs" variant="secondary" leftIcon={<RefreshCw />} loading={busy === inv.id} onClick={() => void resend(inv, true)}>
                        Resend
                      </Button>
                      <Button size="xs" variant="secondary" leftIcon={<Copy />} disabled={busy === inv.id} onClick={() => void resend(inv, false)} title="Creates a fresh link and copies it">
                        Copy link
                      </Button>
                      <Button size="xs" variant="ghost" leftIcon={<X />} disabled={busy === inv.id} onClick={() => void revoke(inv)} aria-label={`Revoke invitation for ${inv.email}`}>
                        Revoke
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
  invited: 'Invited',
  invalid: 'Invalid address',
  domain_not_allowed: 'Domain not allowed',
  already_member: 'Already a member',
  limit: 'Limit reached',
}

function InviteDialog({ open, org, onClose, onSent }: { open: boolean; org: Org; onClose: () => void; onSent: () => void }) {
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
      if (n) toast.success(`${n} invitation${n === 1 ? '' : 's'} created`)
      onSent()
    } catch (err) {
      toast.error('Could not send invitations', errorMessage(err))
    } finally {
      setBusy(false)
    }
  }

  return (
    <Dialog open={open} onClose={close} title={results ? 'Invitations' : `Invite people to ${org.name}`} description={results ? undefined : 'They join when they sign in with the invited email address. Links expire after 7 days.'} size="md">
      {results ? (
        <div className="space-y-4">
          {!mailConfigured && (
            <p className="rounded-xl bg-amber-50 px-3 py-2 text-sm text-amber-800 ring-1 ring-amber-200 dark:bg-amber-500/10 dark:text-amber-300 dark:ring-amber-500/30">
              Email isn't configured on this server, so nothing was sent. Copy each link and share it yourself.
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
                    onClick={() => void copyText(r.link!).then((ok) => (ok ? toast.success('Link copied') : toast.info('Copy this link', r.link)))}
                    aria-label={`Copy invitation link for ${r.email}`}
                  >
                    {r.delivered ? 'Copy link' : 'Copy link (not emailed)'}
                  </Button>
                )}
              </li>
            ))}
          </ul>
          <div className="flex justify-end gap-2">
            <Button variant="secondary" onClick={() => setResults(null)}>
              Invite more
            </Button>
            <Button onClick={close}>Done</Button>
          </div>
        </div>
      ) : (
        <form onSubmit={submit} className="space-y-4">
          <div>
            <label htmlFor={emailsId} className="mb-1.5 block text-sm font-medium text-fg">
              Email addresses
            </label>
            <textarea
              id={emailsId}
              className="field min-h-28 py-2"
              placeholder={'ada@example.com, grace@example.com\none per line also works'}
              value={emails}
              onChange={(e) => setEmails(e.target.value)}
              data-autofocus
              aria-describedby={`${emailsId}-help`}
            />
            <p id={`${emailsId}-help`} className="mt-1 text-xs text-muted">
              {parsed.length} address{parsed.length === 1 ? '' : 'es'}
              {domains.length ? ` · allowed domains: ${domains.join(', ')}` : ''}
            </p>
          </div>
          <div>
            <label htmlFor={roleId} className="mb-1.5 block text-sm font-medium text-fg">
              Role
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
              Cancel
            </Button>
            <Button type="submit" leftIcon={<Send />} loading={busy} disabled={!parsed.length}>
              Send invitations
            </Button>
          </div>
        </form>
      )}
    </Dialog>
  )
}
