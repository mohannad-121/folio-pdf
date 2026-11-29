/**
 * Team admin console: organizations, members & seats, invitations, shared resources, the audit log
 * and settings (allowed domains, required MFA, SAML SSO). Backend: /api/teams.
 */
import { useCallback, useEffect, useId, useMemo, useState, type FormEvent, type ReactNode } from 'react'
import { Link, useSearchParams } from 'react-router-dom'
import { Building, KeyRound, LogIn, Plus, ScrollText, Settings, Share2, UserPlus, Users } from 'lucide-react'
import { Badge, Button, Card, Dialog, EmptyState, Segmented, Skeleton, toast } from '../../../components/ui'
import { useAccountsEnabled, useAuth } from '../../../lib/auth'
import { AuditPanel } from './AuditPanel'
import { InvitationsPanel } from './InvitationsPanel'
import { MembersPanel } from './MembersPanel'
import { SettingsPanel } from './SettingsPanel'
import { SharedPanel } from './SharedPanel'
import { createOrg, errorCode, errorMessage, getOrg, isAdmin, listMyOrgs, ROLE_LABELS, type Org } from './teamsApi'

type Tab = 'members' | 'invitations' | 'shared' | 'audit' | 'settings'

export default function TeamsPage() {
  const accounts = useAccountsEnabled()
  const me = useAuth((s) => s.me)
  const loading = useAuth((s) => s.loading)

  if (loading) return <PageSkeleton />
  if (!accounts) {
    return (
      <Centered>
        <EmptyState
          icon={<Users />}
          title="Teams need accounts"
          description="This Folio server runs without sign-in, so there are no organizations to manage. Configure Supabase accounts on the server to enable teams."
          action={<Link to="/" className="font-medium text-brand-700 hover:underline dark:text-brand-300">Go to all tools</Link>}
        />
      </Centered>
    )
  }
  if (!me?.user) {
    return (
      <Centered>
        <EmptyState
          icon={<Users />}
          title="Sign in to manage your team"
          description="Create an organization, invite your colleagues and share seats, templates and policies."
          action={
            <div className="flex flex-wrap justify-center gap-2">
              <Link to="/login?next=/teams" className="inline-flex h-10 items-center gap-2 rounded-lg bg-brand-600 px-4 text-sm font-medium text-white hover:bg-brand-500">
                <LogIn size={16} aria-hidden="true" /> Sign in
              </Link>
              <Link to="/sso" className="inline-flex h-10 items-center gap-2 rounded-lg border border-border-strong bg-surface px-4 text-sm font-medium text-fg hover:bg-surface-2">
                <KeyRound size={16} aria-hidden="true" /> Sign in with SSO
              </Link>
            </div>
          }
        />
      </Centered>
    )
  }
  return <Console />
}

function Console() {
  const [orgs, setOrgs] = useState<Org[] | null>(null)
  const [loadError, setLoadError] = useState<string | null>(null)
  const [params, setParams] = useSearchParams()
  const [creating, setCreating] = useState(false)
  // Keyed by org id so switching organizations never shows the previous org's details.
  const [detailState, setDetailState] = useState<{ id: string; org: Org | null; error: { code?: string; message: string } | null } | null>(null)

  const reload = useCallback(
    () =>
      listMyOrgs().then(
        (list) => {
          setOrgs(list)
          setLoadError(null)
          return list
        },
        (e: unknown) => {
          setLoadError(errorMessage(e))
          setOrgs([])
          return [] as Org[]
        },
      ),
    [],
  )

  useEffect(() => {
    void reload()
  }, [reload])

  const requested = params.get('org')
  const current = useMemo(() => orgs?.find((o) => o.id === requested) ?? orgs?.[0] ?? null, [orgs, requested])
  const role = current?.role
  const admin = isAdmin(role)

  const tabs = useMemo(() => {
    const t: { value: Tab; label: string; icon: ReactNode }[] = [{ value: 'members', label: 'Members', icon: <Users size={14} /> }]
    if (admin) t.push({ value: 'invitations', label: 'Invitations', icon: <UserPlus size={14} /> })
    t.push({ value: 'shared', label: 'Shared', icon: <Share2 size={14} /> })
    if (admin) t.push({ value: 'audit', label: 'Audit log', icon: <ScrollText size={14} /> })
    t.push({ value: 'settings', label: 'Settings', icon: <Settings size={14} /> })
    return t
  }, [admin])
  const tabParam = params.get('tab') as Tab | null
  const tab: Tab = tabParam && tabs.some((t) => t.value === tabParam) ? tabParam : 'members'

  const select = (orgId: string, nextTab?: Tab) => {
    const next = new URLSearchParams(params)
    next.set('org', orgId)
    if (nextTab) next.set('tab', nextTab)
    else next.delete('tab')
    setParams(next, { replace: true })
  }
  const setTab = (t: Tab) => {
    const next = new URLSearchParams(params)
    if (current) next.set('org', current.id)
    if (t === 'members') next.delete('tab')
    else next.set('tab', t)
    setParams(next, { replace: true })
  }

  // Full org (with settings) for admins; also surfaces SSO / MFA policy errors early.
  const currentId = current?.id
  const loadDetail = useCallback(() => {
    if (!currentId) return
    getOrg(currentId).then(
      (o) => setDetailState({ id: currentId, org: o, error: null }),
      (e: unknown) => setDetailState({ id: currentId, org: null, error: { code: errorCode(e), message: errorMessage(e) } }),
    )
  }, [currentId])
  useEffect(() => {
    loadDetail()
  }, [loadDetail])
  const detail = detailState && detailState.id === currentId ? detailState.org : null
  const detailError = detailState && detailState.id === currentId ? detailState.error : null

  const onOrgChanged = (o: Org) => {
    setDetailState({ id: o.id, org: o, error: null })
    setOrgs((list) => (list ? list.map((x) => (x.id === o.id ? { ...x, ...o, role: x.role, seat_assigned: x.seat_assigned } : x)) : list))
  }
  const onLeft = async () => {
    const list = await reload()
    const next = new URLSearchParams(params)
    next.delete('tab')
    if (list[0]) next.set('org', list[0].id)
    else next.delete('org')
    setParams(next, { replace: true })
  }

  if (orgs === null) return <PageSkeleton />

  if (!orgs.length) {
    return (
      <div className="mx-auto max-w-3xl px-4 py-10 sm:py-14">
        {loadError && <ErrorNote message={loadError} onRetry={() => void reload()} />}
        <CreateOrgCard
          onCreated={(o) => {
            setOrgs([o])
            select(o.id)
          }}
        />
      </div>
    )
  }

  return (
    <div className="mx-auto max-w-6xl px-4 py-8 sm:py-10">
      <header className="mb-6 flex flex-wrap items-end justify-between gap-4">
        <div className="min-w-0">
          <div className="text-eyebrow mb-1 text-brand-600 dark:text-brand-300">Team</div>
          <h1 className="truncate text-2xl font-semibold tracking-tight text-fg sm:text-3xl">{current?.name}</h1>
          {current && (
            <div className="mt-2 flex flex-wrap items-center gap-2 text-sm text-muted">
              {role && <Badge tone={role === 'owner' ? 'brand' : 'neutral'}>{ROLE_LABELS[role]}</Badge>}
              <span>
                {current.member_count} member{current.member_count === 1 ? '' : 's'}
              </span>
              <span aria-hidden="true">·</span>
              <span className="tabular">
                {current.seats.used} of {current.seats.total} seats in use
              </span>
              {current.sso_enabled && <Badge tone="success">SSO</Badge>}
              {current.require_mfa && <Badge tone="info">MFA required</Badge>}
            </div>
          )}
        </div>
        <div className="flex flex-wrap items-center gap-2">
          {orgs.length > 1 && (
            <label className="flex items-center gap-2 text-sm text-muted">
              <span className="sr-only sm:not-sr-only">Organization</span>
              <select className="field h-10 w-auto min-w-44" value={current?.id ?? ''} onChange={(e) => select(e.target.value)} aria-label="Switch organization">
                {orgs.map((o) => (
                  <option key={o.id} value={o.id}>
                    {o.name}
                  </option>
                ))}
              </select>
            </label>
          )}
          <Button variant="secondary" leftIcon={<Plus />} onClick={() => setCreating(true)}>
            New organization
          </Button>
        </div>
      </header>

      {detailError?.code === 'sso_required' ? (
        <Card padding="lg">
          <EmptyState
            icon={<KeyRound />}
            title="Single sign-on required"
            description={detailError.message}
            action={
              <Link to="/sso" className="inline-flex h-10 items-center gap-2 rounded-lg bg-brand-600 px-4 text-sm font-medium text-white hover:bg-brand-500">
                <LogIn size={16} aria-hidden="true" /> Sign in with SSO
              </Link>
            }
          />
        </Card>
      ) : current ? (
        <>
          <div className="-mx-4 mb-6 overflow-x-auto px-4">
            <Segmented value={tab} onChange={setTab} options={tabs} aria-label="Team sections" />
          </div>
          <div role="tabpanel" aria-label={tabs.find((t) => t.value === tab)?.label}>
            {tab === 'members' && <MembersPanel key={current.id} org={current} onChanged={() => void reload()} onLeft={() => void onLeft()} />}
            {tab === 'invitations' && admin && <InvitationsPanel key={current.id} org={detail ?? current} />}
            {tab === 'shared' && <SharedPanel key={current.id} org={current} />}
            {tab === 'audit' && admin && <AuditPanel key={current.id} org={current} />}
            {tab === 'settings' && (
              <SettingsPanel key={current.id} org={detail ?? current} role={role} onChanged={onOrgChanged} onGone={() => void onLeft()} onReload={loadDetail} />
            )}
          </div>
        </>
      ) : null}

      <CreateOrgDialog
        open={creating}
        onClose={() => setCreating(false)}
        onCreated={(o) => {
          setCreating(false)
          setOrgs((list) => [...(list ?? []), o])
          select(o.id)
        }}
      />
    </div>
  )
}

function CreateOrgForm({ onCreated, autoFocus }: { onCreated: (o: Org) => void; autoFocus?: boolean }) {
  const nameId = useId()
  const [name, setName] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const submit = async (e: FormEvent) => {
    e.preventDefault()
    if (!name.trim()) return
    setBusy(true)
    setError(null)
    try {
      const o = await createOrg(name.trim())
      toast.success('Organization created', o.name)
      onCreated(o)
    } catch (err) {
      setError(errorMessage(err))
    } finally {
      setBusy(false)
    }
  }
  return (
    <form onSubmit={submit} className="space-y-3">
      <div>
        <label htmlFor={nameId} className="mb-1.5 block text-sm font-medium text-fg">
          Organization name
        </label>
        <input id={nameId} className="field h-10" value={name} onChange={(e) => setName(e.target.value)} placeholder="Acme Inc." maxLength={120} autoComplete="organization" data-autofocus={autoFocus || undefined} required />
      </div>
      {error && (
        <p role="alert" className="text-sm text-red-600 dark:text-red-400">
          {error}
        </p>
      )}
      <Button type="submit" loading={busy} disabled={!name.trim()} leftIcon={<Plus />}>
        Create organization
      </Button>
    </form>
  )
}

function CreateOrgCard({ onCreated }: { onCreated: (o: Org) => void }) {
  return (
    <Card padding="lg" className="overflow-hidden">
      <div className="mb-6 flex items-start gap-4">
        <span className="grid size-12 shrink-0 place-items-center rounded-2xl bg-brand-50 text-brand-700 ring-1 ring-brand-200 dark:bg-brand-500/15 dark:text-brand-300 dark:ring-brand-500/30">
          <Building size={22} aria-hidden="true" />
        </span>
        <div>
          <h1 className="text-xl font-semibold tracking-tight text-fg sm:text-2xl">Create your team</h1>
          <p className="mt-1 text-sm text-muted">
            An organization lets you invite colleagues, assign seats from your plan, share templates, stamps and policies, require two-step verification, and sign in with your company's SAML identity provider.
          </p>
        </div>
      </div>
      <ul className="mb-6 grid gap-2 text-sm text-muted sm:grid-cols-3">
        <li className="rounded-xl bg-surface-2/70 p-3 ring-1 ring-inset ring-border">
          <strong className="block text-fg">Roles</strong>Owner, admin, billing and member
        </li>
        <li className="rounded-xl bg-surface-2/70 p-3 ring-1 ring-inset ring-border">
          <strong className="block text-fg">Seats</strong>Max includes 5 seats that share your plan
        </li>
        <li className="rounded-xl bg-surface-2/70 p-3 ring-1 ring-inset ring-border">
          <strong className="block text-fg">Audit log</strong>Every admin action, exportable as CSV
        </li>
      </ul>
      <CreateOrgForm onCreated={onCreated} />
    </Card>
  )
}

function CreateOrgDialog({ open, onClose, onCreated }: { open: boolean; onClose: () => void; onCreated: (o: Org) => void }) {
  return (
    <Dialog open={open} onClose={onClose} title="New organization" description="You'll be its owner. Seats come from your plan." size="sm">
      {open && <CreateOrgForm onCreated={onCreated} autoFocus />}
    </Dialog>
  )
}

export function ErrorNote({ message, onRetry }: { message: string; onRetry?: () => void }) {
  return (
    <div role="alert" className="mb-4 flex flex-wrap items-center justify-between gap-3 rounded-xl border border-red-200 bg-red-50 px-4 py-3 text-sm text-red-700 dark:border-red-500/30 dark:bg-red-500/10 dark:text-red-300">
      <span>{message}</span>
      {onRetry && (
        <Button size="xs" variant="secondary" onClick={onRetry}>
          Try again
        </Button>
      )}
    </div>
  )
}

function Centered({ children }: { children: ReactNode }) {
  return <div className="mx-auto max-w-lg px-4 py-20">{children}</div>
}

function PageSkeleton() {
  return (
    <div className="mx-auto max-w-6xl space-y-4 px-4 py-10" aria-busy="true" aria-label="Loading">
      <Skeleton className="h-10 w-64 rounded-xl" />
      <Skeleton className="h-10 w-96 max-w-full rounded-xl" />
      <Skeleton className="h-72 rounded-2xl" />
    </div>
  )
}
