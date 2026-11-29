import { useCallback, useEffect, useState, type CSSProperties, type FormEvent, type ReactNode } from 'react'
import { Link, useLocation } from 'react-router-dom'
import { ChevronRight, Copy, Download, Fingerprint, IdCard, KeyRound, Plus, Star, Trash2, Upload } from 'lucide-react'
import clsx from 'clsx'
import { ApiError, downloadUrl, uploadFiles, type FileOut } from '../../../lib/api'
import { useEntitlement } from '../../../lib/auth'
import { CATEGORY_LABELS } from '../../../lib/tools'
import { categoryAccent } from '../../../lib/theme'
import UpgradeCard from '../../../components/UpgradeCard'
import { Badge, Button, Card, CardHeader, Dialog, EmptyState, Segmented, Skeleton, Switch, toast } from '../../../components/ui'
import {
  changeIdPassword,
  deleteId,
  deleteTrusted,
  exportId,
  exportTrusted,
  flagsOf,
  generateId,
  importId,
  importTrusted,
  listIds,
  listTrusted,
  setDefaultId,
  updateTrust,
  type DigitalId,
  type GenerateBody,
  type IdListing,
  type TrustedCert,
  type TrustFlags,
} from './certApi'

type Tab = 'ids' | 'trust'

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
  const location = useLocation()
  const [tab, setTab] = useState<Tab>(location.pathname.endsWith('trust-store') ? 'trust' : 'ids')
  const entitlement = useEntitlement(tab === 'ids' ? 'digital-ids' : 'trust-store')
  const acc = categoryAccent('forms-sign')

  return (
    <div className="mx-auto max-w-6xl px-4 py-8" style={acc.style as CSSProperties}>
      <header className="card-wash-strong relative mb-8 overflow-hidden rounded-3xl border border-border bg-surface p-6 shadow-card sm:p-8">
        <nav aria-label="Breadcrumb" className="relative mb-4 flex items-center gap-1 text-xs text-muted">
          <Link to="/" className="rounded transition hover:text-fg">
            All tools
          </Link>
          <ChevronRight size={12} aria-hidden="true" />
          <Link to="/#cat-forms-sign" className={clsx('rounded font-medium transition hover:underline', acc.text)}>
            {CATEGORY_LABELS['forms-sign']}
          </Link>
        </nav>
        <div className="relative flex items-start gap-4 sm:gap-5">
          <span className={clsx('grid size-14 shrink-0 place-items-center rounded-2xl sm:size-16', acc.tile)}>
            {tab === 'ids' ? <IdCard size={30} aria-hidden="true" /> : <Fingerprint size={30} aria-hidden="true" />}
          </span>
          <div className="min-w-0">
            <h1 className="text-title text-[1.75rem] sm:text-4xl">Digital IDs &amp; trusted identities</h1>
            <p className="mt-2 max-w-[62ch] text-[15px] leading-relaxed text-pretty text-muted">
              Keep the certificates you sign with, and the certificates you trust when validating signatures. Stored IDs can be used in{' '}
              <Link to="/tools/sign-pro" className={clsx('font-medium hover:underline', acc.text)}>
                Sign with Certificate
              </Link>
              ,{' '}
              <Link to="/tools/certify-pdf" className={clsx('font-medium hover:underline', acc.text)}>
                Certify PDF
              </Link>{' '}
              and{' '}
              <Link to="/tools/electronic-seal" className={clsx('font-medium hover:underline', acc.text)}>
                Electronic Seal
              </Link>
              .
            </p>
          </div>
        </div>
      </header>

      <Segmented<Tab>
        className="mb-6"
        aria-label="Section"
        value={tab}
        onChange={setTab}
        options={[
          { value: 'ids', label: 'My digital IDs', icon: <IdCard size={15} aria-hidden="true" /> },
          { value: 'trust', label: 'Trusted identities', icon: <Fingerprint size={15} aria-hidden="true" /> },
        ]}
      />

      {!entitlement.allowed && <UpgradeCard tier={entitlement.requiredPlan} toolName={tab === 'ids' ? 'Digital ID store' : 'Trusted identities'} className="mb-6" />}

      {tab === 'ids' ? <IdsTab /> : <TrustTab />}
    </div>
  )
}

/* ---------------------------------------------------------------- digital IDs */

function IdsTab() {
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
      toast.success('Default digital ID changed', d.name)
      await reload()
    } catch (e) {
      toast.error('Could not change the default', message(e))
    }
  }
  const remove = async (d: DigitalId) => {
    try {
      await deleteId(d.id)
      toast.success('Digital ID deleted', d.name)
      await reload()
    } catch (e) {
      toast.error('Could not delete the digital ID', message(e))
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
          title="Your digital IDs"
          description="Each ID is kept encrypted on the server. Its password is never stored: you enter it each time you sign."
          action={
            <div className="flex flex-wrap gap-2">
              <Button size="sm" variant="secondary" leftIcon={<Upload size={14} />} onClick={() => setImporting(true)}>
                Import .p12
              </Button>
              <Button size="sm" leftIcon={<Plus size={14} />} onClick={() => setCreating(true)}>
                Create ID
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
            <EmptyState icon={<IdCard />} title="No digital IDs yet" description="Create a self-signed ID (optionally with its own CA), or import a .p12 / .pfx from your certificate authority." />
          ) : (
            <ul className="divide-y divide-border">
              {listing.ids.map((d) => (
                <li key={d.id} className="flex flex-col gap-3 py-4 sm:flex-row sm:items-start sm:justify-between">
                  <div className="min-w-0 space-y-1">
                    <div className="flex flex-wrap items-center gap-2">
                      <span className="font-semibold">{d.name}</span>
                      {d.is_default && <Badge tone="brand">Default</Badge>}
                      {d.expired ? <Badge tone="danger">Expired</Badge> : <Badge tone="success">Valid until {fmtDate(d.not_after)}</Badge>}
                      <Badge>{d.self_signed ? 'Self-signed' : `Chain of ${d.chain_length}`}</Badge>
                      <Badge>{d.key_type}</Badge>
                    </div>
                    <p className="truncate text-sm text-muted" title={d.subject}>
                      {d.subject}
                    </p>
                    <p className="truncate text-xs text-muted" title={d.issuer}>
                      Issued by {d.issuer} · {d.source} {fmtDate(d.created_at)} · last used {fmtDate(d.last_used_at)}
                    </p>
                    <Fingerprint64 value={d.fingerprint} />
                    <p className="flex items-center gap-1.5 text-xs text-muted">
                      <span>ID for the signing tools:</span>
                      <code className="font-mono text-fg">{d.id}</code>
                      <button
                        type="button"
                        className="rounded p-0.5 hover:bg-surface-2 hover:text-fg"
                        aria-label="Copy ID"
                        onClick={() =>
                          void navigator.clipboard.writeText(d.id).then(
                            () => toast.success('ID copied', 'Paste it into "Stored digital ID" when signing.'),
                            () => toast.error('Could not copy the ID'),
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
                        Make default
                      </Button>
                    )}
                    <Button size="xs" variant="ghost" leftIcon={<Download size={13} />} onClick={() => setExporting(d)}>
                      Export
                    </Button>
                    <Button size="xs" variant="ghost" leftIcon={<KeyRound size={13} />} onClick={() => setRekeying(d)}>
                      Password
                    </Button>
                    <Button size="xs" variant="ghost" leftIcon={<Trash2 size={13} />} onClick={() => setDeleting(d)} aria-label={`Delete ${d.name}`}>
                      Delete
                    </Button>
                  </div>
                </li>
              ))}
            </ul>
          )}
          {created.length > 0 && (
            <div className="mt-4 rounded-xl border border-border bg-surface-2 p-4 text-sm">
              <p className="font-medium">Your new digital ID files</p>
              <p className="text-muted">Keep the .p12 safe. Send the certificate (.cer) to people who need to trust your signatures.</p>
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
      <Dialog open={!!deleting} onClose={() => setDeleting(null)} title="Delete digital ID?" description={deleting ? `${deleting.name} is removed from the store. Documents you already signed stay valid. Make sure you have a backup of the .p12 if you still need it.` : undefined} size="sm">
        <div className="flex justify-end gap-2">
          <Button variant="secondary" onClick={() => setDeleting(null)}>
            Cancel
          </Button>
          <Button variant="danger" onClick={() => deleting && void remove(deleting)}>
            Delete
          </Button>
        </div>
      </Dialog>
    </div>
  )
}

const EMPTY_GEN: GenerateBody = { name: '', common_name: '', org: '', org_unit: '', email: '', country: '', days: 1095, key: 'rsa-2048', with_ca: true, password: '', make_default: false }

function CreateIdDialog({ open, onClose, onDone }: { open: boolean; onClose: () => void; onDone: (files: FileOut[]) => Promise<void> }) {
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
      toast.success('Digital ID created', form.common_name)
      setForm(EMPTY_GEN)
      setConfirm('')
      await onDone(res.outputs)
    } catch (err) {
      toast.error('Could not create the digital ID', message(err))
    } finally {
      setBusy(false)
    }
  }

  return (
    <Dialog open={open} onClose={onClose} title="Create a digital ID" description="A new key pair and certificate. With a private CA, viewers such as Acrobat show a certificate chain, and recipients trust the CA once for all IDs it issues." size="lg">
      <form onSubmit={submit} className="space-y-4">
        <div className="grid gap-4 sm:grid-cols-2">
          <Field label="Name (common name)">
            <input className={inputCls} required maxLength={64} value={form.common_name} onChange={(e) => set('common_name', e.target.value)} placeholder="Ada Lovelace" />
          </Field>
          <Field label="Email">
            <input className={inputCls} type="email" value={form.email} onChange={(e) => set('email', e.target.value)} placeholder="ada@example.com" />
          </Field>
          <Field label="Organisation">
            <input className={inputCls} value={form.org} onChange={(e) => set('org', e.target.value)} placeholder="Analytical Engines Ltd" />
          </Field>
          <Field label="Department">
            <input className={inputCls} value={form.org_unit} onChange={(e) => set('org_unit', e.target.value)} placeholder="Finance" />
          </Field>
          <Field label="Country" help="Two-letter code, e.g. GB">
            <input className={inputCls} maxLength={2} value={form.country} onChange={(e) => set('country', e.target.value)} placeholder="GB" />
          </Field>
          <Field label="Valid for (days)">
            <input className={inputCls} type="number" min={1} max={7300} value={form.days} onChange={(e) => set('days', Number(e.target.value) || 1)} />
          </Field>
          <Field label="Key">
            <select className={inputCls} value={form.key} onChange={(e) => set('key', e.target.value as GenerateBody['key'])}>
              <option value="rsa-2048">RSA 2048 (most compatible)</option>
              <option value="rsa-3072">RSA 3072</option>
              <option value="ec-p256">ECDSA P-256</option>
            </select>
          </Field>
          <Field label="Label in your store" help="Defaults to the name">
            <input className={inputCls} maxLength={120} value={form.name} onChange={(e) => set('name', e.target.value)} />
          </Field>
          <Field label="Password" help={`At least ${MIN_PASSWORD} characters. Protects the .p12; Folio never stores it.`}>
            <input className={inputCls} type="password" autoComplete="new-password" required minLength={MIN_PASSWORD} value={form.password} onChange={(e) => set('password', e.target.value)} />
          </Field>
          <Field label="Confirm password">
            <input className={clsx(inputCls, mismatch && 'border-red-500')} type="password" autoComplete="new-password" required value={confirm} onChange={(e) => setConfirm(e.target.value)} aria-invalid={mismatch} />
            {mismatch && <span className="mt-1 block text-xs text-red-600 dark:text-red-400">Passwords do not match</span>}
          </Field>
        </div>
        <div className="space-y-3">
          <Switch checked={form.with_ca} onChange={(v) => set('with_ca', v)} label="Issue from a private CA" description="Creates a CA certificate (.cer) plus your ID, instead of one self-signed certificate." />
          <Switch checked={form.make_default} onChange={(v) => set('make_default', v)} label="Make this my default ID" />
        </div>
        <div className="flex justify-end gap-2">
          <Button type="button" variant="secondary" onClick={onClose}>
            Cancel
          </Button>
          <Button type="submit" loading={busy} disabled={!form.common_name.trim() || form.password.length < MIN_PASSWORD || form.password !== confirm}>
            Create digital ID
          </Button>
        </div>
      </form>
    </Dialog>
  )
}

function ImportIdDialog({ open, onClose, onDone }: { open: boolean; onClose: () => void; onDone: () => Promise<void> }) {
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
      toast.success('Digital ID imported', String(res.data.name ?? file.name))
      for (const w of res.warnings) toast.info('Note', w)
      setFile(null)
      setName('')
      setPassword('')
      await onDone()
    } catch (err) {
      toast.error('Could not import the digital ID', message(err))
    } finally {
      setBusy(false)
    }
  }

  return (
    <Dialog open={open} onClose={onClose} title="Import a digital ID" description="A PKCS#12 file (.p12 / .pfx) containing your certificate and private key.">
      <form onSubmit={submit} className="space-y-4">
        <Field label="Digital ID file">
          <input className={inputCls} type="file" accept=".p12,.pfx" required onChange={(e) => setFile(e.target.files?.[0] ?? null)} />
        </Field>
        <Field label="Password" help="Checked now to unlock the file; never stored.">
          <input className={inputCls} type="password" autoComplete="current-password" value={password} onChange={(e) => setPassword(e.target.value)} />
        </Field>
        <Field label="Label (optional)">
          <input className={inputCls} maxLength={120} value={name} onChange={(e) => setName(e.target.value)} placeholder="Work ID" />
        </Field>
        <Switch checked={makeDefault} onChange={setMakeDefault} label="Make this my default ID" />
        <div className="flex justify-end gap-2">
          <Button type="button" variant="secondary" onClick={onClose}>
            Cancel
          </Button>
          <Button type="submit" loading={busy} disabled={!file}>
            Import
          </Button>
        </div>
      </form>
    </Dialog>
  )
}

function ExportIdDialog({ ident, onClose }: { ident: DigitalId | null; onClose: () => void }) {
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
      toast.error('Could not export', message(err))
    } finally {
      setBusy(false)
    }
  }

  return (
    <Dialog open={!!ident} onClose={close} title={`Export ${ident?.name ?? ''}`} description="Your password is checked before anything is exported.">
      <form onSubmit={submit} className="space-y-4">
        <Field label="Format">
          <select className={inputCls} value={format} onChange={(e) => setFormat(e.target.value as typeof format)}>
            <option value="p12">Digital ID with private key (.p12)</option>
            <option value="cer">Certificate only (.cer), to share with others</option>
            <option value="pem">Certificate chain (.pem)</option>
          </select>
        </Field>
        <Field label="Digital ID password">
          <input className={inputCls} type="password" autoComplete="current-password" required value={password} onChange={(e) => setPassword(e.target.value)} />
        </Field>
        {format === 'p12' && (
          <Field label="New password for the exported copy (optional)" help={`At least ${MIN_PASSWORD} characters; empty keeps the current password.`}>
            <input className={inputCls} type="password" autoComplete="new-password" value={newPassword} onChange={(e) => setNewPassword(e.target.value)} />
          </Field>
        )}
        <Downloads files={files} />
        <div className="flex justify-end gap-2">
          <Button type="button" variant="secondary" onClick={close}>
            Close
          </Button>
          <Button type="submit" loading={busy} disabled={!password || (format === 'p12' && newPassword.length > 0 && newPassword.length < MIN_PASSWORD)}>
            Export
          </Button>
        </div>
      </form>
    </Dialog>
  )
}

function PasswordDialog({ ident, onClose }: { ident: DigitalId | null; onClose: () => void }) {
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
      toast.success('Password changed', ident.name)
      close()
    } catch (err) {
      toast.error('Could not change the password', message(err))
    } finally {
      setBusy(false)
    }
  }

  return (
    <Dialog open={!!ident} onClose={close} title={`Change password: ${ident?.name ?? ''}`} size="sm">
      <form onSubmit={submit} className="space-y-4">
        <Field label="Current password">
          <input className={inputCls} type="password" autoComplete="current-password" required value={current} onChange={(e) => setCurrent(e.target.value)} />
        </Field>
        <Field label="New password" help={`At least ${MIN_PASSWORD} characters.`}>
          <input className={inputCls} type="password" autoComplete="new-password" required minLength={MIN_PASSWORD} value={next} onChange={(e) => setNext(e.target.value)} />
        </Field>
        <Field label="Confirm new password">
          <input className={inputCls} type="password" autoComplete="new-password" required value={confirm} onChange={(e) => setConfirm(e.target.value)} />
        </Field>
        <div className="flex justify-end gap-2">
          <Button type="button" variant="secondary" onClick={close}>
            Cancel
          </Button>
          <Button type="submit" loading={busy} disabled={!current || next.length < MIN_PASSWORD || next !== confirm}>
            Change password
          </Button>
        </div>
      </form>
    </Dialog>
  )
}

/* ---------------------------------------------------------------- trusted identities */

const FLAG_LABELS: { key: keyof TrustFlags; label: string; description: string }[] = [
  { key: 'signatures', label: 'Signatures', description: 'Approval signatures by this certificate (or certificates it issued) validate as trusted.' },
  { key: 'certified_documents', label: 'Certified documents', description: 'Certification (author) signatures are trusted too.' },
  { key: 'dynamic_content', label: 'Dynamic content', description: 'Recorded for compatibility with Acrobat trust settings.' },
  { key: 'javascript', label: 'Embedded JavaScript', description: 'Recorded for compatibility with Acrobat trust settings.' },
]

function TrustTab() {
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
      toast.error('Could not update trust settings', message(e))
      await reload()
    }
  }
  const remove = async (c: TrustedCert) => {
    try {
      await deleteTrusted(c.id)
      toast.success('Certificate removed', c.common_name ?? c.subject)
      await reload()
    } catch (e) {
      toast.error('Could not remove the certificate', message(e))
    } finally {
      setDeleting(null)
    }
  }
  const exportAll = async () => {
    setBusyExport(true)
    try {
      setExported((await exportTrusted()).outputs)
    } catch (e) {
      toast.error('Could not export', message(e))
    } finally {
      setBusyExport(false)
    }
  }

  return (
    <div className="space-y-6">
      <Card padding="lg">
        <CardHeader
          title="Trusted identities"
          description="Signatures that chain to one of these certificates show as trusted when you validate a PDF."
          action={
            <div className="flex flex-wrap gap-2">
              <Button size="sm" variant="secondary" leftIcon={<Download size={14} />} loading={busyExport} disabled={!certs?.length} onClick={() => void exportAll()}>
                Export PEM
              </Button>
              <Button size="sm" leftIcon={<Plus size={14} />} onClick={() => setAdding(true)}>
                Add certificate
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
            <EmptyState icon={<Fingerprint />} title="No trusted certificates" description="Add a .cer, .pem or .p7b file, or a signed PDF to trust its signers." />
          ) : (
            <ul className="divide-y divide-border">
              {certs.map((c) => (
                <li key={c.id} className="space-y-3 py-4">
                  <div className="flex flex-col gap-2 sm:flex-row sm:items-start sm:justify-between">
                    <div className="min-w-0 space-y-1">
                      <div className="flex flex-wrap items-center gap-2">
                        <span className="font-semibold">{c.common_name ?? c.subject}</span>
                        {c.is_ca && <Badge tone="info">CA</Badge>}
                        {c.expired ? <Badge tone="danger">Expired</Badge> : <Badge tone="success">Valid until {fmtDate(c.not_after)}</Badge>}
                      </div>
                      <p className="truncate text-sm text-muted" title={c.subject}>
                        {c.subject}
                      </p>
                      <p className="truncate text-xs text-muted" title={c.issuer}>
                        Issued by {c.issuer} · from {c.source}
                      </p>
                      <Fingerprint64 value={c.fingerprint} />
                    </div>
                    <Button size="xs" variant="ghost" leftIcon={<Trash2 size={13} />} onClick={() => setDeleting(c)} aria-label={`Remove ${c.common_name ?? c.subject}`}>
                      Remove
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
      <Dialog open={!!deleting} onClose={() => setDeleting(null)} title="Remove trusted certificate?" description="Signatures that chain only to this certificate will no longer validate as trusted." size="sm">
        <div className="flex justify-end gap-2">
          <Button variant="secondary" onClick={() => setDeleting(null)}>
            Cancel
          </Button>
          <Button variant="danger" onClick={() => deleting && void remove(deleting)}>
            Remove
          </Button>
        </div>
      </Dialog>
    </div>
  )
}

function AddTrustDialog({ open, onClose, onDone }: { open: boolean; onClose: () => void; onDone: () => Promise<void> }) {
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
      toast.success(added ? `Added ${added} certificate${added === 1 ? '' : 's'}` : 'Already trusted', file.name)
      for (const w of res.warnings) toast.info('Note', w)
      setFile(null)
      setPassword('')
      await onDone()
    } catch (err) {
      toast.error('Could not add the certificate', message(err))
    } finally {
      setBusy(false)
    }
  }

  return (
    <Dialog open={open} onClose={onClose} title="Add a trusted certificate" description="A certificate file (.cer, .crt, .der, .pem, .p7b), or a signed PDF whose signers you want to trust." size="lg">
      <form onSubmit={submit} className="space-y-4">
        <Field label="Certificate or signed PDF">
          <input className={inputCls} type="file" accept=".cer,.crt,.der,.pem,.p7b,.p7c,.pdf" required onChange={(e) => setFile(e.target.files?.[0] ?? null)} />
        </Field>
        {isPdf && (
          <>
            <Field label="PDF password (if encrypted)">
              <input className={inputCls} type="password" value={password} onChange={(e) => setPassword(e.target.value)} />
            </Field>
            <Switch checked={includeChain} onChange={setIncludeChain} label="Also trust root certificates embedded in the signatures" description="Only if you know the PDF came from the real signer." />
          </>
        )}
        <fieldset className="space-y-3">
          <legend className="mb-1 text-sm font-medium">Trust this certificate for</legend>
          {FLAG_LABELS.map((f) => (
            <Switch key={f.key} checked={flags[f.key]} onChange={(v) => setFlags((x) => ({ ...x, [f.key]: v }))} label={f.label} description={f.description} />
          ))}
        </fieldset>
        <div className="flex justify-end gap-2">
          <Button type="button" variant="secondary" onClick={onClose}>
            Cancel
          </Button>
          <Button type="submit" loading={busy} disabled={!file}>
            Add
          </Button>
        </div>
      </form>
    </Dialog>
  )
}
