/**
 * Security policies: list (built-in + yours), create / edit / duplicate / delete, export and
 * import JSON, apply to many files, view a policy's history and read a PDF's encryption report.
 */
import { useCallback, useEffect, useRef, useState } from 'react'
import { useLocation } from 'react-router-dom'
import { Ban, Building2, CopyPlus, Download, FileBraces, ScrollText, KeyRound, FileKey, Pencil, Plus, RotateCcw, ShieldCheck, ShieldEllipsis, ShieldQuestionMark, Trash2, Upload } from 'lucide-react'
import { useEntitlement } from '../../../lib/auth'
import UpgradeCard from '../../../components/UpgradeCard'
import { Badge, Button, Card, Dialog, EmptyState, Segmented, Skeleton, toast } from '../../../components/ui'
import ApplyPanel from './ApplyPanel'
import EncryptionReportPanel from './EncryptionReportPanel'
import PolicyDialog from './PolicyDialog'
import { deletePolicy, duplicateToMine, exportPolicy, importPolicy, issuedDocuments, listPolicies, policyAudit, policyDocuments, revokeDocument, unrevokeDocument, updatePolicyAccess, type AuditEntry, type DocState, type ExpiryAction, type Policy, type PolicyEvent, type RegistryDocument } from './policiesApi'
import { Check, Field, Notice, PageHeader, Warnings } from './shared'
import { ENCRYPTION_LABELS, MODIFY_LABELS, PRINT_LABELS, accStyle, fmtDate, inputCls, message, readLocalText, triggerDownload } from './sharedUtils'
import { translate, useT } from '../../../lib/i18n'

type Tab = 'policies' | 'apply' | 'report'

function initialTab(path: string): Tab {
  if (path.endsWith('apply-security-policy')) return 'apply'
  if (path.endsWith('encryption-report')) return 'report'
  return 'policies'
}

export default function SecurityPoliciesPage() {
  const t = useT()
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
      <PageHeader icon={<ShieldEllipsis size={30} aria-hidden="true" />} title={t('policies.securityPoliciesPage.securityPolicies')}>
        {t('policies.securityPoliciesPage.savePasswordsPermissionsAndCertificate')}
      </PageHeader>

      <Segmented<Tab>
        className="mb-6"
        aria-label={t('common.section')}
        value={tab}
        onChange={setTab}
        options={[
          { value: 'policies', label: t('policies.securityPoliciesPage.policies'), icon: <ShieldEllipsis size={15} aria-hidden="true" /> },
          { value: 'apply', label: t('policies.securityPoliciesPage.applyToFiles'), icon: <ShieldCheck size={15} aria-hidden="true" /> },
          { value: 'report', label: t('policies.securityPoliciesPage.encryptionReport'), icon: <ShieldQuestionMark size={15} aria-hidden="true" /> },
        ]}
      />

      {!entitlement.allowed && <UpgradeCard tier={entitlement.requiredPlan} toolName={tab === 'report' ? 'Encryption report' : 'Security policies'} className="mb-6" />}
      {loadError && tab !== 'report' && (
        <Notice tone="error" className="mb-6">
          {t('policies.securityPoliciesPage.couldNotLoadPoliciesLoaderror', { loadError })}
          <button type="button" className="font-medium underline" onClick={() => void reload()}>
            {t('common.retry')}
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
  const t = useT()
  const [editing, setEditing] = useState<Policy | null>(null)
  const [template, setTemplate] = useState<Policy | null>(null)
  const [dialogOpen, setDialogOpen] = useState(false)
  const [deleting, setDeleting] = useState<Policy | null>(null)
  const [exporting, setExporting] = useState<Policy | null>(null)
  const [history, setHistory] = useState<Policy | null>(null)
  const [importOpen, setImportOpen] = useState(false)
  const [busyId, setBusyId] = useState<string | null>(null)
  const [warnings, setWarnings] = useState<string[]>([])

  const builtins = (policies ?? []).filter((p) => p.builtin)
  const mine = (policies ?? []).filter((p) => !p.builtin && !p.readonly)
  const sharedWithMe = (policies ?? []).filter((p) => p.readonly)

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
      const res = await duplicateToMine(p.id)
      toast.success(p.readonly ? t('policies.securityPoliciesPage.copiedToYourPolicies') : t('policies.securityPoliciesPage.policyDuplicated'), res.policy.name)
      setWarnings(res.warnings ?? [])
      await reload()
    } catch (e) {
      toast.error(t('policies.securityPoliciesPage.couldNotDuplicateThePolicy'), message(e))
    } finally {
      setBusyId(null)
    }
  }

  const remove = async (p: Policy) => {
    try {
      await deletePolicy(p.id)
      toast.success(t('policies.securityPoliciesPage.policyDeleted'), p.name)
      await reload()
    } catch (e) {
      toast.error(t('policies.securityPoliciesPage.couldNotDeleteThePolicy'), message(e))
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
              <Badge tone={p.kind === 'certificate' ? 'info' : 'neutral'}>{p.kind === 'certificate' ? t('policies.securityPoliciesPage.certificate') : p.kind === 'folio' ? t('policies.securityPoliciesPage.folioManaged') : t('common.password')}</Badge>
              {p.builtin && <Badge tone="brand">{t('common.builtIn')}</Badge>}
              {p.shared && (
                <Badge tone="accent">
                  <Building2 size={11} aria-hidden="true" /> {p.shared.org_name}
                </Badge>
              )}
              <Badge>{p.settings.encryption.toUpperCase()}</Badge>
            </div>
          </div>
        </div>
        {p.description && <p className="mb-2 line-clamp-3 text-sm text-muted">{p.description}</p>}
        <ul className="mb-3 space-y-0.5 text-xs text-muted">
          {summary(p).map((x) => (
            <li key={x}>{x}</li>
          ))}
          {p.kind === 'certificate' && <li>{p.settings.recipients.length ? t('policies.securityPoliciesPage.lengthRecipientValue', { length: p.settings.recipients.length, value: p.settings.recipients.length === 1 ? '' : 's' }) : t('policies.securityPoliciesPage.recipientsAddedWhenApplied')}</li>}
          {p.kind !== 'certificate' && (p.settings.has_user_password || p.settings.has_owner_password) && (
            <li>{t('policies.securityPoliciesPage.stored')} {[p.settings.has_user_password && 'open password', p.settings.has_owner_password && 'permissions password'].filter(Boolean).join(', ')}</li>
          )}
          {!p.settings.encrypt_metadata && <li>{t('policies.securityPoliciesPage.metadataLeftReadable')}</li>}
          {p.kind === 'folio' && <li>{p.settings.expires_at ? t('policies.securityPoliciesPage.expiresDateValue', { date: fmtDate(p.settings.expires_at, true), value: p.settings.expiry_action === 'read_only' ? t('policies.securityPoliciesPage.thenViewOnly') : '' }) : t('policies.securityPoliciesPage.noExpiry')}</li>}
          {p.kind === 'folio' && !!p.settings.allowed_users?.length && <li>{t('policies.securityPoliciesPage.lengthNamedReaderValue', { length: p.settings.allowed_users.length, value: p.settings.allowed_users.length === 1 ? '' : 's' })}</li>}
          {p.readonly && <li>{t('policies.securityPoliciesPage.sharedWithYourOrganizationRead')}</li>}
          {!p.builtin && <li>{t('policies.securityPoliciesPage.appliedAppliedCountTimeValue', { applied_count: p.applied_count, value: p.applied_count === 1 ? '' : 's' })}{p.last_applied_at ? t('policies.securityPoliciesPage.lastDate', { date: fmtDate(p.last_applied_at) }) : ''}</li>}
        </ul>
        <div className="mt-auto flex flex-wrap gap-1.5 border-t border-border pt-3">
          <Button size="xs" leftIcon={<ShieldCheck />} onClick={() => onApply(p)}>
            {t('common.apply')}
          </Button>
          {p.readonly ? null : p.builtin ? (
            <Button size="xs" variant="secondary" leftIcon={<Pencil />} onClick={() => openNew(p)}>
              {t('policies.securityPoliciesPage.customize')}
            </Button>
          ) : (
            <Button size="xs" variant="secondary" leftIcon={<Pencil />} onClick={() => openEdit(p)}>
              {t('common.edit')}
            </Button>
          )}
          <Button size="xs" variant={p.readonly ? 'secondary' : 'ghost'} leftIcon={<CopyPlus />} loading={busyId === p.id} onClick={() => void duplicate(p)} aria-label={p.readonly ? t('policies.securityPoliciesPage.duplicateNameToYourPolicies', { name: p.name }) : t('policies.securityPoliciesPage.duplicateName', { name: p.name })}>
            {p.readonly ? t('common.duplicateToMine') : t('common.duplicate')}
          </Button>
          {!p.readonly && (
            <Button size="xs" variant="ghost" leftIcon={<Download />} onClick={() => setExporting(p)} aria-label={t('policies.securityPoliciesPage.exportName', { name: p.name })}>
              {t('common.export')}
            </Button>
          )}
          {!p.builtin && !p.readonly && (
            <>
              <Button size="xs" variant="ghost" leftIcon={<ScrollText />} onClick={() => setHistory(p)} aria-label={t('policies.securityPoliciesPage.historyOfName', { name: p.name })}>
                {t('policies.securityPoliciesPage.history')}
              </Button>
              <Button size="xs" variant="ghost" className="text-red-600 hover:text-red-700 dark:text-red-400" leftIcon={<Trash2 />} onClick={() => setDeleting(p)} aria-label={t('policies.securityPoliciesPage.deleteName', { name: p.name })}>
                {t('common.delete')}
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
            {t('policies.securityPoliciesPage.yourPolicies')}
          </h2>
          <Button size="sm" variant="secondary" leftIcon={<Upload />} onClick={() => setImportOpen(true)}>
            {t('policies.securityPoliciesPage.importJson')}
          </Button>
          <Button size="sm" leftIcon={<Plus />} onClick={() => openNew()}>
            {t('policies.securityPoliciesPage.newPolicy')}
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
              title={t('policies.securityPoliciesPage.noPoliciesOfYourOwn')}
              description={t('policies.securityPoliciesPage.createOneFromScratchCustomize')}
              action={
                <Button size="sm" leftIcon={<Plus />} onClick={() => openNew()}>
                  {t('policies.securityPoliciesPage.newPolicy')}
                </Button>
              }
            />
          </Card>
        )}
      </section>

      {sharedWithMe.length > 0 && (
        <section aria-labelledby="shared-policies">
          <h2 id="shared-policies" className="mb-1 text-lg font-semibold tracking-tight">
            {t('policies.securityPoliciesPage.sharedWithYourOrganization')}
          </h2>
          <p className="mb-3 text-sm text-muted">{t('policies.securityPoliciesPage.yourTeamAdminsShareThese')}</p>
          <ul className="grid gap-4 sm:grid-cols-2 lg:grid-cols-3">{sharedWithMe.map(card)}</ul>
          {sharedWithMe.some((p) => p.kind === 'folio') && (
            <Card padding="md" className="mt-4">
              <h3 className="text-sm font-semibold">{t('policies.securityPoliciesPage.documentsYouIssuedUnderShared')}</h3>
              <p className="mb-3 mt-0.5 text-xs text-muted">
                {t('policies.securityPoliciesPage.thePolicyOwnerAlsoSees')}
              </p>
              <DocumentsTab policy={null} />
            </Card>
          )}
        </section>
      )}

      <section aria-labelledby="builtin-policies">
        <h2 id="builtin-policies" className="mb-3 text-lg font-semibold tracking-tight">
          {t('policies.securityPoliciesPage.builtInPolicies')}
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
          toast.success(editing ? t('policies.securityPoliciesPage.policySaved') : t('policies.securityPoliciesPage.policyCreated'), p.name)
          void reload()
        }}
      />

      <Dialog open={!!deleting} onClose={() => setDeleting(null)} size="sm" title={t('policies.securityPoliciesPage.deletePolicy')} description={deleting ? t('policies.securityPoliciesPage.nameAndItsStoredPasswords', { name: deleting.name }) : undefined}>
        <div className="flex justify-end gap-2 px-5 py-4">
          <Button variant="ghost" onClick={() => setDeleting(null)}>
            {t('common.cancel')}
          </Button>
          <Button variant="danger" onClick={() => deleting && void remove(deleting)} data-autofocus>
            {t('common.delete')}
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
          toast.success(t('policies.securityPoliciesPage.policyImported'), p.name)
          void reload()
        }}
      />
      <HistoryDialog policy={history} onClose={() => setHistory(null)} onChanged={() => void reload()} />
    </div>
  )
}

/* ---------------------------------------------------------------- export / import / history */

function ExportDialog({ policy, onClose }: { policy: Policy | null; onClose: () => void }) {
  const t = useT()
  return (
    <Dialog open={!!policy} onClose={onClose} size="sm" title={t('policies.securityPoliciesPage.exportPolicy')} description={t('policies.securityPoliciesPage.downloadThePolicyAsA')}>
      {policy && <ExportBody policy={policy} onClose={onClose} />}
    </Dialog>
  )
}

/* Dialog children mount on open, so each opening starts from fresh state. */
function ExportBody({ policy, onClose }: { policy: Policy; onClose: () => void }) {
  const t = useT()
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
      toast.error(t('common.exportFailed'), message(e))
    } finally {
      setBusy(false)
    }
  }

  return (
    <>
      <div className="space-y-4 px-5 py-4">
        {hasPasswords ? (
          <Check checked={withPasswords} onChange={setWithPasswords} label={t('policies.securityPoliciesPage.includeStoredPasswords')} help={t('policies.securityPoliciesPage.theFileWillContainThem')} />
        ) : (
          <p className="text-sm text-muted">{t('policies.securityPoliciesPage.thisPolicyHasNoStored')}</p>
        )}
        <div className="flex justify-end gap-2">
          <Button variant="ghost" onClick={onClose}>
            {t('common.cancel')}
          </Button>
          <Button leftIcon={<Download />} loading={busy} onClick={() => void run()}>
            {t('policies.securityPoliciesPage.downloadJson')}
          </Button>
        </div>
      </div>
    </>
  )
}

function ImportDialog({ open, onClose, onImported }: { open: boolean; onClose: () => void; onImported: (p: Policy, warnings: string[]) => void }) {
  const t = useT()
  return (
    <Dialog open={open} onClose={onClose} title={t('policies.securityPoliciesPage.importAPolicy')} description={t('policies.securityPoliciesPage.chooseAFolioPolicyJson')}>
      <ImportBody onClose={onClose} onImported={onImported} />
    </Dialog>
  )
}

function ImportBody({ onClose, onImported }: { onClose: () => void; onImported: (p: Policy, warnings: string[]) => void }) {
  const t = useT()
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
      if (!data || typeof data !== 'object' || Array.isArray(data) || !('settings' in data) || !('kind' in data)) throw new Error(t('policies.securityPoliciesPage.thisIsNotAFolio'))
      const obj = data as Record<string, unknown>
      setPayload(obj)
      setFileName(f.name)
      setName(typeof obj.name === 'string' ? obj.name : '')
    } catch (e) {
      setPayload(null)
      setError(e instanceof SyntaxError ? t('policies.securityPoliciesPage.theFileIsNotValid') : message(e))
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
          {fileName || t('policies.securityPoliciesPage.chooseJsonFile')}
        </Button>
        {payload && (
          <>
            <Field label={t('common.name')}>
              <input className={inputCls} value={name} onChange={(e) => setName(e.target.value)} maxLength={120} />
            </Field>
            {isPassword && (
              <div className="grid gap-3 sm:grid-cols-2">
                <Field label={t('common.openPasswordOptional')}>
                  <input type="password" autoComplete="new-password" className={inputCls} value={userPw} onChange={(e) => setUserPw(e.target.value)} maxLength={128} />
                </Field>
                <Field label={t('policies.securityPoliciesPage.permissionsPasswordOptional')}>
                  <input type="password" autoComplete="new-password" className={inputCls} value={ownerPw} onChange={(e) => setOwnerPw(e.target.value)} maxLength={128} />
                </Field>
                <p className="text-xs text-muted sm:col-span-2">{t('policies.securityPoliciesPage.overrideThePasswordsInThe')}</p>
              </div>
            )}
            {payload.kind && (
              <p className="text-sm text-muted">
                {t('policies.securityPoliciesPage.type')} <strong className="text-fg">{String(payload.kind)}</strong>
                {typeof (payload.settings as { encryption?: unknown })?.encryption === 'string' && <> · {ENCRYPTION_LABELS[(payload.settings as { encryption: string }).encryption] ?? ''}</>}
              </p>
            )}
          </>
        )}
        {error && <Notice tone="error">{error}</Notice>}
        <div className="flex justify-end gap-2">
          <Button variant="ghost" onClick={onClose}>
            {t('common.cancel')}
          </Button>
          <Button leftIcon={<Upload />} loading={busy} disabled={!payload} onClick={() => void run()}>
            {t('common.import')}
          </Button>
        </div>
    </div>
  )
}

function HistoryDialog({ policy, onClose, onChanged }: { policy: Policy | null; onClose: () => void; onChanged: () => void }) {
  const t = useT()
  return (
    <Dialog
      open={!!policy}
      onClose={onClose}
      size="lg"
      title={policy ? t('policies.securityPoliciesPage.auditName', { name: policy.name }) : t('policies.securityPoliciesPage.audit')}
      description={policy?.kind === 'folio' ? t('policies.securityPoliciesPage.documentsProtectedWithThisPolicy') : t('policies.securityPoliciesPage.documentsProtectedWithThisPolicy2')}
    >
      {policy && <AuditBody policy={policy} onChanged={onChanged} />}
    </Dialog>
  )
}

type AuditTab = 'documents' | 'access' | 'applications' | 'events'

function AuditBody({ policy, onChanged }: { policy: Policy; onChanged: () => void }) {
  const t = useT()
  const managed = policy.kind === 'folio'
  const [tab, setTab] = useState<AuditTab>(managed ? 'documents' : 'applications')
  return (
    <div className="px-5 py-4">
      {managed && (
        <Segmented<AuditTab>
          className="mb-4"
          aria-label={t('policies.securityPoliciesPage.auditSection')}
          value={tab}
          onChange={setTab}
          options={[
            { value: 'documents', label: t('common.documents') },
            { value: 'access', label: t('policies.securityPoliciesPage.access') },
            { value: 'applications', label: t('policies.securityPoliciesPage.applied') },
            { value: 'events', label: t('policies.securityPoliciesPage.events') },
          ]}
        />
      )}
      {managed && (tab === 'documents' || tab === 'access') && (
        <Notice tone="info" className="mb-4">
          {t('policies.securityPoliciesPage.folioChecksExpiryNamedReaders')}
        </Notice>
      )}
      <div className="max-h-[55vh] overflow-y-auto">
        {tab === 'documents' && <DocumentsTab policy={policy} />}
        {tab === 'access' && <AccessTab policy={policy} onChanged={onChanged} />}
        {tab === 'applications' && <ApplicationsTab policy={policy} />}
        {tab === 'events' && <EventsTab policy={policy} />}
      </div>
    </div>
  )
}

const STATE_TONE: Record<DocState, 'success' | 'warning' | 'danger' | 'neutral'> = { ok: 'success', expired: 'warning', revoked: 'danger', forbidden: 'neutral' }
const STATE_LABEL: Record<DocState, string> = { get ok() { return translate('common.active') }, get expired() { return translate('common.expired') }, get revoked() { return translate('policies.securityPoliciesPage.revoked') }, get forbidden() { return translate('policies.securityPoliciesPage.restricted') } }

function DocumentsTab({ policy }: { policy: Policy | null }) {
  const t = useT()
  const [rows, setRows] = useState<RegistryDocument[] | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState<string | null>(null)
  const [confirm, setConfirm] = useState<RegistryDocument | null>(null)
  const [reason, setReason] = useState('')
  const [filter, setFilter] = useState('')
  const load = useCallback(() => {
    const req = policy ? policyDocuments(policy.id) : issuedDocuments()
    req.then(
      (r) => {
        setRows(r.documents)
        setError(null)
      },
      (e: unknown) => setError(message(e)),
    )
  }, [policy])
  useEffect(() => load(), [load])

  const toggle = async (d: RegistryDocument, revoke: boolean) => {
    setBusy(d.doc_id)
    try {
      const res = revoke ? await revokeDocument(d.doc_id, reason.trim()) : await unrevokeDocument(d.doc_id)
      setRows((rs) => rs && rs.map((x) => (x.doc_id === d.doc_id ? res.document : x)))
      toast.success(revoke ? t('policies.securityPoliciesPage.accessRevoked') : t('policies.securityPoliciesPage.accessRestored'), d.document)
    } catch (e) {
      toast.error(revoke ? t('common.couldNotRevoke') : t('policies.securityPoliciesPage.couldNotRestoreAccess'), message(e))
    } finally {
      setBusy(null)
      setConfirm(null)
      setReason('')
    }
  }

  if (error) {
    return (
      <Notice tone="error">
        {error}{' '}
        <button type="button" className="font-medium underline" onClick={load}>
          {t('common.retry')}
        </button>
      </Notice>
    )
  }
  if (rows === null) {
    return (
      <div className="space-y-2">
        <Skeleton className="h-10 w-full" />
        <Skeleton className="h-10 w-5/6" />
      </div>
    )
  }
  if (!rows.length)
    return policy ? (
      <EmptyState compact icon={<ScrollText />} title={t('policies.securityPoliciesPage.noDocumentsYet')} description={t('policies.securityPoliciesPage.applyThisPolicyToA')} />
    ) : (
      <p className="text-sm text-muted">{t('policies.securityPoliciesPage.youHaveNotIssuedDocuments')}</p>
    )
  const q = filter.trim().toLowerCase()
  const shown = q ? rows.filter((r) => r.document.toLowerCase().includes(q) || r.recipients.some((x) => x.includes(q))) : rows
  return (
    <div className="space-y-3">
      {rows.length > 6 && <input type="search" className={inputCls} placeholder={t('policies.securityPoliciesPage.filterByDocumentOrReader')} aria-label={t('policies.securityPoliciesPage.filterDocuments')} value={filter} onChange={(e) => setFilter(e.target.value)} />}
      <ul className="divide-y divide-border rounded-xl border border-border">
        {shown.map((d) => (
          <li key={d.doc_id} className="flex flex-wrap items-center gap-x-3 gap-y-1 px-3 py-2.5 text-sm">
            <div className="min-w-0 flex-1">
              <p className="truncate font-medium" title={d.document}>
                {d.document || t('common.untitled')}
              </p>
              <p className="truncate text-xs text-muted">
                {t('policies.securityPoliciesPage.issuedDate', { date: fmtDate(d.created_at, true) })}
                {d.effective_expires_at ? t('policies.securityPoliciesPage.expiresDate', { date: fmtDate(d.effective_expires_at, true) }) : ''}
                {d.recipients.length ? t('policies.securityPoliciesPage.forRecipients', { recipients: d.recipients.join(', ') }) : ''}
                {t('policies.securityPoliciesPage.openedCheckCountTimeValue', { check_count: d.check_count, value: d.check_count === 1 ? '' : 's' })}
                {d.revoked_reason ? ` · ${d.revoked_reason}` : ''}
                {!policy && d.policy ? t('policies.securityPoliciesPage.policyPolicy', { policy: d.policy }) : ''}
              </p>
            </div>
            <Badge tone={STATE_TONE[d.state]}>{STATE_LABEL[d.state]}</Badge>
            {d.revoked_at ? (
              <Button size="xs" variant="secondary" leftIcon={<RotateCcw />} loading={busy === d.doc_id} onClick={() => void toggle(d, false)} aria-label={t('policies.securityPoliciesPage.restoreAccessToDocument', { document: d.document })}>
                {t('common.restore')}
              </Button>
            ) : (
              <Button size="xs" variant="ghost" className="text-red-600 hover:text-red-700 dark:text-red-400" leftIcon={<Ban />} loading={busy === d.doc_id} onClick={() => setConfirm(d)} aria-label={t('policies.securityPoliciesPage.revokeDocument', { document: d.document })}>
                {t('common.revoke')}
              </Button>
            )}
          </li>
        ))}
      </ul>
      {confirm && (
        <Card padding="md" className="border-red-300 dark:border-red-500/40" role="alertdialog" aria-label={t('policies.securityPoliciesPage.revokeDocument2', { document: confirm.document })}>
          <p className="mb-2 text-sm font-medium">{t('policies.securityPoliciesPage.revokeDocument3', { document: confirm.document })}</p>
          <p className="mb-3 text-xs text-muted">{t('policies.securityPoliciesPage.folioWillRefuseToOpen')}</p>
          <Field label={t('policies.securityPoliciesPage.reasonOptionalKeptInThe')}>
            <input className={inputCls} value={reason} onChange={(e) => setReason(e.target.value)} maxLength={500} data-autofocus />
          </Field>
          <div className="mt-3 flex justify-end gap-2">
            <Button size="sm" variant="ghost" onClick={() => setConfirm(null)}>
              {t('common.cancel')}
            </Button>
            <Button size="sm" variant="danger" loading={busy === confirm.doc_id} onClick={() => void toggle(confirm, true)}>
              {t('policies.securityPoliciesPage.revokeAccess')}
            </Button>
          </div>
        </Card>
      )}
    </div>
  )
}

/** ISO -> value for <input type="datetime-local"> (local time). */
function toLocalInput(iso: string | null | undefined): string {
  if (!iso) return ''
  const d = new Date(iso)
  if (Number.isNaN(d.getTime())) return ''
  const pad = (n: number) => String(n).padStart(2, '0')
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}T${pad(d.getHours())}:${pad(d.getMinutes())}`
}

function AccessTab({ policy, onChanged }: { policy: Policy; onChanged: () => void }) {
  const t = useT()
  const [expires, setExpires] = useState(toLocalInput(policy.settings.expires_at))
  const [action, setAction] = useState<ExpiryAction>(policy.settings.expiry_action ?? 'block')
  const [readers, setReaders] = useState((policy.settings.allowed_users ?? []).join('\n'))
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const save = async () => {
    setBusy(true)
    setError(null)
    try {
      const list = readers
        .split(/[\s,;]+/)
        .map((x) => x.trim())
        .filter(Boolean)
      await updatePolicyAccess(policy.id, { expires_at: expires ? new Date(expires).toISOString() : null, expiry_action: action, allowed_users: list })
      toast.success(t('policies.securityPoliciesPage.accessSettingsSaved'), t('policies.securityPoliciesPage.theyApplyToEveryCopy'))
      onChanged()
    } catch (e) {
      setError(message(e))
    } finally {
      setBusy(false)
    }
  }
  return (
    <div className="space-y-4">
      <div className="grid gap-3 sm:grid-cols-2">
        <Field label={t('common.expires')} help={t('policies.securityPoliciesPage.leaveEmptyForNoExpiry')}>
          <input type="datetime-local" className={inputCls} value={expires} onChange={(e) => setExpires(e.target.value)} />
        </Field>
        <Field label={t('policies.securityPoliciesPage.afterExpiry')}>
          <select className={inputCls} value={action} onChange={(e) => setAction(e.target.value as ExpiryAction)}>
            <option value="block">{t('policies.securityPoliciesPage.refuseToOpen')}</option>
            <option value="read_only">{t('policies.securityPoliciesPage.openReadOnly')}</option>
          </select>
        </Field>
      </div>
      <Field label={t('policies.securityPoliciesPage.allowedReaders')} help={t('policies.securityPoliciesPage.eMailAddressesOnePer')}>
        <textarea className={clsxInput} rows={4} value={readers} onChange={(e) => setReaders(e.target.value)} placeholder="ana@example.com" />
      </Field>
      {error && <Notice tone="error">{error}</Notice>}
      <div className="flex justify-end">
        <Button loading={busy} onClick={() => void save()}>
          {t('policies.securityPoliciesPage.saveAccessSettings')}
        </Button>
      </div>
    </div>
  )
}

const clsxInput = `${inputCls} h-auto py-2 font-mono text-xs`

function ApplicationsTab({ policy }: { policy: Policy }) {
  const t = useT()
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

  return error ? (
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
          <th scope="col" className="py-1.5 pr-3 font-medium">{t('common.document')}</th>
          <th scope="col" className="py-1.5 pr-3 font-medium">{t('policies.securityPoliciesPage.applied')}</th>
          <th scope="col" className="hidden py-1.5 font-medium sm:table-cell">{t('policies.securityPoliciesPage.sha256')}</th>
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
    <EmptyState compact icon={<ScrollText />} title={t('policies.securityPoliciesPage.notAppliedYet')} />
  )
}

const EVENT_LABEL: Record<string, string> = { get issued() { return translate('policies.securityPoliciesPage.issued') }, get revoked() { return translate('policies.securityPoliciesPage.revoked') }, get unrevoked() { return translate('policies.securityPoliciesPage.accessRestored') }, get denied() { return translate('policies.securityPoliciesPage.openRefused') } }

function EventsTab({ policy }: { policy: Policy }) {
  const t = useT()
  const [rows, setRows] = useState<PolicyEvent[] | null>(null)
  const [error, setError] = useState<string | null>(null)
  useEffect(() => {
    let alive = true
    policyAudit(policy.id).then(
      (r) => alive && setRows(r.events ?? []),
      (e: unknown) => alive && setError(message(e)),
    )
    return () => {
      alive = false
    }
  }, [policy])
  if (error) return <Notice tone="error">{error}</Notice>
  if (rows === null) return <Skeleton className="h-20 w-full" />
  if (!rows.length) return <EmptyState compact icon={<ScrollText />} title={t('policies.securityPoliciesPage.noEventsYet')} />
  return (
    <ol className="space-y-1.5 text-sm">
      {rows.map((e, i) => (
        <li key={i} className="flex flex-wrap items-baseline gap-x-2">
          <span className="w-36 shrink-0 text-xs whitespace-nowrap text-muted">{fmtDate(e.at, true)}</span>
          <span className="font-medium">{EVENT_LABEL[e.action] ?? e.action}</span>
          <span className="min-w-0 truncate text-muted">
            {[e.actor, e.detail].filter(Boolean).join(' · ')}
          </span>
        </li>
      ))}
    </ol>
  )
}
