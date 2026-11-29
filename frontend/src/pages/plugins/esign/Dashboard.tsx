/** Agreements dashboard (Acrobat Sign "Manage"): tabs, search, status chips and quick actions. */
import { useCallback, useEffect, useState } from 'react'
import { Link, useNavigate } from 'react-router-dom'
import { Bell, Ban, Download, FileText, Inbox, LayoutTemplate, Pencil, Plus, Search, Send, Trash } from 'lucide-react'
import clsx from 'clsx'
import { Button, Card, Dialog, EmptyState, Skeleton, toast } from '../../../components/ui'
import {
  agreementDownloadPath,
  cancelAgreement,
  deleteAgreement,
  downloadFile,
  errorMessage,
  fmtDate,
  getConfig,
  getInbox,
  listAgreements,
  remindAgreement,
  type AgreementList,
  type AgreementSummary,
  type EsignConfig,
  type InboxItem,
} from './esignApi'
import { ErrorNote, PageHeader, StatusChip, SubNav, textareaCls } from './ui'
import { translate, useT } from '../../../lib/i18n'

type Tab = 'inbox' | 'out_for_signature' | 'completed' | 'draft' | 'ended'

const TABS: { id: Tab; label: string }[] = [
  { id: 'inbox', get label() { return translate('esign.dashboard.waitingForYou') } },
  { id: 'out_for_signature', get label() { return translate('esign.dashboard.waitingForOthers') } },
  { id: 'completed', get label() { return translate('common.completed') } },
  { id: 'draft', get label() { return translate('esign.dashboard.drafts') } },
  { id: 'ended', get label() { return translate('esign.dashboard.expiredCancelled') } },
]

export default function Dashboard() {
  const tr = useT()
  const [tab, setTab] = useState<Tab>('out_for_signature')
  const [q, setQ] = useState('')
  const [query, setQuery] = useState('')
  const [page, setPage] = useState(1)
  const [data, setData] = useState<AgreementList | null>(null)
  const [inbox, setInbox] = useState<InboxItem[] | null>(null)
  const [config, setConfig] = useState<EsignConfig | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [cancelling, setCancelling] = useState<AgreementSummary | null>(null)

  useEffect(() => {
    const t = window.setTimeout(() => {
      setQuery(q.trim())
      setPage(1)
    }, 250)
    return () => window.clearTimeout(t)
  }, [q])

  const reload = useCallback(() => {
    setError(null)
    if (tab === 'inbox') {
      setInbox(null)
      getInbox().then((r) => setInbox(r.items), (e: unknown) => setError(errorMessage(e)))
      return
    }
    setData(null)
    listAgreements({ status: tab, q: query, page }).then(setData, (e: unknown) => setError(errorMessage(e)))
  }, [tab, query, page])

  useEffect(() => {
    reload()
  }, [reload])

  useEffect(() => {
    getConfig().then(setConfig, () => undefined)
  }, [])

  const counts = data?.counts ?? {}
  const countFor = (t: Tab) =>
    t === 'ended' ? (counts.cancelled ?? 0) + (counts.expired ?? 0) + (counts.declined ?? 0) : t === 'inbox' ? inbox?.length : counts[t]

  const usage = config?.usage
  return (
    <div className="mx-auto max-w-7xl px-4 py-8 sm:py-10">
      <PageHeader
        eyebrow={tr('common.eSignatures')}
        title={tr('common.signRequests')}
        description={tr('esign.dashboard.sendDocumentsToOthersTo')}
        actions={
          <>
            <Link to="/esign/templates">
              <Button variant="secondary" leftIcon={<LayoutTemplate />}>
                {tr('esign.dashboard.useATemplate')}
              </Button>
            </Link>
            <Link to="/esign/new">
              <Button leftIcon={<Plus />}>{tr('esign.dashboard.requestSignatures')}</Button>
            </Link>
          </>
        }
      />
      <SubNav />
      {usage && usage.monthly_limit !== null && (
        <p className="mb-4 rounded-lg border border-border bg-surface-2 px-3 py-2 text-sm text-muted">
          {tr('esign.dashboard.sentThisMonthOfMonthly', { sent_this_month: usage.sent_this_month, monthly_limit: usage.monthly_limit })}
          <Link to="/pricing" className="font-medium text-brand-600 hover:underline dark:text-brand-300">
            {tr('esign.dashboard.upgradeForUnlimited')}
          </Link>
        </p>
      )}

      <div className="mb-4 flex flex-wrap items-center justify-between gap-3">
        <div role="tablist" aria-label={tr('esign.dashboard.agreementStatus')} className="flex flex-wrap gap-1">
          {TABS.map((t) => (
            <button
              key={t.id}
              role="tab"
              type="button"
              aria-selected={tab === t.id}
              onClick={() => {
                setTab(t.id)
                setPage(1)
              }}
              className={clsx(
                'rounded-lg px-3 py-1.5 text-sm font-medium transition focus-visible:outline-2 focus-visible:outline-brand-500',
                tab === t.id ? 'bg-brand-600 text-white' : 'text-muted hover:bg-surface-2 hover:text-fg',
              )}
            >
              {t.label}
              {countFor(t.id) ? <span className="ml-1.5 tabular opacity-80">{countFor(t.id)}</span> : null}
            </button>
          ))}
        </div>
        {tab !== 'inbox' && (
          <label className="relative w-full sm:w-72">
            <span className="sr-only">{tr('esign.dashboard.searchAgreements')}</span>
            <Search size={15} className="pointer-events-none absolute top-1/2 left-3 -translate-y-1/2 text-muted" aria-hidden="true" />
            <input
              value={q}
              onChange={(e) => setQ(e.target.value)}
              placeholder={tr('esign.dashboard.searchByNameOrRecipient')}
              className="h-9 w-full rounded-lg border border-border-strong bg-surface pr-3 pl-9 text-sm focus-visible:outline-2 focus-visible:outline-brand-500"
            />
          </label>
        )}
      </div>

      {error && <ErrorNote className="mb-4">{error}</ErrorNote>}

      {tab === 'inbox' ? (
        <InboxList items={inbox} />
      ) : (
        <AgreementRows
          data={data}
          onChanged={reload}
          onCancel={setCancelling}
          emptyTab={tab}
          page={page}
          setPage={setPage}
        />
      )}

      <CancelDialog
        agreement={cancelling}
        onClose={() => setCancelling(null)}
        onDone={() => {
          setCancelling(null)
          reload()
        }}
      />
    </div>
  )
}

function InboxList({ items }: { items: InboxItem[] | null }) {
  const tr = useT()
  if (!items) return <RowsSkeleton />
  if (!items.length)
    return (
      <Card padding="md">
        <EmptyState icon={<Inbox />} title={tr('esign.dashboard.nothingWaitingForYou')} description={tr('esign.dashboard.documentsOtherPeopleSendTo')} />
      </Card>
    )
  return (
    <ul className="divide-y divide-border overflow-hidden rounded-xl border border-border bg-surface">
      {items.map((i) => (
        <li key={i.agreement_id} className="flex flex-wrap items-center gap-3 px-4 py-3">
          <FileText size={18} className="text-muted" aria-hidden="true" />
          <div className="min-w-0 flex-1">
            <div className="truncate font-medium">{i.name}</div>
            <div className="text-xs text-muted">
              {tr('esign.dashboard.fromSenderNameSentDate', { sender_name: i.sender_name || i.sender_email, date: fmtDate(i.sent_at) })}
              {i.expires_at ? tr('esign.dashboard.dueDate', { date: fmtDate(i.expires_at, false) }) : ''}
            </div>
          </div>
          <a href={i.sign_path}>
            <Button size="sm" leftIcon={<Send />}>
              {tr('esign.dashboard.openTo')} {i.role === 'approver' ? 'approve' : 'sign'}
            </Button>
          </a>
        </li>
      ))}
    </ul>
  )
}

function RowsSkeleton() {
  return (
    <div className="space-y-2" aria-busy="true">
      {[0, 1, 2, 3].map((i) => (
        <Skeleton key={i} className="h-16 w-full rounded-xl" />
      ))}
    </div>
  )
}

function AgreementRows({
  data,
  onChanged,
  onCancel,
  emptyTab,
  page,
  setPage,
}: {
  data: AgreementList | null
  onChanged: () => void
  onCancel: (a: AgreementSummary) => void
  emptyTab: Tab
  page: number
  setPage: (n: number) => void
}) {
  const tr = useT()
  const navigate = useNavigate()
  const [busy, setBusy] = useState<string | null>(null)
  if (!data) return <RowsSkeleton />
  if (!data.items.length)
    return (
      <Card padding="md">
        <EmptyState
          icon={<Send />}
          title={emptyTab === 'draft' ? tr('esign.dashboard.noDrafts') : emptyTab === 'completed' ? tr('esign.dashboard.nothingCompletedYet') : tr('esign.dashboard.noAgreementsHere')}
          description={tr('esign.dashboard.sendAPdfForSignature')}
          action={
            <Link to="/esign/new">
              <Button leftIcon={<Plus />}>{tr('esign.dashboard.requestSignatures')}</Button>
            </Link>
          }
        />
      </Card>
    )
  const act = async (id: string, fn: () => Promise<unknown>, ok?: string) => {
    setBusy(id)
    try {
      await fn()
      if (ok) toast.success(ok)
      onChanged()
    } catch (e) {
      toast.error(tr('common.somethingWentWrong'), errorMessage(e))
    } finally {
      setBusy(null)
    }
  }
  const pages = Math.max(1, Math.ceil(data.total / data.page_size))
  return (
    <>
      <ul className="divide-y divide-border overflow-hidden rounded-xl border border-border bg-surface">
        {data.items.map((a) => (
          <li key={a.id} className="flex flex-wrap items-center gap-3 px-4 py-3 hover:bg-surface-2/60">
            <button
              type="button"
              onClick={() => navigate(a.status === 'draft' ? `/esign/${a.id}/edit` : `/esign/${a.id}`)}
              className="min-w-0 flex-1 text-left focus-visible:outline-2 focus-visible:outline-brand-500"
            >
              <div className="flex flex-wrap items-center gap-2">
                <span className="truncate font-medium">{a.name}</span>
                <StatusChip status={a.status} />
              </div>
              <div className="mt-0.5 truncate text-xs text-muted">
                {a.participants
                  .filter((p) => p.role !== 'cc' && p.status !== 'delegated')
                  .map((p) => p.name || p.email)
                  .join(', ') || tr('esign.dashboard.noParticipantsYet')}
                {a.status === 'out_for_signature' && a.waiting_on.length > 0 && tr('esign.dashboard.waitingOnWaitingOn', { waiting_on: a.waiting_on.join(', ') })}
                {' · '}
                {a.status === 'draft' ? tr('esign.dashboard.editedDate', { date: fmtDate(a.updated) }) : a.completed_at ? tr('esign.dashboard.completedDate', { date: fmtDate(a.completed_at) }) : tr('esign.dashboard.sentDate', { date: fmtDate(a.sent_at) })}
              </div>
            </button>
            {a.status === 'out_for_signature' && (
              <span className="tabular text-xs text-muted" aria-label={tr('esign.dashboard.doneOfTotalDone', { done: a.progress.done, total: a.progress.total })}>
                {a.progress.done}/{a.progress.total}
              </span>
            )}
            <div className="flex items-center gap-1">
              {a.status === 'out_for_signature' && (
                <>
                  <Button size="xs" variant="ghost" leftIcon={<Bell />} loading={busy === a.id} onClick={() => act(a.id, () => remindAgreement(a.id), 'Reminder sent')}>
                    {tr('esign.dashboard.remind')}
                  </Button>
                  <Button size="xs" variant="ghost" leftIcon={<Ban />} onClick={() => onCancel(a)}>
                    {tr('common.cancel')}
                  </Button>
                </>
              )}
              {a.status === 'completed' && (
                <Button
                  size="xs"
                  variant="ghost"
                  leftIcon={<Download />}
                  onClick={() => downloadFile(agreementDownloadPath(a.id, 'combined'), `${a.name}.pdf`).catch((e: unknown) => toast.error(tr('common.downloadFailed'), errorMessage(e)))}
                >
                  {tr('common.download')}
                </Button>
              )}
              {a.status === 'draft' && (
                <>
                  <Button size="xs" variant="ghost" leftIcon={<Pencil />} onClick={() => navigate(`/esign/${a.id}/edit`)}>
                    {tr('common.edit')}
                  </Button>
                  <Button
                    size="xs"
                    variant="ghost"
                    aria-label={tr('esign.dashboard.deleteName', { name: a.name })}
                    loading={busy === a.id}
                    onClick={() => {
                      if (window.confirm(tr('esign.dashboard.deleteTheDraftName', { name: a.name }))) void act(a.id, () => deleteAgreement(a.id), 'Draft deleted')
                    }}
                  >
                    <Trash size={14} aria-hidden="true" />
                  </Button>
                </>
              )}
            </div>
          </li>
        ))}
      </ul>
      {pages > 1 && (
        <div className="mt-4 flex items-center justify-center gap-2 text-sm">
          <Button size="sm" variant="secondary" disabled={page <= 1} onClick={() => setPage(page - 1)}>
            {tr('common.previous')}
          </Button>
          <span className="tabular text-muted">
            {tr('esign.dashboard.pagePageOfPages', { page, pages })}
          </span>
          <Button size="sm" variant="secondary" disabled={page >= pages} onClick={() => setPage(page + 1)}>
            {tr('common.next')}
          </Button>
        </div>
      )}
    </>
  )
}

export function CancelDialog({ agreement, onClose, onDone }: { agreement: AgreementSummary | null; onClose: () => void; onDone: () => void }) {
  const tr = useT()
  const [reason, setReason] = useState('')
  const [busy, setBusy] = useState(false)
  return (
    <Dialog open={!!agreement} onClose={onClose} title={tr('esign.dashboard.cancelThisAgreement')} description={tr('esign.dashboard.everyoneWhoWasNotifiedGets')}>
      <div className="space-y-3 p-5">
        <label htmlFor="esign-cancel-reason" className="text-sm font-medium">
          {tr('esign.dashboard.reasonOptionalSharedWithParticipants')}
        </label>
        <textarea id="esign-cancel-reason" rows={3} className={textareaCls} value={reason} onChange={(e) => setReason(e.target.value)} maxLength={2000} />
        <div className="flex justify-end gap-2">
          <Button variant="secondary" onClick={onClose}>
            {tr('esign.dashboard.keepIt')}
          </Button>
          <Button
            variant="danger"
            loading={busy}
            onClick={async () => {
              if (!agreement) return
              setBusy(true)
              try {
                await cancelAgreement(agreement.id, reason)
                toast.success(tr('esign.dashboard.agreementCancelled'))
                setReason('')
                onDone()
              } catch (e) {
                toast.error(tr('esign.dashboard.couldNotCancel'), errorMessage(e))
              } finally {
                setBusy(false)
              }
            }}
          >
            {tr('esign.dashboard.cancelAgreement')}
          </Button>
        </div>
      </div>
    </Dialog>
  )
}
