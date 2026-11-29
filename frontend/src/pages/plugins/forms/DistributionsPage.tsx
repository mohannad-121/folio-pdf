/**
 * Distributed forms (Acrobat "Tracker"): every form you sent, who has responded and who has not,
 * reminders, more recipients, closing the form, and exporting all responses to CSV or Excel.
 * `?d=<id>` opens one distribution (notification links use it); `?file=<id>` opens the
 * "Distribute a form" dialog for that file.
 */
import clsx from 'clsx'
import { BellRing, Copy, Download, FileSpreadsheet, Inbox, Lock, Plus, RefreshCw, Send, Trash, Users } from 'lucide-react'
import { useCallback, useEffect, useMemo, useState } from 'react'
import { useSearchParams } from 'react-router-dom'
import { Badge, Button, Card, EmptyState, Skeleton, toast } from '../../../components/ui'
import DistributeDialog from './DistributeDialog'
import { addRecipients, closeDistribution, deleteDistribution, downloadAuthed, errorMessage, exportPath, getTracker, listDistributions, parseRecipients, remind, responseFilePath, type Distribution, type Recipient, type Tracker } from './formsClient'
import { translate, useT } from '../../../lib/i18n'

function when(iso: string | null): string {
  if (!iso) return ''
  const d = new Date(iso)
  return Number.isNaN(d.getTime()) ? '' : d.toLocaleString(undefined, { dateStyle: 'medium', timeStyle: 'short' })
}

const STATUS: Record<Recipient['status'], { label: string; tone: 'success' | 'info' | 'neutral' }> = {
  responded: { get label() { return translate('forms.distributionsPage.responded') }, tone: 'success' },
  opened: { get label() { return translate('common.opened') }, tone: 'info' },
  pending: { get label() { return translate('forms.distributionsPage.notOpened') }, tone: 'neutral' },
}

export default function DistributionsPage() {
  const tr = useT()
  const [params, setParams] = useSearchParams()
  const [items, setItems] = useState<Distribution[] | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [creating, setCreating] = useState(() => !!params.get('file'))
  const selectedId = params.get('d')

  const reload = useCallback(
    () =>
      listDistributions().then(
        (l) => {
          setItems(l)
          setError(null)
        },
        (e: unknown) => {
          setError(errorMessage(e))
          setItems([])
        },
      ),
    [],
  )

  useEffect(() => {
    void reload()
  }, [reload])

  const select = (id: string | null) => {
    const next = new URLSearchParams(params)
    if (id) next.set('d', id)
    else next.delete('d')
    next.delete('file')
    setParams(next, { replace: true })
  }

  return (
    <div className="mx-auto max-w-7xl px-4 py-8 sm:py-10">
      <header className="mb-6 flex flex-wrap items-end justify-between gap-4">
        <div className="min-w-0">
          <div className="text-eyebrow mb-1 text-brand-600 dark:text-brand-300">{tr('common.forms')}</div>
          <h1 className="text-title text-2xl sm:text-3xl">{tr('forms.distributionsPage.distributedForms')}</h1>
          <p className="mt-1 max-w-2xl text-sm text-muted">{tr('forms.distributionsPage.sendAFillablePdfTo')}</p>
        </div>
        <Button leftIcon={<Send />} onClick={() => setCreating(true)}>
          {tr('forms.distributionsPage.distributeAForm')}
        </Button>
      </header>
      <div className="grid gap-6 lg:grid-cols-[20rem_minmax(0,1fr)]">
        <aside aria-label={tr('forms.distributionsPage.yourDistributedForms')} className="space-y-2">
          {items === null ? (
            <>
              <Skeleton className="h-20 rounded-2xl" />
              <Skeleton className="h-20 rounded-2xl" />
            </>
          ) : items.length === 0 ? (
            <Card padding="sm">
              <EmptyState compact icon={<Inbox />} title={error ? tr('forms.distributionsPage.couldNotLoadYourForms') : tr('forms.distributionsPage.noFormsSentYet')} description={error ?? tr('forms.distributionsPage.distributeAFormToStart')} action={<Button size="sm" leftIcon={<Plus />} onClick={() => setCreating(true)}>{tr('forms.distributionsPage.distributeAForm')}</Button>} />
            </Card>
          ) : (
            <ul className="space-y-2">
              {items.map((d) => {
                const pct = d.counts.total ? Math.round((d.counts.responded / d.counts.total) * 100) : 0
                return (
                  <li key={d.id}>
                    <button type="button" onClick={() => select(d.id)} aria-current={d.id === selectedId ? 'true' : undefined} className={clsx('w-full rounded-2xl border bg-surface p-3 text-left transition-colors focus-visible:outline-2 focus-visible:outline-brand-500', d.id === selectedId ? 'border-brand-500 ring-1 ring-brand-500/40' : 'border-border hover:border-border-strong')}>
                      <div className="flex items-start gap-2">
                        <span className="min-w-0 flex-1 truncate text-sm font-medium text-fg">{d.title || d.file_name}</span>
                        {d.closed && <Badge tone="neutral">{tr('forms.distributionsPage.closed')}</Badge>}
                      </div>
                      <p className="mt-0.5 text-xs text-muted">
                        {tr('forms.distributionsPage.respondedOfTotalResponded', { responded: d.counts.responded, total: d.counts.total })}{d.deadline ? tr('forms.distributionsPage.dueWhen', { when: when(d.deadline) }) : ''}
                      </p>
                      <div className="mt-2 h-1.5 overflow-hidden rounded-full bg-surface-3" role="progressbar" aria-valuemin={0} aria-valuemax={100} aria-valuenow={pct} aria-label={tr('forms.distributionsPage.responses')}>
                        <div className="h-full rounded-full bg-emerald-500" style={{ width: `${pct}%` }} />
                      </div>
                    </button>
                  </li>
                )
              })}
            </ul>
          )}
        </aside>
        <section aria-label={tr('forms.distributionsPage.tracker')} className="min-w-0">
          {selectedId ? (
            <TrackerView key={selectedId} id={selectedId} onChanged={() => void reload()} onDeleted={() => (select(null), void reload())} />
          ) : (
            <Card padding="lg">
              <EmptyState icon={<Users />} title={tr('forms.distributionsPage.pickAForm')} description={tr('forms.distributionsPage.chooseADistributedFormTo')} />
            </Card>
          )}
        </section>
      </div>
      {creating && (
        <DistributeDialog
          open
          initialFileId={params.get('file')}
          onClose={() => {
            setCreating(false)
            if (params.get('file')) {
              const next = new URLSearchParams(params)
              next.delete('file')
              setParams(next, { replace: true })
            }
          }}
          onCreated={(t) => {
            void reload()
            const next = new URLSearchParams(params)
            next.set('d', t.id)
            next.delete('file')
            setParams(next, { replace: true })
          }}
        />
      )}
    </div>
  )
}

function TrackerView({ id, onChanged, onDeleted }: { id: string; onChanged: () => void; onDeleted: () => void }) {
  const tr = useT()
  const [t, setT] = useState<Tracker | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState<string | null>(null)
  const [adding, setAdding] = useState('')
  const [tab, setTab] = useState<'people' | 'responses'>('people')

  const load = useCallback(
    () =>
      getTracker(id).then(
        (x) => {
          setT(x)
          setError(null)
        },
        (e: unknown) => setError(errorMessage(e)),
      ),
    [id],
  )
  useEffect(() => {
    void load()
  }, [load])

  const run = async (label: string, fn: () => Promise<void>) => {
    setBusy(label)
    try {
      await fn()
    } catch (e) {
      toast.error(tr('forms.distributionsPage.couldNotLabel', { label }), errorMessage(e))
    } finally {
      setBusy(null)
    }
  }

  const columns = useMemo(() => {
    if (!t) return []
    const cols = t.fields.slice()
    for (const r of t.responses) for (const k of Object.keys(r.values)) if (!cols.includes(k)) cols.push(k)
    return cols
  }, [t])

  if (error) return <Card padding="lg"><EmptyState icon={<Inbox />} title={tr('forms.distributionsPage.couldNotLoadThisForm')} description={error} action={<Button onClick={() => void load()}>{tr('common.tryAgain')}</Button>} /></Card>
  if (!t) return <Skeleton className="h-96 rounded-2xl" />
  const pending = t.recipients.filter((r) => r.status !== 'responded').length
  const parsed = parseRecipients(adding)

  return (
    <Card padding="none" className="overflow-hidden">
      <div className="flex flex-wrap items-start gap-3 border-b border-border p-4">
        <div className="min-w-0 flex-1">
          <h2 className="truncate text-lg font-semibold text-fg">{t.title || t.file_name}</h2>
          <p className="text-xs text-muted">
            {tr('forms.distributionsPage.sentWhenLengthFields', { when: when(t.created_at), length: t.fields.length })}
            {t.deadline ? tr('forms.distributionsPage.dueWhen', { when: when(t.deadline) }) : ''}
            {t.closed ? tr('forms.distributionsPage.closed2') : ''}
          </p>
        </div>
        <div className="flex flex-wrap gap-2">
          <Button size="sm" variant="secondary" leftIcon={<RefreshCw />} onClick={() => void load()} aria-label={tr('common.refresh')}>
            {tr('common.refresh')}
          </Button>
          <Button size="sm" variant="secondary" leftIcon={<BellRing />} disabled={t.closed || pending === 0} loading={busy === 'remind'} onClick={() => void run('remind', async () => {
            const r = await remind(t.id)
            toast.success(r.reminded.length ? tr('forms.distributionsPage.remindedLengthRecipientValue', { length: r.reminded.length, value: r.reminded.length === 1 ? '' : 's' }) : tr('forms.distributionsPage.nobodyToRemindRightNow'), r.skipped.length ? tr('forms.distributionsPage.lengthWereRemindedAFew', { length: r.skipped.length }) : undefined)
            await load()
          })}>
            {tr('forms.distributionsPage.remindValue', { value: pending > 0 ? `(${pending})` : '' })}
          </Button>
          <Button size="sm" variant="secondary" leftIcon={<FileSpreadsheet />} disabled={!t.responses.length} loading={busy === 'export'} onClick={() => void run('export', () => downloadAuthed(exportPath(t.id, 'xlsx'), 'responses.xlsx'))}>
            Excel
          </Button>
          <Button size="sm" variant="secondary" leftIcon={<Download />} disabled={!t.responses.length} loading={busy === 'csv'} onClick={() => void run('csv', () => downloadAuthed(exportPath(t.id, 'csv'), 'responses.csv'))}>
            CSV
          </Button>
          {!t.closed && (
            <Button size="sm" variant="secondary" leftIcon={<Lock />} loading={busy === 'close'} onClick={() => window.confirm(tr('forms.distributionsPage.stopAcceptingResponsesToThis')) && void run('close', async () => {
              await closeDistribution(t.id)
              await load()
              onChanged()
            })}>
              {tr('common.close')}
            </Button>
          )}
          <Button size="sm" variant="danger" leftIcon={<Trash />} loading={busy === 'delete'} onClick={() => window.confirm(tr('forms.distributionsPage.deleteThisFormAndAll')) && void run('delete', async () => {
            await deleteDistribution(t.id)
            toast.success(tr('forms.distributionsPage.formDeleted'))
            onDeleted()
          })}>
            {tr('common.delete')}
          </Button>
        </div>
      </div>
      <div className="grid grid-cols-3 divide-x divide-border border-b border-border text-center">
        {[
          ['Responded', t.counts.responded, 'text-emerald-600 dark:text-emerald-400'],
          ['Opened', t.counts.opened, 'text-sky-600 dark:text-sky-400'],
          ['Not opened', t.counts.total - t.counts.responded - t.counts.opened, 'text-muted'],
        ].map(([k, v, cls]) => (
          <div key={k as string} className="p-3">
            <div className={clsx('text-2xl font-semibold tabular-nums', cls as string)}>{v}</div>
            <div className="text-xs text-muted">{k}</div>
          </div>
        ))}
      </div>
      <div role="tablist" aria-label={tr('forms.distributionsPage.tracker')} className="flex gap-1 border-b border-border px-4 pt-2">
        {(['people', 'responses'] as const).map((k) => (
          <button key={k} type="button" role="tab" aria-selected={tab === k} onClick={() => setTab(k)} className={clsx('-mb-px border-b-2 px-3 py-2 text-sm font-medium', tab === k ? 'border-brand-500 text-fg' : 'border-transparent text-muted hover:text-fg')}>
            {k === 'people' ? tr('forms.distributionsPage.recipientsLength', { length: t.recipients.length }) : tr('forms.distributionsPage.responsesLength', { length: t.responses.length })}
          </button>
        ))}
      </div>
      {tab === 'people' ? (
        <div className="p-4">
          <div className="overflow-x-auto">
            <table className="w-full min-w-[560px] text-sm">
              <thead>
                <tr className="border-b border-border text-left text-xs text-muted">
                  <th className="py-2 pr-3 font-medium">{tr('forms.distributionsPage.recipient')}</th>
                  <th className="py-2 pr-3 font-medium">{tr('common.status')}</th>
                  <th className="py-2 pr-3 font-medium">{tr('forms.distributionsPage.lastActivity')}</th>
                  <th className="py-2 font-medium">
                    <span className="sr-only">{tr('common.link')}</span>
                  </th>
                </tr>
              </thead>
              <tbody>
                {t.recipients.map((r) => (
                  <tr key={r.id} className="border-b border-border last:border-b-0">
                    <td className="py-2 pr-3">
                      <div className="font-medium text-fg">{r.name || r.email}</div>
                      {r.name && <div className="text-xs text-muted">{r.email}</div>}
                    </td>
                    <td className="py-2 pr-3">
                      <Badge tone={STATUS[r.status].tone}>{STATUS[r.status].label}</Badge>
                      {!r.email_delivered && r.status === 'pending' && <span className="ml-2 text-xs text-muted">{tr('forms.distributionsPage.notEmailed')}</span>}
                    </td>
                    <td className="py-2 pr-3 text-xs text-muted">{when(r.responded_at ?? r.opened_at ?? r.reminded_at ?? r.invited_at)}{r.reminders ? tr('forms.distributionsPage.remindersReminderValue', { reminders: r.reminders, value: r.reminders === 1 ? '' : 's' }) : ''}</td>
                    <td className="py-2 text-right">
                      <Button size="xs" variant="ghost" leftIcon={<Copy />} onClick={() => void navigator.clipboard?.writeText(r.link).then(() => toast.success(tr('common.linkCopied')), () => toast.error(tr('common.couldNotCopy'), r.link))} aria-label={tr('forms.distributionsPage.copyTheLinkForEmail', { email: r.email })}>
                        {tr('common.link')}
                      </Button>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          {!t.closed && (
            <form
              className="mt-4 flex flex-wrap items-start gap-2"
              onSubmit={(e) => {
                e.preventDefault()
                if (!parsed.ok.length || parsed.bad.length) return toast.error(tr('forms.distributionsPage.checkTheEmailAddresses'), parsed.bad.join(', '))
                void run('add recipients', async () => {
                  const r = await addRecipients(t.id, parsed.ok)
                  setAdding('')
                  const undelivered = r.deliveries.filter((d) => !d.delivered).length
                  toast.success(tr('forms.distributionsPage.addedLengthRecipientValue', { length: r.recipients.length, value: r.recipients.length === 1 ? '' : 's' }), undelivered ? tr('forms.distributionsPage.emailIsNotSetUp') : undefined)
                  await load()
                  onChanged()
                })
              }}
            >
              <label className="sr-only" htmlFor="add-recipients">
                {tr('forms.distributionsPage.addRecipients')}
              </label>
              <input id="add-recipients" className="h-9 min-w-0 flex-1 rounded-lg border border-border bg-surface px-3 text-sm text-fg outline-none focus:border-brand-500" placeholder={tr('forms.distributionsPage.addPeopleAnnExampleCom')} value={adding} onChange={(e) => setAdding(e.target.value)} />
              <Button type="submit" size="sm" leftIcon={<Plus />} disabled={!parsed.ok.length} loading={busy === 'add recipients'}>
                {tr('forms.distributionsPage.addAndEmail')}
              </Button>
            </form>
          )}
        </div>
      ) : t.responses.length === 0 ? (
        <div className="p-6">
          <EmptyState compact icon={<Inbox />} title={tr('forms.distributionsPage.noResponsesYet')} description={tr('forms.distributionsPage.responsesAppearHereAsSoon')} />
        </div>
      ) : (
        <div className="overflow-x-auto p-4">
          <table className="w-full text-sm">
            <thead>
              <tr className="border-b border-border text-left text-xs whitespace-nowrap text-muted">
                <th className="py-2 pr-3 font-medium">{tr('forms.distributionsPage.from')}</th>
                <th className="py-2 pr-3 font-medium">{tr('forms.distributionsPage.submitted')}</th>
                {columns.map((c) => (
                  <th key={c} className="py-2 pr-3 font-mono font-medium">
                    {c}
                  </th>
                ))}
                <th className="py-2 font-medium">
                  <span className="sr-only">PDF</span>
                </th>
              </tr>
            </thead>
            <tbody>
              {t.responses.map((r) => (
                <tr key={r.id} className="border-b border-border align-top last:border-b-0">
                  <td className="py-2 pr-3 whitespace-nowrap text-fg">{r.name || r.email}</td>
                  <td className="py-2 pr-3 text-xs whitespace-nowrap text-muted">
                    {when(r.submitted_at)}
                    {r.submissions > 1 ? tr('forms.distributionsPage.updatedCountX', { count: r.submissions - 1 }) : ''}
                  </td>
                  {columns.map((c) => {
                    const v = r.values[c]
                    return (
                      <td key={c} className="max-w-[16rem] truncate py-2 pr-3 text-fg" title={Array.isArray(v) ? v.join('; ') : String(v ?? '')}>
                        {v === true ? tr('common.yes') : v === false ? tr('common.no') : Array.isArray(v) ? v.join('; ') : (v ?? '')}
                      </td>
                    )
                  })}
                  <td className="py-2 text-right">
                    {r.has_file && (
                      <Button size="xs" variant="ghost" leftIcon={<Download />} onClick={() => void run('download', () => downloadAuthed(responseFilePath(t.id, r.id), 'response.pdf'))}>
                        PDF
                      </Button>
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </Card>
  )
}
