import { useCallback, useEffect, useId, useState } from 'react'
import { Download, ScrollText } from 'lucide-react'
import { Badge, Button, Card, EmptyState, Skeleton, toast } from '../../../components/ui'
import { ErrorNote } from './TeamsPage'
import { downloadAuditCsv, errorMessage, fmtDate, listAudit, type AuditEvent, type AuditFilters, type Org } from './teamsApi'

const ACTION_LABELS: Record<string, string> = {
  'org.create': 'Created organization',
  'org.update': 'Changed settings',
  'member.role': 'Changed role',
  'member.remove': 'Removed member',
  'member.leave': 'Left',
  'seat.assign': 'Assigned seat',
  'seat.unassign': 'Freed seat',
  'invitation.create': 'Invited',
  'invitation.resend': 'Resent invitation',
  'invitation.link': 'Copied invitation link',
  'invitation.revoke': 'Revoked invitation',
  'invitation.accept': 'Joined',
  'shared.add': 'Shared resource',
  'shared.remove': 'Unshared resource',
  'sso.configure': 'Configured SSO',
  'sso.verify': 'Verified SSO domain',
  'sso.verify_failed': 'SSO verification failed',
  'sso.remove': 'Removed SSO',
}

const label = (a: string) => ACTION_LABELS[a] ?? a
const toIso = (d: string, end = false) => (d ? `${d}T${end ? '23:59:59' : '00:00:00'}Z` : undefined)

function summary(ev: AuditEvent): string {
  const d = ev.data ?? {}
  if (ev.action === 'member.role' && typeof d.from === 'string') return `${d.from} → ${String(d.to)}`
  if (ev.action === 'invitation.create' && typeof d.role === 'string') return `as ${d.role}`
  if (ev.action === 'org.update') return Object.keys(d).join(', ')
  if (ev.action === 'sso.verify_failed' && typeof d.error === 'string') return d.error
  return ''
}

export function AuditPanel({ org }: { org: Org }) {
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
      toast.error('Could not load more', errorMessage(e))
    } finally {
      setMore(false)
    }
  }

  const exportCsv = async () => {
    setExporting(true)
    try {
      await downloadAuditCsv(org.id, filters, `${org.slug}-audit.csv`)
    } catch (e) {
      toast.error('Export failed', errorMessage(e))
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
              Action
            </label>
            <select id={`${id}-action`} className="field h-10" value={draft.action} onChange={(e) => apply({ action: e.target.value })}>
              <option value="">All actions</option>
              {actions.map((a) => (
                <option key={a} value={a}>
                  {label(a)}
                </option>
              ))}
            </select>
          </div>
          <div>
            <label htmlFor={`${id}-actor`} className="mb-1.5 block text-xs font-medium text-muted">
              Actor email
            </label>
            <input id={`${id}-actor`} className="field h-10" type="search" placeholder="name@company.com" value={draft.actor} onChange={(e) => setDraft({ ...draft, actor: e.target.value })} />
          </div>
          <div>
            <label htmlFor={`${id}-since`} className="mb-1.5 block text-xs font-medium text-muted">
              From
            </label>
            <input id={`${id}-since`} className="field h-10" type="date" value={draft.since} onChange={(e) => apply({ since: e.target.value })} />
          </div>
          <div>
            <label htmlFor={`${id}-until`} className="mb-1.5 block text-xs font-medium text-muted">
              To
            </label>
            <input id={`${id}-until`} className="field h-10" type="date" value={draft.until} onChange={(e) => apply({ until: e.target.value })} />
          </div>
          <div className="flex gap-2">
            <Button type="submit" variant="secondary">
              Filter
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
          <EmptyState compact icon={<ScrollText />} title="No events" description="Admin actions in this organization appear here." />
        ) : (
          <div className="overflow-x-auto">
            <table className="w-full min-w-[720px] text-sm">
              <thead>
                <tr className="border-b border-border text-left text-xs tracking-wide text-muted uppercase">
                  <th scope="col" className="px-4 py-2.5 font-medium">
                    When
                  </th>
                  <th scope="col" className="px-4 py-2.5 font-medium">
                    Who
                  </th>
                  <th scope="col" className="px-4 py-2.5 font-medium">
                    Action
                  </th>
                  <th scope="col" className="px-4 py-2.5 font-medium">
                    Target
                  </th>
                  <th scope="col" className="px-4 py-2.5 font-medium">
                    IP
                  </th>
                </tr>
              </thead>
              <tbody>
                {events.map((ev) => (
                  <tr key={ev.id} className="border-b border-border align-top last:border-0">
                    <td className="px-4 py-2.5 whitespace-nowrap text-muted tabular">{fmtDate(ev.created, true)}</td>
                    <td className="px-4 py-2.5 text-fg">{ev.actor ? ev.actor.email || ev.actor.name || 'Former member' : 'System'}</td>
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
              Load older events
            </Button>
          </div>
        )}
      </Card>
    </div>
  )
}
