/** Bulk send: one template to many recipients from a CSV, with per-child status and data export. */
import { useCallback, useEffect, useRef, useState } from 'react'
import { Link } from 'react-router-dom'
import { Download, FileStack, Upload } from 'lucide-react'
import { Badge, Button, Card, EmptyState, Skeleton, toast } from '../../../components/ui'
import { uploadFiles } from '../../../lib/api'
import { downloadFile, errorMessage, fmtDate, getBulk, listBulk, listTemplates, P, startBulk, type BulkSend, type Template } from './esignApi'
import { ErrorNote, FormRow, inputCls, PageHeader, StatusChip, SubNav, textareaCls } from './ui'
import { useT } from '../../../lib/i18n'

export default function Bulk() {
  const tr = useT()
  const [templates, setTemplates] = useState<Template[] | null>(null)
  const [items, setItems] = useState<BulkSend[] | null>(null)
  const [templateId, setTemplateId] = useState('')
  const [name, setName] = useState('')
  const [message, setMessage] = useState('')
  const [file, setFile] = useState<File | null>(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [open, setOpen] = useState<BulkSend | null>(null)
  const input = useRef<HTMLInputElement>(null)

  const load = useCallback(() => {
    listBulk().then((r) => setItems(r.items), (e: unknown) => setError(errorMessage(e)))
    listTemplates().then(
      (r) => {
        setTemplates(r.items)
        setTemplateId((cur) => cur || r.items[0]?.id || '')
      },
      () => setTemplates([]),
    )
  }, [])
  useEffect(() => {
    load()
  }, [load])

  const tpl = templates?.find((t) => t.id === templateId)
  const sampleCsv = tpl ? ['email', 'name', ...tpl.fields.filter((f) => !['signature', 'initials', 'stamp', 'date_signed', 'attachment'].includes(f.type)).map((f) => f.name ?? f.type)].join(',') : 'email,name'

  const submit = async () => {
    if (!file || !templateId) return
    setBusy(true)
    setError(null)
    try {
      const [up] = await uploadFiles([file])
      const r = await startBulk({ template_id: templateId, file_id: up.file_id, name: name.trim() || undefined, message: message.trim() || null })
      toast.success(tr('esign.bulk.sentCreatedCountAgreementValue', { created_count: r.created_count, value: r.created_count === 1 ? '' : 's' }), r.failed_count ? tr('esign.bulk.failedCountRowSFailed', { failed_count: r.failed_count }) : undefined)
      setFile(null)
      load()
      setOpen(await getBulk(r.id))
    } catch (e) {
      setError(errorMessage(e))
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="mx-auto max-w-7xl px-4 py-8 sm:py-10">
      <PageHeader eyebrow={tr('common.eSignatures')} title={tr('esign.bulk.bulkSend')} description={tr('esign.bulk.sendATemplateToMany')} />
      <SubNav />
      <div className="grid gap-6 lg:grid-cols-[24rem_minmax(0,1fr)]">
        <Card padding="lg" className="space-y-4 self-start">
          <h2 className="font-semibold">{tr('esign.bulk.newBulkSend')}</h2>
          {error && <ErrorNote>{error}</ErrorNote>}
          {templates && templates.length === 0 ? (
            <p className="text-sm text-muted">
              {tr('esign.bulk.bulkSendUsesATemplate')}
              <Link to="/esign/templates/new" className="text-brand-600 hover:underline dark:text-brand-300">
                {tr('esign.bulk.createOneFirst')}
              </Link>
              .
            </p>
          ) : (
            <>
              <FormRow label={tr('common.template')} htmlFor="bulk-tpl">
                <select id="bulk-tpl" className={inputCls} value={templateId} onChange={(e) => setTemplateId(e.target.value)}>
                  {templates?.map((t) => (
                    <option key={t.id} value={t.id}>
                      {t.name}
                    </option>
                  ))}
                </select>
              </FormRow>
              <FormRow label={tr('common.name')} htmlFor="bulk-name">
                <input id="bulk-name" className={inputCls} value={name} placeholder={tpl?.name} onChange={(e) => setName(e.target.value)} />
              </FormRow>
              <FormRow label={tr('esign.bulk.messageOptional')} htmlFor="bulk-msg">
                <textarea id="bulk-msg" rows={2} className={textareaCls} value={message} onChange={(e) => setMessage(e.target.value)} />
              </FormRow>
              <div>
                <span className="mb-1 block text-xs font-medium text-muted">{tr('esign.bulk.recipientsCsv')}</span>
                <Button variant="secondary" leftIcon={<Upload />} onClick={() => input.current?.click()}>
                  {file ? file.name : tr('esign.bulk.chooseCsv')}
                </Button>
                <input ref={input} type="file" accept=".csv,text/csv" className="sr-only" tabIndex={-1} aria-hidden="true" onChange={(e) => setFile(e.target.files?.[0] ?? null)} />
                <p className="mt-2 text-xs text-muted">
                  {tr('esign.bulk.columns')} <code className="rounded bg-surface-2 px-1">{sampleCsv}</code>{tr('esign.bulk.optional')} <code>role</code> {tr('esign.bulk.picksWhichTemplateRoleThe')}
                </p>
              </div>
              <Button block loading={busy} disabled={!file || !templateId} onClick={() => void submit()}>
                {tr('esign.bulk.sendToEveryone')}
              </Button>
            </>
          )}
        </Card>

        <div className="min-w-0 space-y-4">
          {!items ? (
            <Skeleton className="h-40 w-full rounded-xl" />
          ) : items.length === 0 ? (
            <Card padding="md">
              <EmptyState icon={<FileStack />} title={tr('esign.bulk.noBulkSendsYet')} description={tr('esign.bulk.yourBulkSendsAndTheir')} />
            </Card>
          ) : (
            <ul className="divide-y divide-border overflow-hidden rounded-xl border border-border bg-surface">
              {items.map((b) => (
                <li key={b.id} className="flex flex-wrap items-center gap-3 px-4 py-3">
                  <button type="button" className="min-w-0 flex-1 text-left focus-visible:outline-2 focus-visible:outline-brand-500" onClick={() => getBulk(b.id).then(setOpen, (e: unknown) => toast.error(errorMessage(e)))}>
                    <div className="truncate font-medium">{b.name}</div>
                    <div className="text-xs text-muted">
                      {tr('esign.bulk.dateCreatedCountSent', { date: fmtDate(b.created), created_count: b.created_count })}{b.failed_count ? tr('esign.bulk.failedCountFailed', { failed_count: b.failed_count }) : ''} {tr('esign.bulk.completedCompleted', { completed: b.children.completed ?? 0 })}
                    </div>
                  </button>
                  <Badge tone={b.status === 'completed' ? 'success' : b.status === 'failed' ? 'danger' : 'info'}>{b.status}</Badge>
                  <Button size="xs" variant="ghost" leftIcon={<Download />} onClick={() => downloadFile(`${P}/bulk/${b.id}/report.csv`, 'bulk-report.csv').catch((e: unknown) => toast.error(errorMessage(e)))}>
                    {tr('esign.bulk.report')}
                  </Button>
                  <Button size="xs" variant="ghost" leftIcon={<Download />} onClick={() => downloadFile(`${P}/bulk/${b.id}/data.csv`, 'bulk-field-data.csv').catch((e: unknown) => toast.error(errorMessage(e)))}>
                    {tr('esign.bulk.fieldData')}
                  </Button>
                </li>
              ))}
            </ul>
          )}
          {open && (
            <Card padding="md">
              <div className="mb-3 flex items-center justify-between">
                <h2 className="font-semibold">{open.name}</h2>
                <Button size="xs" variant="ghost" onClick={() => setOpen(null)}>
                  {tr('common.close')}
                </Button>
              </div>
              {open.errors.length > 0 && (
                <ErrorNote className="mb-3">
                  <ul className="space-y-0.5">
                    {open.errors.slice(0, 20).map((e) => (
                      <li key={e.row}>
                        {tr('esign.bulk.rowRowEmailError', { row: e.row, email: e.email && `(${e.email})`, error: e.error })}
                      </li>
                    ))}
                  </ul>
                </ErrorNote>
              )}
              <ul className="divide-y divide-border">
                {open.agreements?.map((a) => (
                  <li key={a.id} className="flex items-center gap-3 py-2 text-sm">
                    <Link to={`/esign/${a.id}`} className="min-w-0 flex-1 truncate hover:underline">
                      {a.name}
                    </Link>
                    <StatusChip status={a.status} />
                  </li>
                ))}
              </ul>
            </Card>
          )}
        </div>
      </div>
    </div>
  )
}
