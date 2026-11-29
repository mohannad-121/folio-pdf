/** "Apply to files": drop PDFs, choose a policy, protect them all and download the results. */
import { useEffect, useRef, useState } from 'react'
import { Copy, FileText, ShieldCheck, Upload, X } from 'lucide-react'
import { formatBytes, uploadFiles, type FileOut, type ToolResult } from '../../../lib/api'
import UploadDropzone from '../../../components/UploadDropzone'
import { Badge, Button, Card, CardHeader, ProgressBar, toast } from '../../../components/ui'
import { applyPolicy, type Policy } from './policiesApi'
import { Check, Downloads, Field, Notice, Warnings } from './shared'
import { inputCls, message } from './sharedUtils'

const CERT_ACCEPT = '.cer,.crt,.pem,.der,.p7b,.p7c'
const MAX_FILES = 50

export default function ApplyPanel({ policies, policyId, onPolicyChange, onApplied }: { policies: Policy[]; policyId: string; onPolicyChange: (id: string) => void; onApplied: () => void }) {
  const [files, setFiles] = useState<File[]>([])
  const [userPw, setUserPw] = useState('')
  const [ownerPw, setOwnerPw] = useState('')
  const [currentPw, setCurrentPw] = useState('')
  const [certs, setCerts] = useState<File[]>([])
  const [ignoreKeyUsage, setIgnoreKeyUsage] = useState(false)
  const [busy, setBusy] = useState(false)
  const [progress, setProgress] = useState<{ frac: number; label: string } | null>(null)
  const [result, setResult] = useState<ToolResult | null>(null)
  const [error, setError] = useState<string | null>(null)
  const certInput = useRef<HTMLInputElement>(null)

  const policy = policies.find((p) => p.id === policyId) ?? policies[0]
  useEffect(() => {
    if (policies.length && !policies.some((p) => p.id === policyId)) onPolicyChange(policies[0].id)
  }, [policies, policyId, onPolicyChange])

  const addFiles = (list: File[]) => {
    setResult(null)
    setFiles((cur) => {
      const seen = new Set(cur.map((f) => `${f.name}:${f.size}`))
      const next = [...cur, ...list.filter((f) => !seen.has(`${f.name}:${f.size}`))]
      if (next.length > MAX_FILES) toast.info(`Only the first ${MAX_FILES} files are kept`)
      return next.slice(0, MAX_FILES)
    })
  }

  const run = async () => {
    if (!policy || !files.length) return
    setBusy(true)
    setError(null)
    setResult(null)
    try {
      setProgress({ frac: 0, label: 'Uploading…' })
      const uploaded: FileOut[] = await uploadFiles(files, (f) => setProgress({ frac: f * 0.5, label: `Uploading ${Math.round(f * 100)}%` }))
      let certIds: string[] = []
      if (policy.kind === 'certificate' && certs.length) certIds = (await uploadFiles(certs)).map((f) => f.file_id)
      setProgress({ frac: 0.5, label: 'Protecting…' })
      const res = await applyPolicy(
        {
          file_ids: uploaded.map((f) => f.file_id),
          policy_id: policy.id,
          user_password: policy.kind !== 'certificate' && userPw ? userPw : undefined,
          owner_password: policy.kind !== 'certificate' && ownerPw ? ownerPw : undefined,
          recipient_cert_file_ids: certIds.length ? certIds : undefined,
          ignore_key_usage: policy.kind === 'certificate' ? ignoreKeyUsage : undefined,
          password: currentPw || undefined,
        },
        (frac, label) => setProgress({ frac: 0.5 + frac * 0.5, label: label || 'Protecting…' }),
      )
      setResult(res)
      onApplied()
      toast.success(`Protected ${res.outputs.length} file${res.outputs.length === 1 ? '' : 's'}`, policy.name)
    } catch (e) {
      setError(message(e))
    } finally {
      setBusy(false)
      setProgress(null)
    }
  }

  const generated = typeof result?.data.generated_owner_password === 'string' ? result.data.generated_owner_password : null
  const needsCerts = policy?.kind === 'certificate' && !policy.settings.recipients.length && !certs.length

  return (
    <Card padding="lg">
      <CardHeader icon={<ShieldCheck size={18} />} title="Apply a policy to files" description="Drop up to 50 PDFs, pick a policy and download the protected copies. Originals are not changed." />
      <div className="grid gap-6 lg:grid-cols-[1fr_20rem]">
        <div className="min-w-0 space-y-4">
          <UploadDropzone onFiles={addFiles} accept={{ 'application/pdf': ['.pdf'] }} multiple size={files.length ? 'sm' : 'lg'} title={files.length ? 'Add more PDFs' : 'Drop PDFs here'} hint="or click to choose files" label="Choose PDFs to protect" disabled={busy} />
          {files.length > 0 && (
            <ul className="divide-y divide-border rounded-xl border border-border" aria-label="Files to protect">
              {files.map((f, i) => (
                <li key={`${f.name}:${f.size}`} className="flex items-center gap-3 px-3 py-2">
                  <FileText size={16} className="shrink-0 text-muted" aria-hidden="true" />
                  <span className="min-w-0 flex-1 truncate text-sm">{f.name}</span>
                  <span className="shrink-0 text-xs text-muted">{formatBytes(f.size)}</span>
                  <button type="button" disabled={busy} className="rounded-md p-1.5 text-muted hover:bg-surface-2 hover:text-fg disabled:opacity-50" aria-label={`Remove ${f.name}`} onClick={() => setFiles((cur) => cur.filter((_, j) => j !== i))}>
                    <X size={14} />
                  </button>
                </li>
              ))}
            </ul>
          )}
          {progress && (
            <div aria-live="polite">
              <p className="mb-1 text-xs text-muted">{progress.label}</p>
              <ProgressBar value={progress.frac} label={progress.label} />
            </div>
          )}
          {error && <Notice tone="error">{error}</Notice>}
          {result && (
            <div className="space-y-3 rounded-xl border border-border bg-surface-2/50 p-4">
              <h3 className="text-sm font-semibold">Protected files</h3>
              <Warnings items={result.warnings} />
              {generated && (
                <Notice>
                  <p className="font-medium">Generated permissions password (shown once):</p>
                  <div className="mt-1 flex items-center gap-2">
                    <code className="min-w-0 flex-1 truncate rounded bg-surface px-2 py-1 font-mono text-xs text-fg">{generated}</code>
                    <Button
                      size="xs"
                      variant="secondary"
                      leftIcon={<Copy />}
                      onClick={() => navigator.clipboard?.writeText(generated).then(() => toast.success('Copied'), () => toast.error('Could not copy'))}
                    >
                      Copy
                    </Button>
                  </div>
                </Notice>
              )}
              <Downloads files={result.outputs} />
            </div>
          )}
        </div>

        <div className="space-y-4">
          <Field label="Policy">
            <select className={inputCls} value={policy?.id ?? ''} onChange={(e) => onPolicyChange(e.target.value)} disabled={busy || !policies.length}>
              <optgroup label="Built-in">
                {policies.filter((p) => p.builtin).map((p) => (
                  <option key={p.id} value={p.id}>
                    {p.name}
                  </option>
                ))}
              </optgroup>
              {policies.some((p) => !p.builtin) && (
                <optgroup label="Your policies">
                  {policies.filter((p) => !p.builtin).map((p) => (
                    <option key={p.id} value={p.id}>
                      {p.name}
                    </option>
                  ))}
                </optgroup>
              )}
            </select>
          </Field>
          {policy && (
            <p className="text-xs text-muted">
              <Badge tone={policy.kind === 'certificate' ? 'info' : 'neutral'} className="mr-1.5">
                {policy.kind === 'certificate' ? 'Certificate' : 'Password'}
              </Badge>
              {policy.description || 'No description.'}
            </p>
          )}
          {policy && policy.kind !== 'certificate' && (
            <>
              <Field label="Open password (optional)" help={policy.settings.has_user_password ? 'Overrides the stored one for this run.' : 'Leave empty to open without a password.'}>
                <input type="password" autoComplete="new-password" className={inputCls} value={userPw} onChange={(e) => setUserPw(e.target.value)} maxLength={128} disabled={busy} />
              </Field>
              <Field label="Permissions password (optional)" help={policy.settings.has_owner_password ? 'Overrides the stored one for this run.' : 'Generated and shown once if left empty.'}>
                <input type="password" autoComplete="new-password" className={inputCls} value={ownerPw} onChange={(e) => setOwnerPw(e.target.value)} maxLength={128} disabled={busy} />
              </Field>
            </>
          )}
          {policy?.kind === 'certificate' && (
            <div className="space-y-2">
              <p className="text-sm font-medium">Recipients</p>
              {policy.settings.recipients.length > 0 && <p className="text-xs text-muted">{policy.settings.recipients.length} stored in the policy. Add more for this run if needed.</p>}
              {certs.length > 0 && (
                <ul className="space-y-1">
                  {certs.map((c, i) => (
                    <li key={`${c.name}:${i}`} className="flex items-center gap-2 text-sm">
                      <span className="min-w-0 flex-1 truncate">{c.name}</span>
                      <button type="button" className="rounded p-1 text-muted hover:text-fg" aria-label={`Remove ${c.name}`} onClick={() => setCerts((cur) => cur.filter((_, j) => j !== i))}>
                        <X size={13} />
                      </button>
                    </li>
                  ))}
                </ul>
              )}
              <input
                ref={certInput}
                type="file"
                accept={CERT_ACCEPT}
                multiple
                className="sr-only"
                tabIndex={-1}
                aria-hidden="true"
                onChange={(e) => {
                  setCerts((cur) => [...cur, ...Array.from(e.target.files ?? [])])
                  e.target.value = ''
                }}
              />
              <Button size="sm" variant="secondary" leftIcon={<Upload />} onClick={() => certInput.current?.click()} disabled={busy}>
                Add certificate files
              </Button>
              <Check checked={ignoreKeyUsage} onChange={setIgnoreKeyUsage} label="Allow certificates not marked for encryption" />
              {needsCerts && <p className="text-xs text-amber-700 dark:text-amber-300">This policy has no stored recipients: add at least one certificate.</p>}
            </div>
          )}
          <Field label="Current PDF password (if already protected)">
            <input type="password" autoComplete="off" className={inputCls} value={currentPw} onChange={(e) => setCurrentPw(e.target.value)} disabled={busy} />
          </Field>
          <Button block onClick={() => void run()} loading={busy} disabled={!files.length || !policy || needsCerts} leftIcon={<ShieldCheck />}>
            Protect {files.length || ''} file{files.length === 1 ? '' : 's'}
          </Button>
        </div>
      </div>
    </Card>
  )
}
