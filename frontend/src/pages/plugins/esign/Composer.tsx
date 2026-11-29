/**
 * Agreement / template composer: document, participants (roles, authentication, signing order
 * with drag to reorder and stages), field placement, options, preview and send.
 */
import { useCallback, useEffect, useMemo, useState, type DragEvent } from 'react'
import { useNavigate, useParams } from 'react-router-dom'
import { ArrowDown, ArrowUp, Check, Copy, Eye, GripVertical, Plus, Save, Send, Trash, UserPlus, WandSparkles, X } from 'lucide-react'
import clsx from 'clsx'
import { Button, Card, Segmented, Switch, toast } from '../../../components/ui'
import DocPicker, { type PickedDoc } from './DocPicker'
import FieldEditor, { type EditorParticipant } from './FieldEditor'
import {
  agreementPagePath,
  AUTH_LABEL,
  colorFor,
  createAgreement,
  createTemplate,
  detectFields,
  errorMessage,
  getAgreement,
  getConfig,
  getTemplate,
  newKey,
  sendAgreement,
  templatePagePath,
  updateAgreement,
  updateTemplate,
  type AuthMethod,
  type EsignConfig,
  type FieldIn,
  type Role,
  type Routing,
} from './esignApi'
import { ErrorNote, FormRow, inputCls, PageHeader, Spinner, textareaCls } from './ui'
import { translate, useT } from '../../../lib/i18n'

type Step = 'document' | 'participants' | 'fields' | 'send'
const STEPS: { id: Step; label: string }[] = [
  { id: 'document', get label() { return translate('common.document') } },
  { id: 'participants', get label() { return translate('esign.composer.participants') } },
  { id: 'fields', get label() { return translate('esign.composer.fields') } },
  { id: 'send', get label() { return translate('esign.composer.reviewSend') } },
]

const ROLE_OPTIONS: { value: Role; label: string }[] = [
  { value: 'signer', get label() { return translate('esign.composer.signer') } },
  { value: 'approver', get label() { return translate('esign.composer.approver') } },
  { value: 'acceptor', get label() { return translate('esign.composer.acceptor') } },
  { value: 'form_filler', get label() { return translate('esign.composer.formFiller') } },
  { value: 'certified_recipient', get label() { return translate('esign.composer.certifiedRecipient') } },
  { value: 'delegator', get label() { return translate('esign.composer.delegator') } },
  { value: 'cc', get label() { return translate('esign.composer.ccGetsACopy') } },
]

interface Part {
  key: string
  email: string
  name: string
  role: Role
  order: number
  auth_method: AuthMethod
  access_code: string
  phone: string
  private_message: string
  label: string
  can_delegate: boolean
  showMessage: boolean
}

const EMAIL_RE = /^[^@\s<>"',;]+@[^@\s<>"',;]+\.[^@\s<>"',;]+$/

function blankPart(i: number, template: boolean): Part {
  return {
    key: newKey('p'),
    email: '',
    name: '',
    role: 'signer',
    order: i,
    auth_method: 'email',
    access_code: '',
    phone: '',
    private_message: '',
    label: template ? translate('esign.composer.signerCount', { count: i + 1 }) : '',
    can_delegate: true,
    showMessage: false,
  }
}

export default function Composer({ mode = 'agreement' }: { mode?: 'agreement' | 'template' }) {
  const tr = useT()
  const isTemplate = mode === 'template'
  const params = useParams()
  const id = (isTemplate ? params.templateId : params.id) ?? null
  const navigate = useNavigate()
  const [step, setStep] = useState<Step>(id ? 'participants' : 'document')
  const [loading, setLoading] = useState(!!id)
  const [error, setError] = useState<string | null>(null)
  const [config, setConfig] = useState<EsignConfig | null>(null)
  const [name, setName] = useState('')
  const [docName, setDocName] = useState('')
  const [message, setMessage] = useState('')
  const [routing, setRouting] = useState<Routing>('sequential')
  const [expires, setExpires] = useState<number | ''>('')
  const [remindEvery, setRemindEvery] = useState<number | ''>('')
  const [allowDelegation, setAllowDelegation] = useState(true)
  const [allowDownload, setAllowDownload] = useState(true)
  const [callbackUrl, setCallbackUrl] = useState('')
  const [parts, setParts] = useState<Part[]>([blankPart(0, isTemplate)])
  const [fields, setFields] = useState<FieldIn[]>([])
  const [pages, setPages] = useState<[number, number][]>([])
  const [busy, setBusy] = useState<string | null>(null)
  const [sent, setSent] = useState<{ to: string; delivered: boolean; link: string; kind: string }[] | null>(null)
  const [dragIdx, setDragIdx] = useState<number | null>(null)
  const [dirty, setDirty] = useState(false)

  useEffect(() => {
    getConfig().then(setConfig, () => undefined)
  }, [])

  // ---- load ----------------------------------------------------------------------------------
  useEffect(() => {
    if (!id) return
    let alive = true
    setLoading(true)
    const load = isTemplate
      ? getTemplate(id).then((t) => {
          if (!alive) return
          setName(t.name)
          setDocName(t.doc_name ?? '')
          setMessage(t.message)
          setRouting(t.routing)
          setExpires(t.expires_in_days ?? '')
          setRemindEvery(t.reminders?.every_days || '')
          setPages(t.pages ?? [])
          const keys = t.participants.map((_, i) => `p${i}`)
          setParts(
            t.participants.map((p, i) => ({
              ...blankPart(i, true),
              key: keys[i],
              email: p.email ?? '',
              name: p.name ?? '',
              role: p.role,
              order: p.order,
              auth_method: p.auth_method,
              label: p.label,
              private_message: p.private_message ?? '',
            })),
          )
          setFields(
            t.fields.map((f) => ({
              ...f,
              key: f.key || newKey('f'),
              participant: keys[f.participant] ?? keys[0],
              conditional: f.conditional ?? null,
            })),
          )
        })
      : getAgreement(id).then((a) => {
          if (!alive) return
          if (a.status !== 'draft') {
            navigate(`/esign/${a.id}`, { replace: true })
            return
          }
          setName(a.name)
          setDocName(a.doc_name)
          setMessage(a.message)
          setRouting(a.routing)
          setExpires(a.reminder_policy.expires_in_days ?? '')
          setRemindEvery(a.reminder_policy.every_days || '')
          setAllowDelegation(a.allow_delegation)
          setAllowDownload(a.allow_download)
          setCallbackUrl(a.callback_url)
          setPages(a.pages)
          if (a.participants.length)
            setParts(
              a.participants.map((p) => ({
                key: p.id,
                email: p.email,
                name: p.name,
                role: p.role,
                order: p.order,
                auth_method: p.auth_method,
                access_code: '',
                phone: p.phone,
                private_message: p.private_message,
                label: p.label,
                can_delegate: p.can_delegate,
                showMessage: !!p.private_message,
              })),
            )
          setFields(
            a.fields.map((f) => ({
              key: f.id,
              participant: f.participant_id ?? '',
              type: f.type,
              name: f.name,
              label: f.label,
              page: f.page,
              rect: f.rect,
              required: f.required,
              read_only: f.read_only,
              options: f.options,
              validation: f.validation,
              conditional: f.conditional?.field_id ? { field: f.conditional.field_id, equals: f.conditional.equals ?? '' } : null,
              font_size: f.font_size,
              value: typeof f.value === 'string' ? f.value : '',
              anchor: f.anchor,
            })),
          )
        })
    load.then(
      () => alive && setLoading(false),
      (e: unknown) => {
        if (!alive) return
        setError(errorMessage(e))
        setLoading(false)
      },
    )
    return () => {
      alive = false
    }
  }, [id, isTemplate, navigate])

  // ---- derived -------------------------------------------------------------------------------
  const editorParts: EditorParticipant[] = useMemo(
    () =>
      parts.map((p, i) => ({
        key: p.key,
        role: p.role,
        color: colorFor(i),
        label: (isTemplate ? p.label : p.name || p.email) || tr('esign.composer.participantCount', { count: i + 1 }),
      })),
    [parts, isTemplate, tr],
  )

  const problems = useMemo(() => {
    const out: string[] = []
    if (!parts.length) out.push('Add at least one participant.')
    parts.forEach((p, i) => {
      const who = (isTemplate ? p.label : p.email) || `Participant ${i + 1}`
      if (!isTemplate && !EMAIL_RE.test(p.email.trim())) out.push(`${who}: enter a valid email address.`)
      if (isTemplate && p.email && !EMAIL_RE.test(p.email.trim())) out.push(`${who}: the default email is not valid.`)
      if (!isTemplate && p.auth_method === 'access_code' && p.access_code.trim().length < 4) out.push(`${who}: set an access code of at least 4 characters.`)
      if (p.auth_method === 'sms_otp' && !p.phone.trim()) out.push(`${who}: enter a phone number for SMS verification.`)
      if (p.role === 'signer' && !fields.some((f) => f.participant === p.key && f.type === 'signature')) out.push(`${who} signs but has no signature field.`)
    })
    if (parts.every((p) => p.role === 'cc')) out.push('At least one participant must sign, approve or fill in the document.')
    if (isTemplate && new Set(parts.map((p) => p.label.trim())).size !== parts.length) out.push('Each role needs a unique label.')
    return out
  }, [parts, fields, isTemplate])

  // ---- persistence ---------------------------------------------------------------------------
  const agreementBody = useCallback(
    () => ({
      name: name.trim() || docName || 'Agreement',
      message,
      routing,
      expires_in_days: expires === '' ? null : Number(expires),
      reminders: remindEvery === '' ? { every_days: 0 } : { every_days: Number(remindEvery) },
      allow_delegation: allowDelegation,
      allow_download: allowDownload,
      callback_url: callbackUrl.trim() || null,
      participants: parts.map((p, i) => ({
        key: p.key,
        email: p.email.trim(),
        name: p.name.trim(),
        role: p.role,
        order: routing === 'hybrid' ? p.order : i,
        auth_method: p.auth_method,
        access_code: p.auth_method === 'access_code' ? p.access_code.trim() || undefined : undefined,
        phone: p.auth_method === 'sms_otp' ? p.phone.trim() || undefined : undefined,
        private_message: p.private_message,
        label: p.label,
        can_delegate: p.can_delegate,
      })),
      fields: fields.filter((f) => parts.some((p) => p.key === f.participant && p.role !== 'cc')),
    }),
    [name, docName, message, routing, expires, remindEvery, allowDelegation, allowDownload, callbackUrl, parts, fields],
  )

  const templateBody = useCallback(() => {
    const index = Object.fromEntries(parts.map((p, i) => [p.key, i]))
    return {
      name: name.trim() || docName || 'Template',
      message,
      routing,
      expires_in_days: expires === '' ? null : Number(expires),
      reminders: remindEvery === '' ? { every_days: 0 } : { every_days: Number(remindEvery) },
      participants: parts.map((p, i) => ({
        label: p.label.trim() || tr('esign.composer.signerCount', { count: i + 1 }),
        role: p.role,
        order: routing === 'hybrid' ? p.order : i,
        auth_method: p.auth_method === 'access_code' || p.auth_method === 'sms_otp' ? 'email_otp' : p.auth_method,
        email: p.email.trim() || null,
        name: p.name.trim(),
        private_message: p.private_message,
      })),
      fields: fields.filter((f) => f.participant in index && parts[index[f.participant]].role !== 'cc').map((f) => ({ ...f, participant: index[f.participant] })),
    }
  }, [name, docName, message, routing, expires, remindEvery, parts, fields, tr])

  const save = async (quiet = false): Promise<boolean> => {
    if (!id) return false
    setBusy('save')
    setError(null)
    try {
      if (isTemplate) await updateTemplate(id, templateBody())
      else await updateAgreement(id, agreementBody())
      setDirty(false)
      if (!quiet) toast.success(isTemplate ? tr('esign.composer.templateSaved') : tr('esign.composer.draftSaved'))
      return true
    } catch (e) {
      setError(errorMessage(e))
      return false
    } finally {
      setBusy(null)
    }
  }

  const pick = async (d: PickedDoc) => {
    setBusy('create')
    setError(null)
    const base = d.name.replace(/\.pdf$/i, '')
    try {
      if (isTemplate) {
        const t = await createTemplate({ name: name.trim() || base, file_id: d.file_id, doc_id: d.doc_id, participants: [{ label: tr('esign.composer.signer1'), role: 'signer' }] })
        navigate(`/esign/templates/${t.id}/edit`, { replace: true })
      } else {
        const a = await createAgreement({
          name: name.trim() || base,
          file_id: d.file_id,
          doc_id: d.doc_id,
          message: '',
          participants: [],
          fields: [],
          routing: 'sequential',
          expires_in_days: null,
          reminders: null,
          allow_delegation: true,
          allow_download: true,
        })
        navigate(`/esign/${a.id}/edit`, { replace: true })
      }
    } catch (e) {
      setError(errorMessage(e))
    } finally {
      setBusy(null)
    }
  }

  const send = async () => {
    if (!id || problems.length) return
    if (!(await save(true))) return
    setBusy('send')
    try {
      const res = await sendAgreement(id)
      setSent(res.emails ?? [])
      toast.success(tr('common.sentForSignature'))
    } catch (e) {
      setError(errorMessage(e))
    } finally {
      setBusy(null)
    }
  }

  const autoDetect = async () => {
    if (!id || isTemplate) return
    if (dirty && !(await save(true))) return
    setBusy('detect')
    try {
      const res = await detectFields(id)
      const signers = parts.filter((p) => p.role !== 'cc')
      if (!signers.length) {
        toast.info(tr('esign.composer.addParticipantsFirst'))
        return
      }
      const added: FieldIn[] = res.proposals.map((p) => ({
        key: newKey('f'),
        participant: signers[Math.min(p.participant, signers.length - 1)].key,
        type: p.type,
        label: p.label.slice(0, 200),
        page: p.page,
        rect: p.rect,
        required: p.type !== 'checkbox',
        read_only: false,
        options: [],
        validation: {},
        conditional: null,
        font_size: 0,
        value: '',
        anchor: p.anchor,
      }))
      setFields((f) => [...f, ...added])
      setDirty(true)
      toast[added.length ? 'success' : 'info'](added.length ? `Placed ${added.length} field${added.length === 1 ? '' : 's'}` : 'No fields found', added.length ? 'Check them before sending.' : 'Place fields from the palette instead.')
    } catch (e) {
      toast.error(tr('esign.composer.couldNotDetectFields'), errorMessage(e))
    } finally {
      setBusy(null)
    }
  }

  const updatePart = (key: string, patch: Partial<Part>) => {
    setParts((ps) => ps.map((p) => (p.key === key ? { ...p, ...patch } : p)))
    setDirty(true)
  }
  const movePart = (from: number, to: number) => {
    if (to < 0 || to >= parts.length || from === to) return
    setParts((ps) => {
      const next = [...ps]
      const [x] = next.splice(from, 1)
      next.splice(to, 0, x)
      return next
    })
    setDirty(true)
  }

  // ---- render --------------------------------------------------------------------------------
  if (loading) return <Spinner label={isTemplate ? tr('esign.composer.loadingTemplate') : tr('esign.composer.loadingDraft')} />

  if (sent)
    return (
      <div className="mx-auto max-w-2xl px-4 py-12">
        <Card padding="lg" className="text-center">
          <div className="mx-auto mb-3 grid size-12 place-items-center rounded-full bg-emerald-100 text-emerald-700 dark:bg-emerald-500/15 dark:text-emerald-300">
            <Check aria-hidden="true" />
          </div>
          <h1 className="text-xl font-semibold">{tr('common.sentForSignature')}</h1>
          <p className="mt-1 text-sm text-muted">{tr('esign.composer.weWillNotifyYouAs')}</p>
          {sent.some((m) => !m.delivered && m.link) && (
            <div className="mt-5 space-y-2 text-left">
              <p className="text-sm text-muted">{tr('esign.composer.emailIsNotConfiguredOn')}</p>
              {sent
                .filter((m) => !m.delivered && m.link)
                .map((m) => (
                  <div key={m.to + m.link} className="flex items-center gap-2 rounded-lg border border-border px-3 py-2 text-sm">
                    <span className="min-w-0 flex-1 truncate">{m.to}</span>
                    <Button
                      size="xs"
                      variant="secondary"
                      leftIcon={<Copy />}
                      onClick={() => navigator.clipboard.writeText(m.link).then(() => toast.success(tr('common.linkCopied')), () => toast.error(tr('common.couldNotCopy')))}
                    >
                      {tr('common.copyLink')}
                    </Button>
                  </div>
                ))}
            </div>
          )}
          <div className="mt-6 flex justify-center gap-2">
            <Button variant="secondary" onClick={() => navigate('/esign')}>
              {tr('esign.composer.allAgreements')}
            </Button>
            <Button onClick={() => navigate(`/esign/${id}`)}>{tr('esign.composer.trackThisAgreement')}</Button>
          </div>
        </Card>
      </div>
    )

  const stepIdx = STEPS.findIndex((s) => s.id === step)
  const visibleSteps = isTemplate ? STEPS.map((s) => (s.id === 'send' ? { ...s, label: tr('esign.composer.optionsSave') } : s)) : STEPS
  return (
    <div className="mx-auto max-w-[96rem] px-4 py-8">
      <PageHeader
        back={isTemplate ? { to: '/esign/templates', label: tr('common.templates') } : { to: '/esign', label: tr('common.signRequests') }}
        eyebrow={isTemplate ? tr('common.template') : tr('esign.composer.newAgreement')}
        title={name || docName || (isTemplate ? tr('esign.composer.newTemplate') : tr('esign.composer.requestSignatures'))}
        actions={
          id && (
            <Button variant="secondary" leftIcon={<Save />} loading={busy === 'save'} onClick={() => void save()}>
              {isTemplate ? tr('esign.composer.saveTemplate') : tr('esign.composer.saveDraft')}
            </Button>
          )
        }
      />
      <ol className="mb-6 flex flex-wrap gap-2" aria-label={tr('common.steps')}>
        {visibleSteps.map((s, i) => (
          <li key={s.id}>
            <button
              type="button"
              disabled={!id && s.id !== 'document'}
              aria-current={step === s.id ? 'step' : undefined}
              onClick={() => setStep(s.id)}
              className={clsx(
                'flex items-center gap-2 rounded-full border px-3 py-1.5 text-sm transition focus-visible:outline-2 focus-visible:outline-brand-500 disabled:opacity-50',
                step === s.id ? 'border-brand-500 bg-brand-50 text-brand-700 dark:bg-brand-500/15 dark:text-brand-200' : 'border-border text-muted hover:text-fg',
              )}
            >
              <span className={clsx('grid size-5 place-items-center rounded-full text-[11px] font-semibold', i < stepIdx ? 'bg-emerald-600 text-white' : 'bg-surface-2')}>
                {i < stepIdx ? <Check size={12} aria-hidden="true" /> : i + 1}
              </span>
              {s.label}
            </button>
          </li>
        ))}
      </ol>
      {error && <ErrorNote className="mb-4">{error}</ErrorNote>}

      {step === 'document' && (
        <Card padding="lg" className="max-w-3xl">
          <FormRow label={isTemplate ? tr('esign.composer.templateName') : tr('esign.composer.agreementName')} htmlFor="esign-name" className="mb-5">
            <input id="esign-name" className={inputCls} value={name} maxLength={255} onChange={(e) => setName(e.target.value)} placeholder={tr('esign.composer.defaultsToTheDocumentName')} />
          </FormRow>
          {id ? (
            <div className="space-y-3">
              <p className="text-sm">
                {tr('esign.composer.document')} <span className="font-medium">{docName}</span> {tr('esign.composer.lengthPages', { length: pages.length })}
              </p>
              <Button onClick={() => setStep('participants')}>{tr('esign.composer.nextParticipants')}</Button>
            </div>
          ) : (
            <DocPicker onPick={pick} busy={busy === 'create'} />
          )}
        </Card>
      )}

      {step === 'participants' && (
        <Card padding="lg" className="max-w-4xl space-y-5">
          <div className="flex flex-wrap items-center justify-between gap-3">
            <div>
              <h2 className="font-semibold">{tr('esign.composer.whoNeedsToAct')}</h2>
              <p className="text-sm text-muted">
                {routing === 'sequential' ? tr('esign.composer.participantsActOneAfterAnother') : routing === 'parallel' ? tr('esign.composer.everyoneIsAskedAtThe') : tr('esign.composer.participantsWithTheSameStage')}
              </p>
            </div>
            <Segmented
              aria-label={tr('esign.composer.signingOrder')}
              size="sm"
              value={routing}
              onChange={(v) => {
                setRouting(v)
                setDirty(true)
              }}
              options={[
                { value: 'sequential', label: tr('esign.composer.inOrder') },
                { value: 'parallel', label: tr('esign.composer.anyOrder') },
                { value: 'hybrid', label: tr('esign.composer.stages') },
              ]}
            />
          </div>
          <ol className="space-y-3">
            {parts.map((p, i) => (
              <li
                key={p.key}
                draggable
                onDragStart={(e: DragEvent) => {
                  setDragIdx(i)
                  e.dataTransfer.effectAllowed = 'move'
                }}
                onDragOver={(e) => e.preventDefault()}
                onDrop={() => {
                  if (dragIdx !== null) movePart(dragIdx, i)
                  setDragIdx(null)
                }}
                className={clsx('rounded-xl border bg-surface p-3', dragIdx === i ? 'border-brand-500 opacity-70' : 'border-border')}
                style={{ borderLeft: `4px solid ${colorFor(i)}` }}
              >
                <div className="flex flex-wrap items-start gap-2">
                  <div className="flex flex-col items-center gap-0.5 pt-1 text-muted">
                    <GripVertical size={16} className="cursor-grab" aria-hidden="true" />
                    <button type="button" className="rounded p-0.5 hover:bg-surface-2 disabled:opacity-30" disabled={i === 0} onClick={() => movePart(i, i - 1)} aria-label={tr('esign.composer.moveParticipantCountUp', { count: i + 1 })}>
                      <ArrowUp size={13} />
                    </button>
                    <button type="button" className="rounded p-0.5 hover:bg-surface-2 disabled:opacity-30" disabled={i === parts.length - 1} onClick={() => movePart(i, i + 1)} aria-label={tr('esign.composer.moveParticipantCountDown', { count: i + 1 })}>
                      <ArrowDown size={13} />
                    </button>
                  </div>
                  <div className="grid min-w-0 flex-1 gap-2 sm:grid-cols-2 lg:grid-cols-[1.3fr_1fr_0.9fr_0.9fr_auto]">
                    {isTemplate && (
                      <input aria-label={tr('esign.composer.roleLabelCount', { count: i + 1 })} className={inputCls} placeholder={tr('esign.composer.roleLabelEGSigner')} value={p.label} maxLength={80} onChange={(e) => updatePart(p.key, { label: e.target.value })} />
                    )}
                    <input
                      aria-label={tr('esign.composer.emailCount', { count: i + 1 })}
                      type="email"
                      className={clsx(inputCls, !isTemplate && p.email && !EMAIL_RE.test(p.email.trim()) && 'border-red-400')}
                      placeholder={isTemplate ? tr('esign.composer.defaultEmailOptional') : tr('esign.composer.emailAddress')}
                      value={p.email}
                      onChange={(e) => updatePart(p.key, { email: e.target.value })}
                    />
                    <input aria-label={tr('esign.composer.nameCount', { count: i + 1 })} className={inputCls} placeholder={tr('esign.composer.nameOptional')} value={p.name} maxLength={200} onChange={(e) => updatePart(p.key, { name: e.target.value })} />
                    <select aria-label={tr('esign.composer.roleCount', { count: i + 1 })} className={inputCls} value={p.role} onChange={(e) => updatePart(p.key, { role: e.target.value as Role })}>
                      {ROLE_OPTIONS.map((r) => (
                        <option key={r.value} value={r.value}>
                          {r.label}
                        </option>
                      ))}
                    </select>
                    <select aria-label={tr('esign.composer.verificationCount', { count: i + 1 })} className={inputCls} value={p.auth_method} onChange={(e) => updatePart(p.key, { auth_method: e.target.value as AuthMethod })} disabled={p.role === 'cc'}>
                      {(config?.auth_methods ?? ['email', 'access_code', 'email_otp'])
                        .filter((m) => !isTemplate || (m !== 'access_code' && m !== 'sms_otp'))
                        .map((m) => (
                          <option key={m} value={m}>
                            {AUTH_LABEL[m] ?? m}
                          </option>
                        ))}
                      <option value="kba" disabled>
                        {tr('esign.composer.knowledgeBasedNotAvailable')}
                      </option>
                    </select>
                    {routing === 'hybrid' && (
                      <input
                        aria-label={tr('esign.composer.stageCount', { count: i + 1 })}
                        type="number"
                        min={1}
                        max={100}
                        className={clsx(inputCls, 'w-24')}
                        value={p.order + 1}
                        onChange={(e) => updatePart(p.key, { order: Math.max(0, Number(e.target.value) - 1) })}
                        title={tr('esign.composer.stage')}
                      />
                    )}
                  </div>
                  <button
                    type="button"
                    onClick={() => {
                      setParts((ps) => ps.filter((x) => x.key !== p.key))
                      setFields((fs) => fs.filter((f) => f.participant !== p.key))
                      setDirty(true)
                    }}
                    className="rounded-md p-2 text-muted hover:bg-surface-2 hover:text-red-600"
                    aria-label={tr('esign.composer.removeParticipantCount', { count: i + 1 })}
                  >
                    <Trash size={15} />
                  </button>
                </div>
                <div className="mt-2 flex flex-wrap items-center gap-3 pl-7 text-sm">
                  {p.auth_method === 'access_code' && (
                    <input aria-label={tr('common.accessCode')} className={clsx(inputCls, 'w-56')} placeholder={id ? tr('esign.composer.accessCodeEnterAgainTo') : tr('common.accessCode')} value={p.access_code} maxLength={64} onChange={(e) => updatePart(p.key, { access_code: e.target.value })} />
                  )}
                  {p.auth_method === 'sms_otp' && <input aria-label={tr('esign.composer.phone')} className={clsx(inputCls, 'w-56')} placeholder="+15551234567" value={p.phone} onChange={(e) => updatePart(p.key, { phone: e.target.value })} />}
                  <button type="button" className="text-brand-600 hover:underline dark:text-brand-300" onClick={() => updatePart(p.key, { showMessage: !p.showMessage })}>
                    {p.showMessage ? tr('esign.composer.hidePrivateMessage') : tr('esign.composer.addPrivateMessage')}
                  </button>
                </div>
                {p.showMessage && (
                  <textarea aria-label={tr('esign.composer.privateMessage')} rows={2} className={clsx(textareaCls, 'mt-2 ml-7 w-[calc(100%-1.75rem)]')} placeholder={tr('esign.composer.onlyThisParticipantSeesThis')} value={p.private_message} maxLength={2000} onChange={(e) => updatePart(p.key, { private_message: e.target.value })} />
                )}
              </li>
            ))}
          </ol>
          <div className="flex flex-wrap justify-between gap-2">
            <Button
              variant="secondary"
              leftIcon={<UserPlus />}
              disabled={parts.length >= 50}
              onClick={() => {
                setParts((ps) => [...ps, blankPart(ps.length, isTemplate)])
                setDirty(true)
              }}
            >
              {tr('esign.composer.addParticipant')}
            </Button>
            <Button
              onClick={async () => {
                if (await save(true)) setStep('fields')
              }}
              loading={busy === 'save'}
            >
              {tr('esign.composer.nextPlaceFields')}
            </Button>
          </div>
        </Card>
      )}

      {step === 'fields' && id && (
        <div className="space-y-4">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <p className="text-sm text-muted">{tr('esign.composer.lengthFieldValuePlacedEach', { length: fields.length, value: fields.length === 1 ? '' : 's' })}</p>
            <div className="flex gap-2">
              {!isTemplate && (
                <Button variant="secondary" leftIcon={<WandSparkles />} loading={busy === 'detect'} onClick={() => void autoDetect()}>
                  {tr('esign.composer.autoDetectFields')}
                </Button>
              )}
              <Button
                onClick={async () => {
                  if (await save(true)) setStep('send')
                }}
                loading={busy === 'save'}
              >
                {tr('esign.composer.nextReview')}
              </Button>
            </div>
          </div>
          <FieldEditor
            pages={pages}
            pagePath={(n) => (isTemplate ? templatePagePath(id, n) : agreementPagePath(id, n))}
            participants={editorParts}
            fields={fields}
            onChange={(f) => {
              setFields(f)
              setDirty(true)
            }}
          />
        </div>
      )}

      {step === 'send' && id && (
        <div className="grid gap-6 lg:grid-cols-[minmax(0,26rem)_minmax(0,1fr)]">
          <Card padding="lg" className="space-y-4 self-start">
            <FormRow label={isTemplate ? tr('esign.composer.templateName') : tr('esign.composer.agreementName')} htmlFor="esign-name2">
              <input id="esign-name2" className={inputCls} value={name} maxLength={255} onChange={(e) => (setName(e.target.value), setDirty(true))} />
            </FormRow>
            <FormRow label={tr('esign.composer.messageToEveryone')} htmlFor="esign-message">
              <textarea id="esign-message" rows={4} className={textareaCls} value={message} maxLength={5000} onChange={(e) => (setMessage(e.target.value), setDirty(true))} placeholder={tr('esign.composer.pleaseReviewAndSign')} />
            </FormRow>
            <div className="grid grid-cols-2 gap-3">
              <FormRow label={tr('common.expiresAfterDays')} htmlFor="esign-exp">
                <input id="esign-exp" type="number" min={1} max={365} className={inputCls} value={expires} placeholder={tr('common.never')} onChange={(e) => (setExpires(e.target.value ? Number(e.target.value) : ''), setDirty(true))} />
              </FormRow>
              <FormRow label={tr('esign.composer.remindEveryDays')} htmlFor="esign-rem">
                <input id="esign-rem" type="number" min={1} max={30} className={inputCls} value={remindEvery} placeholder={tr('common.off')} onChange={(e) => (setRemindEvery(e.target.value ? Number(e.target.value) : ''), setDirty(true))} />
              </FormRow>
            </div>
            {!isTemplate && (
              <>
                <Switch checked={allowDelegation} onChange={(v) => (setAllowDelegation(v), setDirty(true))} label={tr('esign.composer.participantsMayDelegate')} description={tr('esign.composer.letSomeoneForwardTheirPart')} />
                <Switch checked={allowDownload} onChange={(v) => (setAllowDownload(v), setDirty(true))} label={tr('esign.composer.participantsCanDownloadTheResult')} />
                <FormRow label={tr('esign.composer.webhookUrlOptional')} htmlFor="esign-hook" hint={tr('esign.composer.receivesSignedJsonEventsSent')}>
                  <input id="esign-hook" type="url" className={inputCls} value={callbackUrl} placeholder="https://example.com/hooks/esign" onChange={(e) => (setCallbackUrl(e.target.value), setDirty(true))} />
                </FormRow>
              </>
            )}
            {problems.length > 0 && (
              <ErrorNote>
                <ul className="list-disc space-y-0.5 pl-4">
                  {problems.map((p) => (
                    <li key={p}>{p}</li>
                  ))}
                </ul>
              </ErrorNote>
            )}
            {config?.usage && config.usage.monthly_limit !== null && !isTemplate && (
              <p className="text-xs text-muted">
                {tr('esign.composer.sentThisMonthOfMonthly', { sent_this_month: config.usage.sent_this_month, monthly_limit: config.usage.monthly_limit })}
              </p>
            )}
            <div className="flex flex-wrap justify-end gap-2">
              {isTemplate ? (
                <Button leftIcon={<Save />} loading={busy === 'save'} disabled={problems.length > 0} onClick={async () => (await save()) && navigate('/esign/templates')}>
                  {tr('esign.composer.saveTemplate')}
                </Button>
              ) : (
                <Button leftIcon={<Send />} loading={busy === 'send' || busy === 'save'} disabled={problems.length > 0} onClick={() => void send()}>
                  {tr('esign.composer.sendForSignature')}
                </Button>
              )}
            </div>
          </Card>
          <div className="min-w-0">
            <h2 className="mb-2 flex items-center gap-1.5 text-sm font-semibold">
              <Eye size={15} aria-hidden="true" /> {tr('common.preview')}
            </h2>
            <ul className="mb-3 flex flex-wrap gap-2 text-xs">
              {editorParts.map((p, i) => (
                <li key={p.key} className="flex items-center gap-1.5 rounded-full border border-border px-2 py-1">
                  <span className="size-2.5 rounded-full" style={{ backgroundColor: p.color }} aria-hidden="true" />
                  {routing === 'sequential' ? `${i + 1}. ` : routing === 'hybrid' ? tr('esign.composer.stageCount2', { count: parts[i].order + 1 }) : ''}
                  {p.label}
                  {parts[i].role === 'cc' ? ' (CC)' : ''}
                </li>
              ))}
            </ul>
            <FieldEditor readOnly pages={pages} pagePath={(n) => (isTemplate ? templatePagePath(id, n, 1) : agreementPagePath(id, n, 1))} participants={editorParts} fields={fields} />
          </div>
        </div>
      )}
      {step !== 'document' && !id && (
        <p className="text-sm text-muted">
          <X size={14} className="inline" aria-hidden="true" /> {tr('esign.composer.chooseADocumentFirst')}
          <button type="button" className="text-brand-600 underline" onClick={() => setStep('document')}>
            <Plus size={12} className="inline" aria-hidden="true" /> {tr('esign.composer.pickOne')}
          </button>
        </p>
      )}
    </div>
  )
}
