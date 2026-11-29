/**
 * Account page tabs for the workspace services: Team, Library storage, AI usage and Connected
 * storage. Each shows a summary from its plugin's API and links to the full page.
 */
import { useEffect, useState, type ReactNode } from 'react'
import { Link } from 'react-router-dom'
import { ArrowRight, Bot, Cloud, HardDrive, Users } from 'lucide-react'
import { formatBytes } from '../../lib/api'
import { useT } from '../../lib/i18n'
import { errorMessage, getUsage, type LibraryUsage } from '../../lib/libraryClient'
import { Badge, EmptyState, ProgressBar, Skeleton } from '../ui'
import { loadOptional } from '../services/optional'

function Panel({ icon, title, description, to, cta, children }: { icon: ReactNode; title: string; description: string; to: string; cta: string; children: ReactNode }) {
  return (
    <section className="rounded-2xl border border-border bg-surface shadow-card">
      <div className="flex flex-wrap items-start gap-3 border-b border-border px-5 py-4 sm:px-6">
        <span className="grid size-9 shrink-0 place-items-center rounded-xl bg-brand-500/12 text-brand-600 dark:text-brand-300" aria-hidden="true">
          {icon}
        </span>
        <div className="min-w-0 flex-1">
          <h2 className="font-semibold">{title}</h2>
          <p className="mt-0.5 text-sm text-muted">{description}</p>
        </div>
        <Link to={to} className="inline-flex items-center gap-1 self-center text-sm font-medium text-brand-700 hover:underline dark:text-brand-300">
          {cta} <ArrowRight size={14} className="rtl:-scale-x-100" aria-hidden="true" />
        </Link>
      </div>
      <div className="p-5 sm:p-6">{children}</div>
    </section>
  )
}

function useLoad<T>(load: () => Promise<T>): { data: T | null; error: string | null } {
  const [state, setState] = useState<{ data: T | null; error: string | null }>({ data: null, error: null })
  useEffect(() => {
    let live = true
    load().then(
      (data) => live && setState({ data, error: null }),
      (e: unknown) => live && setState({ data: null, error: errorMessage(e) }),
    )
    return () => {
      live = false
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps -- load once
  }, [])
  return state
}

const Loading = () => <Skeleton className="h-16 w-full rounded-xl" />
const Failed = ({ error }: { error: string }) => <p className="rounded-lg bg-red-50 px-3 py-2 text-sm text-red-700 dark:bg-red-500/10 dark:text-red-300">{error}</p>

export function TeamTab() {
  const t = useT()
  const { data, error } = useLoad(() => loadOptional('teams').then((m) => m.listMyOrgs()))
  return (
    <Panel icon={<Users size={18} />} title={t('acct.team')} description={t('acct.teamDesc')} to="/teams" cta={t('acct.openTeam')}>
      {error ? (
        <Failed error={error} />
      ) : !data ? (
        <Loading />
      ) : data.length === 0 ? (
        <EmptyState compact icon={<Users />} title={t('acct.noTeam')} description={t('acct.noTeamDesc')} />
      ) : (
        <ul className="divide-y divide-border">
          {data.map((o) => (
            <li key={o.id} className="flex flex-wrap items-center gap-3 py-2.5">
              <span className="min-w-0 flex-1 truncate font-medium">{o.name}</span>
              {o.role && <Badge tone="brand">{o.role}</Badge>}
              <span className="text-xs text-muted tabular">{t('acct.members', { count: o.member_count })}</span>
              {o.sso_enabled && <Badge tone="info">SSO</Badge>}
            </li>
          ))}
        </ul>
      )}
    </Panel>
  )
}

export function StorageTab() {
  const t = useT()
  const { data, error } = useLoad<LibraryUsage>(getUsage)
  const frac = data && data.quota_bytes > 0 ? data.bytes_used / data.quota_bytes : null
  return (
    <Panel icon={<HardDrive size={18} />} title={t('acct.storage')} description={t('acct.storageDesc')} to="/library" cta={t('svc.openLibrary')}>
      {error ? (
        <Failed error={error} />
      ) : !data ? (
        <Loading />
      ) : (
        <div className="space-y-4">
          <div>
            <div className="mb-1.5 flex items-baseline justify-between gap-3 text-sm">
              <span className="font-medium tabular">
                {data.quota_bytes > 0 ? t('acct.usedOf', { used: formatBytes(data.bytes_used), total: formatBytes(data.quota_bytes) }) : t('acct.used', { used: formatBytes(data.bytes_used) })}
              </span>
              {frac !== null && <span className="text-xs text-muted tabular">{Math.round(frac * 100)}%</span>}
            </div>
            {frac !== null && <ProgressBar value={frac} size="md" label={t('acct.storage')} barClassName={frac > 0.9 ? 'bg-red-500' : undefined} />}
          </div>
          <dl className="grid grid-cols-2 gap-3 text-sm sm:grid-cols-3">
            <Stat label={t('acct.documents')} value={String(data.documents)} />
            <Stat label={t('acct.inTrash')} value={String(data.trashed_documents)} />
            <Stat label={t('acct.plan')} value={data.tier} />
          </dl>
        </div>
      )}
    </Panel>
  )
}

export function AiUsageTab() {
  const t = useT()
  const { data, error } = useLoad(() => loadOptional('aiClient').then((m) => m.getStatus()))
  const q = data?.quota
  return (
    <Panel icon={<Bot size={18} />} title={t('acct.ai')} description={t('acct.aiDesc')} to="/assistant" cta={t('acct.openAi')}>
      {error ? (
        <Failed error={error} />
      ) : !data ? (
        <Loading />
      ) : !data.enabled ? (
        <EmptyState compact icon={<Bot />} title={t('acct.aiOff')} description={data.setup ?? t('acct.aiOffDesc')} />
      ) : (
        <div className="space-y-4">
          {q && (
            <div>
              <div className="mb-1.5 flex items-baseline justify-between gap-3 text-sm">
                <span className="font-medium tabular">{q.limit != null ? t('acct.aiUsedOf', { used: q.used, total: q.limit }) : t('acct.aiUsed', { used: q.used })}</span>
                <span className="text-xs text-muted">{q.month}</span>
              </div>
              {q.limit != null && q.limit > 0 && <ProgressBar value={q.used / q.limit} size="md" label={t('acct.ai')} />}
            </div>
          )}
          <dl className="grid grid-cols-2 gap-3 text-sm sm:grid-cols-3">
            <Stat label={t('acct.aiProvider')} value={data.provider ?? '—'} />
            <Stat label={t('acct.aiModel')} value={data.model ?? '—'} />
            <Stat label={t('acct.plan')} value={q?.tier ?? '—'} />
          </dl>
        </div>
      )}
    </Panel>
  )
}

export function ConnectedTab() {
  const t = useT()
  const { data, error } = useLoad(() => loadOptional('connectors').then((m) => m.listProviders()))
  const providers = data?.providers.filter((p) => p.configured) ?? []
  return (
    <Panel icon={<Cloud size={18} />} title={t('acct.connected')} description={t('acct.connectedDesc')} to="/connectors" cta={t('acct.manageConnections')}>
      {error ? (
        <Failed error={error} />
      ) : !data ? (
        <Loading />
      ) : providers.length === 0 ? (
        <EmptyState compact icon={<Cloud />} title={t('acct.noProviders')} description={t('acct.noProvidersDesc')} />
      ) : (
        <ul className="divide-y divide-border">
          {providers.map((p) => (
            <li key={p.id} className="flex flex-wrap items-center gap-3 py-2.5">
              <span className="min-w-0 flex-1">
                <span className="block font-medium">{p.name}</span>
                {p.connected && (p.account_email || p.account_name) && <span className="block truncate text-xs text-muted">{p.account_email ?? p.account_name}</span>}
              </span>
              {p.needs_reconnect ? <Badge tone="warning">{t('acct.reconnect')}</Badge> : p.connected ? <Badge tone="success">{t('acct.connectedBadge')}</Badge> : <Badge tone="neutral">{t('acct.notConnected')}</Badge>}
            </li>
          ))}
        </ul>
      )}
    </Panel>
  )
}

function Stat({ label, value }: { label: string; value: string }) {
  return (
    <div className="rounded-xl bg-surface-2 px-3 py-2">
      <dt className="text-xs text-muted">{label}</dt>
      <dd className="mt-0.5 truncate font-medium capitalize">{value}</dd>
    </div>
  )
}
