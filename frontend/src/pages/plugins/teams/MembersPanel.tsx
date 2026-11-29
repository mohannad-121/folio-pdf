import { useCallback, useEffect, useMemo, useState } from 'react'
import { Link } from 'react-router-dom'
import { Armchair, Crown, Search, UserMinus, Users } from 'lucide-react'
import clsx from 'clsx'
import { Badge, Button, Card, Dialog, EmptyState, ProgressBar, Skeleton, Switch, toast } from '../../../components/ui'
import { useAuth } from '../../../lib/auth'
import { ErrorNote } from './TeamsPage'
import {
  canManageSeats,
  errorCode,
  errorMessage,
  fmtDate,
  isAdmin,
  listMembers,
  removeMember,
  ROLE_HELP,
  ROLE_LABELS,
  setMemberRole,
  setSeat,
  type Member,
  type MembersResponse,
  type Org,
  type Role,
} from './teamsApi'
import { useT } from '../../../lib/i18n'

const ROLES: Role[] = ['owner', 'admin', 'billing', 'member']

export function MembersPanel({ org, onChanged, onLeft }: { org: Org; onChanged: () => void; onLeft: () => void }) {
  const t = useT()
  const myId = useAuth((s) => s.me?.user?.id)
  const [data, setData] = useState<MembersResponse | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState<string | null>(null)
  const [query, setQuery] = useState('')
  const [confirm, setConfirm] = useState<Member | null>(null)

  const load = useCallback(
    () =>
      listMembers(org.id).then(
        (d) => {
          setData(d)
          setError(null)
        },
        (e: unknown) => setError(errorMessage(e)),
      ),
    [org.id],
  )
  useEffect(() => {
    void load()
  }, [load])

  const myRole = data?.my_role ?? org.role
  const admin = isAdmin(myRole)
  const seatsEditable = canManageSeats(myRole)
  const ownerCount = data?.members.filter((m) => m.role === 'owner').length ?? 0

  const members = useMemo(() => {
    const q = query.trim().toLowerCase()
    const list = data?.members ?? []
    return q ? list.filter((m) => `${m.name ?? ''} ${m.email ?? ''}`.toLowerCase().includes(q)) : list
  }, [data, query])

  const changeRole = async (m: Member, role: Role) => {
    setBusy(m.user_id)
    try {
      const updated = await setMemberRole(org.id, m.user_id, role)
      setData((d) => (d ? { ...d, members: d.members.map((x) => (x.user_id === m.user_id ? { ...x, role: updated.role } : x)) } : d))
      toast.success(t('teams.membersPanel.roleUpdated'), t('teams.membersPanel.emailIsNowValue', { email: m.email ?? t('teams.membersPanel.member'), value: ROLE_LABELS[role].toLowerCase() }))
      onChanged()
    } catch (e) {
      toast.error(t('teams.membersPanel.couldNotChangeTheRole'), errorMessage(e))
    } finally {
      setBusy(null)
    }
  }

  const toggleSeat = async (m: Member, assigned: boolean) => {
    setBusy(m.user_id)
    try {
      const r = await setSeat(org.id, m.user_id, assigned)
      setData((d) => (d ? { ...d, seats: r.seats, members: d.members.map((x) => (x.user_id === m.user_id ? { ...x, seat_assigned: r.seat_assigned } : x)) } : d))
      onChanged()
    } catch (e) {
      if (errorCode(e) === 'upgrade_required') toast.error(t('teams.membersPanel.noSeatsLeft'), errorMessage(e))
      else toast.error(t('teams.membersPanel.couldNotChangeTheSeat'), errorMessage(e))
    } finally {
      setBusy(null)
    }
  }

  const doRemove = async (m: Member) => {
    setBusy(m.user_id)
    try {
      await removeMember(org.id, m.user_id)
      setConfirm(null)
      if (m.user_id === myId) {
        toast.success(t('teams.membersPanel.youLeftTheOrganization'), org.name)
        onLeft()
        return
      }
      toast.success(t('teams.membersPanel.memberRemoved'), m.email ?? undefined)
      await load()
      onChanged()
    } catch (e) {
      toast.error(t('common.couldNotRemove'), errorMessage(e))
    } finally {
      setBusy(null)
    }
  }

  if (error && !data) return <ErrorNote message={error} onRetry={() => void load()} />
  if (!data) {
    return (
      <div className="space-y-3" aria-busy="true">
        <Skeleton className="h-20 rounded-2xl" />
        <Skeleton className="h-64 rounded-2xl" />
      </div>
    )
  }

  const { seats } = data
  const full = seats.used >= seats.total

  return (
    <div className="space-y-5">
      <Card padding="md">
        <div className="flex flex-wrap items-center justify-between gap-4">
          <div className="flex items-center gap-3">
            <span className="grid size-10 place-items-center rounded-xl bg-surface-2 text-muted ring-1 ring-inset ring-border">
              <Armchair size={18} aria-hidden="true" />
            </span>
            <div>
              <div className="text-sm font-medium text-fg">
                {t('teams.membersPanel.seats')} <span className="tabular">{seats.used}</span> {t('teams.membersPanel.usedOf')} <span className="tabular">{seats.total}</span>
              </div>
              <p className="text-xs text-muted">
                {t('teams.membersPanel.membersWithASeatUse')}
              </p>
            </div>
          </div>
          <div className="flex min-w-48 flex-1 items-center gap-3 sm:max-w-xs">
            <ProgressBar value={seats.total ? seats.used / seats.total : 0} size="sm" label={t('teams.membersPanel.seatsUsed')} barClassName={full ? 'bg-amber-500' : undefined} />
            {full && (
              <Link to="/pricing" className="whitespace-nowrap text-xs font-medium text-brand-700 hover:underline dark:text-brand-300">
                {t('teams.membersPanel.getMore')}
              </Link>
            )}
          </div>
        </div>
      </Card>

      <Card padding="none">
        <div className="flex flex-wrap items-center justify-between gap-3 border-b border-border p-4">
          <h2 className="text-base font-semibold text-fg">
            {t('teams.membersPanel.members')} <span className="text-muted tabular">({data.members.length})</span>
          </h2>
          <label className="relative w-full sm:w-64">
            <span className="sr-only">{t('teams.membersPanel.searchMembers')}</span>
            <Search size={16} className="pointer-events-none absolute top-1/2 left-3 -translate-y-1/2 text-muted" aria-hidden="true" />
            <input className="field h-9 pl-9" type="search" placeholder={t('teams.membersPanel.searchByNameOrEmail')} value={query} onChange={(e) => setQuery(e.target.value)} />
          </label>
        </div>
        {members.length === 0 ? (
          <EmptyState compact icon={<Users />} title={t('teams.membersPanel.noMembersMatch')} description={t('teams.membersPanel.tryAnotherNameOrEmail')} />
        ) : (
          <div className="overflow-x-auto">
            <table className="w-full min-w-[640px] text-sm">
              <thead>
                <tr className="border-b border-border text-left text-xs tracking-wide text-muted uppercase">
                  <th scope="col" className="px-4 py-2.5 font-medium">
                    {t('common.person')}
                  </th>
                  <th scope="col" className="px-4 py-2.5 font-medium">
                    {t('common.role')}
                  </th>
                  <th scope="col" className="px-4 py-2.5 font-medium">
                    {t('teams.membersPanel.seat')}
                  </th>
                  <th scope="col" className="px-4 py-2.5 font-medium">
                    {t('teams.membersPanel.joined')}
                  </th>
                  <th scope="col" className="px-4 py-2.5 text-right font-medium">
                    <span className="sr-only">{t('common.actions')}</span>
                  </th>
                </tr>
              </thead>
              <tbody>
                {members.map((m) => {
                  const self = m.user_id === myId
                  const roleLocked = !admin || (m.role === 'owner' && myRole !== 'owner') || (m.role === 'owner' && ownerCount <= 1)
                  const canRemove = self ? !(m.role === 'owner' && ownerCount <= 1) : admin && (myRole === 'owner' || (m.role !== 'owner' && m.role !== 'admin'))
                  return (
                    <tr key={m.user_id} className={clsx('border-b border-border last:border-0', busy === m.user_id && 'opacity-60')}>
                      <td className="px-4 py-3">
                        <div className="flex items-center gap-2 font-medium text-fg">
                          {m.name || m.email || t('teams.membersPanel.deletedUser')}
                          {self && <Badge size="sm">{t('teams.membersPanel.you')}</Badge>}
                          {m.user_id === data.owner_user_id && (
                            <span title={t('teams.membersPanel.billingOwnerTheirPlanSets')} className="text-amber-600 dark:text-amber-400">
                              <Crown size={14} aria-label={t('teams.membersPanel.billingOwner')} />
                            </span>
                          )}
                        </div>
                        {m.name && m.email && <div className="text-xs text-muted">{m.email}</div>}
                      </td>
                      <td className="px-4 py-3">
                        {roleLocked ? (
                          <Badge tone={m.role === 'owner' ? 'brand' : 'neutral'} title={ROLE_HELP[m.role]}>
                            {ROLE_LABELS[m.role]}
                          </Badge>
                        ) : (
                          <select
                            className="field h-8 w-auto py-0 text-sm"
                            value={m.role}
                            disabled={busy === m.user_id}
                            aria-label={t('teams.membersPanel.roleForEmail', { email: m.email ?? m.user_id })}
                            onChange={(e) => void changeRole(m, e.target.value as Role)}
                          >
                            {ROLES.filter((r) => r !== 'owner' || myRole === 'owner').map((r) => (
                              <option key={r} value={r} title={ROLE_HELP[r]}>
                                {ROLE_LABELS[r]}
                              </option>
                            ))}
                          </select>
                        )}
                      </td>
                      <td className="px-4 py-3">
                        <Switch
                          size="sm"
                          checked={m.seat_assigned}
                          disabled={!seatsEditable || busy === m.user_id || (!m.seat_assigned && full) || (m.user_id === data.owner_user_id && m.seat_assigned)}
                          onChange={(v) => void toggleSeat(m, v)}
                          label={<span className="sr-only">{t('teams.membersPanel.seatForEmail', { email: m.email ?? m.user_id })}</span>}
                        />
                      </td>
                      <td className="px-4 py-3 whitespace-nowrap text-muted">{fmtDate(m.joined_at)}</td>
                      <td className="px-4 py-3 text-right">
                        {canRemove && (
                          <Button size="xs" variant="ghost" leftIcon={<UserMinus />} onClick={() => setConfirm(m)} aria-label={self ? t('teams.membersPanel.leaveOrganization') : t('teams.membersPanel.removeEmail', { email: m.email ?? 'member' })}>
                            {self ? t('common.leave') : t('common.remove')}
                          </Button>
                        )}
                      </td>
                    </tr>
                  )
                })}
              </tbody>
            </table>
          </div>
        )}
      </Card>

      <Dialog
        open={!!confirm}
        onClose={() => setConfirm(null)}
        title={confirm?.user_id === myId ? t('teams.membersPanel.leaveOrganization2') : t('teams.membersPanel.removeMember')}
        description={
          confirm?.user_id === myId
            ? t('teams.membersPanel.youllLoseAccessToName', { name: org.name })
            : t('teams.membersPanel.emailWillLoseAccessTo', { email: confirm?.email ?? t('teams.membersPanel.thisMember'), name: org.name, value: confirm?.seat_assigned ? t('teams.membersPanel.andTheirSeatWillBe') : '' })
        }
        size="sm"
      >
        <div className="flex justify-end gap-2">
          <Button variant="secondary" onClick={() => setConfirm(null)}>
            {t('common.cancel')}
          </Button>
          <Button variant="danger" loading={!!confirm && busy === confirm.user_id} onClick={() => confirm && void doRemove(confirm)}>
            {confirm?.user_id === myId ? t('common.leave') : t('common.remove')}
          </Button>
        </div>
      </Dialog>
    </div>
  )
}
