/** Encryption report viewer: upload a PDF and see how (and whether) it is protected. */
import { useState, type ReactNode } from 'react'
import { CircleCheck, CircleX, LockKeyhole, LockKeyholeOpen, ShieldQuestionMark } from 'lucide-react'
import clsx from 'clsx'
import { uploadFiles } from '../../../lib/api'
import UploadDropzone from '../../../components/UploadDropzone'
import { Badge, Card, CardHeader, Skeleton } from '../../../components/ui'
import { encryptionReport, type EncryptionReport } from './policiesApi'
import { Notice } from './shared'
import { message } from './sharedUtils'

const PERM_LABELS: Record<string, string> = {
  print: 'Printing',
  print_high: 'High-quality printing',
  print_high_quality: 'High-quality printing',
  modify: 'Changing the document',
  copy: 'Copying content',
  annotate: 'Commenting',
  fill_forms: 'Filling in form fields',
  forms: 'Filling in form fields',
  accessibility: 'Content access for screen readers',
  assemble: 'Document assembly',
}

const label = (k: string) => PERM_LABELS[k] ?? k.replace(/_/g, ' ').replace(/^./, (c) => c.toUpperCase())

function Row({ term, children }: { term: string; children: ReactNode }) {
  return (
    <div className="grid grid-cols-[minmax(8rem,12rem)_1fr] gap-3 py-2 text-sm">
      <dt className="text-muted">{term}</dt>
      <dd className="min-w-0 break-words">{children}</dd>
    </div>
  )
}

export default function EncryptionReportPanel() {
  const [busy, setBusy] = useState(false)
  const [report, setReport] = useState<EncryptionReport | null>(null)
  const [error, setError] = useState<string | null>(null)

  const onFiles = async (files: File[]) => {
    const f = files[0]
    if (!f) return
    setBusy(true)
    setError(null)
    setReport(null)
    try {
      const [up] = await uploadFiles([f])
      setReport(await encryptionReport(up.file_id))
    } catch (e) {
      setError(message(e))
    } finally {
      setBusy(false)
    }
  }

  return (
    <Card padding="lg">
      <CardHeader icon={<ShieldQuestionMark size={18} />} title="Encryption report" description="See the security method, key length, permissions and certificate recipients of any PDF. Nothing is decrypted." />
      <div className="space-y-5">
        <UploadDropzone onFiles={(f) => void onFiles(f)} accept={{ 'application/pdf': ['.pdf'] }} multiple={false} size={report ? 'sm' : 'lg'} title={report ? 'Check another PDF' : 'Drop a PDF to inspect'} label="Choose a PDF to inspect" disabled={busy} />
        {busy && (
          <div className="space-y-2" aria-busy="true" aria-label="Reading the document">
            <Skeleton className="h-6 w-1/3" />
            <Skeleton className="h-4 w-2/3" />
            <Skeleton className="h-4 w-1/2" />
          </div>
        )}
        {error && <Notice tone="error">{error}</Notice>}
        {report && <ReportView report={report} />}
      </div>
    </Card>
  )
}

export function ReportView({ report: r }: { report: EncryptionReport }) {
  return (
    <section aria-label={`Encryption report for ${r.file}`} className="rounded-xl border border-border p-4 sm:p-5">
      <div className="mb-3 flex flex-wrap items-center gap-3">
        <span className={clsx('grid size-10 place-items-center rounded-xl', r.encrypted ? 'bg-emerald-100 text-emerald-700 dark:bg-emerald-500/15 dark:text-emerald-300' : 'bg-surface-2 text-muted')}>
          {r.encrypted ? <LockKeyhole size={20} aria-hidden="true" /> : <LockKeyholeOpen size={20} aria-hidden="true" />}
        </span>
        <div className="min-w-0 flex-1">
          <h3 className="truncate font-semibold">{r.file}</h3>
          <p className="text-sm text-muted">{r.encrypted ? `Encrypted with ${r.method ?? 'an unknown method'}` : 'Not encrypted: anyone can open, print and change it.'}</p>
        </div>
        {r.encrypted && <Badge tone={r.handler === 'certificate' ? 'info' : 'brand'}>{r.handler === 'certificate' ? 'Certificate security' : r.handler === 'password' ? 'Password security' : r.handler}</Badge>}
      </div>
      <dl className="divide-y divide-border">
        {r.encrypted && (
          <>
            <Row term="Method">
              {r.method} {r.key_length ? `(${r.key_length}-bit key)` : ''}
            </Row>
            <Row term="Security handler">
              {r.filter}
              {r.sub_filter ? ` / ${r.sub_filter}` : ''}
              {r.version != null ? ` · V${r.version}` : ''}
              {r.revision ? ` R${r.revision}` : ''}
            </Row>
            <Row term="Metadata">{r.encrypt_metadata ? 'Encrypted' : 'Left readable (searchable by indexers)'}</Row>
            {r.needs_password != null && <Row term="Open password">{r.needs_password ? 'Required' : 'Not required'}</Row>}
            {r.needs_certificate && <Row term="Opening">Needs one of the recipients’ Digital IDs</Row>}
          </>
        )}
        {r.page_count != null && <Row term="Pages">{r.page_count}</Row>}
      </dl>

      {r.permissions && (
        <div className="mt-4">
          <h4 className="mb-2 text-sm font-semibold">Permissions</h4>
          <ul className="grid gap-1.5 sm:grid-cols-2">
            {Object.entries(r.permissions).map(([k, v]) => (
              <li key={k} className="flex items-center gap-2 text-sm">
                {v ? <CircleCheck size={15} className="shrink-0 text-emerald-600 dark:text-emerald-400" aria-hidden="true" /> : <CircleX size={15} className="shrink-0 text-red-600 dark:text-red-400" aria-hidden="true" />}
                <span>{label(k)}</span>
                <span className="sr-only">{v ? 'allowed' : 'not allowed'}</span>
              </li>
            ))}
          </ul>
        </div>
      )}

      {r.recipients && (
        <div className="mt-4">
          <h4 className="mb-2 text-sm font-semibold">Recipients ({r.recipients.length})</h4>
          {r.recipients.length ? (
            <div className="overflow-x-auto rounded-lg border border-border">
              <table className="w-full min-w-[32rem] text-left text-sm">
                <thead className="bg-surface-2 text-xs text-muted">
                  <tr>
                    <th scope="col" className="px-3 py-2 font-medium">Recipient</th>
                    <th scope="col" className="px-3 py-2 font-medium">Issuer / serial</th>
                    <th scope="col" className="px-3 py-2 font-medium">Key</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-border">
                  {r.recipients.map((x, i) => (
                    <tr key={i}>
                      <td className="px-3 py-2">{x.error ? <span className="text-red-600 dark:text-red-400">{x.error}</span> : x.subject || <span className="text-muted">Unknown certificate</span>}</td>
                      <td className="px-3 py-2 text-xs text-muted">
                        {x.issuer ?? (x.key_id ? `Key id ${x.key_id}` : '—')}
                        {x.serial && <code className="block font-mono">{x.serial}</code>}
                      </td>
                      <td className="px-3 py-2 text-xs text-muted">{[x.key_algorithm, x.envelope_algorithm].filter(Boolean).join(' · ') || '—'}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          ) : (
            <p className="text-sm text-muted">No recipient envelopes found.</p>
          )}
        </div>
      )}
      {r.note && <p className="mt-3 text-xs text-muted">{r.note}</p>}
    </section>
  )
}
