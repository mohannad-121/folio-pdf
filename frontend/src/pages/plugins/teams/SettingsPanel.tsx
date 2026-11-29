import { useId, useState, type FormEvent, type ReactNode } from 'react'
import { CircleCheck, Copy, Globe, KeyRound, LoaderCircle, LockKeyhole, RefreshCw, Trash } from 'lucide-react'
import clsx from 'clsx'
import { Badge, Button, Card, CardHeader, Dialog, Switch, toast } from '../../../components/ui'
import { useAuth } from '../../../lib/auth'
import { configureSso, copyText, deleteOrg, errorCode, errorMessage, fmtDate, isAdmin, removeMember, removeSso, updateOrg, verifySso, type Org, type Role, type SsoConfig } from './teamsApi'

interface Props {
  org: Org
  role?: Role
  onChanged: (o: Org) => void
  onGone: () => void
  onReload: () => void
}

export function SettingsPanel({ org, role, onChanged, onGone, onReload }: Props) {
  const admin = isAdmin(role)
  return (
    <div className="space-y-6">
      {admin ? (
        org.settings ? (
          <>
            {/* Keys remount the forms when the saved values change (e.g. after a reload). */}
            <GeneralSettings key={`${org.name}|${org.settings.require_mfa}|${org.settings.allowed_email_domains.join(',')}`} org={org} onChanged={onChanged} />
            <SsoWizard key={JSON.stringify(org.settings.sso)} org={org} sso={org.settings.sso} onSaved={onReload} />
          </>
        ) : (
          <Card padding="lg" className="flex items-center gap-2 text-sm text-muted" aria-busy="true">
            <LoaderCircle className="animate-spin" size={16} aria-hidden="true" /> Loading settings…
          </Card>
        )
      ) : (
        <Card padding="lg">
          <CardHeader title="Organization settings" description="Only owners and admins can change settings." icon={<LockKeyhole size={18} />} />
          <dl className="mt-4 grid gap-3 text-sm sm:grid-cols-3">
            <div>
              <dt className="text-muted">Two-step verification</dt>
              <dd className="font-medium text-fg">{org.require_mfa ? 'Required' : 'Optional'}</dd>
            </div>
            <div>
              <dt className="text-muted">Single sign-on</dt>
              <dd className="font-medium text-fg">{org.sso_enabled ? 'Enabled' : 'Off'}</dd>
            </div>
            <div>
              <dt className="text-muted">Created</dt>
              <dd className="font-medium text-fg">{fmtDate(org.created)}</dd>
            </div>
          </dl>
        </Card>
      )}
      <DangerZone org={org} role={role} onGone={onGone} />
    </div>
  )
}

function GeneralSettings({ org, onChanged }: { org: Org; onChanged: (o: Org) => void }) {
  const id = useId()
  const s = org.settings!
  const [name, setName] = useState(org.name)
  const [domains, setDomains] = useState(s.allowed_email_domains.join(', '))
  const [mfa, setMfa] = useState(s.require_mfa)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const domainList = domains
    .split(/[\s,;]+/)
    .map((d) => d.trim())
    .filter(Boolean)
  const dirty = name.trim() !== org.name || mfa !== s.require_mfa || domainList.join(',') !== s.allowed_email_domains.join(',')

  const submit = async (e: FormEvent) => {
    e.preventDefault()
    setBusy(true)
    setError(null)
    try {
      const o = await updateOrg(org.id, { name: name.trim() || undefined, settings: { require_mfa: mfa, allowed_email_domains: domainList } })
      onChanged(o)
      toast.success('Settings saved')
    } catch (err) {
      setError(errorCode(err) === 'mfa_setup_required' ? `${errorMessage(err)} You can do that under Account → Security.` : errorMessage(err))
    } finally {
      setBusy(false)
    }
  }

  return (
    <Card padding="lg">
      <CardHeader title="General" description="Name, who can be invited and sign-in requirements." />
      <form onSubmit={submit} className="mt-5 space-y-5">
        <div className="grid gap-4 sm:grid-cols-2">
          <div>
            <label htmlFor={`${id}-name`} className="mb-1.5 block text-sm font-medium text-fg">
              Organization name
            </label>
            <input id={`${id}-name`} className="field h-10" value={name} onChange={(e) => setName(e.target.value)} maxLength={120} required />
          </div>
          <div>
            <label htmlFor={`${id}-slug`} className="mb-1.5 block text-sm font-medium text-fg">
              URL name
            </label>
            <input id={`${id}-slug`} className="field h-10 font-mono" value={org.slug} readOnly disabled />
          </div>
        </div>
        <div>
          <label htmlFor={`${id}-domains`} className="mb-1.5 block text-sm font-medium text-fg">
            Allowed email domains
          </label>
          <input id={`${id}-domains`} className="field h-10" value={domains} onChange={(e) => setDomains(e.target.value)} placeholder="example.com, example.co.uk" aria-describedby={`${id}-domains-help`} />
          <p id={`${id}-domains-help`} className="mt-1 text-xs text-muted">
            Leave empty to allow anyone. Subdomains are included. Existing members are not affected.
          </p>
        </div>
        <Switch checked={mfa} onChange={setMfa} label="Require two-step verification" description="Admin changes need an authenticator code, and other features can ask members to set one up." />
        {error && (
          <p role="alert" className="text-sm text-red-600 dark:text-red-400">
            {error}
          </p>
        )}
        <div className="flex justify-end">
          <Button type="submit" loading={busy} disabled={!dirty}>
            Save changes
          </Button>
        </div>
      </form>
    </Card>
  )
}

function Step({ n, done, active, title, children }: { n: number; done: boolean; active: boolean; title: string; children: ReactNode }) {
  return (
    <li className="relative flex gap-4 pb-6 last:pb-0">
      <span
        className={clsx(
          'grid size-8 shrink-0 place-items-center rounded-full text-sm font-semibold ring-1',
          done ? 'bg-emerald-600 text-white ring-emerald-600' : active ? 'bg-brand-600 text-white ring-brand-600' : 'bg-surface-2 text-muted ring-border',
        )}
        aria-hidden="true"
      >
        {done ? <CircleCheck size={16} /> : n}
      </span>
      <div className="min-w-0 flex-1">
        <h3 className={clsx('text-sm font-semibold', active || done ? 'text-fg' : 'text-muted')}>
          <span className="sr-only">Step {n}{done ? ' (done)' : ''}: </span>
          {title}
        </h3>
        <div className="mt-2">{children}</div>
      </div>
    </li>
  )
}

function SsoWizard({ org, sso, onSaved }: { org: Org; sso: SsoConfig | null; onSaved: () => void }) {
  const id = useId()
  const [domain, setDomain] = useState(sso?.domain ?? '')
  const [provider, setProvider] = useState(sso?.provider_id ?? '')
  const [enforce, setEnforce] = useState(!!sso?.enforce)
  const [current, setCurrent] = useState<SsoConfig | null>(sso)
  const [busy, setBusy] = useState<'save' | 'verify' | 'remove' | null>(null)
  const [error, setError] = useState<string | null>(null)

  const save = async (e: FormEvent) => {
    e.preventDefault()
    setBusy('save')
    setError(null)
    try {
      setCurrent(await configureSso(org.id, { domain: domain.trim(), provider_id: provider.trim() || null, enforce }))
      toast.success('SSO settings saved')
      onSaved()
    } catch (err) {
      setError(errorCode(err) === 'upgrade_required' ? `${errorMessage(err)}` : errorMessage(err))
    } finally {
      setBusy(null)
    }
  }
  const verify = async () => {
    setBusy('verify')
    setError(null)
    try {
      const r = await verifySso(org.id)
      setCurrent(r)
      if (r.verified) toast.success('Domain verified', `${r.domain} can now sign in with SSO.`)
      else toast.info('Not verified yet', r.last_error ?? undefined)
      onSaved()
    } catch (err) {
      setError(errorMessage(err))
    } finally {
      setBusy(null)
    }
  }
  const remove = async () => {
    setBusy('remove')
    try {
      await removeSso(org.id)
      setCurrent(null)
      setDomain('')
      setProvider('')
      setEnforce(false)
      toast.success('SSO removed')
      onSaved()
    } catch (err) {
      setError(errorMessage(err))
    } finally {
      setBusy(null)
    }
  }

  const saved = !!current
  const verified = !!current?.verified
  const record = current?.txt_record

  return (
    <Card padding="lg">
      <CardHeader
        title="Single sign-on (SAML)"
        description="Let people at your company sign in through your identity provider (Okta, Microsoft Entra ID, Google Workspace…) via Supabase Auth SSO."
        icon={<KeyRound size={18} />}
        action={verified ? <Badge tone="success" dot>Active</Badge> : saved ? <Badge tone="warning" dot>Pending verification</Badge> : <Badge>Off</Badge>}
      />
      <ol className="mt-6">
        <Step n={1} done={saved} active={!saved} title="Add your identity provider to Supabase">
          <p className="text-sm text-muted">
            In your Supabase project, register the SAML provider with the Supabase CLI (<code className="font-mono text-xs">supabase sso add --type saml --metadata-url … --domains example.com</code>), then paste its provider id below.
          </p>
        </Step>
        <Step n={2} done={saved} active={!saved} title="Choose the email domain">
          <form onSubmit={save} className="space-y-3">
            <div className="grid gap-3 sm:grid-cols-2">
              <div>
                <label htmlFor={`${id}-domain`} className="mb-1.5 block text-xs font-medium text-muted">
                  Email domain
                </label>
                <div className="relative">
                  <Globe size={16} className="pointer-events-none absolute top-1/2 left-3 -translate-y-1/2 text-muted" aria-hidden="true" />
                  <input id={`${id}-domain`} className="field h-10 pl-9" value={domain} onChange={(e) => setDomain(e.target.value)} placeholder="example.com" required autoComplete="off" spellCheck={false} />
                </div>
              </div>
              <div>
                <label htmlFor={`${id}-provider`} className="mb-1.5 block text-xs font-medium text-muted">
                  Supabase SSO provider id (optional)
                </label>
                <input id={`${id}-provider`} className="field h-10 font-mono" value={provider} onChange={(e) => setProvider(e.target.value)} placeholder="00000000-0000-0000-0000-000000000000" autoComplete="off" spellCheck={false} />
              </div>
            </div>
            <Switch size="sm" checked={enforce} onChange={setEnforce} label="Require SSO for this domain" description="Members with this email domain must sign in with SSO to use the organization. Owners keep password access as a fallback. To block password sign-in entirely, also turn it off for this domain in Supabase." />
            <Button type="submit" size="sm" variant={saved ? 'secondary' : 'primary'} loading={busy === 'save'} disabled={!domain.trim()}>
              {saved ? 'Update' : 'Save and continue'}
            </Button>
          </form>
        </Step>
        <Step n={3} done={verified} active={saved && !verified} title="Prove you own the domain">
          {record ? (
            <div className="space-y-3">
              <p className="text-sm text-muted">Add this TXT record at your DNS provider, then check it. DNS changes can take a few minutes to an hour.</p>
              <div className="overflow-hidden rounded-xl ring-1 ring-border">
                <dl className="grid text-sm sm:grid-cols-[6rem_1fr]">
                  <dt className="bg-surface-2 px-3 py-2 text-muted">Type</dt>
                  <dd className="px-3 py-2 font-mono">TXT</dd>
                  <dt className="bg-surface-2 px-3 py-2 text-muted">Host</dt>
                  <dd className="px-3 py-2 font-mono">{record.name} <span className="font-sans text-xs text-muted">(or @)</span></dd>
                  <dt className="bg-surface-2 px-3 py-2 text-muted">Value</dt>
                  <dd className="flex items-center gap-2 px-3 py-2">
                    <code className="min-w-0 flex-1 font-mono break-all">{record.value}</code>
                    <Button size="xs" variant="ghost" leftIcon={<Copy />} onClick={() => void copyText(record.value).then((ok) => (ok ? toast.success('Copied') : toast.info('Copy this value', record.value)))} aria-label="Copy TXT value">
                      Copy
                    </Button>
                  </dd>
                </dl>
              </div>
              <div className="flex flex-wrap items-center gap-3">
                <Button size="sm" leftIcon={<RefreshCw />} loading={busy === 'verify'} onClick={() => void verify()}>
                  {verified ? 'Check again' : 'Verify domain'}
                </Button>
                {current?.last_checked_at && <span className="text-xs text-muted">Last checked {fmtDate(current.last_checked_at, true)}</span>}
              </div>
              {verified && current?.provider_status === 'missing' ? (
                <p className="text-sm text-amber-700 dark:text-amber-400" role="status">
                  Domain verified, but Supabase has no SAML provider for {current.domain} yet, so “Sign in with SSO” stays hidden.{' '}
                  {current.provider_error}
                </p>
              ) : verified ? (
                <p className="text-sm text-emerald-700 dark:text-emerald-400" role="status">
                  Verified {fmtDate(current?.verified_at, true)}. People at {current?.domain} can use “Sign in with SSO”.
                  {current?.provider_status === 'unknown' && ' Folio could not confirm the Supabase provider (no server secret key); make sure it is registered.'}
                </p>
              ) : (
                current?.last_error && (
                  <p className="text-sm text-amber-700 dark:text-amber-400" role="status">
                    {current.last_error}
                  </p>
                )
              )}
            </div>
          ) : (
            <p className="text-sm text-muted">Save a domain first.</p>
          )}
        </Step>
      </ol>
      {error && (
        <p role="alert" className="mt-4 text-sm text-red-600 dark:text-red-400">
          {error}
        </p>
      )}
      {saved && (
        <div className="mt-5 flex justify-end border-t border-border pt-4">
          <Button size="sm" variant="ghost" leftIcon={<Trash />} loading={busy === 'remove'} onClick={() => void remove()}>
            Remove SSO
          </Button>
        </div>
      )}
    </Card>
  )
}

function DangerZone({ org, role, onGone }: { org: Org; role?: Role; onGone: () => void }) {
  const id = useId()
  const myId = useAuth((s) => s.me?.user?.id)
  const [open, setOpen] = useState<'delete' | 'leave' | null>(null)
  const [typed, setTyped] = useState('')
  const [busy, setBusy] = useState(false)
  const owner = role === 'owner'

  const run = async () => {
    setBusy(true)
    try {
      if (open === 'delete') await deleteOrg(org.id)
      else if (myId) await removeMember(org.id, myId)
      toast.success(open === 'delete' ? 'Organization deleted' : 'You left the organization', org.name)
      setOpen(null)
      onGone()
    } catch (e) {
      toast.error(open === 'delete' ? 'Could not delete' : 'Could not leave', errorMessage(e))
    } finally {
      setBusy(false)
    }
  }

  return (
    <Card padding="lg" className="border-red-200 dark:border-red-500/30">
      <CardHeader title="Danger zone" description={owner ? 'Leaving needs another owner. Deleting removes every membership, invitation, shared resource and the audit log.' : 'Leave this organization. An admin can invite you again.'} />
      <div className="mt-4 flex flex-wrap gap-2">
        <Button variant="secondary" onClick={() => setOpen('leave')}>
          Leave organization
        </Button>
        {owner && (
          <Button
            variant="danger"
            leftIcon={<Trash />}
            onClick={() => {
              setTyped('')
              setOpen('delete')
            }}
          >
            Delete organization
          </Button>
        )}
      </div>
      <Dialog open={!!open} onClose={() => setOpen(null)} title={open === 'delete' ? `Delete ${org.name}?` : `Leave ${org.name}?`} description={open === 'delete' ? 'This cannot be undone. Members keep their own accounts and files.' : 'You will lose access to this organization and its shared resources.'} size="sm">
        {open === 'delete' && (
          <div className="mb-4">
            <label htmlFor={`${id}-typed`} className="mb-1.5 block text-sm text-muted">
              Type <strong className="text-fg">{org.name}</strong> to confirm
            </label>
            <input id={`${id}-typed`} className="field h-10" value={typed} onChange={(e) => setTyped(e.target.value)} autoComplete="off" data-autofocus />
          </div>
        )}
        <div className="flex justify-end gap-2">
          <Button variant="secondary" onClick={() => setOpen(null)}>
            Cancel
          </Button>
          <Button variant="danger" loading={busy} disabled={open === 'delete' && typed.trim() !== org.name} onClick={() => void run()}>
            {open === 'delete' ? 'Delete forever' : 'Leave'}
          </Button>
        </div>
      </Dialog>
    </Card>
  )
}
