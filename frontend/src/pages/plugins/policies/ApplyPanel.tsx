/**
 * "Apply to files": drop PDFs, choose a policy, protect them all and download the results.
 * Certificate policies take recipients from certificate files or from an LDAP directory search
 * (Search directory, backed by /api/certs/directories).
 */
import { useEffect, useRef, useState, type FormEvent } from 'react'
import { Link } from 'react-router-dom'
import { Copy, FileText, Search, Server, ShieldCheck, Upload, UserPlus, X } from 'lucide-react'
import { formatBytes, uploadFiles, type FileOut, type ToolResult } from '../../../lib/api'
import UploadDropzone from '../../../components/UploadDropzone'
import { Badge, Button, Card, CardHeader, Dialog, EmptyState, ProgressBar, Skeleton, toast } from '../../../components/ui'
import { certFile, directoryResults, listDirectories, searchDirectory, type CertDirectory, type DirectoryResult } from '../certificates/certApi'
import { applyPolicy, type Policy } from './policiesApi'
import { Check, Downloads, Field, Notice, Warnings } from './shared'
import { inputCls, message } from './sharedUtils'
import { useT } from '../../../lib/i18n'

const CERT_ACCEPT = '.cer,.crt,.pem,.der,.p7b,.p7c'
const MAX_FILES = 50

export default function ApplyPanel({ policies, policyId, onPolicyChange, onApplied }: { policies: Policy[]; policyId: string; onPolicyChange: (id: string) => void; onApplied: () => void }) {
  const t = useT()
  const [files, setFiles] = useState<File[]>([])
  const [userPw, setUserPw] = useState('')
  const [ownerPw, setOwnerPw] = useState('')
  const [currentPw, setCurrentPw] = useState('')
  const [certs, setCerts] = useState<File[]>([])
  const [ignoreKeyUsage, setIgnoreKeyUsage] = useState(false)
  const [docRecipients, setDocRecipients] = useState('')
  const [docExpires, setDocExpires] = useState('')
  const [busy, setBusy] = useState(false)
  const [progress, setProgress] = useState<{ frac: number; label: string } | null>(null)
  const [result, setResult] = useState<ToolResult | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [dirOpen, setDirOpen] = useState(false)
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
      if (next.length > MAX_FILES) toast.info(t('policies.applyPanel.onlyTheFirstMaxFiles', { MAX_FILES }))
      return next.slice(0, MAX_FILES)
    })
  }

  const recipientList = docRecipients
    .split(/[\s,;]+/)
    .map((x) => x.trim())
    .filter(Boolean)
  const badRecipient = recipientList.find((x) => !/^[^@\s]+@[^@\s]+\.[^@\s]+$/.test(x))

  const run = async () => {
    if (!policy || !files.length) return
    if (policy.kind === 'folio' && docExpires && new Date(docExpires).getTime() <= Date.now()) {
      setError(t('policies.applyPanel.chooseAnExpiryTimeIn'))
      return
    }
    setBusy(true)
    setError(null)
    setResult(null)
    try {
      setProgress({ frac: 0, label: t('common.uploading') })
      const uploaded: FileOut[] = await uploadFiles(files, (f) => setProgress({ frac: f * 0.5, label: t('policies.applyPanel.uploadingRound', { round: Math.round(f * 100) }) }))
      let certIds: string[] = []
      if (policy.kind === 'certificate' && certs.length) certIds = (await uploadFiles(certs)).map((f) => f.file_id)
      setProgress({ frac: 0.5, label: t('policies.applyPanel.protecting') })
      const res = await applyPolicy(
        {
          file_ids: uploaded.map((f) => f.file_id),
          policy_id: policy.id,
          user_password: policy.kind !== 'certificate' && userPw ? userPw : undefined,
          owner_password: policy.kind !== 'certificate' && ownerPw ? ownerPw : undefined,
          recipient_cert_file_ids: certIds.length ? certIds : undefined,
          ignore_key_usage: policy.kind === 'certificate' ? ignoreKeyUsage : undefined,
          password: currentPw || undefined,
          document_recipients: policy.kind === 'folio' && recipientList.length ? recipientList : undefined,
          document_expires_at: policy.kind === 'folio' && docExpires ? new Date(docExpires).toISOString() : undefined,
        },
        (frac, label) => setProgress({ frac: 0.5 + frac * 0.5, label: label || t('policies.applyPanel.protecting') }),
      )
      setResult(res)
      onApplied()
      toast.success(t('policies.applyPanel.protectedLengthFileValue', { length: res.outputs.length, value: res.outputs.length === 1 ? '' : 's' }), policy.name)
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
      <CardHeader icon={<ShieldCheck size={18} />} title={t('policies.applyPanel.applyAPolicyToFiles')} description={t('policies.applyPanel.dropUpTo50Pdfs')} />
      <div className="grid gap-6 lg:grid-cols-[1fr_20rem]">
        <div className="min-w-0 space-y-4">
          <UploadDropzone onFiles={addFiles} accept={{ 'application/pdf': ['.pdf'] }} multiple size={files.length ? 'sm' : 'lg'} title={files.length ? t('policies.applyPanel.addMorePdfs') : t('policies.applyPanel.dropPdfsHere')} hint={t('policies.applyPanel.orClickToChooseFiles')} label={t('policies.applyPanel.choosePdfsToProtect')} disabled={busy} />
          {files.length > 0 && (
            <ul className="divide-y divide-border rounded-xl border border-border" aria-label={t('policies.applyPanel.filesToProtect')}>
              {files.map((f, i) => (
                <li key={`${f.name}:${f.size}`} className="flex items-center gap-3 px-3 py-2">
                  <FileText size={16} className="shrink-0 text-muted" aria-hidden="true" />
                  <span className="min-w-0 flex-1 truncate text-sm">{f.name}</span>
                  <span className="shrink-0 text-xs text-muted">{formatBytes(f.size)}</span>
                  <button type="button" disabled={busy} className="rounded-md p-1.5 text-muted hover:bg-surface-2 hover:text-fg disabled:opacity-50" aria-label={t('policies.applyPanel.removeName', { name: f.name })} onClick={() => setFiles((cur) => cur.filter((_, j) => j !== i))}>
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
              <h3 className="text-sm font-semibold">{t('policies.applyPanel.protectedFiles')}</h3>
              <Warnings items={result.warnings} />
              {generated && (
                <Notice>
                  <p className="font-medium">{t('policies.applyPanel.generatedPermissionsPasswordShownOnce')}</p>
                  <div className="mt-1 flex items-center gap-2">
                    <code className="min-w-0 flex-1 truncate rounded bg-surface px-2 py-1 font-mono text-xs text-fg">{generated}</code>
                    <Button
                      size="xs"
                      variant="secondary"
                      leftIcon={<Copy />}
                      onClick={() => navigator.clipboard?.writeText(generated).then(() => toast.success(t('common.copied')), () => toast.error(t('common.couldNotCopy')))}
                    >
                      {t('common.copy')}
                    </Button>
                  </div>
                </Notice>
              )}
              <Downloads files={result.outputs} />
            </div>
          )}
        </div>

        <div className="space-y-4">
          <Field label={t('policies.applyPanel.policy')}>
            <select className={inputCls} value={policy?.id ?? ''} onChange={(e) => onPolicyChange(e.target.value)} disabled={busy || !policies.length}>
              <optgroup label={t('common.builtIn')}>
                {policies.filter((p) => p.builtin).map((p) => (
                  <option key={p.id} value={p.id}>
                    {p.name}
                  </option>
                ))}
              </optgroup>
              {policies.some((p) => !p.builtin) && (
                <optgroup label={t('policies.applyPanel.yourPolicies')}>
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
                {policy.kind === 'certificate' ? t('policies.applyPanel.certificate') : policy.kind === 'folio' ? t('policies.applyPanel.folioManaged') : t('common.password')}
              </Badge>
              {policy.description || t('policies.applyPanel.noDescription')}
            </p>
          )}
          {policy && policy.kind !== 'certificate' && (
            <>
              <Field label={t('common.openPasswordOptional')} help={policy.settings.has_user_password ? t('policies.applyPanel.overridesTheStoredOneFor') : t('policies.applyPanel.leaveEmptyToOpenWithout')}>
                <input type="password" autoComplete="new-password" className={inputCls} value={userPw} onChange={(e) => setUserPw(e.target.value)} maxLength={128} disabled={busy} />
              </Field>
              <Field label={t('policies.applyPanel.permissionsPasswordOptional')} help={policy.settings.has_owner_password ? t('policies.applyPanel.overridesTheStoredOneFor') : t('policies.applyPanel.generatedAndShownOnceIf')}>
                <input type="password" autoComplete="new-password" className={inputCls} value={ownerPw} onChange={(e) => setOwnerPw(e.target.value)} maxLength={128} disabled={busy} />
              </Field>
            </>
          )}
          {policy?.kind === 'certificate' && (
            <div className="space-y-2">
              <p className="text-sm font-medium">{t('common.recipients')}</p>
              {policy.settings.recipients.length > 0 && <p className="text-xs text-muted">{t('policies.applyPanel.lengthStoredInThePolicy', { length: policy.settings.recipients.length })}</p>}
              {certs.length > 0 && (
                <ul className="space-y-1">
                  {certs.map((c, i) => (
                    <li key={`${c.name}:${i}`} className="flex items-center gap-2 text-sm">
                      <span className="min-w-0 flex-1 truncate">{c.name}</span>
                      <button type="button" className="rounded p-1 text-muted hover:text-fg" aria-label={t('policies.applyPanel.removeName', { name: c.name })} onClick={() => setCerts((cur) => cur.filter((_, j) => j !== i))}>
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
              <div className="flex flex-wrap gap-2">
                <Button size="sm" variant="secondary" leftIcon={<Upload />} onClick={() => certInput.current?.click()} disabled={busy}>
                  {t('policies.applyPanel.addCertificateFiles')}
                </Button>
                <Button size="sm" variant="secondary" leftIcon={<Search />} onClick={() => setDirOpen(true)} disabled={busy} aria-haspopup="dialog">
                  {t('policies.applyPanel.searchDirectory')}
                </Button>
              </div>
              <Check checked={ignoreKeyUsage} onChange={setIgnoreKeyUsage} label={t('policies.applyPanel.allowCertificatesNotMarkedFor')} />
              {needsCerts && <p className="text-xs text-amber-700 dark:text-amber-300">{t('policies.applyPanel.thisPolicyHasNoStored')}</p>}
            </div>
          )}
          {policy?.kind === 'folio' && (
            <div className="space-y-3 rounded-xl border border-border p-3">
              <p className="text-sm font-medium">{t('policies.applyPanel.thisCopyOnlyOptional')}</p>
              <Field label={t('policies.applyPanel.readers')} help={badRecipient ? <span className="text-red-600 dark:text-red-400">{t('policies.applyPanel.badrecipientIsNotAnEmail', { badRecipient })}</span> : t('policies.applyPanel.emailsSeparatedByCommasOnly')}>
                <textarea className={inputCls} rows={2} value={docRecipients} onChange={(e) => setDocRecipients(e.target.value)} placeholder={t('policies.applyPanel.anaExampleComBenExample')} disabled={busy} />
              </Field>
              <Field label={t('common.expires')} help={t('policies.applyPanel.earlierThanThePolicysOwn')}>
                <input type="datetime-local" className={inputCls} value={docExpires} onChange={(e) => setDocExpires(e.target.value)} disabled={busy} />
              </Field>
            </div>
          )}
          <Field label={t('policies.applyPanel.currentPdfPasswordIfAlready')}>
            <input type="password" autoComplete="off" className={inputCls} value={currentPw} onChange={(e) => setCurrentPw(e.target.value)} disabled={busy} />
          </Field>
          <Button block onClick={() => void run()} loading={busy} disabled={!files.length || !policy || needsCerts || (policy.kind === 'folio' && !!badRecipient)} leftIcon={<ShieldCheck />}>
            {t('policies.applyPanel.protectLengthFileValue', { length: files.length || '', value: files.length === 1 ? '' : 's' })}
          </Button>
        </div>
      </div>
      <DirectoryPicker
        open={dirOpen}
        onClose={() => setDirOpen(false)}
        chosen={new Set(certs.map((c) => c.name))}
        onAdd={(file) => setCerts((cur) => (cur.some((c) => c.name === file.name) ? cur : [...cur, file]))}
      />
    </Card>
  )
}

/** Find recipients in an LDAP directory (Certificates > Directory servers) and add their certificates. */
function DirectoryPicker({ open, onClose, onAdd, chosen }: { open: boolean; onClose: () => void; onAdd: (f: File) => void; chosen: Set<string> }) {
  const t = useT()
  const [dirs, setDirs] = useState<CertDirectory[] | null>(null)
  const [loadError, setLoadError] = useState<string | null>(null)
  const [dirId, setDirId] = useState('')
  const [query, setQuery] = useState('')
  const [results, setResults] = useState<DirectoryResult[] | null>(null)
  const [searching, setSearching] = useState(false)
  const [searchError, setSearchError] = useState<string | null>(null)

  useEffect(() => {
    if (!open || dirs) return
    let alive = true
    listDirectories().then(
      (r) => {
        if (!alive) return
        setDirs(r.directories)
        setDirId((cur) => cur || r.directories[0]?.id || '')
      },
      (e: unknown) => alive && setLoadError(message(e)),
    )
    return () => {
      alive = false
    }
  }, [open, dirs])

  const search = async (e: FormEvent) => {
    e.preventDefault()
    if (!dirId || !query.trim()) return
    setSearching(true)
    setSearchError(null)
    try {
      setResults(directoryResults(await searchDirectory(dirId, query.trim())))
    } catch (err) {
      setResults(null)
      setSearchError(message(err))
    } finally {
      setSearching(false)
    }
  }

  return (
    <Dialog open={open} onClose={onClose} title={t('policies.applyPanel.searchDirectory')} description={t('policies.applyPanel.findRecipientsByNameOr')} size="md">
      {loadError ? (
        <Notice tone="error">{loadError}</Notice>
      ) : !dirs ? (
        <Skeleton className="h-24" />
      ) : dirs.length === 0 ? (
        <EmptyState
          compact
          icon={<Server />}
          title={t('policies.applyPanel.noDirectoryServers')}
          description={t('policies.applyPanel.addYourOrganisationsLdapServer')}
          action={
            <Link to="/certificates?tab=directories" className="text-sm font-medium text-brand-600 hover:underline dark:text-brand-300" onClick={onClose}>
              {t('policies.applyPanel.setUpADirectoryServer')}
            </Link>
          }
        />
      ) : (
        <div className="space-y-3">
          <form className="grid gap-2 sm:grid-cols-[10rem_1fr_auto] sm:items-end" onSubmit={(e) => void search(e)} role="search">
            <Field label={t('policies.applyPanel.directory')}>
              <select className={inputCls} value={dirId} onChange={(e) => setDirId(e.target.value)}>
                {dirs.map((d) => (
                  <option key={d.id} value={d.id}>
                    {d.name}
                  </option>
                ))}
              </select>
            </Field>
            <Field label={t('policies.applyPanel.nameOrEMail')}>
              <input type="search" className={inputCls} value={query} onChange={(e) => setQuery(e.target.value)} maxLength={100} placeholder="grace@example.com" autoFocus />
            </Field>
            <Button type="submit" loading={searching} disabled={!query.trim()} leftIcon={<Search />}>
              {t('common.search')}
            </Button>
          </form>
          <div aria-live="polite">
            {searchError && <Notice tone="error">{searchError}</Notice>}
            {results && results.length === 0 && <p className="py-4 text-center text-sm text-muted">{t('policies.applyPanel.nobodyFound')}</p>}
            {results && results.length > 0 && (
              <ul className="max-h-80 divide-y divide-border overflow-y-auto rounded-xl border border-border">
                {results.map((r, i) => {
                  const c = r.certificate
                  const usable = !!c && !c.expired
                  const file = c ? certFile(c) : null
                  const added = !!file && chosen.has(file.name)
                  return (
                    <li key={`${r.dn}:${c?.fingerprint ?? i}`} className="flex items-start gap-3 p-3">
                      <div className="min-w-0 flex-1">
                        <p className="truncate text-sm font-medium">{r.cn ?? c?.common_name ?? r.dn}</p>
                        <p className="truncate text-xs text-muted">{c?.email ?? r.mail ?? '—'}</p>
                        {c ? (
                          <p className="truncate text-xs text-muted" title={c.issuer}>
                            {c.expired ? t('common.expired') : t('policies.applyPanel.validUntilValue', { value: c.not_after ? new Date(c.not_after).toLocaleDateString() : '—' })} · {c.issuer}
                          </p>
                        ) : (
                          <p className="text-xs text-muted">{t('policies.applyPanel.noCertificatePublished')}</p>
                        )}
                        {c && !c.key_usage.some((k) => /encipher|agreement/i.test(k)) && c.key_usage.length > 0 && (
                          <Badge tone="warning" className="mt-1">
                            {t('policies.applyPanel.notMarkedForEncryption')}
                          </Badge>
                        )}
                      </div>
                      {c && (
                        <Button
                          size="xs"
                          variant={added ? 'ghost' : 'secondary'}
                          leftIcon={<UserPlus />}
                          disabled={!usable || added}
                          onClick={() => {
                            if (!file) return
                            onAdd(file)
                            toast.success(t('policies.applyPanel.recipientAdded'), c.common_name ?? c.email ?? c.subject)
                          }}
                          aria-label={t('policies.applyPanel.addCnAsARecipient', { cn: r.cn ?? c.common_name ?? t('policies.applyPanel.thisPerson') })}
                        >
                          {added ? t('policies.applyPanel.added') : c.expired ? t('common.expired') : t('common.add2')}
                        </Button>
                      )}
                    </li>
                  )
                })}
              </ul>
            )}
          </div>
          <div className="flex justify-end">
            <Button variant="secondary" size="sm" onClick={onClose}>
              {t('common.done')}
            </Button>
          </div>
        </div>
      )}
    </Dialog>
  )
}
