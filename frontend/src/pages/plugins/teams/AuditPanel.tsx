import { useCallback, useEffect, useId, useState } from 'react'
import { Download, ScrollText } from 'lucide-react'
import { Badge, Button, Card, EmptyState, Skeleton, toast } from '../../../components/ui'
import { ErrorNote } from './TeamsPage'
import { downloadAuditCsv, errorMessage, fmtDate, listAudit, type AuditEvent, type AuditFilters, type Org } from './teamsApi'
import { translate, useT } from '../../../lib/i18n'

const ACTION_LABELS: Record<string, string> = {
  get 'org.create'() { return translate('teams.auditPanel.createdOrganization') },
  get 'org.update'() { return translate('teams.auditPanel.changedSettings') },
  get 'member.role'() { return translate('teams.auditPanel.changedRole') },
  get 'member.remove'() { return translate('teams.auditPanel.removedMember') },
  get 'member.leave'() { return translate('teams.auditPanel.left') },
  get 'seat.assign'() { return translate('teams.auditPanel.assignedSeat') },
  get 'seat.unassign'() { return translate('teams.auditPanel.freedSeat') },
  get 'invitation.create'() { return translate('teams.auditPanel.invited') },
  get 'invitation.resend'() { return translate('teams.auditPanel.resentInvitation') },
  get 'invitation.link'() { return translate('teams.auditPanel.copiedInvitationLink') },
  get 'invitation.revoke'() { return translate('teams.auditPanel.revokedInvitation') },
  get 'invitation.accept'() { return translate('teams.auditPanel.joined') },
  get 'shared.add'() { return translate('teams.auditPanel.sharedResource') },
  get 'shared.remove'() { return translate('teams.auditPanel.unsharedResource') },
  get 'sso.configure'() { return translate('teams.auditPanel.configuredSso') },
  get 'sso.verify'() { return translate('teams.auditPanel.verifiedSsoDomain') },
  get 'sso.verify_failed'() { return translate('teams.auditPanel.ssoVerificationFailed') },
  get 'sso.remove'() { return translate('teams.auditPanel.removedSso') },
}

const label = (a: string) => ACTION_LABELS[a] ?? a
const toIso = (d: string, end = false) => (d ? `${d}T${end ? '23:59:59' : '00:00:00'}Z` : undefined)

function summary(ev: AuditEvent): string {
  const d = ev.data ?? {}
  if (ev.action === 'member.role' && typeof d.from === 'string') return `${d.from} → ${String(d.to)}`
  if (ev.action === 'invitation.create' && typeof d.role === 'string') return translate('teams.auditPanel.asRole', { role: d.role })
  if (ev.action === 'org.update') return Object.keys(d).join(', ')
  if (ev.action === 'sso.verify_failed' && typeof d.error === 'string') return d.error
  return ''
}

export function AuditPanel({ org }: { org: Org }) {
  const t = useT()
  const id = useId()
  const [draft, setDraft] = useState({ action: '', actor: '', since: '', until: '' })
  const [filters, setFilters] = useState<AuditFilters>({})
  const [events, setEvents] = useState<AuditEvent[] | null>(null)
  const [actions, setActions] = useState<string[]>([])
  const [next, setNext] = useState<number | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [more, setMore] = useState(false)
  const [exporting, setExporting] = useState(false)

  const load = useCallback(() => {
    return listAudit(org.id, filters).then(
      (r) => {
        setEvents(r.events)
        setActions(r.actions)
        setNext(r.next_before)
        setError(null)
      },
      (e: unknown) => {
        setEvents([])
        setError(errorMessage(e))
      },
    )
  }, [org.id, filters])
  useEffect(() => {
    void load()
  }, [load])

  const apply = (patch: Partial<typeof draft> = {}) => {
    const d = { ...draft, ...patch }
    setDraft(d)
    setEvents(null)
    setFilters({ action: d.action || undefined, actor: d.actor.trim() || undefined, since: toIso(d.since), until: toIso(d.until, true) })
  }

  const loadMore = async () => {
    if (!next) return
    setMore(true)
    try {
      const r = await listAudit(org.id, filters, next)
      setEvents((l) => [...(l ?? []), ...r.events])
      setNext(r.next_before)
    } catch (e) {
      toast.error(t('teams.auditPanel.couldNotLoadMore'), errorMessage(e))
    } finally {
      setMore(false)
    }
  }

  const exportCsv = async () => {
    setExporting(true)
    try {
      await downloadAuditCsv(org.id, filters, `${org.slug}-audit.csv`)
    } catch (e) {
      toast.error(t('common.exportFailed'), errorMessage(e))
    } finally {
      setExporting(false)
    }
  }

  return (
    <div className="space-y-4">
      <Card padding="md">
        <form
          className="grid gap-3 sm:grid-cols-2 lg:grid-cols-[1fr_1fr_10rem_10rem_auto] lg:items-end"
          onSubmit={(e) => {
            e.preventDefault()
            apply()
          }}
        >
          <div>
            <label htmlFor={`${id}-action`} className="mb-1.5 block text-xs font-medium text-muted">
              {t('common.action')}
            </label>
            <select id={`${id}-action`} className="field h-10" value={draft.action} onChange={(e) => apply({ action: e.target.value })}>
              <option value="">{t('teams.auditPanel.allActions')}</option>
              {actions.map((a) => (
                <option key={a} value={a}>
                  {label(a)}
                </option>
              ))}
            </select>
          </div>
          <div>
            <label htmlFor={`${id}-actor`} className="mb-1.5 block text-xs font-medium text-muted">
              {t('teams.auditPanel.actorEmail')}
            </label>
            <input id={`${id}-actor`} className="field h-10" type="search" placeholder="name@company.com" value={draft.actor} onChange={(e) => setDraft({ ...draft, actor: e.target.value })} />
          </div>
          <div>
            <label htmlFor={`${id}-since`} className="mb-1.5 block text-xs font-medium text-muted">
              {t('teams.auditPanel.from')}
            </label>
            <input id={`${id}-since`} className="field h-10" type="date" value={draft.since} onChange={(e) => apply({ since: e.target.value })} />
          </div>
          <div>
            <label htmlFor={`${id}-until`} className="mb-1.5 block text-xs font-medium text-muted">
              {t('teams.auditPanel.to')}
            </label>
            <input id={`${id}-until`} className="field h-10" type="date" value={draft.until} onChange={(e) => apply({ until: e.target.value })} />
          </div>
          <div className="flex gap-2">
            <Button type="submit" variant="secondary">
              {t('common.filter')}
            </Button>
            <Button leftIcon={<Download />} loading={exporting} onClick={() => void exportCsv()}>
              CSV
            </Button>
          </div>
        </form>
      </Card>
      {error && <ErrorNote message={error} onRetry={() => void load()} />}
      <Card padding="none">
        {events === null ? (
          <div className="space-y-2 p-4" aria-busy="true">
            <Skeleton className="h-9" />
            <Skeleton className="h-9" />
            <Skeleton className="h-9" />
          </div>
        ) : events.length === 0 ? (
          <EmptyState compact icon={<ScrollText />} title={t('teams.auditPanel.noEvents')} description={t('teams.auditPanel.adminActionsInThisOrganization')} />
        ) : (
          <div className="overflow-x-auto">
            <table className="w-full min-w-[720px] text-sm">
              <thead>
                <tr className="border-b border-border text-left text-xs tracking-wide text-muted uppercase">
                  <th scope="col" className="px-4 py-2.5 font-medium">
                    {t('teams.auditPanel.when')}
                  </th>
                  <th scope="col" className="px-4 py-2.5 font-medium">
                    {t('teams.auditPanel.who')}
                  </th>
                  <th scope="col" className="px-4 py-2.5 font-medium">
                    {t('common.action')}
                  </th>
                  <th scope="col" className="px-4 py-2.5 font-medium">
                    {t('teams.auditPanel.target')}
                  </th>
                  <th scope="col" className="px-4 py-2.5 font-medium">
                    {t('teams.auditPanel.ip')}
                  </th>
                </tr>
              </thead>
              <tbody>
                {events.map((ev) => (
                  <tr key={ev.id} className="border-b border-border align-top last:border-0">
                    <td className="px-4 py-2.5 whitespace-nowrap text-muted tabular">{fmtDate(ev.created, true)}</td>
                    <td className="px-4 py-2.5 text-fg">{ev.actor ? ev.actor.email || ev.actor.name || t('teams.auditPanel.formerMember') : t('teams.auditPanel.system')}</td>
                    <td className="px-4 py-2.5">
                      <Badge tone={ev.action.endsWith('failed') ? 'warning' : ev.action.includes('remove') || ev.action.includes('revoke') ? 'danger' : 'neutral'}>{label(ev.action)}</Badge>
                    </td>
                    <td className="px-4 py-2.5">
                      <div className="text-fg">{ev.target ?? '—'}</div>
                      {summary(ev) && <div className="text-xs text-muted">{summary(ev)}</div>}
                    </td>
                    <td className="px-4 py-2.5 font-mono text-xs text-muted">{ev.ip ?? ''}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
        {next && (
          <div className="border-t border-border p-3 text-center">
            <Button size="sm" variant="ghost" loading={more} onClick={() => void loadMore()}>
              {t('teams.auditPanel.loadOlderEvents')}
            </Button>
          </div>
        )}
      </Card>
    </div>
  )
}
