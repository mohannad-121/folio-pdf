import { useCallback, useEffect, useState, type CSSProperties, type FormEvent, type ReactNode } from 'react'
import { Link, useLocation } from 'react-router-dom'
import { ChevronRight, Copy, Download, Fingerprint, IdCard, KeyRound, Plus, Search, Server, Star, Trash2, Upload } from 'lucide-react'
import clsx from 'clsx'
import { ApiError, downloadUrl, uploadFiles, type FileOut } from '../../../lib/api'
import { useEntitlement } from '../../../lib/auth'
import { CATEGORY_LABELS } from '../../../lib/tools'
import { categoryAccent } from '../../../lib/theme'
import UpgradeCard from '../../../components/UpgradeCard'
import { Badge, Button, Card, CardHeader, Dialog, EmptyState, Segmented, Skeleton, Switch, toast } from '../../../components/ui'
import {
  changeIdPassword,
  deleteDirectory,
  deleteId,
  deleteTrusted,
  directoryResults,
  exportId,
  exportTrusted,
  flagsOf,
  generateId,
  importFromDirectory,
  importId,
  importTrusted,
  listDirectories,
  listIds,
  listTrusted,
  saveDirectory,
  searchDirectory,
  setDefaultId,
  updateTrust,
  type CertDirectory,
  type DigitalId,
  type DirectoryBody,
  type DirectoryResult,
  type GenerateBody,
  type IdListing,
  type TrustedCert,
  type TrustFlags,
} from './certApi'
import { translate, useT } from '../../../lib/i18n'

type Tab = 'ids' | 'trust' | 'dirs'

const TAB_TOOL: Record<Tab, [string, string]> = {
  ids: ['digital-ids', 'Digital ID store'],
  trust: ['trust-store', 'Trusted identities'],
  dirs: ['cert-directories', 'Directory servers'],
}

const MIN_PASSWORD = 6

const message = (e: unknown) => (e instanceof ApiError || e instanceof Error ? e.message : String(e))

const inputCls =
  'w-full rounded-lg border border-border-strong bg-surface px-3 py-2 text-sm text-fg shadow-[0_1px_2px_rgb(15_23_42/0.04)] focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-brand-500'

const fmtDate = (iso: string | null | undefined) => {
  if (!iso) return '—'
  const d = new Date(iso)
  return Number.isNaN(d.getTime()) ? '—' : d.toLocaleDateString(undefined, { year: 'numeric', month: 'short', day: 'numeric' })
}

function Field({ label, help, children }: { label: string; help?: string; children: ReactNode }) {
  return (
    <label className="block text-sm">
      <span className="mb-1 block font-medium">{label}</span>
      {children}
      {help && <span className="mt-1 block text-xs text-muted">{help}</span>}
    </label>
  )
}

function Downloads({ files }: { files: FileOut[] }) {
  if (!files.length) return null
  return (
    <ul className="mt-3 space-y-1.5">
      {files.map((f) => (
        <li key={f.file_id}>
          <a href={downloadUrl(f)} download={f.name} className="inline-flex items-center gap-1.5 text-sm font-medium text-brand-600 hover:underline dark:text-brand-300">
            <Download size={14} aria-hidden="true" />
            {f.name}
          </a>
        </li>
      ))}
    </ul>
  )
}

function Fingerprint64({ value }: { value: string }) {
  return <code className="block truncate font-mono text-[11px] text-muted" title={value}>{value}</code>
}

export default function CertificatesPage() {
  const t = useT()
  const location = useLocation()
  const [tab, setTab] = useState<Tab>(() => {
    const q = new URLSearchParams(location.search).get('tab')
    if (q === 'directories') return 'dirs'
    return location.pathname.endsWith('trust-store') || q === 'trust' ? 'trust' : 'ids'
  })
  const entitlement = useEntitlement(TAB_TOOL[tab][0])
  const acc = categoryAccent('forms-sign')

  return (
    <div className="mx-auto max-w-6xl px-4 py-8" style={acc.style as CSSProperties}>
      <header className="card-wash-strong relative mb-8 overflow-hidden rounded-3xl border border-border bg-surface p-6 shadow-card sm:p-8">
        <nav aria-label={t('common.breadcrumb')} className="relative mb-4 flex items-center gap-1 text-xs text-muted">
          <Link to="/" className="rounded transition hover:text-fg">
            {t('common.allTools')}
          </Link>
          <ChevronRight size={12} aria-hidden="true" />
          <Link to="/#cat-forms-sign" className={clsx('rounded font-medium transition hover:underline', acc.text)}>
            {CATEGORY_LABELS['forms-sign']}
          </Link>
        </nav>
        <div className="relative flex items-start gap-4 sm:gap-5">
          <span className={clsx('grid size-14 shrink-0 place-items-center rounded-2xl sm:size-16', acc.tile)}>
            {tab === 'ids' ? <IdCard size={30} aria-hidden="true" /> : tab === 'dirs' ? <Server size={30} aria-hidden="true" /> : <Fingerprint size={30} aria-hidden="true" />}
          </span>
          <div className="min-w-0">
            <h1 className="text-title text-[1.75rem] sm:text-4xl">{t('certificates.certificatesPage.digitalIdsTrustedIdentities')}</h1>
            <p className="mt-2 max-w-[62ch] text-[15px] leading-relaxed text-pretty text-muted">
              {t('certificates.certificatesPage.keepTheCertificatesYouSign')}
              <Link to="/tools/sign-pro" className={clsx('font-medium hover:underline', acc.text)}>
                {t('certificates.certificatesPage.signWithCertificate')}
              </Link>
              ,{' '}
              <Link to="/tools/certify-pdf" className={clsx('font-medium hover:underline', acc.text)}>
                {t('certificates.certificatesPage.certifyPdf')}
              </Link> {t('certificates.certificatesPage.and')}
              <Link to="/tools/electronic-seal" className={clsx('font-medium hover:underline', acc.text)}>
                {t('certificates.certificatesPage.electronicSeal')}
              </Link>
              .
            </p>
          </div>
        </div>
      </header>

      <Segmented<Tab>
        className="mb-6"
        aria-label={t('common.section')}
        value={tab}
        onChange={setTab}
        options={[
          { value: 'ids', label: t('certificates.certificatesPage.myDigitalIds'), icon: <IdCard size={15} aria-hidden="true" /> },
          { value: 'trust', label: t('certificates.certificatesPage.trustedIdentities'), icon: <Fingerprint size={15} aria-hidden="true" /> },
          { value: 'dirs', label: t('certificates.certificatesPage.directoryServers'), icon: <Server size={15} aria-hidden="true" /> },
        ]}
      />

      {!entitlement.allowed && <UpgradeCard tier={entitlement.requiredPlan} toolName={TAB_TOOL[tab][1]} className="mb-6" />}

      {tab === 'ids' ? <IdsTab /> : tab === 'trust' ? <TrustTab /> : <DirectoriesTab />}
    </div>
  )
}

/* ---------------------------------------------------------------- digital IDs */

function IdsTab() {
  const t = useT()
  const [listing, setListing] = useState<IdListing | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [creating, setCreating] = useState(false)
  const [importing, setImporting] = useState(false)
  const [exporting, setExporting] = useState<DigitalId | null>(null)
  const [rekeying, setRekeying] = useState<DigitalId | null>(null)
  const [deleting, setDeleting] = useState<DigitalId | null>(null)
  const [created, setCreated] = useState<FileOut[]>([])

  const reload = useCallback(async () => {
    try {
      setListing(await listIds())
      setError(null)
    } catch (e) {
      setError(message(e))
    }
  }, [])
  useEffect(() => {
    let alive = true
    listIds().then(
      (l) => alive && setListing(l),
      (e: unknown) => alive && setError(message(e)),
    )
    return () => {
      alive = false
    }
  }, [])

  const makeDefault = async (d: DigitalId) => {
    try {
      await setDefaultId(d.id)
      toast.success(t('certificates.certificatesPage.defaultDigitalIdChanged'), d.name)
      await reload()
    } catch (e) {
      toast.error(t('certificates.certificatesPage.couldNotChangeTheDefault'), message(e))
    }
  }
  const remove = async (d: DigitalId) => {
    try {
      await deleteId(d.id)
      toast.success(t('certificates.certificatesPage.digitalIdDeleted'), d.name)
      await reload()
    } catch (e) {
      toast.error(t('certificates.certificatesPage.couldNotDeleteTheDigital'), message(e))
    } finally {
      setDeleting(null)
    }
  }

  return (
    <div className="space-y-6">
      {listing?.store_warning && (
        <div role="alert" className="rounded-xl border border-amber-300 bg-amber-50 px-4 py-3 text-sm text-amber-900 dark:border-amber-500/40 dark:bg-amber-500/10 dark:text-amber-200">
          {listing.store_warning}
        </div>
      )}
      <Card padding="lg">
        <CardHeader
          title={t('certificates.certificatesPage.yourDigitalIds')}
          description={t('certificates.certificatesPage.eachIdIsKeptEncrypted')}
          action={
            <div className="flex flex-wrap gap-2">
              <Button size="sm" variant="secondary" leftIcon={<Upload size={14} />} onClick={() => setImporting(true)}>
                {t('certificates.certificatesPage.importP12')}
              </Button>
              <Button size="sm" leftIcon={<Plus size={14} />} onClick={() => setCreating(true)}>
                {t('certificates.certificatesPage.createId')}
              </Button>
            </div>
          }
        />
        <div className="mt-5">
          {error ? (
            <p className="text-sm text-red-600 dark:text-red-400">{error}</p>
          ) : !listing ? (
            <div className="space-y-3">
              <Skeleton className="h-20" />
              <Skeleton className="h-20" />
            </div>
          ) : listing.ids.length === 0 ? (
            <EmptyState icon={<IdCard />} title={t('certificates.certificatesPage.noDigitalIdsYet')} description={t('certificates.certificatesPage.createASelfSignedId')} />
          ) : (
            <ul className="divide-y divide-border">
              {listing.ids.map((d) => (
                <li key={d.id} className="flex flex-col gap-3 py-4 sm:flex-row sm:items-start sm:justify-between">
                  <div className="min-w-0 space-y-1">
                    <div className="flex flex-wrap items-center gap-2">
                      <span className="font-semibold">{d.name}</span>
                      {d.is_default && <Badge tone="brand">{t('common.default')}</Badge>}
                      {d.expired ? <Badge tone="danger">{t('common.expired')}</Badge> : <Badge tone="success">{t('certificates.certificatesPage.validUntilDate', { date: fmtDate(d.not_after) })}</Badge>}
                      <Badge>{d.self_signed ? t('certificates.certificatesPage.selfSigned') : t('certificates.certificatesPage.chainOfChainLength', { chain_length: d.chain_length })}</Badge>
                      <Badge>{d.key_type}</Badge>
                    </div>
                    <p className="truncate text-sm text-muted" title={d.subject}>
                      {d.subject}
                    </p>
                    <p className="truncate text-xs text-muted" title={d.issuer}>
                      {t('certificates.certificatesPage.issuedByIssuerSourceDate', { issuer: d.issuer, source: d.source, date: fmtDate(d.created_at), date2: fmtDate(d.last_used_at) })}
                    </p>
                    <Fingerprint64 value={d.fingerprint} />
                    <p className="flex items-center gap-1.5 text-xs text-muted">
                      <span>{t('certificates.certificatesPage.idForTheSigningTools')}</span>
                      <code className="font-mono text-fg">{d.id}</code>
                      <button
                        type="button"
                        className="rounded p-0.5 hover:bg-surface-2 hover:text-fg"
                        aria-label={t('certificates.certificatesPage.copyId')}
                        onClick={() =>
                          void navigator.clipboard.writeText(d.id).then(
                            () => toast.success(t('certificates.certificatesPage.idCopied'), t('certificates.certificatesPage.pasteItIntoStoredDigital')),
                            () => toast.error(t('certificates.certificatesPage.couldNotCopyTheId')),
                          )
                        }
                      >
                        <Copy size={12} aria-hidden="true" />
                      </button>
                    </p>
                  </div>
                  <div className="flex shrink-0 flex-wrap gap-1.5">
                    {!d.is_default && (
                      <Button size="xs" variant="ghost" leftIcon={<Star size={13} />} onClick={() => void makeDefault(d)}>
                        {t('certificates.certificatesPage.makeDefault')}
                      </Button>
                    )}
                    <Button size="xs" variant="ghost" leftIcon={<Download size={13} />} onClick={() => setExporting(d)}>
                      {t('common.export')}
                    </Button>
                    <Button size="xs" variant="ghost" leftIcon={<KeyRound size={13} />} onClick={() => setRekeying(d)}>
                      {t('common.password')}
                    </Button>
                    <Button size="xs" variant="ghost" leftIcon={<Trash2 size={13} />} onClick={() => setDeleting(d)} aria-label={t('certificates.certificatesPage.deleteName', { name: d.name })}>
                      {t('common.delete')}
                    </Button>
                  </div>
                </li>
              ))}
            </ul>
          )}
          {created.length > 0 && (
            <div className="mt-4 rounded-xl border border-border bg-surface-2 p-4 text-sm">
              <p className="font-medium">{t('certificates.certificatesPage.yourNewDigitalIdFiles')}</p>
              <p className="text-muted">{t('certificates.certificatesPage.keepTheP12SafeSend')}</p>
              <Downloads files={created} />
            </div>
          )}
        </div>
      </Card>

      <CreateIdDialog
        open={creating}
        onClose={() => setCreating(false)}
        onDone={async (files) => {
          setCreated(files)
          setCreating(false)
          await reload()
        }}
      />
      <ImportIdDialog
        open={importing}
        onClose={() => setImporting(false)}
        onDone={async () => {
          setImporting(false)
          await reload()
        }}
      />
      <ExportIdDialog ident={exporting} onClose={() => setExporting(null)} />
      <PasswordDialog ident={rekeying} onClose={() => setRekeying(null)} />
      <Dialog open={!!deleting} onClose={() => setDeleting(null)} title={t('certificates.certificatesPage.deleteDigitalId')} description={deleting ? t('certificates.certificatesPage.nameIsRemovedFromThe', { name: deleting.name }) : undefined} size="sm">
        <div className="flex justify-end gap-2">
          <Button variant="secondary" onClick={() => setDeleting(null)}>
            {t('common.cancel')}
          </Button>
          <Button variant="danger" onClick={() => deleting && void remove(deleting)}>
            {t('common.delete')}
          </Button>
        </div>
      </Dialog>
    </div>
  )
}

const EMPTY_GEN: GenerateBody = { name: '', common_name: '', org: '', org_unit: '', email: '', country: '', days: 1095, key: 'rsa-2048', with_ca: true, password: '', make_default: false }

function CreateIdDialog({ open, onClose, onDone }: { open: boolean; onClose: () => void; onDone: (files: FileOut[]) => Promise<void> }) {
  const t = useT()
  const [form, setForm] = useState<GenerateBody>(EMPTY_GEN)
  const [confirm, setConfirm] = useState('')
  const [busy, setBusy] = useState(false)
  const set = <K extends keyof GenerateBody>(k: K, v: GenerateBody[K]) => setForm((f) => ({ ...f, [k]: v }))
  const mismatch = confirm.length > 0 && confirm !== form.password

  const submit = async (e: FormEvent) => {
    e.preventDefault()
    if (form.password.length < MIN_PASSWORD || form.password !== confirm) return
    setBusy(true)
    try {
      const res = await generateId({ ...form, country: form.country?.trim().toUpperCase() || undefined })
      toast.success(t('certificates.certificatesPage.digitalIdCreated'), form.common_name)
      setForm(EMPTY_GEN)
      setConfirm('')
      await onDone(res.outputs)
    } catch (err) {
      toast.error(t('certificates.certificatesPage.couldNotCreateTheDigital'), message(err))
    } finally {
      setBusy(false)
    }
  }

  return (
    <Dialog open={open} onClose={onClose} title={t('certificates.certificatesPage.createADigitalId')} description={t('certificates.certificatesPage.aNewKeyPairAnd')} size="lg">
      <form onSubmit={submit} className="space-y-4">
        <div className="grid gap-4 sm:grid-cols-2">
          <Field label={t('certificates.certificatesPage.nameCommonName')}>
            <input className={inputCls} required maxLength={64} value={form.common_name} onChange={(e) => set('common_name', e.target.value)} placeholder={t('certificates.certificatesPage.adaLovelace')} />
          </Field>
          <Field label={t('common.email')}>
            <input className={inputCls} type="email" value={form.email} onChange={(e) => set('email', e.target.value)} placeholder="ada@example.com" />
          </Field>
          <Field label={t('certificates.certificatesPage.organisation')}>
            <input className={inputCls} value={form.org} onChange={(e) => set('org', e.target.value)} placeholder={t('certificates.certificatesPage.analyticalEnginesLtd')} />
          </Field>
          <Field label={t('certificates.certificatesPage.department')}>
            <input className={inputCls} value={form.org_unit} onChange={(e) => set('org_unit', e.target.value)} placeholder={t('certificates.certificatesPage.finance')} />
          </Field>
          <Field label={t('certificates.certificatesPage.country')} help={t('certificates.certificatesPage.twoLetterCodeEG')}>
            <input className={inputCls} maxLength={2} value={form.country} onChange={(e) => set('country', e.target.value)} placeholder="GB" />
          </Field>
          <Field label={t('certificates.certificatesPage.validForDays')}>
            <input className={inputCls} type="number" min={1} max={7300} value={form.days} onChange={(e) => set('days', Number(e.target.value) || 1)} />
          </Field>
          <Field label={t('certificates.certificatesPage.key')}>
            <select className={inputCls} value={form.key} onChange={(e) => set('key', e.target.value as GenerateBody['key'])}>
              <option value="rsa-2048">{t('certificates.certificatesPage.rsa2048MostCompatible')}</option>
              <option value="rsa-3072">{t('certificates.certificatesPage.rsa3072')}</option>
              <option value="ec-p256">{t('certificates.certificatesPage.ecdsaP256')}</option>
            </select>
          </Field>
          <Field label={t('certificates.certificatesPage.labelInYourStore')} help={t('certificates.certificatesPage.defaultsToTheName')}>
            <input className={inputCls} maxLength={120} value={form.name} onChange={(e) => set('name', e.target.value)} />
          </Field>
          <Field label={t('common.password')} help={t('certificates.certificatesPage.atLeastMinPasswordCharacters', { MIN_PASSWORD })}>
            <input className={inputCls} type="password" autoComplete="new-password" required minLength={MIN_PASSWORD} value={form.password} onChange={(e) => set('password', e.target.value)} />
          </Field>
          <Field label={t('certificates.certificatesPage.confirmPassword')}>
            <input className={clsx(inputCls, mismatch && 'border-red-500')} type="password" autoComplete="new-password" required value={confirm} onChange={(e) => setConfirm(e.target.value)} aria-invalid={mismatch} />
            {mismatch && <span className="mt-1 block text-xs text-red-600 dark:text-red-400">{t('certificates.certificatesPage.passwordsDoNotMatch')}</span>}
          </Field>
        </div>
        <div className="space-y-3">
          <Switch checked={form.with_ca} onChange={(v) => set('with_ca', v)} label={t('certificates.certificatesPage.issueFromAPrivateCa')} description={t('certificates.certificatesPage.createsACaCertificateCer')} />
          <Switch checked={form.make_default} onChange={(v) => set('make_default', v)} label={t('certificates.certificatesPage.makeThisMyDefaultId')} />
        </div>
        <div className="flex justify-end gap-2">
          <Button type="button" variant="secondary" onClick={onClose}>
            {t('common.cancel')}
          </Button>
          <Button type="submit" loading={busy} disabled={!form.common_name.trim() || form.password.length < MIN_PASSWORD || form.password !== confirm}>
            {t('certificates.certificatesPage.createDigitalId')}
          </Button>
        </div>
      </form>
    </Dialog>
  )
}

function ImportIdDialog({ open, onClose, onDone }: { open: boolean; onClose: () => void; onDone: () => Promise<void> }) {
  const t = useT()
  const [file, setFile] = useState<File | null>(null)
  const [name, setName] = useState('')
  const [password, setPassword] = useState('')
  const [makeDefault, setMakeDefault] = useState(false)
  const [busy, setBusy] = useState(false)

  const submit = async (e: FormEvent) => {
    e.preventDefault()
    if (!file) return
    setBusy(true)
    try {
      const [up] = await uploadFiles([file])
      const res = await importId({ p12_file_id: up.file_id, name: name.trim() || undefined, password, make_default: makeDefault })
      toast.success(t('certificates.certificatesPage.digitalIdImported'), String(res.data.name ?? file.name))
      for (const w of res.warnings) toast.info(t('common.note'), w)
      setFile(null)
      setName('')
      setPassword('')
      await onDone()
    } catch (err) {
      toast.error(t('certificates.certificatesPage.couldNotImportTheDigital'), message(err))
    } finally {
      setBusy(false)
    }
  }

  return (
    <Dialog open={open} onClose={onClose} title={t('certificates.certificatesPage.importADigitalId')} description={t('certificates.certificatesPage.aPkcs12FileP12')}>
      <form onSubmit={submit} className="space-y-4">
        <Field label={t('certificates.certificatesPage.digitalIdFile')}>
          <input className={inputCls} type="file" accept=".p12,.pfx" required onChange={(e) => setFile(e.target.files?.[0] ?? null)} />
        </Field>
        <Field label={t('common.password')} help={t('certificates.certificatesPage.checkedNowToUnlockThe')}>
          <input className={inputCls} type="password" autoComplete="current-password" value={password} onChange={(e) => setPassword(e.target.value)} />
        </Field>
        <Field label={t('certificates.certificatesPage.labelOptional')}>
          <input className={inputCls} maxLength={120} value={name} onChange={(e) => setName(e.target.value)} placeholder={t('certificates.certificatesPage.workId')} />
        </Field>
        <Switch checked={makeDefault} onChange={setMakeDefault} label={t('certificates.certificatesPage.makeThisMyDefaultId')} />
        <div className="flex justify-end gap-2">
          <Button type="button" variant="secondary" onClick={onClose}>
            {t('common.cancel')}
          </Button>
          <Button type="submit" loading={busy} disabled={!file}>
            {t('common.import')}
          </Button>
        </div>
      </form>
    </Dialog>
  )
}

function ExportIdDialog({ ident, onClose }: { ident: DigitalId | null; onClose: () => void }) {
  const t = useT()
  const [password, setPassword] = useState('')
  const [format, setFormat] = useState<'p12' | 'cer' | 'pem'>('p12')
  const [newPassword, setNewPassword] = useState('')
  const [busy, setBusy] = useState(false)
  const [files, setFiles] = useState<FileOut[]>([])

  const close = () => {
    setPassword('')
    setNewPassword('')
    setFiles([])
    onClose()
  }
  const submit = async (e: FormEvent) => {
    e.preventDefault()
    if (!ident) return
    setBusy(true)
    try {
      const res = await exportId({ id: ident.id, password, format, new_password: format === 'p12' && newPassword ? newPassword : undefined })
      setFiles(res.outputs)
    } catch (err) {
      toast.error(t('certificates.certificatesPage.couldNotExport'), message(err))
    } finally {
      setBusy(false)
    }
  }

  return (
    <Dialog open={!!ident} onClose={close} title={t('certificates.certificatesPage.exportName', { name: ident?.name ?? '' })} description={t('certificates.certificatesPage.yourPasswordIsCheckedBefore')}>
      <form onSubmit={submit} className="space-y-4">
        <Field label={t('common.format')}>
          <select className={inputCls} value={format} onChange={(e) => setFormat(e.target.value as typeof format)}>
            <option value="p12">{t('certificates.certificatesPage.digitalIdWithPrivateKey')}</option>
            <option value="cer">{t('certificates.certificatesPage.certificateOnlyCerToShare')}</option>
            <option value="pem">{t('certificates.certificatesPage.certificateChainPem')}</option>
          </select>
        </Field>
        <Field label={t('certificates.certificatesPage.digitalIdPassword')}>
          <input className={inputCls} type="password" autoComplete="current-password" required value={password} onChange={(e) => setPassword(e.target.value)} />
        </Field>
        {format === 'p12' && (
          <Field label={t('certificates.certificatesPage.newPasswordForTheExported')} help={t('certificates.certificatesPage.atLeastMinPasswordCharacters2', { MIN_PASSWORD })}>
            <input className={inputCls} type="password" autoComplete="new-password" value={newPassword} onChange={(e) => setNewPassword(e.target.value)} />
          </Field>
        )}
        <Downloads files={files} />
        <div className="flex justify-end gap-2">
          <Button type="button" variant="secondary" onClick={close}>
            {t('common.close')}
          </Button>
          <Button type="submit" loading={busy} disabled={!password || (format === 'p12' && newPassword.length > 0 && newPassword.length < MIN_PASSWORD)}>
            {t('common.export')}
          </Button>
        </div>
      </form>
    </Dialog>
  )
}

function PasswordDialog({ ident, onClose }: { ident: DigitalId | null; onClose: () => void }) {
  const t = useT()
  const [current, setCurrent] = useState('')
  const [next, setNext] = useState('')
  const [confirm, setConfirm] = useState('')
  const [busy, setBusy] = useState(false)

  const close = () => {
    setCurrent('')
    setNext('')
    setConfirm('')
    onClose()
  }
  const submit = async (e: FormEvent) => {
    e.preventDefault()
    if (!ident || next !== confirm || next.length < MIN_PASSWORD) return
    setBusy(true)
    try {
      await changeIdPassword({ id: ident.id, password: current, new_password: next })
      toast.success(t('certificates.certificatesPage.passwordChanged'), ident.name)
      close()
    } catch (err) {
      toast.error(t('certificates.certificatesPage.couldNotChangeThePassword'), message(err))
    } finally {
      setBusy(false)
    }
  }

  return (
    <Dialog open={!!ident} onClose={close} title={t('certificates.certificatesPage.changePasswordName', { name: ident?.name ?? '' })} size="sm">
      <form onSubmit={submit} className="space-y-4">
        <Field label={t('certificates.certificatesPage.currentPassword')}>
          <input className={inputCls} type="password" autoComplete="current-password" required value={current} onChange={(e) => setCurrent(e.target.value)} />
        </Field>
        <Field label={t('common.newPassword')} help={t('certificates.certificatesPage.atLeastMinPasswordCharacters3', { MIN_PASSWORD })}>
          <input className={inputCls} type="password" autoComplete="new-password" required minLength={MIN_PASSWORD} value={next} onChange={(e) => setNext(e.target.value)} />
        </Field>
        <Field label={t('common.confirmNewPassword')}>
          <input className={inputCls} type="password" autoComplete="new-password" required value={confirm} onChange={(e) => setConfirm(e.target.value)} />
        </Field>
        <div className="flex justify-end gap-2">
          <Button type="button" variant="secondary" onClick={close}>
            {t('common.cancel')}
          </Button>
          <Button type="submit" loading={busy} disabled={!current || next.length < MIN_PASSWORD || next !== confirm}>
            {t('certificates.certificatesPage.changePassword')}
          </Button>
        </div>
      </form>
    </Dialog>
  )
}

/* ---------------------------------------------------------------- trusted identities */

const FLAG_LABELS: { key: keyof TrustFlags; label: string; description: string }[] = [
  { key: 'signatures', get label() { return translate('common.signatures') }, get description() { return translate('certificates.certificatesPage.approvalSignaturesByThisCertificate') } },
  { key: 'certified_documents', get label() { return translate('certificates.certificatesPage.certifiedDocuments') }, get description() { return translate('certificates.certificatesPage.certificationAuthorSignaturesAreTrusted') } },
  { key: 'dynamic_content', get label() { return translate('certificates.certificatesPage.dynamicContent') }, get description() { return translate('certificates.certificatesPage.recordedForCompatibilityWithAcrobat') } },
  { key: 'javascript', get label() { return translate('certificates.certificatesPage.embeddedJavascript') }, get description() { return translate('certificates.certificatesPage.recordedForCompatibilityWithAcrobat') } },
]

function TrustTab() {
  const t = useT()
  const [certs, setCerts] = useState<TrustedCert[] | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [adding, setAdding] = useState(false)
  const [deleting, setDeleting] = useState<TrustedCert | null>(null)
  const [exported, setExported] = useState<FileOut[]>([])
  const [busyExport, setBusyExport] = useState(false)

  const reload = useCallback(async () => {
    try {
      setCerts((await listTrusted()).certificates)
      setError(null)
    } catch (e) {
      setError(message(e))
    }
  }, [])
  useEffect(() => {
    let alive = true
    listTrusted().then(
      (r) => alive && setCerts(r.certificates),
      (e: unknown) => alive && setError(message(e)),
    )
    return () => {
      alive = false
    }
  }, [])

  const toggle = async (c: TrustedCert, key: keyof TrustFlags, value: boolean) => {
    const flags = { ...flagsOf(c), [key]: value }
    setCerts((list) => list?.map((x) => (x.id === c.id ? { ...x, [`trust_${key}`]: value } : x)) ?? null)
    try {
      await updateTrust(c.id, flags)
    } catch (e) {
      toast.error(t('certificates.certificatesPage.couldNotUpdateTrustSettings'), message(e))
      await reload()
    }
  }
  const remove = async (c: TrustedCert) => {
    try {
      await deleteTrusted(c.id)
      toast.success(t('certificates.certificatesPage.certificateRemoved'), c.common_name ?? c.subject)
      await reload()
    } catch (e) {
      toast.error(t('certificates.certificatesPage.couldNotRemoveTheCertificate'), message(e))
    } finally {
      setDeleting(null)
    }
  }
  const exportAll = async () => {
    setBusyExport(true)
    try {
      setExported((await exportTrusted()).outputs)
    } catch (e) {
      toast.error(t('certificates.certificatesPage.couldNotExport'), message(e))
    } finally {
      setBusyExport(false)
    }
  }

  return (
    <div className="space-y-6">
      <Card padding="lg">
        <CardHeader
          title={t('certificates.certificatesPage.trustedIdentities')}
          description={t('certificates.certificatesPage.signaturesThatChainToOne')}
          action={
            <div className="flex flex-wrap gap-2">
              <Button size="sm" variant="secondary" leftIcon={<Download size={14} />} loading={busyExport} disabled={!certs?.length} onClick={() => void exportAll()}>
                {t('certificates.certificatesPage.exportPem')}
              </Button>
              <Button size="sm" leftIcon={<Plus size={14} />} onClick={() => setAdding(true)}>
                {t('certificates.certificatesPage.addCertificate')}
              </Button>
            </div>
          }
        />
        <Downloads files={exported} />
        <div className="mt-5">
          {error ? (
            <p className="text-sm text-red-600 dark:text-red-400">{error}</p>
          ) : !certs ? (
            <div className="space-y-3">
              <Skeleton className="h-24" />
              <Skeleton className="h-24" />
            </div>
          ) : certs.length === 0 ? (
            <EmptyState icon={<Fingerprint />} title={t('certificates.certificatesPage.noTrustedCertificates')} description={t('certificates.certificatesPage.addACerPemOr')} />
          ) : (
            <ul className="divide-y divide-border">
              {certs.map((c) => (
                <li key={c.id} className="space-y-3 py-4">
                  <div className="flex flex-col gap-2 sm:flex-row sm:items-start sm:justify-between">
                    <div className="min-w-0 space-y-1">
                      <div className="flex flex-wrap items-center gap-2">
                        <span className="font-semibold">{c.common_name ?? c.subject}</span>
                        {c.is_ca && <Badge tone="info">{t('certificates.certificatesPage.ca')}</Badge>}
                        {c.expired ? <Badge tone="danger">{t('common.expired')}</Badge> : <Badge tone="success">{t('certificates.certificatesPage.validUntilDate', { date: fmtDate(c.not_after) })}</Badge>}
                      </div>
                      <p className="truncate text-sm text-muted" title={c.subject}>
                        {c.subject}
                      </p>
                      <p className="truncate text-xs text-muted" title={c.issuer}>
                        {t('certificates.certificatesPage.issuedByIssuerFromSource', { issuer: c.issuer, source: c.source })}
                      </p>
                      <Fingerprint64 value={c.fingerprint} />
                    </div>
                    <Button size="xs" variant="ghost" leftIcon={<Trash2 size={13} />} onClick={() => setDeleting(c)} aria-label={t('certificates.certificatesPage.removeCommonName', { common_name: c.common_name ?? c.subject })}>
                      {t('common.remove')}
                    </Button>
                  </div>
                  <div className="grid gap-2 sm:grid-cols-2">
                    {FLAG_LABELS.map((f) => (
                      <Switch key={f.key} size="sm" checked={flagsOf(c)[f.key]} onChange={(v) => void toggle(c, f.key, v)} label={f.label} />
                    ))}
                  </div>
                </li>
              ))}
            </ul>
          )}
        </div>
      </Card>

      <AddTrustDialog
        open={adding}
        onClose={() => setAdding(false)}
        onDone={async () => {
          setAdding(false)
          await reload()
        }}
      />
      <Dialog open={!!deleting} onClose={() => setDeleting(null)} title={t('certificates.certificatesPage.removeTrustedCertificate')} description={t('certificates.certificatesPage.signaturesThatChainOnlyTo')} size="sm">
        <div className="flex justify-end gap-2">
          <Button variant="secondary" onClick={() => setDeleting(null)}>
            {t('common.cancel')}
          </Button>
          <Button variant="danger" onClick={() => deleting && void remove(deleting)}>
            {t('common.remove')}
          </Button>
        </div>
      </Dialog>
    </div>
  )
}

function AddTrustDialog({ open, onClose, onDone }: { open: boolean; onClose: () => void; onDone: () => Promise<void> }) {
  const t = useT()
  const [file, setFile] = useState<File | null>(null)
  const [flags, setFlags] = useState<TrustFlags>({ signatures: true, certified_documents: false, dynamic_content: false, javascript: false })
  const [includeChain, setIncludeChain] = useState(false)
  const [password, setPassword] = useState('')
  const [busy, setBusy] = useState(false)
  const isPdf = !!file && file.name.toLowerCase().endsWith('.pdf')

  const submit = async (e: FormEvent) => {
    e.preventDefault()
    if (!file) return
    setBusy(true)
    try {
      const [up] = await uploadFiles([file])
      const res = await importTrusted({ file_id: up.file_id, include_chain: includeChain, password: password || undefined, trust: flags })
      const added = Number(res.data.count ?? 0)
      toast.success(added ? t('certificates.certificatesPage.addedAddedCertificateValue', { added, value: added === 1 ? '' : 's' }) : t('certificates.certificatesPage.alreadyTrusted'), file.name)
      for (const w of res.warnings) toast.info(t('common.note'), w)
      setFile(null)
      setPassword('')
      await onDone()
    } catch (err) {
      toast.error(t('certificates.certificatesPage.couldNotAddTheCertificate'), message(err))
    } finally {
      setBusy(false)
    }
  }

  return (
    <Dialog open={open} onClose={onClose} title={t('certificates.certificatesPage.addATrustedCertificate')} description={t('certificates.certificatesPage.aCertificateFileCerCrt')} size="lg">
      <form onSubmit={submit} className="space-y-4">
        <Field label={t('certificates.certificatesPage.certificateOrSignedPdf')}>
          <input className={inputCls} type="file" accept=".cer,.crt,.der,.pem,.p7b,.p7c,.pdf" required onChange={(e) => setFile(e.target.files?.[0] ?? null)} />
        </Field>
        {isPdf && (
          <>
            <Field label={t('certificates.certificatesPage.pdfPasswordIfEncrypted')}>
              <input className={inputCls} type="password" value={password} onChange={(e) => setPassword(e.target.value)} />
            </Field>
            <Switch checked={includeChain} onChange={setIncludeChain} label={t('certificates.certificatesPage.alsoTrustRootCertificatesEmbedded')} description={t('certificates.certificatesPage.onlyIfYouKnowThe')} />
          </>
        )}
        <fieldset className="space-y-3">
          <legend className="mb-1 text-sm font-medium">{t('certificates.certificatesPage.trustThisCertificateFor')}</legend>
          {FLAG_LABELS.map((f) => (
            <Switch key={f.key} checked={flags[f.key]} onChange={(v) => setFlags((x) => ({ ...x, [f.key]: v }))} label={f.label} description={f.description} />
          ))}
        </fieldset>
        <div className="flex justify-end gap-2">
          <Button type="button" variant="secondary" onClick={onClose}>
            {t('common.cancel')}
          </Button>
          <Button type="submit" loading={busy} disabled={!file}>
            {t('common.add2')}
          </Button>
        </div>
      </form>
    </Dialog>
  )
}

/* ---------------------------------------------------------------- directory servers */

const EMPTY_DIR: DirectoryBody = { name: '', host: '', port: null, base_dn: '', bind_dn: '', bind_password: '', use_ssl: true }

function DirectoriesTab() {
  const t = useT()
  const [dirs, setDirs] = useState<CertDirectory[] | null>(null)
  const [allowPrivate, setAllowPrivate] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [editing, setEditing] = useState<CertDirectory | 'new' | null>(null)
  const [deleting, setDeleting] = useState<CertDirectory | null>(null)
  const [dirId, setDirId] = useState('')
  const [query, setQuery] = useState('')
  const [searching, setSearching] = useState(false)
  const [results, setResults] = useState<DirectoryResult[] | null>(null)
  const [searchError, setSearchError] = useState<string | null>(null)
  const [importing, setImporting] = useState<string | null>(null)

  const apply = useCallback((r: { directories: CertDirectory[]; allow_private: boolean }) => {
    setDirs(r.directories)
    setAllowPrivate(r.allow_private)
    setDirId((cur) => (r.directories.some((d) => d.id === cur) ? cur : (r.directories[0]?.id ?? '')))
    setError(null)
  }, [])
  const reload = useCallback(async () => {
    try {
      apply(await listDirectories())
    } catch (e) {
      setError(message(e))
    }
  }, [apply])
  useEffect(() => {
    let alive = true
    listDirectories().then(
      (r) => alive && apply(r),
      (e: unknown) => alive && setError(message(e)),
    )
    return () => {
      alive = false
    }
  }, [apply])

  const search = async (e: FormEvent) => {
    e.preventDefault()
    const q = query.trim()
    if (!dirId || !q) return
    setSearching(true)
    setSearchError(null)
    try {
      setResults(directoryResults(await searchDirectory(dirId, q)))
    } catch (err) {
      setResults(null)
      setSearchError(message(err))
    } finally {
      setSearching(false)
    }
  }
  const trust = async (r: DirectoryResult) => {
    const c = r.certificate
    if (!c) return
    setImporting(c.fingerprint)
    try {
      const res = await importFromDirectory(dirId, c.fingerprint)
      toast.success(res.data.added ? t('certificates.certificatesPage.addedToTrustedIdentities') : t('certificates.certificatesPage.alreadyTrusted'), c.common_name ?? c.subject)
      for (const w of res.warnings) if (w !== 'Already trusted') toast.info(t('common.note'), w)
      setResults((list) => list?.map((x) => (x.certificate?.fingerprint === c.fingerprint ? { ...x, certificate: { ...c, trusted: true } } : x)) ?? null)
    } catch (err) {
      toast.error(t('certificates.certificatesPage.couldNotAddTheCertificate'), message(err))
    } finally {
      setImporting(null)
    }
  }
  const remove = async (d: CertDirectory) => {
    try {
      await deleteDirectory(d.id)
      toast.success(t('certificates.certificatesPage.directoryRemoved'), d.name)
      if (dirId === d.id) setResults(null)
      await reload()
    } catch (e) {
      toast.error(t('certificates.certificatesPage.couldNotRemoveTheDirectory'), message(e))
    } finally {
      setDeleting(null)
    }
  }

  return (
    <div className="space-y-6">
      <Card padding="lg">
        <CardHeader
          title={t('certificates.certificatesPage.directoryServers')}
          description={t('certificates.certificatesPage.ldapDirectoriesWhereYourOrganisation')}
          action={
            <Button size="sm" leftIcon={<Plus size={14} />} onClick={() => setEditing('new')}>
              {t('certificates.certificatesPage.addDirectory')}
            </Button>
          }
        />
        <div className="mt-5">
          {error ? (
            <p role="alert" className="text-sm text-red-600 dark:text-red-400">
              {error}
            </p>
          ) : !dirs ? (
            <Skeleton className="h-20" />
          ) : dirs.length === 0 ? (
            <EmptyState
              icon={<Server />}
              title={t('certificates.certificatesPage.noDirectoryServers')}
              description={t('certificates.certificatesPage.addYourOrganisationsLdapServer', { value: allowPrivate ? '' : t('certificates.certificatesPage.internalAddressesMustBeAllowed') })}
            />
          ) : (
            <ul className="divide-y divide-border">
              {dirs.map((d) => (
                <li key={d.id} className="flex flex-col gap-2 py-3 sm:flex-row sm:items-center sm:justify-between">
                  <div className="min-w-0 space-y-0.5">
                    <div className="flex flex-wrap items-center gap-2">
                      <span className="font-semibold">{d.name}</span>
                      {d.use_ssl ? <Badge tone="success">{t('certificates.certificatesPage.ldaps')}</Badge> : <Badge tone="warning">{t('certificates.certificatesPage.unencrypted')}</Badge>}
                      {d.bind_dn ? <Badge tone="neutral">{t('certificates.certificatesPage.authenticated')}</Badge> : <Badge tone="neutral">{t('certificates.certificatesPage.anonymous')}</Badge>}
                    </div>
                    <p className="truncate font-mono text-xs text-muted">
                      {d.host}:{d.port}
                      {d.base_dn ? ` · ${d.base_dn}` : ''}
                    </p>
                  </div>
                  <div className="flex shrink-0 gap-1">
                    <Button size="xs" variant="secondary" leftIcon={<Search size={13} />} onClick={() => setDirId(d.id)} aria-pressed={dirId === d.id}>
                      {t('common.search')}
                    </Button>
                    <Button size="xs" variant="ghost" onClick={() => setEditing(d)} aria-label={t('certificates.certificatesPage.editName', { name: d.name })}>
                      {t('common.edit')}
                    </Button>
                    <Button size="xs" variant="ghost" leftIcon={<Trash2 size={13} />} onClick={() => setDeleting(d)} aria-label={t('certificates.certificatesPage.removeName', { name: d.name })}>
                      {t('common.remove')}
                    </Button>
                  </div>
                </li>
              ))}
            </ul>
          )}
        </div>
      </Card>

      {dirs && dirs.length > 0 && (
        <Card padding="lg">
          <CardHeader title={t('certificates.certificatesPage.findACertificate')} description={t('certificates.certificatesPage.searchByNameOrE')} />
          <form className="mt-4 grid gap-3 sm:grid-cols-[14rem_1fr_auto] sm:items-end" onSubmit={(e) => void search(e)} role="search">
            <Field label={t('certificates.certificatesPage.directory')}>
              <select className={inputCls} value={dirId} onChange={(e) => setDirId(e.target.value)}>
                {dirs.map((d) => (
                  <option key={d.id} value={d.id}>
                    {d.name}
                  </option>
                ))}
              </select>
            </Field>
            <Field label={t('certificates.certificatesPage.nameOrEMail')}>
              <input className={inputCls} value={query} onChange={(e) => setQuery(e.target.value)} placeholder="grace@example.com" maxLength={100} type="search" />
            </Field>
            <Button type="submit" loading={searching} disabled={!query.trim() || !dirId} leftIcon={<Search size={15} />}>
              {t('common.search')}
            </Button>
          </form>
          <div className="mt-4" aria-live="polite">
            {searchError && (
              <p role="alert" className="rounded-lg bg-red-50 px-3 py-2 text-sm text-red-700 dark:bg-red-500/10 dark:text-red-300">
                {searchError}
              </p>
            )}
            {results && results.length === 0 && <EmptyState compact icon={<Search />} title={t('certificates.certificatesPage.nobodyFound')} description={t('certificates.certificatesPage.tryPartOfTheName')} />}
            {results && results.length > 0 && (
              <ul className="divide-y divide-border rounded-xl border border-border">
                {results.map((r, i) => {
                  const c = r.certificate
                  return (
                    <li key={`${r.dn}:${c?.fingerprint ?? i}`} className="flex flex-col gap-2 p-3 sm:flex-row sm:items-start sm:justify-between">
                      <div className="min-w-0 space-y-0.5">
                        <div className="flex flex-wrap items-center gap-2">
                          <span className="font-semibold">{r.cn ?? c?.common_name ?? r.dn}</span>
                          {(c?.email || r.mail) && <span className="text-sm text-muted">{c?.email ?? r.mail}</span>}
                          {c && (c.expired ? <Badge tone="danger">{t('common.expired')}</Badge> : <Badge tone="success">{t('certificates.certificatesPage.validUntilDate', { date: fmtDate(c.not_after) })}</Badge>)}
                          {c?.trusted && <Badge tone="info">{t('certificates.certificatesPage.trusted')}</Badge>}
                        </div>
                        {c ? (
                          <>
                            <p className="truncate text-xs text-muted" title={c.subject}>
                              {c.subject}
                            </p>
                            <p className="truncate text-xs text-muted" title={c.issuer}>
                              {t('certificates.certificatesPage.issuedByIssuerFromDate', { issuer: c.issuer, date: fmtDate(c.not_before) })}
                            </p>
                            <Fingerprint64 value={c.fingerprint} />
                          </>
                        ) : (
                          <p className="text-xs text-muted">{t('certificates.certificatesPage.noCertificatePublishedForThis')}</p>
                        )}
                      </div>
                      {c && (
                        <Button size="xs" variant="secondary" disabled={c.trusted} loading={importing === c.fingerprint} leftIcon={<Fingerprint size={13} />} onClick={() => void trust(r)}>
                          {c.trusted ? t('certificates.certificatesPage.trusted') : t('certificates.certificatesPage.trust')}
                        </Button>
                      )}
                    </li>
                  )
                })}
              </ul>
            )}
          </div>
        </Card>
      )}

      <DirectoryDialog
        key={editing === 'new' ? 'new' : (editing?.id ?? 'closed')}
        dir={editing}
        onClose={() => setEditing(null)}
        onSaved={async (id) => {
          setEditing(null)
          await reload()
          setDirId(id)
        }}
      />
      <Dialog open={!!deleting} onClose={() => setDeleting(null)} title={t('certificates.certificatesPage.removeDirectoryServer')} description={t('certificates.certificatesPage.itsStoredBindPasswordIs')} size="sm">
        <div className="flex justify-end gap-2">
          <Button variant="secondary" onClick={() => setDeleting(null)}>
            {t('common.cancel')}
          </Button>
          <Button variant="danger" onClick={() => deleting && void remove(deleting)}>
            {t('common.remove')}
          </Button>
        </div>
      </Dialog>
    </div>
  )
}

const HOST_RE = /^(?=.{1,253}$)(?!-)[A-Za-z0-9-]{1,63}(?<!-)(\.(?!-)[A-Za-z0-9-]{1,63}(?<!-))*\.?$|^\[?[0-9A-Fa-f:.]+\]?$/

function DirectoryDialog({ dir, onClose, onSaved }: { dir: CertDirectory | 'new' | null; onClose: () => void; onSaved: (id: string) => Promise<void> }) {
  const t = useT()
  // Remounted (key) for every directory it edits, so the form starts from that directory.
  const existing = dir && dir !== 'new' ? dir : null
  const [form, setForm] = useState<DirectoryBody>(() =>
    existing
      ? { id: existing.id, name: existing.name, host: existing.host, base_dn: existing.base_dn, bind_dn: existing.bind_dn ?? '', bind_password: '', use_ssl: existing.use_ssl }
      : EMPTY_DIR,
  )
  const [port, setPort] = useState(existing ? String(existing.port) : '')
  const [clearPw, setClearPw] = useState(false)
  const [busy, setBusy] = useState(false)

  const set = <K extends keyof DirectoryBody>(k: K, v: DirectoryBody[K]) => setForm((f) => ({ ...f, [k]: v }))
  const hostOk = HOST_RE.test(form.host.trim())
  const portNum = port.trim() ? Number(port) : null
  const portOk = portNum === null || (Number.isInteger(portNum) && portNum >= 1 && portNum <= 65535)
  const valid = form.name.trim() && hostOk && portOk

  const submit = async (e: FormEvent) => {
    e.preventDefault()
    if (!valid) return
    setBusy(true)
    try {
      const pw = form.bind_password ?? ''
      const body: DirectoryBody = {
        ...form,
        name: form.name.trim(),
        host: form.host.trim(),
        port: portNum,
        bind_dn: form.bind_dn?.trim() || null,
        // existing directory: blank keeps the stored password unless "clear" is ticked
        bind_password: existing ? (clearPw ? '' : pw || null) : pw,
      }
      const res = await saveDirectory(body)
      toast.success(existing ? t('certificates.certificatesPage.directoryUpdated') : t('certificates.certificatesPage.directoryAdded'), body.name)
      for (const w of res.warnings) toast.info(t('common.note'), w)
      await onSaved(String(res.data.id))
    } catch (err) {
      toast.error(t('certificates.certificatesPage.couldNotSaveTheDirectory'), message(err))
    } finally {
      setBusy(false)
    }
  }

  return (
    <Dialog open={!!dir} onClose={onClose} title={existing ? t('certificates.certificatesPage.editName', { name: existing.name }) : t('certificates.certificatesPage.addDirectoryServer')} description={t('certificates.certificatesPage.folioConnectsToTheServer')} size="md">
      <form className="space-y-3" onSubmit={(e) => void submit(e)}>
        <Field label={t('common.name')}>
          <input className={inputCls} value={form.name} onChange={(e) => set('name', e.target.value)} maxLength={120} required placeholder={t('certificates.certificatesPage.companyDirectory')} />
        </Field>
        <div className="grid gap-3 sm:grid-cols-[1fr_7rem]">
          <Field label={t('certificates.certificatesPage.host')} help={!form.host || hostOk ? t('certificates.certificatesPage.hostNameOrIpWithout') : undefined}>
            <input className={clsx(inputCls, form.host && !hostOk && 'border-red-500')} value={form.host} onChange={(e) => set('host', e.target.value)} maxLength={253} required placeholder="ldap.example.com" aria-invalid={!!form.host && !hostOk} spellCheck={false} />
          </Field>
          <Field label={t('certificates.certificatesPage.port')}>
            <input className={clsx(inputCls, !portOk && 'border-red-500')} value={port} onChange={(e) => setPort(e.target.value.replace(/[^\d]/g, ''))} inputMode="numeric" placeholder={form.use_ssl ? '636' : '389'} aria-invalid={!portOk} />
          </Field>
        </div>
        {form.host && !hostOk && <p className="text-xs text-red-600 dark:text-red-400">{t('certificates.certificatesPage.enterAHostNameOr')}</p>}
        <Switch checked={form.use_ssl} onChange={(v) => set('use_ssl', v)} label={t('certificates.certificatesPage.useSslTlsLdaps')} />
        <Field label={t('certificates.certificatesPage.searchBaseBaseDn')} help={t('certificates.certificatesPage.wherePeopleAreStoredE')}>
          <input className={inputCls} value={form.base_dn} onChange={(e) => set('base_dn', e.target.value)} maxLength={500} spellCheck={false} />
        </Field>
        <Field label={t('certificates.certificatesPage.bindDnOptional')} help={t('certificates.certificatesPage.leaveEmptyForAnonymousAccess')}>
          <input className={inputCls} value={form.bind_dn ?? ''} onChange={(e) => set('bind_dn', e.target.value)} maxLength={500} spellCheck={false} autoComplete="off" />
        </Field>
        <Field label={t('certificates.certificatesPage.bindPassword')} help={existing?.has_password ? t('certificates.certificatesPage.storedEncryptedLeaveEmptyTo') : t('certificates.certificatesPage.storedEncryptedWithTheCertificate')}>
          <input type="password" className={inputCls} value={form.bind_password ?? ''} onChange={(e) => set('bind_password', e.target.value)} maxLength={500} autoComplete="new-password" disabled={clearPw} />
        </Field>
        {existing?.has_password && <Switch size="sm" checked={clearPw} onChange={setClearPw} label={t('certificates.certificatesPage.removeTheStoredPassword')} />}
        {!form.use_ssl && (form.bind_password || existing?.has_password) && !clearPw && (
          <p className="rounded-lg bg-amber-50 px-3 py-2 text-xs text-amber-800 dark:bg-amber-500/10 dark:text-amber-200">{t('certificates.certificatesPage.withoutSslTlsTheBind')}</p>
        )}
        <div className="flex justify-end gap-2 pt-1">
          <Button variant="secondary" onClick={onClose}>
            {t('common.cancel')}
          </Button>
          <Button type="submit" loading={busy} disabled={!valid}>
            {existing ? t('common.save') : t('certificates.certificatesPage.addDirectory')}
          </Button>
        </div>
      </form>
    </Dialog>
  )
}
