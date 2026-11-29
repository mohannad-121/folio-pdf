/** Create / edit a security policy: kind, passwords or recipients, permissions and encryption. */
import { useEffect, useMemo, useRef, useState, type FormEvent } from 'react'
import { BadgeCheck, FileKey, KeyRound, Trash2, Upload, X } from 'lucide-react'
import clsx from 'clsx'
import { uploadFiles, type FileOut } from '../../../lib/api'
import { Badge, Button, Dialog, Segmented, toast } from '../../../components/ui'
import {
  createPolicy,
  listTrusted,
  updatePolicy,
  type EncryptionAlg,
  type ModifyLevel,
  type Permissions,
  type Policy,
  type PolicyBody,
  type PolicyKind,
  type PrintLevel,
  type Recipient,
  type RecipientRef,
  type TrustedCert,
} from './policiesApi'
import { Check, Field, Notice } from './shared'
import { ENCRYPTION_LABELS, MODIFY_LABELS, PRINT_LABELS, fmtDate, inputCls, message } from './sharedUtils'

const CERT_ACCEPT = '.cer,.crt,.pem,.der,.p7b,.p7c'
const DEFAULT_PERMS: Permissions = { print: 'high', modify: 'none', copy: true, accessibility: true }

/** Recipient in the editor: one already in the policy, a trust-store certificate or an uploaded file. */
type Pending =
  | { type: 'stored'; key: string; label: string; detail: string; value: Recipient }
  | { type: 'trusted'; key: string; label: string; detail: string; value: string }
  | { type: 'file'; key: string; label: string; detail: string; value: string }

export interface PolicyDialogProps {
  open: boolean
  onClose: () => void
  /** Policy to edit; null creates a new one (optionally seeded from `template`). */
  policy: Policy | null
  template?: Policy | null
  onSaved: (p: Policy, warnings: string[]) => void
}

const cn = (subject: string) => /(?:^|,)CN=([^,]+)/.exec(subject)?.[1] ?? subject

export default function PolicyDialog({ open, onClose, policy, template, onSaved }: PolicyDialogProps) {
  return (
    <Dialog open={open} onClose={onClose} size="lg" title={policy ? `Edit “${policy.name}”` : 'New security policy'} description="Policies save protection settings once so you can apply them to many documents.">
      {/* Dialog children mount on open, so the form starts from the policy's current values every time. */}
      {open && <PolicyForm onClose={onClose} policy={policy} template={template ?? null} onSaved={onSaved} />}
    </Dialog>
  )
}

function PolicyForm({ onClose, policy, template, onSaved }: Omit<PolicyDialogProps, 'open' | 'template'> & { template: Policy | null }) {
  const editing = !!policy
  const seed = policy ?? template
  const [name, setName] = useState(policy ? policy.name : template ? `${template.name} (custom)` : '')
  const [description, setDescription] = useState(seed?.description ?? '')
  const [kind, setKind] = useState<PolicyKind>(seed?.kind ?? 'password')
  const [perms, setPerms] = useState<Permissions>(seed?.settings.permissions ?? DEFAULT_PERMS)
  const [encryption, setEncryption] = useState<EncryptionAlg>(seed?.settings.encryption ?? 'aes-256')
  const [encryptMetadata, setEncryptMetadata] = useState(seed?.settings.encrypt_metadata ?? true)
  const [userPw, setUserPw] = useState('')
  const [ownerPw, setOwnerPw] = useState('')
  const [clearUser, setClearUser] = useState(false)
  const [clearOwner, setClearOwner] = useState(false)
  const [recipients, setRecipients] = useState<Pending[]>(() =>
    (policy?.settings.recipients ?? []).map((r) => ({ type: 'stored', key: `fp:${r.fingerprint}`, label: cn(r.subject), detail: `Expires ${fmtDate(r.not_after)}`, value: r })),
  )
  const [trusted, setTrusted] = useState<TrustedCert[] | null>(null)
  const [trustedError, setTrustedError] = useState<string | null>(null)
  const [uploading, setUploading] = useState(false)
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const fileInput = useRef<HTMLInputElement>(null)

  useEffect(() => {
    if (kind !== 'certificate' || trusted) return
    let alive = true
    listTrusted().then(
      (t) => alive && setTrusted(t.filter((c) => !c.is_ca)),
      (e: unknown) => alive && setTrustedError(message(e)),
    )
    return () => {
      alive = false
    }
  }, [kind, trusted])

  const chosenFingerprints = useMemo(() => new Set(recipients.map((r) => (r.type === 'stored' ? r.value.fingerprint : r.type === 'trusted' ? trusted?.find((t) => t.id === r.value)?.fingerprint : r.key))), [recipients, trusted])

  const addTrusted = (id: string) => {
    const t = trusted?.find((c) => c.id === id)
    if (!t || chosenFingerprints.has(t.fingerprint)) return
    setRecipients((rs) => [...rs, { type: 'trusted', key: `t:${t.id}`, label: t.common_name || cn(t.subject), detail: t.expired ? 'Expired' : `Expires ${fmtDate(t.not_after)}`, value: t.id }])
  }

  const onUpload = async (list: FileList | null) => {
    const files = Array.from(list ?? [])
    if (!files.length) return
    setUploading(true)
    try {
      const out: FileOut[] = await uploadFiles(files)
      setRecipients((rs) => [...rs, ...out.map((f) => ({ type: 'file' as const, key: `f:${f.file_id}`, label: f.name, detail: 'Uploaded certificate file', value: f.file_id }))])
    } catch (e) {
      toast.error('Upload failed', message(e))
    } finally {
      setUploading(false)
      if (fileInput.current) fileInput.current.value = ''
    }
  }

  const submit = async (e: FormEvent) => {
    e.preventDefault()
    setError(null)
    if (!name.trim()) return setError('Give the policy a name.')
    if (kind !== 'certificate' && userPw && ownerPw && userPw === ownerPw) return setError('The open password and the permissions password must differ.')
    const settings: PolicyBody['settings'] = { permissions: perms, encryption, encrypt_metadata: encryptMetadata }
    if (kind === 'certificate') {
      settings.recipients = recipients.map((r): RecipientRef => r.value)
    } else {
      // On update an omitted password keeps its stored value; null removes it.
      if (userPw) settings.user_password = userPw
      else if (!editing || clearUser) settings.user_password = null
      if (ownerPw) settings.owner_password = ownerPw
      else if (!editing || clearOwner) settings.owner_password = null
    }
    const body: PolicyBody = { name: name.trim(), description: description.trim(), kind, settings }
    setSaving(true)
    try {
      const res = policy ? await updatePolicy(policy.id, body) : await createPolicy(body)
      onSaved(res.policy, res.warnings ?? [])
    } catch (err) {
      setError(message(err))
    } finally {
      setSaving(false)
    }
  }

  const s = seed?.settings
  const setPerm = <K extends keyof Permissions>(k: K, v: Permissions[K]) => setPerms((p) => ({ ...p, [k]: v }))
  const availableTrusted = (trusted ?? []).filter((t) => !chosenFingerprints.has(t.fingerprint))

  return (
      <form onSubmit={submit} className="flex max-h-[75vh] flex-col">
        <div className="space-y-5 overflow-y-auto px-5 py-4">
          <div className="grid gap-4 sm:grid-cols-2">
            <Field label="Name">
              <input className={inputCls} value={name} onChange={(e) => setName(e.target.value)} maxLength={120} required data-autofocus />
            </Field>
            <Field label="Description (optional)">
              <input className={inputCls} value={description} onChange={(e) => setDescription(e.target.value)} maxLength={1000} />
            </Field>
          </div>

          {kind === 'folio' ? (
            <Notice tone="info">This policy uses a permissions password managed by Folio. Its type cannot be changed here.</Notice>
          ) : (
            <div>
              <span id="policy-kind" className="mb-1.5 block text-sm font-medium">
                Protect with
              </span>
              <Segmented<PolicyKind>
                aria-labelledby="policy-kind"
                value={kind}
                onChange={setKind}
                options={[
                  { value: 'password', label: 'Passwords', icon: <KeyRound size={14} aria-hidden="true" /> },
                  { value: 'certificate', label: 'Certificates', icon: <FileKey size={14} aria-hidden="true" /> },
                ]}
              />
            </div>
          )}

          {kind === 'password' && (
            <fieldset className="space-y-3 rounded-xl border border-border p-4">
              <legend className="px-1 text-sm font-semibold">Passwords</legend>
              <div className="grid gap-4 sm:grid-cols-2">
                <div className="space-y-2">
                  <Field label="Open password (optional)" help={editing && s?.has_user_password && !clearUser ? 'Stored. Leave empty to keep it.' : 'Needed to open the document. Leave empty to open freely.'}>
                    <input type="password" autoComplete="new-password" className={inputCls} value={userPw} onChange={(e) => setUserPw(e.target.value)} maxLength={128} disabled={clearUser} />
                  </Field>
                  {editing && policy?.settings.has_user_password && <Check checked={clearUser} onChange={setClearUser} label="Remove the stored open password" />}
                </div>
                <div className="space-y-2">
                  <Field
                    label="Permissions password (optional)"
                    help={editing && s?.has_owner_password && !clearOwner ? 'Stored. Leave empty to keep it.' : 'Protects the permissions. If empty, one is generated each time and shown once.'}
                  >
                    <input type="password" autoComplete="new-password" className={inputCls} value={ownerPw} onChange={(e) => setOwnerPw(e.target.value)} maxLength={128} disabled={clearOwner} />
                  </Field>
                  {editing && policy?.settings.has_owner_password && <Check checked={clearOwner} onChange={setClearOwner} label="Remove the stored permissions password" />}
                </div>
              </div>
              <p className="text-xs text-muted">Stored passwords are never shown again. Anyone who can use this policy can protect files with them.</p>
            </fieldset>
          )}

          {kind === 'certificate' && (
            <fieldset className="space-y-3 rounded-xl border border-border p-4">
              <legend className="px-1 text-sm font-semibold">Recipients</legend>
              <p className="text-xs text-muted">Only people holding the private key of one of these certificates can open protected files. You can also add recipients each time you apply the policy.</p>
              {recipients.length ? (
                <ul className="divide-y divide-border rounded-lg border border-border">
                  {recipients.map((r) => (
                    <li key={r.key} className="flex items-center gap-3 px-3 py-2">
                      <BadgeCheck size={16} className="shrink-0 text-muted" aria-hidden="true" />
                      <div className="min-w-0 flex-1">
                        <div className="truncate text-sm font-medium" title={r.type === 'stored' ? r.value.subject : r.label}>
                          {r.label}
                        </div>
                        <div className="truncate text-xs text-muted">{r.detail}</div>
                      </div>
                      <Badge tone={r.type === 'stored' ? 'success' : 'neutral'}>{r.type === 'stored' ? 'In policy' : r.type === 'trusted' ? 'Trust store' : 'New file'}</Badge>
                      <button type="button" className="rounded-md p-1.5 text-muted hover:bg-surface-2 hover:text-fg" aria-label={`Remove ${r.label}`} onClick={() => setRecipients((rs) => rs.filter((x) => x.key !== r.key))}>
                        <X size={14} />
                      </button>
                    </li>
                  ))}
                </ul>
              ) : (
                <p className="rounded-lg border border-dashed border-border px-3 py-4 text-center text-sm text-muted">No recipients yet.</p>
              )}
              <div className="flex flex-col gap-2 sm:flex-row sm:items-end">
                <Field label="Add from trusted identities" className="min-w-0 flex-1" help={trustedError ? `Trust store unavailable: ${trustedError}` : trusted && !trusted.length ? 'Your trust store is empty.' : undefined}>
                  <select
                    className={inputCls}
                    value=""
                    disabled={!availableTrusted.length}
                    onChange={(e) => {
                      addTrusted(e.target.value)
                      e.target.value = ''
                    }}
                  >
                    <option value="">{trusted === null && !trustedError ? 'Loading…' : availableTrusted.length ? 'Choose a certificate…' : 'No more certificates'}</option>
                    {availableTrusted.map((t) => (
                      <option key={t.id} value={t.id}>
                        {(t.common_name || cn(t.subject)) + (t.expired ? ' (expired)' : '')}
                      </option>
                    ))}
                  </select>
                </Field>
                <input ref={fileInput} type="file" accept={CERT_ACCEPT} multiple className="sr-only" tabIndex={-1} aria-hidden="true" onChange={(e) => void onUpload(e.target.files)} />
                <Button variant="secondary" leftIcon={<Upload />} loading={uploading} onClick={() => fileInput.current?.click()}>
                  Upload .cer / .pem
                </Button>
              </div>
            </fieldset>
          )}

          <fieldset className="space-y-4 rounded-xl border border-border p-4">
            <legend className="px-1 text-sm font-semibold">Permissions</legend>
            <div className="grid gap-4 sm:grid-cols-2">
              <Field label="Printing allowed">
                <select className={inputCls} value={perms.print} onChange={(e) => setPerm('print', e.target.value as PrintLevel)}>
                  {(['none', 'low', 'high'] as const).map((v) => (
                    <option key={v} value={v}>
                      {PRINT_LABELS[v]}
                    </option>
                  ))}
                </select>
              </Field>
              <Field label="Changes allowed">
                <select className={inputCls} value={perms.modify} onChange={(e) => setPerm('modify', e.target.value as ModifyLevel)}>
                  {(['none', 'assembly', 'forms', 'annotations', 'all'] as const).map((v) => (
                    <option key={v} value={v}>
                      {MODIFY_LABELS[v]}
                    </option>
                  ))}
                </select>
              </Field>
            </div>
            <div className="grid gap-3 sm:grid-cols-2">
              <Check checked={perms.copy} onChange={(v) => setPerm('copy', v)} label="Allow copying text, images and other content" />
              <Check checked={perms.accessibility} onChange={(v) => setPerm('accessibility', v)} label="Allow text access for screen readers" />
            </div>
          </fieldset>

          <fieldset className="space-y-4 rounded-xl border border-border p-4">
            <legend className="px-1 text-sm font-semibold">Encryption</legend>
            <Field label="Algorithm" help={encryption === 'rc4-128' ? 'RC4 is weak and only for very old readers.' : undefined}>
              <select className={inputCls} value={encryption} onChange={(e) => setEncryption(e.target.value as EncryptionAlg)}>
                {(['aes-256', 'aes-128', 'rc4-128'] as const).map((v) => (
                  <option key={v} value={v}>
                    {ENCRYPTION_LABELS[v]}
                  </option>
                ))}
              </select>
            </Field>
            <Check checked={encryptMetadata} onChange={setEncryptMetadata} label="Encrypt document metadata" help="Untick to let search engines and indexers read the title, author and keywords." />
          </fieldset>

          {error && <Notice tone="error">{error}</Notice>}
        </div>
        <div className={clsx('flex flex-wrap items-center justify-end gap-2 border-t border-border px-5 py-3')}>
          {editing && kind === 'certificate' && recipients.length === 0 && (
            <span className="mr-auto inline-flex items-center gap-1 text-xs text-muted">
              <Trash2 size={12} aria-hidden="true" /> All recipients removed
            </span>
          )}
          <Button variant="ghost" onClick={onClose}>
            Cancel
          </Button>
          <Button type="submit" loading={saving}>
            {editing ? 'Save changes' : 'Create policy'}
          </Button>
        </div>
      </form>
  )
}
