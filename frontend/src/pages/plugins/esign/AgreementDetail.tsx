/** Agreement detail: participants and their progress, actions, downloads and the audit trail. */
import { useCallback, useEffect, useState } from 'react'
import { Link, useNavigate, useParams } from 'react-router-dom'
import { Ban, Bell, CircleCheck, CircleX, Download, LayoutTemplate, Library, RefreshCw, ShieldCheck, UserPlus } from 'lucide-react'
import clsx from 'clsx'
import { Badge, Button, Card, Dialog, toast } from '../../../components/ui'
import { CancelDialog } from './Dashboard'
import FieldEditor from './FieldEditor'
import {
  agreementDownloadPath,
  agreementPagePath,
  AUTH_LABEL,
  colorFor,
  downloadFile,
  errorMessage,
  FIELD_LABEL,
  fmtDate,
  getAgreement,
  remindAgreement,
  replaceParticipant,
  templateFromAgreement,
  type AgreementDetail as Detail,
  type FieldIn,
  type Participant,
} from './esignApi'
import { ErrorNote, FormRow, inputCls, PageHeader, Spinner, StatusChip } from './ui'
import { translate, useT } from '../../../lib/i18n'

const DOWNLOADS: { which: string; label: string }[] = [
  { which: 'combined', get label() { return translate('esign.agreementDetail.signedPdfWithAuditReport') } },
  { which: 'signed', get label() { return translate('esign.agreementDetail.signedPdf') } },
  { which: 'audit', get label() { return translate('esign.agreementDetail.auditReport') } },
  { which: 'original', get label() { return translate('esign.agreementDetail.originalDocument') } },
]

export default function AgreementDetail() {
  const tr = useT()
  const { id = '' } = useParams()
  const navigate = useNavigate()
  const [ag, setAg] = useState<Detail | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState<string | null>(null)
  const [cancelOpen, setCancelOpen] = useState(false)
  const [replacing, setReplacing] = useState<Participant | null>(null)

  const load = useCallback(() => {
    getAgreement(id).then(
      (a) => {
        if (a.status === 'draft') navigate(`/esign/${a.id}/edit`, { replace: true })
        else setAg(a)
      },
      (e: unknown) => setError(errorMessage(e)),
    )
  }, [id, navigate])

  useEffect(() => {
    load()
  }, [load])

  if (error) return <div className="mx-auto max-w-3xl px-4 py-10"><ErrorNote>{error}</ErrorNote></div>
  if (!ag) return <Spinner label={tr('esign.agreementDetail.loadingAgreement')} />

  const run = async (key: string, fn: () => Promise<unknown>, ok: string) => {
    setBusy(key)
    try {
      await fn()
      toast.success(ok)
      load()
    } catch (e) {
      toast.error(tr('common.somethingWentWrong'), errorMessage(e))
    } finally {
      setBusy(null)
    }
  }

  const active = ag.status === 'out_for_signature'
  const parts = ag.participants
  const keyIndex = Object.fromEntries(parts.map((p, i) => [p.id, i]))
  const editorParts = parts.map((p, i) => ({ key: p.id, role: p.role, color: colorFor(i), label: p.name || p.email }))
  const editorFields: FieldIn[] = ag.fields.map((f) => ({
    key: f.id,
    participant: f.participant_id ?? '',
    type: f.type,
    label: f.label,
    page: f.page,
    rect: f.rect,
    required: f.required,
    read_only: f.read_only,
    options: f.options,
    validation: f.validation,
    conditional: null,
    font_size: f.font_size,
    value: '',
  }))

  return (
    <div className="mx-auto max-w-7xl px-4 py-8 sm:py-10">
      <PageHeader
        back={{ to: '/esign', label: tr('common.signRequests') }}
        eyebrow={ag.doc_name}
        title={ag.name}
        description={
          <span className="flex flex-wrap items-center gap-2">
            <StatusChip status={ag.status} />
            <span>
              {tr('esign.agreementDetail.sentDate', { date: fmtDate(ag.sent_at) })}
              {ag.completed_at ? tr('esign.agreementDetail.completedDate', { date: fmtDate(ag.completed_at) }) : ''}
              {active && ag.expires_at ? tr('esign.agreementDetail.expiresDate', { date: fmtDate(ag.expires_at) }) : ''}
            </span>
          </span>
        }
        actions={
          <>
            {active && (
              <>
                <Button variant="secondary" leftIcon={<Bell />} loading={busy === 'remind'} onClick={() => run('remind', () => remindAgreement(ag.id), 'Reminder sent')}>
                  {tr('esign.agreementDetail.remind')}
                </Button>
                <Button variant="secondary" leftIcon={<Ban />} onClick={() => setCancelOpen(true)}>
                  {tr('common.cancel')}
                </Button>
              </>
            )}
            <Button
              variant="ghost"
              leftIcon={<LayoutTemplate />}
              loading={busy === 'tpl'}
              onClick={() =>
                run(
                  'tpl',
                  async () => {
                    const t = await templateFromAgreement(ag.id)
                    navigate(`/esign/templates/${t.id}/edit`)
                  },
                  'Saved as a template',
                )
              }
            >
              {tr('esign.agreementDetail.saveAsTemplate')}
            </Button>
          </>
        }
      />
      {ag.ended_reason && (
        <p className="mb-4 rounded-lg border border-border bg-surface-2 px-3 py-2 text-sm">
          {ag.status === 'declined' ? tr('esign.agreementDetail.declined') : tr('common.cancelled')}: {ag.ended_reason}
        </p>
      )}

      <div className="grid gap-6 lg:grid-cols-[minmax(0,1fr)_22rem]">
        <div className="min-w-0 space-y-6">
          <Card padding="md">
            <h2 className="mb-3 font-semibold">
              {tr('esign.agreementDetail.participants')} <span className="text-sm font-normal text-muted tabular">{tr('esign.agreementDetail.doneOfTotalDone', { done: ag.progress.done, total: ag.progress.total })}</span>
            </h2>
            <ol className="space-y-2">
              {parts.map((p, i) => (
                <li key={p.id} className={clsx('flex flex-wrap items-center gap-3 rounded-lg border px-3 py-2', p.current ? 'border-brand-400 bg-brand-50/40 dark:bg-brand-500/10' : 'border-border')} style={{ borderLeft: `4px solid ${colorFor(i)}` }}>
                  <span className="tabular w-6 text-center text-xs text-muted">{ag.routing === 'parallel' ? '•' : p.order + 1}</span>
                  <div className="min-w-0 flex-1">
                    <div className="truncate text-sm font-medium">
                      {p.name || p.email} <span className="font-normal text-muted">{p.name ? `<${p.email}>` : ''}</span>
                    </div>
                    <div className="text-xs text-muted">
                      {p.role_label} · {AUTH_LABEL[p.auth_method] ?? p.auth_method}
                      {p.signed_at ? ` · ${fmtDate(p.signed_at)}` : p.viewed_at ? tr('esign.agreementDetail.viewedDate', { date: fmtDate(p.viewed_at) }) : p.notified_at ? tr('esign.agreementDetail.sentDate2', { date: fmtDate(p.notified_at) }) : ''}
                      {p.decline_reason ? ` · "${p.decline_reason}"` : ''}
                      {p.delegated_to_id ? tr('esign.agreementDetail.delegatedToEmail', { email: parts[keyIndex[p.delegated_to_id]]?.email ?? 'someone' }) : ''}
                    </div>
                  </div>
                  <StatusChip status={p.status} />
                  {active && ['waiting', 'notified', 'viewed', 'bounced'].includes(p.status) && p.role !== 'cc' && (
                    <Button size="xs" variant="ghost" leftIcon={<UserPlus />} onClick={() => setReplacing(p)}>
                      {tr('common.replace')}
                    </Button>
                  )}
                  {active && p.current && (
                    <Button size="xs" variant="ghost" leftIcon={<RefreshCw />} loading={busy === `r${p.id}`} onClick={() => run(`r${p.id}`, () => remindAgreement(ag.id, '', [p.id]), 'Reminder sent')}>
                      {tr('esign.agreementDetail.remind')}
                    </Button>
                  )}
                </li>
              ))}
            </ol>
          </Card>

          <Card padding="md">
            <h2 className="mb-3 font-semibold">{tr('common.document')}</h2>
            <FieldEditor readOnly pages={ag.pages} pagePath={(n) => agreementPagePath(ag.id, n, 1)} participants={editorParts} fields={editorFields} />
            <ul className="mt-3 flex flex-wrap gap-2 text-xs text-muted">
              {Object.entries(ag.fields.reduce<Record<string, number>>((acc, f) => ({ ...acc, [f.type]: (acc[f.type] ?? 0) + 1 }), {})).map(([t, n]) => (
                <li key={t}>
                  {FIELD_LABEL[t as keyof typeof FIELD_LABEL] ?? t}: {n}
                </li>
              ))}
            </ul>
          </Card>
        </div>

        <aside className="space-y-6">
          <Card padding="md">
            <h2 className="mb-3 font-semibold">{tr('esign.agreementDetail.downloads')}</h2>
            <div className="space-y-2">
              {DOWNLOADS.map((d) => (
                <Button
                  key={d.which}
                  block
                  variant={d.which === 'combined' ? 'primary' : 'secondary'}
                  leftIcon={<Download />}
                  disabled={!ag.downloads.includes(d.which)}
                  loading={busy === `d${d.which}`}
                  onClick={async () => {
                    setBusy(`d${d.which}`)
                    try {
                      await downloadFile(agreementDownloadPath(ag.id, d.which), `${ag.name} - ${d.which}.pdf`)
                    } catch (e) {
                      toast.error(tr('common.downloadFailed'), errorMessage(e))
                    } finally {
                      setBusy(null)
                    }
                  }}
                >
                  {d.label}
                </Button>
              ))}
            </div>
            {ag.final_doc_id && (
              <Link to={`/library`} className="mt-3 inline-flex items-center gap-1 text-sm text-brand-600 hover:underline dark:text-brand-300">
                <Library size={14} aria-hidden="true" /> {tr('esign.agreementDetail.savedToYourLibrary')}
              </Link>
            )}
            {ag.status === 'completed' && (
              <dl className="mt-3 space-y-1 text-xs text-muted">
                <dt className="font-medium text-fg">{tr('esign.agreementDetail.certificateSeal')}</dt>
                <dd>{ag.seal_status || '-'}</dd>
                <dt className="font-medium text-fg">{tr('esign.agreementDetail.signedSha256')}</dt>
                <dd className="font-mono break-all">{ag.signed_sha256}</dd>
              </dl>
            )}
          </Card>

          <Card padding="md">
            <div className="mb-3 flex items-center justify-between gap-2">
              <h2 className="font-semibold">{tr('esign.agreementDetail.auditTrail')}</h2>
              {ag.audit_chain.valid ? (
                <Badge tone="success">
                  <ShieldCheck size={12} aria-hidden="true" /> {tr('esign.agreementDetail.chainIntact')}
                </Badge>
              ) : (
                <Badge tone="danger">
                  <CircleX size={12} aria-hidden="true" /> {tr('esign.agreementDetail.tamperedAtBrokenAt_1')}{ag.audit_chain.broken_at}
                </Badge>
              )}
            </div>
            <ol className="relative space-y-3 border-l border-border pl-4">
              {ag.audit
                .slice()
                .reverse()
                .map((e) => (
                  <li key={e.seq} className="text-sm">
                    <span className="absolute -left-[5px] mt-1.5 size-2.5 rounded-full bg-brand-500" aria-hidden="true" />
                    <div className="font-medium capitalize">{e.event.replace(/_/g, ' ')}</div>
                    <div className="text-xs text-muted">
                      {fmtDate(e.at)}
                      {e.email ? ` · ${e.email}` : ''}
                      {e.ip ? ` · ${e.ip}` : ''}
                    </div>
                  </li>
                ))}
            </ol>
            <p className="mt-3 flex items-center gap-1 font-mono text-[10px] break-all text-muted" title={tr('esign.agreementDetail.hashChainHead')}>
              <CircleCheck size={11} className="shrink-0" aria-hidden="true" /> {ag.audit_chain.head}
            </p>
          </Card>
        </aside>
      </div>

      <CancelDialog
        agreement={cancelOpen ? ag : null}
        onClose={() => setCancelOpen(false)}
        onDone={() => {
          setCancelOpen(false)
          load()
        }}
      />
      <ReplaceDialog
        participant={replacing}
        onClose={() => setReplacing(null)}
        onSubmit={(email, name, reason) =>
          run(
            'replace',
            async () => {
              await replaceParticipant(ag.id, replacing!.id, email, name, reason)
              setReplacing(null)
            },
            'Participant replaced',
          )
        }
        busy={busy === 'replace'}
      />
    </div>
  )
}

function ReplaceDialog({ participant, onClose, onSubmit, busy }: { participant: Participant | null; onClose: () => void; onSubmit: (email: string, name: string, reason: string) => void; busy: boolean }) {
  const tr = useT()
  const [email, setEmail] = useState('')
  const [name, setName] = useState('')
  const [reason, setReason] = useState('')
  return (
    <Dialog open={!!participant} onClose={onClose} title={tr('esign.agreementDetail.replaceParticipant')} description={participant ? tr('esign.agreementDetail.emailHasNotActedYet', { email: participant.email }) : undefined}>
      <form
        className="space-y-3 p-5"
        onSubmit={(e) => {
          e.preventDefault()
          onSubmit(email.trim(), name.trim(), reason)
        }}
      >
        <FormRow label={tr('esign.agreementDetail.newEmail')} htmlFor="esign-rep-email">
          <input id="esign-rep-email" type="email" required className={inputCls} value={email} onChange={(e) => setEmail(e.target.value)} data-autofocus />
        </FormRow>
        <FormRow label={tr('common.name')} htmlFor="esign-rep-name">
          <input id="esign-rep-name" className={inputCls} value={name} onChange={(e) => setName(e.target.value)} />
        </FormRow>
        <FormRow label={tr('esign.agreementDetail.reasonRecordedInTheAudit')} htmlFor="esign-rep-reason">
          <input id="esign-rep-reason" className={inputCls} value={reason} onChange={(e) => setReason(e.target.value)} />
        </FormRow>
        <div className="flex justify-end gap-2">
          <Button variant="secondary" onClick={onClose}>
            {tr('common.cancel')}
          </Button>
          <Button type="submit" loading={busy}>
            {tr('common.replace')}
          </Button>
        </div>
      </form>
    </Dialog>
  )
}
