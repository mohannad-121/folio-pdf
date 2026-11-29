/**
 * Security policies: list (built-in + yours), create / edit / duplicate / delete, export and
 * import JSON, apply to many files, view a policy's history and read a PDF's encryption report.
 */
import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { useLocation } from 'react-router-dom'
import { CopyPlus, Download, FileBraces, ScrollText, KeyRound, FileKey, Pencil, Plus, ShieldCheck, ShieldEllipsis, ShieldQuestionMark, Trash2, Upload } from 'lucide-react'
import { useEntitlement } from '../../../lib/auth'
import UpgradeCard from '../../../components/UpgradeCard'
import { Badge, Button, Card, Dialog, EmptyState, Segmented, Skeleton, toast } from '../../../components/ui'
import ApplyPanel from './ApplyPanel'
import EncryptionReportPanel from './EncryptionReportPanel'
import PolicyDialog from './PolicyDialog'
import { deletePolicy, duplicatePolicy, exportPolicy, importPolicy, listPolicies, policyAudit, type AuditEntry, type Policy } from './policiesApi'
import { Check, Field, Notice, PageHeader, Warnings } from './shared'
import { ENCRYPTION_LABELS, MODIFY_LABELS, PRINT_LABELS, accStyle, fmtDate, inputCls, message, readLocalText, triggerDownload } from './sharedUtils'

type Tab = 'policies' | 'apply' | 'report'

function initialTab(path: string): Tab {
  if (path.endsWith('apply-security-policy')) return 'apply'
  if (path.endsWith('encryption-report')) return 'report'
  return 'policies'
}

export default function SecurityPoliciesPage() {
  const location = useLocation()
  const [tab, setTab] = useState<Tab>(() => initialTab(location.pathname))
  const entitlement = useEntitlement(tab === 'report' ? 'encryption-report' : tab === 'apply' ? 'apply-security-policy' : 'security-policies')
  const [policies, setPolicies] = useState<Policy[] | null>(null)
  const [loadError, setLoadError] = useState<string | null>(null)
  const [applyId, setApplyId] = useState('builtin-restrict-editing-printing')

  // A tool card for another section reuses this page: follow the path when it changes.
  const [path, setPath] = useState(location.pathname)
  if (path !== location.pathname) {
    setPath(location.pathname)
    setTab(initialTab(location.pathname))
  }

  const reload = useCallback(
    () =>
      listPolicies().then(
        (p) => {
          setPolicies(p)
          setLoadError(null)
        },
        (e: unknown) => setLoadError(message(e)),
      ),
    [],
  )
  useEffect(() => {
    void reload()
  }, [reload])

  const openApply = (p: Policy) => {
    setApplyId(p.id)
    setTab('apply')
    window.scrollTo({ top: 0, behavior: 'smooth' })
  }

  return (
    <div className="mx-auto max-w-6xl px-4 py-8" style={accStyle}>
      <PageHeader icon={<ShieldEllipsis size={30} aria-hidden="true" />} title="Security policies">
        Save passwords, permissions and certificate recipients once, then protect any number of PDFs with the same settings. Every application is recorded so you can see which documents a policy protected.
      </PageHeader>

      <Segmented<Tab>
        className="mb-6"
        aria-label="Section"
        value={tab}
        onChange={setTab}
        options={[
          { value: 'policies', label: 'Policies', icon: <ShieldEllipsis size={15} aria-hidden="true" /> },
          { value: 'apply', label: 'Apply to files', icon: <ShieldCheck size={15} aria-hidden="true" /> },
          { value: 'report', label: 'Encryption report', icon: <ShieldQuestionMark size={15} aria-hidden="true" /> },
        ]}
      />

      {!entitlement.allowed && <UpgradeCard tier={entitlement.requiredPlan} toolName={tab === 'report' ? 'Encryption report' : 'Security policies'} className="mb-6" />}
      {loadError && tab !== 'report' && (
        <Notice tone="error" className="mb-6">
          Could not load policies: {loadError}{' '}
          <button type="button" className="font-medium underline" onClick={() => void reload()}>
            Retry
          </button>
        </Notice>
      )}

      {tab === 'policies' && <PolicyList policies={policies} reload={reload} onApply={openApply} />}
      {tab === 'apply' && (policies ? <ApplyPanel policies={policies} policyId={applyId} onPolicyChange={setApplyId} onApplied={() => void reload()} /> : <Skeleton className="h-64 w-full" />)}
      {tab === 'report' && <EncryptionReportPanel />}
    </div>
  )
}

/* ---------------------------------------------------------------- list */

function summary(p: Policy): string[] {
  const s = p.settings
  const out = [`Print: ${PRINT_LABELS[s.permissions.print] ?? s.permissions.print}`, `Changes: ${MODIFY_LABELS[s.permissions.modify] ?? s.permissions.modify}`]
  out.push(s.permissions.copy ? 'Copying allowed' : 'No copying')
  if (!s.permissions.accessibility) out.push('No screen readers')
  return out
}

function PolicyList({ policies, reload, onApply }: { policies: Policy[] | null; reload: () => Promise<void>; onApply: (p: Policy) => void }) {
  const [editing, setEditing] = useState<Policy | null>(null)
  const [template, setTemplate] = useState<Policy | null>(null)
  const [dialogOpen, setDialogOpen] = useState(false)
  const [deleting, setDeleting] = useState<Policy | null>(null)
  const [exporting, setExporting] = useState<Policy | null>(null)
  const [history, setHistory] = useState<Policy | null>(null)
  const [importOpen, setImportOpen] = useState(false)
  const [busyId, setBusyId] = useState<string | null>(null)
  const [warnings, setWarnings] = useState<string[]>([])

  const names = useMemo(() => new Set((policies ?? []).map((p) => p.name.toLowerCase())), [policies])
  const builtins = (policies ?? []).filter((p) => p.builtin)
  const mine = (policies ?? []).filter((p) => !p.builtin)

  const openNew = (tpl: Policy | null = null) => {
    setEditing(null)
    setTemplate(tpl)
    setDialogOpen(true)
  }
  const openEdit = (p: Policy) => {
    setEditing(p)
    setTemplate(null)
    setDialogOpen(true)
  }

  const duplicate = async (p: Policy) => {
    setBusyId(p.id)
    try {
      const res = await duplicatePolicy(p, names)
      toast.success('Policy duplicated', res.policy.name)
      setWarnings(res.warnings ?? [])
      await reload()
    } catch (e) {
      toast.error('Could not duplicate the policy', message(e))
    } finally {
      setBusyId(null)
    }
  }

  const remove = async (p: Policy) => {
    try {
      await deletePolicy(p.id)
      toast.success('Policy deleted', p.name)
      await reload()
    } catch (e) {
      toast.error('Could not delete the policy', message(e))
    } finally {
      setDeleting(null)
    }
  }

  const card = (p: Policy) => (
    <li key={p.id}>
      <Card padding="md" className="flex h-full flex-col">
        <div className="mb-2 flex items-start gap-3">
          <span className="grid size-9 shrink-0 place-items-center rounded-lg bg-surface-2 text-muted">{p.kind === 'certificate' ? <FileKey size={18} aria-hidden="true" /> : <KeyRound size={18} aria-hidden="true" />}</span>
          <div className="min-w-0 flex-1">
            <h3 className="truncate font-semibold" title={p.name}>
              {p.name}
            </h3>
            <div className="mt-1 flex flex-wrap gap-1.5">
              <Badge tone={p.kind === 'certificate' ? 'info' : 'neutral'}>{p.kind === 'certificate' ? 'Certificate' : p.kind === 'folio' ? 'Folio managed' : 'Password'}</Badge>
              {p.builtin && <Badge tone="brand">Built-in</Badge>}
              <Badge>{p.settings.encryption.toUpperCase()}</Badge>
            </div>
          </div>
        </div>
        {p.description && <p className="mb-2 line-clamp-3 text-sm text-muted">{p.description}</p>}
        <ul className="mb-3 space-y-0.5 text-xs text-muted">
          {summary(p).map((x) => (
            <li key={x}>{x}</li>
          ))}
          {p.kind === 'certificate' && <li>{p.settings.recipients.length ? `${p.settings.recipients.length} recipient${p.settings.recipients.length === 1 ? '' : 's'}` : 'Recipients added when applied'}</li>}
          {p.kind !== 'certificate' && (p.settings.has_user_password || p.settings.has_owner_password) && (
            <li>Stored: {[p.settings.has_user_password && 'open password', p.settings.has_owner_password && 'permissions password'].filter(Boolean).join(', ')}</li>
          )}
          {!p.settings.encrypt_metadata && <li>Metadata left readable</li>}
          {!p.builtin && <li>Applied {p.applied_count} time{p.applied_count === 1 ? '' : 's'}{p.last_applied_at ? `, last ${fmtDate(p.last_applied_at)}` : ''}</li>}
        </ul>
        <div className="mt-auto flex flex-wrap gap-1.5 border-t border-border pt-3">
          <Button size="xs" leftIcon={<ShieldCheck />} onClick={() => onApply(p)}>
            Apply
          </Button>
          {p.builtin ? (
            <Button size="xs" variant="secondary" leftIcon={<Pencil />} onClick={() => openNew(p)}>
              Customize
            </Button>
          ) : (
            <Button size="xs" variant="secondary" leftIcon={<Pencil />} onClick={() => openEdit(p)}>
              Edit
            </Button>
          )}
          <Button size="xs" variant="ghost" leftIcon={<CopyPlus />} loading={busyId === p.id} onClick={() => void duplicate(p)} aria-label={`Duplicate ${p.name}`}>
            Duplicate
          </Button>
          <Button size="xs" variant="ghost" leftIcon={<Download />} onClick={() => setExporting(p)} aria-label={`Export ${p.name}`}>
            Export
          </Button>
          {!p.builtin && (
            <>
              <Button size="xs" variant="ghost" leftIcon={<ScrollText />} onClick={() => setHistory(p)} aria-label={`History of ${p.name}`}>
                History
              </Button>
              <Button size="xs" variant="ghost" className="text-red-600 hover:text-red-700 dark:text-red-400" leftIcon={<Trash2 />} onClick={() => setDeleting(p)} aria-label={`Delete ${p.name}`}>
                Delete
              </Button>
            </>
          )}
        </div>
      </Card>
    </li>
  )

  return (
    <div className="space-y-8">
      <Warnings items={warnings} />
      <section aria-labelledby="my-policies">
        <div className="mb-3 flex flex-wrap items-center gap-2">
          <h2 id="my-policies" className="mr-auto text-lg font-semibold tracking-tight">
            Your policies
          </h2>
          <Button size="sm" variant="secondary" leftIcon={<Upload />} onClick={() => setImportOpen(true)}>
            Import JSON
          </Button>
          <Button size="sm" leftIcon={<Plus />} onClick={() => openNew()}>
            New policy
          </Button>
        </div>
        {policies === null ? (
          <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-3">
            {[0, 1, 2].map((i) => (
              <Skeleton key={i} className="h-48 w-full rounded-2xl" />
            ))}
          </div>
        ) : mine.length ? (
          <ul className="grid gap-4 sm:grid-cols-2 lg:grid-cols-3">{mine.map(card)}</ul>
        ) : (
          <Card padding="none">
            <EmptyState
              icon={<ShieldEllipsis />}
              title="No policies of your own yet"
              description="Create one from scratch, customize a built-in policy below, or import a policy file exported from Folio."
              action={
                <Button size="sm" leftIcon={<Plus />} onClick={() => openNew()}>
                  New policy
                </Button>
              }
            />
          </Card>
        )}
      </section>

      <section aria-labelledby="builtin-policies">
        <h2 id="builtin-policies" className="mb-3 text-lg font-semibold tracking-tight">
          Built-in policies
        </h2>
        {policies === null ? <Skeleton className="h-40 w-full rounded-2xl" /> : <ul className="grid gap-4 sm:grid-cols-2 lg:grid-cols-3">{builtins.map(card)}</ul>}
      </section>

      <PolicyDialog
        open={dialogOpen}
        onClose={() => setDialogOpen(false)}
        policy={editing}
        template={template}
        onSaved={(p, w) => {
          setDialogOpen(false)
          setWarnings(w)
          toast.success(editing ? 'Policy saved' : 'Policy created', p.name)
          void reload()
        }}
      />

      <Dialog open={!!deleting} onClose={() => setDeleting(null)} size="sm" title="Delete policy?" description={deleting ? `“${deleting.name}” and its stored passwords will be removed. Files already protected stay protected.` : undefined}>
        <div className="flex justify-end gap-2 px-5 py-4">
          <Button variant="ghost" onClick={() => setDeleting(null)}>
            Cancel
          </Button>
          <Button variant="danger" onClick={() => deleting && void remove(deleting)} data-autofocus>
            Delete
          </Button>
        </div>
      </Dialog>

      <ExportDialog policy={exporting} onClose={() => setExporting(null)} />
      <ImportDialog
        open={importOpen}
        onClose={() => setImportOpen(false)}
        onImported={(p, w) => {
          setImportOpen(false)
          setWarnings(w)
          toast.success('Policy imported', p.name)
          void reload()
        }}
      />
      <HistoryDialog policy={history} onClose={() => setHistory(null)} />
    </div>
  )
}

/* ---------------------------------------------------------------- export / import / history */

function ExportDialog({ policy, onClose }: { policy: Policy | null; onClose: () => void }) {
  return (
    <Dialog open={!!policy} onClose={onClose} size="sm" title="Export policy" description="Download the policy as a JSON file you can import into another Folio installation.">
      {policy && <ExportBody policy={policy} onClose={onClose} />}
    </Dialog>
  )
}

/* Dialog children mount on open, so each opening starts from fresh state. */
function ExportBody({ policy, onClose }: { policy: Policy; onClose: () => void }) {
  const [withPasswords, setWithPasswords] = useState(false)
  const [busy, setBusy] = useState(false)
  const hasPasswords = policy.settings.has_owner_password || policy.settings.has_user_password

  const run = async () => {
    setBusy(true)
    try {
      const res = await exportPolicy(policy.id, withPasswords && hasPasswords)
      if (res.outputs[0]) triggerDownload(res.outputs[0])
      for (const w of res.warnings) toast.info(w)
      onClose()
    } catch (e) {
      toast.error('Export failed', message(e))
    } finally {
      setBusy(false)
    }
  }

  return (
    <>
      <div className="space-y-4 px-5 py-4">
        {hasPasswords ? (
          <Check checked={withPasswords} onChange={setWithPasswords} label="Include stored passwords" help="The file will contain them in clear text. Keep it safe." />
        ) : (
          <p className="text-sm text-muted">This policy has no stored passwords. Certificate recipients are included.</p>
        )}
        <div className="flex justify-end gap-2">
          <Button variant="ghost" onClick={onClose}>
            Cancel
          </Button>
          <Button leftIcon={<Download />} loading={busy} onClick={() => void run()}>
            Download JSON
          </Button>
        </div>
      </div>
    </>
  )
}

function ImportDialog({ open, onClose, onImported }: { open: boolean; onClose: () => void; onImported: (p: Policy, warnings: string[]) => void }) {
  return (
    <Dialog open={open} onClose={onClose} title="Import a policy" description="Choose a .folio-policy.json file exported from Folio.">
      <ImportBody onClose={onClose} onImported={onImported} />
    </Dialog>
  )
}

function ImportBody({ onClose, onImported }: { onClose: () => void; onImported: (p: Policy, warnings: string[]) => void }) {
  const [payload, setPayload] = useState<Record<string, unknown> | null>(null)
  const [fileName, setFileName] = useState('')
  const [name, setName] = useState('')
  const [userPw, setUserPw] = useState('')
  const [ownerPw, setOwnerPw] = useState('')
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const input = useRef<HTMLInputElement>(null)

  const pick = async (f: File | undefined) => {
    if (!f) return
    setError(null)
    try {
      const data = JSON.parse(await readLocalText(f)) as unknown
      if (!data || typeof data !== 'object' || Array.isArray(data) || !('settings' in data) || !('kind' in data)) throw new Error('This is not a Folio security policy file.')
      const obj = data as Record<string, unknown>
      setPayload(obj)
      setFileName(f.name)
      setName(typeof obj.name === 'string' ? obj.name : '')
    } catch (e) {
      setPayload(null)
      setError(e instanceof SyntaxError ? 'The file is not valid JSON.' : message(e))
    } finally {
      if (input.current) input.current.value = ''
    }
  }

  const run = async () => {
    if (!payload) return
    setBusy(true)
    setError(null)
    try {
      const res = await importPolicy({ policy: payload, name: name.trim() || undefined, user_password: userPw || undefined, owner_password: ownerPw || undefined })
      onImported(res.policy, res.warnings ?? [])
    } catch (e) {
      setError(message(e))
    } finally {
      setBusy(false)
    }
  }

  const isPassword = payload && payload.kind !== 'certificate'

  return (
    <div className="space-y-4 px-5 py-4">
        <input ref={input} type="file" accept=".json,application/json" className="sr-only" tabIndex={-1} aria-hidden="true" onChange={(e) => void pick(e.target.files?.[0])} />
        <Button variant="secondary" leftIcon={<FileBraces />} onClick={() => input.current?.click()} data-autofocus>
          {fileName || 'Choose JSON file'}
        </Button>
        {payload && (
          <>
            <Field label="Name">
              <input className={inputCls} value={name} onChange={(e) => setName(e.target.value)} maxLength={120} />
            </Field>
            {isPassword && (
              <div className="grid gap-3 sm:grid-cols-2">
                <Field label="Open password (optional)">
                  <input type="password" autoComplete="new-password" className={inputCls} value={userPw} onChange={(e) => setUserPw(e.target.value)} maxLength={128} />
                </Field>
                <Field label="Permissions password (optional)">
                  <input type="password" autoComplete="new-password" className={inputCls} value={ownerPw} onChange={(e) => setOwnerPw(e.target.value)} maxLength={128} />
                </Field>
                <p className="text-xs text-muted sm:col-span-2">Override the passwords in the file, or supply them when the export left them out.</p>
              </div>
            )}
            {payload.kind && (
              <p className="text-sm text-muted">
                Type: <strong className="text-fg">{String(payload.kind)}</strong>
                {typeof (payload.settings as { encryption?: unknown })?.encryption === 'string' && <> · {ENCRYPTION_LABELS[(payload.settings as { encryption: string }).encryption] ?? ''}</>}
              </p>
            )}
          </>
        )}
        {error && <Notice tone="error">{error}</Notice>}
        <div className="flex justify-end gap-2">
          <Button variant="ghost" onClick={onClose}>
            Cancel
          </Button>
          <Button leftIcon={<Upload />} loading={busy} disabled={!payload} onClick={() => void run()}>
            Import
          </Button>
        </div>
    </div>
  )
}

function HistoryDialog({ policy, onClose }: { policy: Policy | null; onClose: () => void }) {
  return (
    <Dialog open={!!policy} onClose={onClose} size="lg" title={policy ? `History: ${policy.name}` : 'History'} description="Documents protected with this policy, newest first. The SHA-256 identifies each protected output.">
      {policy && <HistoryBody policy={policy} />}
    </Dialog>
  )
}

function HistoryBody({ policy }: { policy: Policy }) {
  const [rows, setRows] = useState<AuditEntry[] | null>(null)
  const [error, setError] = useState<string | null>(null)
  useEffect(() => {
    let alive = true
    policyAudit(policy.id).then(
      (r) => alive && setRows(r.applications),
      (e: unknown) => alive && setError(message(e)),
    )
    return () => {
      alive = false
    }
  }, [policy])

  return (
    <div className="max-h-[60vh] overflow-y-auto px-5 py-4">
        {error ? (
          <Notice tone="error">{error}</Notice>
        ) : rows === null ? (
          <div className="space-y-2">
            <Skeleton className="h-5 w-full" />
            <Skeleton className="h-5 w-5/6" />
          </div>
        ) : rows.length ? (
          <table className="w-full text-left text-sm">
            <thead className="text-xs text-muted">
              <tr>
                <th scope="col" className="py-1.5 pr-3 font-medium">Document</th>
                <th scope="col" className="py-1.5 pr-3 font-medium">Applied</th>
                <th scope="col" className="hidden py-1.5 font-medium sm:table-cell">SHA-256</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-border">
              {rows.map((r, i) => (
                <tr key={i}>
                  <td className="max-w-[14rem] truncate py-1.5 pr-3" title={r.document}>
                    {r.document}
                  </td>
                  <td className="py-1.5 pr-3 whitespace-nowrap text-muted">{fmtDate(r.applied_at, true)}</td>
                  <td className="hidden max-w-[12rem] truncate py-1.5 font-mono text-xs text-muted sm:table-cell" title={r.sha256}>
                    {r.sha256}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        ) : (
          <EmptyState compact icon={<ScrollText />} title="Not applied yet" />
        )}
    </div>
  )
}

