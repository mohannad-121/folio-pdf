/**
 * E-sign workflows (Acrobat Sign "custom workflows"): a reusable signing order with roles,
 * conditional steps, document slots filled from templates, locked settings, CCs and actions that
 * run when everyone has finished. Start one to send an agreement in a few clicks.
 */
import { useCallback, useEffect, useId, useMemo, useState, type DragEvent, type KeyboardEvent } from 'react'
import { useNavigate } from 'react-router-dom'
import { ArrowDown, ArrowUp, Copy, FileUp, GitBranch, GripVertical, Lock, LockOpen, Pencil, Play, Plus, Trash, Workflow as WorkflowIcon, X } from 'lucide-react'
import clsx from 'clsx'
import { Badge, Button, Card, Dialog, EmptyState, Skeleton, Switch, toast } from '../../../components/ui'
import { uploadFiles } from '../../../lib/api'
import {
  AUTH_LABEL,
  createWorkflow,
  deleteWorkflow,
  errorMessage,
  fmtDate,
  listTemplates,
  listWorkflows,
  startWorkflow,
  updateWorkflow,
  type AuthMethod,
  type ConditionOp,
  type DocumentSlot,
  type Role,
  type Template,
  type Workflow,
  type WorkflowIn,
  type WorkflowStep,
} from './esignApi'
import { ErrorNote, FormRow, inputCls, PageHeader, SubNav, textareaCls } from './ui'
import { translate, useT } from '../../../lib/i18n'

const ROLE_OPTIONS: { value: Role; label: string }[] = [
  { value: 'signer', get label() { return translate('esign.workflows.signs') } },
  { value: 'approver', get label() { return translate('esign.workflows.approves') } },
  { value: 'acceptor', get label() { return translate('esign.workflows.accepts') } },
  { value: 'form_filler', get label() { return translate('esign.workflows.fillsIn') } },
  { value: 'certified_recipient', get label() { return translate('esign.workflows.acknowledgesReceipt') } },
  { value: 'delegator', get label() { return translate('esign.workflows.delegates') } },
]
const AUTH_OPTIONS: AuthMethod[] = ['email', 'email_otp', 'access_code', 'sms_otp', 'account']
const OP_LABEL: Record<ConditionOp, string> = { eq: 'is', get neq() { return translate('esign.workflows.isNot') }, contains: 'contains' }

const selectCls = `${inputCls} pr-8`

function emptyWorkflow(): WorkflowIn {
  return {
    name: '',
    description: '',
    message: '',
    expires_in_days: null,
    steps: [{ role: 'signer', recipient_slot: 'Signer', auth_method: 'email', condition: null }],
    document_slots: [{ key: 'doc1', label: translate('common.document'), template_id: null, required: true }],
    locked: { message: false, expiry: false, auth: false },
    cc: [],
    post_actions: { email_copies: [], webhook_url: null },
  }
}

const splitEmails = (v: string) =>
  v
    .split(/[\s,;]+/)
    .map((x) => x.trim())
    .filter(Boolean)

export default function Workflows() {
  const tr = useT()
  const [items, setItems] = useState<Workflow[] | null>(null)
  const [templates, setTemplates] = useState<Template[]>([])
  const [error, setError] = useState<string | null>(null)
  const [editing, setEditing] = useState<{ id: string | null; body: WorkflowIn } | null>(null)
  const [starting, setStarting] = useState<Workflow | null>(null)
  const [deleting, setDeleting] = useState<Workflow | null>(null)

  const load = useCallback(
    () =>
      listWorkflows().then(
        (r) => {
          setItems(r.items)
          setError(null)
        },
        (e: unknown) => setError(errorMessage(e)),
      ),
    [],
  )
  useEffect(() => {
    void load()
    listTemplates().then(
      (r) => setTemplates([...r.items, ...(r.shared ?? [])]),
      () => setTemplates([]),
    )
  }, [load])

  const remove = async (w: Workflow) => {
    try {
      await deleteWorkflow(w.id)
      toast.success(tr('esign.workflows.workflowDeleted'), w.name)
      void load()
    } catch (e) {
      toast.error(tr('common.couldNotDelete'), errorMessage(e))
    } finally {
      setDeleting(null)
    }
  }

  return (
    <div className="mx-auto max-w-7xl px-4 py-8 sm:py-10">
      <PageHeader
        eyebrow={tr('common.eSignatures')}
        title={tr('common.workflows')}
        description={tr('esign.workflows.aWorkflowFixesWhoSigns')}
        back={{ to: '/esign/templates', label: tr('common.templates') }}
        actions={
          <Button leftIcon={<Plus />} onClick={() => setEditing({ id: null, body: emptyWorkflow() })}>
            {tr('esign.workflows.newWorkflow')}
          </Button>
        }
      />
      <SubNav />
      {error && <ErrorNote className="mb-4">{error}</ErrorNote>}
      {!items ? (
        <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
          {[0, 1, 2].map((i) => (
            <Skeleton key={i} className="h-40 rounded-xl" />
          ))}
        </div>
      ) : items.length === 0 ? (
        <Card padding="md">
          <EmptyState
            icon={<WorkflowIcon />}
            title={tr('esign.workflows.noWorkflowsYet')}
            description={tr('esign.workflows.startFromYourTemplatesAdd')}
            action={
              <Button leftIcon={<Plus />} onClick={() => setEditing({ id: null, body: emptyWorkflow() })}>
                {tr('esign.workflows.newWorkflow')}
              </Button>
            }
          />
        </Card>
      ) : (
        <ul className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
          {items.map((w) => {
            const locks = Object.entries(w.locked).filter(([, v]) => v).map(([k]) => k)
            return (
              <li key={w.id}>
                <Card padding="md" className="flex h-full flex-col gap-3">
                  <div className="min-w-0">
                    <h2 className="truncate font-semibold">{w.name}</h2>
                    {w.description && <p className="line-clamp-2 text-sm text-muted">{w.description}</p>}
                    <ol className="mt-2 flex flex-wrap items-center gap-1 text-xs">
                      {w.steps.map((s, i) => (
                        <li key={i} className="flex items-center gap-1">
                          {i > 0 && <span className="text-muted">→</span>}
                          <Badge tone={s.condition ? 'warning' : 'neutral'}>
                            {s.condition && <GitBranch size={10} aria-label={tr('esign.workflows.conditional')} />} {s.recipient_slot}
                          </Badge>
                        </li>
                      ))}
                    </ol>
                    <p className="mt-2 text-xs text-muted">
                      {tr('esign.workflows.lengthDocumentValueStartedRuns', { length: w.document_slots.length, value: w.document_slots.length === 1 ? '' : 's', runs: w.runs, value2: w.runs === 1 ? '' : 's', date: fmtDate(w.updated, false) })}
                      {locks.length ? tr('esign.workflows.lockedLocks', { locks: locks.join(', ') }) : ''}
                    </p>
                  </div>
                  <div className="mt-auto flex flex-wrap gap-2">
                    <Button size="sm" leftIcon={<Play />} onClick={() => setStarting(w)}>
                      {tr('esign.workflows.start')}
                    </Button>
                    <Button size="sm" variant="secondary" leftIcon={<Pencil />} onClick={() => setEditing({ id: w.id, body: toInput(w) })}>
                      {tr('common.edit')}
                    </Button>
                    <Button size="sm" variant="ghost" leftIcon={<Copy />} onClick={() => setEditing({ id: null, body: { ...toInput(w), name: `${w.name} (copy)` } })} aria-label={tr('esign.workflows.duplicateName', { name: w.name })}>
                      {tr('common.duplicate')}
                    </Button>
                    <Button size="sm" variant="ghost" aria-label={tr('esign.workflows.deleteName', { name: w.name })} onClick={() => setDeleting(w)}>
                      <Trash size={14} aria-hidden="true" />
                    </Button>
                  </div>
                </Card>
              </li>
            )
          })}
        </ul>
      )}
      {editing && (
        <WorkflowEditor
          key={editing.id ?? 'new'}
          id={editing.id}
          initial={editing.body}
          templates={templates}
          onClose={() => setEditing(null)}
          onSaved={(w) => {
            setEditing(null)
            for (const warning of w.warnings ?? []) toast.info(warning)
            toast.success(tr('esign.workflows.workflowSaved'), w.name)
            void load()
          }}
        />
      )}
      {starting && <StartDialog workflow={starting} onClose={() => setStarting(null)} />}
      <Dialog open={!!deleting} onClose={() => setDeleting(null)} size="sm" title={tr('esign.workflows.deleteWorkflow')} description={deleting ? tr('esign.workflows.nameWillBeRemovedAgreements', { name: deleting.name }) : undefined}>
        <div className="flex justify-end gap-2 px-5 py-4">
          <Button variant="ghost" onClick={() => setDeleting(null)}>
            {tr('common.cancel')}
          </Button>
          <Button variant="danger" onClick={() => deleting && void remove(deleting)}>
            {tr('common.delete')}
          </Button>
        </div>
      </Dialog>
    </div>
  )
}

function toInput(w: Workflow): WorkflowIn {
  return {
    name: w.name,
    description: w.description,
    message: w.message,
    expires_in_days: w.expires_in_days,
    steps: w.steps.map((s) => ({ ...s, condition: s.condition ?? null })),
    document_slots: w.document_slots,
    locked: { ...w.locked },
    cc: [...w.cc],
    post_actions: { email_copies: [...(w.post_actions.email_copies ?? [])], webhook_url: w.post_actions.webhook_url ?? null },
  }
}

// ---- editor ---------------------------------------------------------------------------------------

function LockToggle({ locked, onChange, what }: { locked: boolean; onChange: (b: boolean) => void; what: string }) {
  const tr = useT()
  return (
    <button
      type="button"
      aria-pressed={locked}
      onClick={() => onChange(!locked)}
      title={locked ? tr('esign.workflows.sendersCannotChangeTheWhat', { what }) : tr('esign.workflows.sendersMayChangeTheWhat', { what })}
      className={clsx('inline-flex h-7 items-center gap-1 rounded-md border px-2 text-xs font-medium transition focus-visible:outline-2 focus-visible:outline-brand-500', locked ? 'border-amber-400 bg-amber-50 text-amber-900 dark:border-amber-500/40 dark:bg-amber-500/10 dark:text-amber-200' : 'border-border text-muted hover:text-fg')}
    >
      {locked ? <Lock size={12} aria-hidden="true" /> : <LockOpen size={12} aria-hidden="true" />} {locked ? tr('esign.workflows.locked') : tr('esign.workflows.unlocked')}
    </button>
  )
}

function WorkflowEditor({ id, initial, templates, onClose, onSaved }: { id: string | null; initial: WorkflowIn; templates: Template[]; onClose: () => void; onSaved: (w: Workflow) => void }) {
  const tr = useT()
  const [body, setBody] = useState<WorkflowIn>(initial)
  const [ccText, setCcText] = useState(initial.cc.join('\n'))
  const [copiesText, setCopiesText] = useState(initial.post_actions.email_copies.join('\n'))
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [dragFrom, setDragFrom] = useState<number | null>(null)
  const [dragOver, setDragOver] = useState<number | null>(null)
  const uid = useId()

  const patch = (p: Partial<WorkflowIn>) => setBody((b) => ({ ...b, ...p }))
  const setStep = (i: number, p: Partial<WorkflowStep>) => setBody((b) => ({ ...b, steps: b.steps.map((s, j) => (j === i ? { ...s, ...p } : s)) }))
  const moveStep = (from: number, to: number) =>
    setBody((b) => {
      if (to < 0 || to >= b.steps.length || from === to) return b
      const steps = b.steps.slice()
      const [s] = steps.splice(from, 1)
      steps.splice(to, 0, s)
      return { ...b, steps }
    })
  const setSlot = (i: number, p: Partial<DocumentSlot>) => setBody((b) => ({ ...b, document_slots: b.document_slots.map((s, j) => (j === i ? { ...s, ...p } : s)) }))

  // Fields the chosen templates define, for step conditions.
  const fieldNames = useMemo(() => {
    const names = new Set<string>()
    for (const sl of body.document_slots) {
      const t = templates.find((x) => x.id === sl.template_id)
      for (const f of t?.fields ?? []) if (f.name && !['signature', 'initials', 'attachment', 'stamp'].includes(f.type)) names.add(f.name)
    }
    return [...names].sort()
  }, [body.document_slots, templates])
  const slotNames = useMemo(() => [...new Set(body.steps.map((s) => s.recipient_slot.trim()).filter(Boolean))], [body.steps])
  const templateRoles = useMemo(() => {
    const roles = new Set<string>()
    for (const sl of body.document_slots) for (const p of templates.find((x) => x.id === sl.template_id)?.participants ?? []) roles.add(p.label)
    return [...roles]
  }, [body.document_slots, templates])
  const unmatched = templateRoles.filter((r) => !slotNames.some((s) => s.toLowerCase() === r.toLowerCase()))

  const onDragStart = (i: number) => (e: DragEvent) => {
    setDragFrom(i)
    e.dataTransfer.effectAllowed = 'move'
    e.dataTransfer.setData('text/plain', String(i))
  }
  const onDrop = (i: number) => (e: DragEvent) => {
    e.preventDefault()
    if (dragFrom !== null) moveStep(dragFrom, i)
    setDragFrom(null)
    setDragOver(null)
  }
  const onHandleKey = (i: number) => (e: KeyboardEvent) => {
    if (e.key === 'ArrowUp' && e.altKey) {
      e.preventDefault()
      moveStep(i, i - 1)
    } else if (e.key === 'ArrowDown' && e.altKey) {
      e.preventDefault()
      moveStep(i, i + 1)
    }
  }

  const save = async () => {
    setBusy(true)
    setError(null)
    try {
      const payload: WorkflowIn = {
        ...body,
        name: body.name.trim(),
        cc: splitEmails(ccText),
        post_actions: { email_copies: splitEmails(copiesText), webhook_url: body.post_actions.webhook_url?.trim() || null },
        steps: body.steps.map((s) => ({ ...s, recipient_slot: s.recipient_slot.trim(), condition: s.condition && s.condition.field.trim() ? { ...s.condition, field: s.condition.field.trim() } : null })),
        document_slots: body.document_slots.map((s, i) => ({ ...s, key: s.key || `doc${i + 1}`, label: s.label.trim() || tr('esign.workflows.documentCount', { count: i + 1 }), template_id: s.template_id || null })),
      }
      const w = id ? await updateWorkflow(id, payload) : await createWorkflow(payload)
      onSaved(w)
    } catch (e) {
      setError(errorMessage(e))
    } finally {
      setBusy(false)
    }
  }

  return (
    <Dialog open onClose={onClose} size="lg" title={id ? tr('esign.workflows.editWorkflow') : tr('esign.workflows.newWorkflow')} description={tr('esign.workflows.stepsRunTopToBottom')}>
      <div className="max-h-[70vh] space-y-6 overflow-y-auto px-5 py-4">
        {error && <ErrorNote>{error}</ErrorNote>}
        <section className="grid gap-3 sm:grid-cols-2">
          <FormRow label={tr('common.name')} htmlFor={`${uid}-name`}>
            <input id={`${uid}-name`} className={inputCls} value={body.name} maxLength={255} onChange={(e) => patch({ name: e.target.value })} data-autofocus />
          </FormRow>
          <FormRow label={tr('common.description')} htmlFor={`${uid}-desc`}>
            <input id={`${uid}-desc`} className={inputCls} value={body.description} maxLength={2000} onChange={(e) => patch({ description: e.target.value })} />
          </FormRow>
          <div className="sm:col-span-2">
            <div className="mb-1 flex items-center justify-between">
              <label htmlFor={`${uid}-msg`} className="text-xs font-medium text-muted">
                {tr('esign.workflows.messageToRecipients')}
              </label>
              <LockToggle what="message" locked={body.locked.message} onChange={(message) => patch({ locked: { ...body.locked, message } })} />
            </div>
            <textarea id={`${uid}-msg`} rows={3} className={textareaCls} value={body.message} maxLength={5000} onChange={(e) => patch({ message: e.target.value })} />
          </div>
          <div>
            <div className="mb-1 flex items-center justify-between">
              <label htmlFor={`${uid}-exp`} className="text-xs font-medium text-muted">
                {tr('common.expiresAfterDays')}
              </label>
              <LockToggle what="expiry" locked={body.locked.expiry} onChange={(expiry) => patch({ locked: { ...body.locked, expiry } })} />
            </div>
            <input id={`${uid}-exp`} type="number" min={1} max={365} className={inputCls} value={body.expires_in_days ?? ''} placeholder={tr('esign.workflows.noExpiry')} onChange={(e) => patch({ expires_in_days: e.target.value ? Math.max(1, Math.min(365, Number(e.target.value))) : null })} />
          </div>
          <div className="flex items-end justify-between gap-2">
            <span className="text-xs text-muted">{tr('esign.workflows.verificationMethodsBelow')}</span>
            <LockToggle what={tr('esign.workflows.verificationMethods')} locked={body.locked.auth} onChange={(auth) => patch({ locked: { ...body.locked, auth } })} />
          </div>
        </section>

        <section aria-labelledby={`${uid}-steps`}>
          <div className="mb-2 flex items-center justify-between">
            <h3 id={`${uid}-steps`} className="text-sm font-semibold">
              {tr('common.steps')}
            </h3>
            <Button size="xs" variant="secondary" leftIcon={<Plus />} onClick={() => patch({ steps: [...body.steps, { role: 'signer', recipient_slot: `Signer ${body.steps.length + 1}`, auth_method: 'email', condition: null }] })} disabled={body.steps.length >= 50}>
              {tr('esign.workflows.addStep')}
            </Button>
          </div>
          <ol className="space-y-2">
            {body.steps.map((s, i) => (
              <li
                key={i}
                onDragOver={(e) => {
                  e.preventDefault()
                  if (dragOver !== i) setDragOver(i)
                }}
                onDragLeave={() => dragOver === i && setDragOver(null)}
                onDrop={onDrop(i)}
                className={clsx('rounded-xl border bg-surface p-3', dragOver === i && dragFrom !== i ? 'border-brand-500 ring-2 ring-brand-500/30' : 'border-border', dragFrom === i && 'opacity-60')}
              >
                <div className="flex flex-wrap items-center gap-2">
                  <span
                    draggable
                    onDragStart={onDragStart(i)}
                    onDragEnd={() => (setDragFrom(null), setDragOver(null))}
                    tabIndex={0}
                    role="button"
                    aria-label={tr('esign.workflows.stepCountDragOrPress', { count: i + 1 })}
                    onKeyDown={onHandleKey(i)}
                    className="grid size-7 cursor-grab place-items-center rounded-md text-muted hover:bg-surface-2 focus-visible:outline-2 focus-visible:outline-brand-500"
                  >
                    <GripVertical size={14} aria-hidden="true" />
                  </span>
                  <span className="grid size-6 place-items-center rounded-full bg-surface-2 text-xs font-semibold">{i + 1}</span>
                  <input aria-label={tr('esign.workflows.stepCountRecipient', { count: i + 1 })} className={clsx(inputCls, 'min-w-32 flex-1')} value={s.recipient_slot} maxLength={80} list={`${uid}-roles`} onChange={(e) => setStep(i, { recipient_slot: e.target.value })} placeholder={tr('esign.workflows.recipientEGClient')} />
                  <select aria-label={tr('esign.workflows.stepCountAction', { count: i + 1 })} className={clsx(selectCls, 'w-auto')} value={s.role} onChange={(e) => setStep(i, { role: e.target.value as Role })}>
                    {ROLE_OPTIONS.map((o) => (
                      <option key={o.value} value={o.value}>
                        {o.label}
                      </option>
                    ))}
                  </select>
                  <select aria-label={tr('esign.workflows.stepCountVerification', { count: i + 1 })} className={clsx(selectCls, 'w-auto')} value={s.auth_method} onChange={(e) => setStep(i, { auth_method: e.target.value as AuthMethod })}>
                    {AUTH_OPTIONS.map((a) => (
                      <option key={a} value={a}>
                        {AUTH_LABEL[a] ?? a}
                      </option>
                    ))}
                  </select>
                  <span className="ms-auto flex gap-1">
                    <Button size="xs" variant="ghost" aria-label={tr('esign.workflows.moveStepCountUp', { count: i + 1 })} disabled={i === 0} onClick={() => moveStep(i, i - 1)}>
                      <ArrowUp size={13} aria-hidden="true" />
                    </Button>
                    <Button size="xs" variant="ghost" aria-label={tr('esign.workflows.moveStepCountDown', { count: i + 1 })} disabled={i === body.steps.length - 1} onClick={() => moveStep(i, i + 1)}>
                      <ArrowDown size={13} aria-hidden="true" />
                    </Button>
                    <Button size="xs" variant="ghost" aria-label={tr('esign.workflows.removeStepCount', { count: i + 1 })} disabled={body.steps.length === 1} onClick={() => patch({ steps: body.steps.filter((_, j) => j !== i) })}>
                      <X size={13} aria-hidden="true" />
                    </Button>
                  </span>
                </div>
                <div className="mt-2 flex flex-wrap items-center gap-2 ps-9 text-xs">
                  <Switch size="sm" checked={!!s.condition} onChange={(on) => setStep(i, { condition: on ? { field: fieldNames[0] ?? '', op: 'eq', value: '' } : null })} label={tr('esign.workflows.onlyWhen')} />
                  {s.condition && (
                    <>
                      <input aria-label={tr('esign.workflows.stepCountConditionField', { count: i + 1 })} className={clsx(inputCls, 'h-8 w-40')} list={`${uid}-fields`} value={s.condition.field} placeholder={tr('esign.workflows.fieldNamePlaceholder')} onChange={(e) => setStep(i, { condition: { ...s.condition!, field: e.target.value } })} />
                      <select aria-label={tr('esign.workflows.stepCountConditionOperator', { count: i + 1 })} className={clsx(selectCls, 'h-8 w-auto')} value={s.condition.op} onChange={(e) => setStep(i, { condition: { ...s.condition!, op: e.target.value as ConditionOp } })}>
                        {(Object.keys(OP_LABEL) as ConditionOp[]).map((op) => (
                          <option key={op} value={op}>
                            {OP_LABEL[op]}
                          </option>
                        ))}
                      </select>
                      <input aria-label={tr('esign.workflows.stepCountConditionValue', { count: i + 1 })} className={clsx(inputCls, 'h-8 w-36')} value={s.condition.value} maxLength={500} placeholder={tr('esign.workflows.valuePlaceholder')} onChange={(e) => setStep(i, { condition: { ...s.condition!, value: e.target.value } })} />
                      <span className="text-muted">{i === 0 ? tr('esign.workflows.checkedAgainstPreFilledValues') : tr('esign.workflows.checkedWhenTheStepBefore')}</span>
                    </>
                  )}
                  {i > 0 && (
                    <label className="ms-auto inline-flex items-center gap-1 text-muted">
                      <input type="checkbox" checked={s.order != null && s.order === (body.steps[i - 1].order ?? i - 1)} onChange={(e) => setStep(i, { order: e.target.checked ? (body.steps[i - 1].order ?? i - 1) : null })} />
                      {tr('esign.workflows.atTheSameTimeAs', { i })}
                    </label>
                  )}
                </div>
              </li>
            ))}
          </ol>
          <datalist id={`${uid}-roles`}>
            {templateRoles.map((r) => (
              <option key={r} value={r} />
            ))}
          </datalist>
          <datalist id={`${uid}-fields`}>
            {fieldNames.map((f) => (
              <option key={f} value={f} />
            ))}
          </datalist>
          {unmatched.length > 0 && <p className="mt-2 text-xs text-amber-700 dark:text-amber-300">{tr('esign.workflows.templateRolesWithoutAStep', { unmatched: unmatched.join(', ') })}</p>}
        </section>

        <section aria-labelledby={`${uid}-docs`}>
          <div className="mb-2 flex items-center justify-between">
            <h3 id={`${uid}-docs`} className="text-sm font-semibold">
              {tr('common.documents')}
            </h3>
            <Button size="xs" variant="secondary" leftIcon={<Plus />} disabled={body.document_slots.length >= 10} onClick={() => patch({ document_slots: [...body.document_slots, { key: `doc${body.document_slots.length + 1}`, label: '', template_id: null, required: false }] })}>
              {tr('esign.workflows.addDocument')}
            </Button>
          </div>
          <ul className="space-y-2">
            {body.document_slots.map((sl, i) => (
              <li key={i} className="flex flex-wrap items-center gap-2 rounded-xl border border-border p-3">
                <input aria-label={tr('esign.workflows.documentCountLabel', { count: i + 1 })} className={clsx(inputCls, 'min-w-32 flex-1')} value={sl.label} maxLength={120} placeholder={tr('esign.workflows.documentCount', { count: i + 1 })} onChange={(e) => setSlot(i, { label: e.target.value })} />
                <select aria-label={tr('esign.workflows.documentCountTemplate', { count: i + 1 })} className={clsx(selectCls, 'w-auto min-w-44')} value={sl.template_id ?? ''} onChange={(e) => setSlot(i, { template_id: e.target.value || null })}>
                  <option value="">{tr('esign.workflows.senderAttachesAFile')}</option>
                  {templates.map((t) => (
                    <option key={t.id} value={t.id}>
                      {t.name}
                      {t.readonly ? ' (shared)' : ''}
                    </option>
                  ))}
                </select>
                <Switch size="sm" checked={sl.required} onChange={(required) => setSlot(i, { required })} label={tr('common.required')} />
                <Button size="xs" variant="ghost" aria-label={tr('esign.workflows.removeDocumentCount', { count: i + 1 })} disabled={body.document_slots.length === 1} onClick={() => patch({ document_slots: body.document_slots.filter((_, j) => j !== i) })}>
                  <X size={13} aria-hidden="true" />
                </Button>
              </li>
            ))}
          </ul>
          <p className="mt-1 text-xs text-muted">{tr('esign.workflows.severalDocumentsAreCombinedInto')}</p>
        </section>

        <section className="grid gap-3 sm:grid-cols-2">
          <FormRow label={tr('esign.workflows.alwaysCopyCc')} htmlFor={`${uid}-cc`} hint={tr('esign.workflows.eMailAddressesOnePer')}>
            <textarea id={`${uid}-cc`} rows={3} className={textareaCls} value={ccText} onChange={(e) => setCcText(e.target.value)} placeholder="legal@example.com" />
          </FormRow>
          <FormRow label={tr('esign.workflows.whenEveryoneHasFinishedEmail')} htmlFor={`${uid}-copies`} hint={tr('esign.workflows.forArchivesOrRecordSystems')}>
            <textarea id={`${uid}-copies`} rows={3} className={textareaCls} value={copiesText} onChange={(e) => setCopiesText(e.target.value)} placeholder="archive@example.com" />
          </FormRow>
          <FormRow label={tr('esign.workflows.andNotifyThisWebhook')} htmlFor={`${uid}-hook`} hint={tr('esign.workflows.httpsAddressSignedLikeOther')} className="sm:col-span-2">
            <input id={`${uid}-hook`} type="url" className={inputCls} value={body.post_actions.webhook_url ?? ''} placeholder="https://example.com/hooks/esign" onChange={(e) => patch({ post_actions: { ...body.post_actions, webhook_url: e.target.value } })} />
          </FormRow>
        </section>
      </div>
      <div className="flex justify-end gap-2 border-t border-border px-5 py-3">
        <Button variant="ghost" onClick={onClose}>
          {tr('common.cancel')}
        </Button>
        <Button loading={busy} disabled={!body.name.trim() || body.steps.some((s) => !s.recipient_slot.trim())} onClick={() => void save()}>
          {tr('esign.workflows.saveWorkflow')}
        </Button>
      </div>
    </Dialog>
  )
}

// ---- start ----------------------------------------------------------------------------------------

function StartDialog({ workflow, onClose }: { workflow: Workflow; onClose: () => void }) {
  const tr = useT()
  const navigate = useNavigate()
  const uid = useId()
  const slots = useMemo(() => [...new Map(workflow.steps.map((s) => [s.recipient_slot.toLowerCase(), s])).values()], [workflow.steps])
  const [recipients, setRecipients] = useState<Record<string, { email: string; name: string; auth_method?: AuthMethod; access_code?: string; phone?: string }>>({})
  const [docs, setDocs] = useState<Record<string, { include: boolean; file_id?: string; name?: string }>>({})
  const [name, setName] = useState(workflow.name)
  const [message, setMessage] = useState(workflow.message)
  const [expires, setExpires] = useState<number | null>(workflow.expires_in_days)
  const [busy, setBusy] = useState<'send' | 'draft' | null>(null)
  const [uploading, setUploading] = useState<string | null>(null)
  const [error, setError] = useState<string | null>(null)

  const setR = (slot: string, p: Partial<{ email: string; name: string; auth_method?: AuthMethod; access_code?: string; phone?: string }>) => setRecipients((r) => ({ ...r, [slot]: { ...(r[slot] ?? { email: '', name: '' }), ...p } }))

  const pick = async (key: string, file: File | undefined) => {
    if (!file) return
    setUploading(key)
    try {
      const [out] = await uploadFiles([file])
      setDocs((d) => ({ ...d, [key]: { include: true, file_id: out.file_id, name: out.name } }))
    } catch (e) {
      toast.error(tr('common.uploadFailed'), errorMessage(e))
    } finally {
      setUploading(null)
    }
  }

  const go = async (send: boolean) => {
    setBusy(send ? 'send' : 'draft')
    setError(null)
    try {
      const documents: Record<string, { include?: boolean; file_id?: string }> = {}
      for (const sl of workflow.document_slots) {
        const d = docs[sl.key]
        if (d?.file_id) documents[sl.key] = { include: true, file_id: d.file_id }
        else if (d && !d.include) documents[sl.key] = { include: false }
        else if (!sl.required && sl.template_id && d?.include === false) documents[sl.key] = { include: false }
      }
      const body = {
        name: name.trim() || undefined,
        documents,
        recipients: Object.fromEntries(
          slots.map((s) => {
            const r = recipients[s.recipient_slot.toLowerCase()] ?? { email: '', name: '' }
            return [s.recipient_slot, { email: r.email.trim(), name: r.name.trim(), ...(r.auth_method && !workflow.locked.auth ? { auth_method: r.auth_method } : {}), ...(r.access_code ? { access_code: r.access_code } : {}), ...(r.phone ? { phone: r.phone } : {}) }]
          }),
        ),
        ...(workflow.locked.message ? {} : { message }),
        ...(workflow.locked.expiry || expires == null ? {} : { expires_in_days: expires }),
        send,
      }
      const a = await startWorkflow(workflow.id, body)
      for (const w of a.warnings ?? []) toast.info(w)
      const undelivered = (a.emails ?? []).filter((m) => !m.delivered && m.link)
      if (undelivered.length) toast.info(tr('esign.workflows.someInvitationsWereNotEmailed'), tr('esign.workflows.copyTheirLinksFromThe'))
      toast.success(send ? tr('common.sentForSignature') : tr('esign.workflows.draftCreated'))
      navigate(send ? `/esign/${a.id}` : `/esign/${a.id}/edit`)
    } catch (e) {
      setError(errorMessage(e))
    } finally {
      setBusy(null)
    }
  }

  const missing = slots.some((s) => !(recipients[s.recipient_slot.toLowerCase()]?.email ?? '').trim()) || workflow.document_slots.some((sl) => sl.required && !sl.template_id && !docs[sl.key]?.file_id)

  return (
    <Dialog open onClose={onClose} size="lg" title={tr('esign.workflows.startName', { name: workflow.name })} description={tr('esign.workflows.fillInWhoTakesEach')}>
      <div className="max-h-[70vh] space-y-5 overflow-y-auto px-5 py-4">
        {error && <ErrorNote>{error}</ErrorNote>}
        <FormRow label={tr('esign.workflows.agreementName')} htmlFor={`${uid}-name`}>
          <input id={`${uid}-name`} className={inputCls} value={name} maxLength={255} onChange={(e) => setName(e.target.value)} />
        </FormRow>
        <section aria-label={tr('common.recipients')} className="space-y-3">
          {slots.map((s) => {
            const key = s.recipient_slot.toLowerCase()
            const r = recipients[key]
            const auth = (!workflow.locked.auth && r?.auth_method) || s.auth_method
            return (
              <div key={key} className="grid gap-2 rounded-xl border border-border p-3 sm:grid-cols-[9rem_1fr_1fr] sm:items-end">
                <div className="text-sm font-medium">
                  {s.recipient_slot}
                  <span className="block text-xs font-normal text-muted">{ROLE_OPTIONS.find((o) => o.value === s.role)?.label}</span>
                </div>
                <FormRow label={tr('common.email')} htmlFor={`${uid}-${key}-email`}>
                  <input id={`${uid}-${key}-email`} type="email" required className={inputCls} value={r?.email ?? ''} onChange={(e) => setR(key, { email: e.target.value })} />
                </FormRow>
                <FormRow label={tr('common.name')} htmlFor={`${uid}-${key}-name`}>
                  <input id={`${uid}-${key}-name`} className={inputCls} value={r?.name ?? ''} onChange={(e) => setR(key, { name: e.target.value })} />
                </FormRow>
                <div className="flex flex-wrap items-end gap-2 sm:col-span-3">
                  <FormRow label={tr('esign.workflows.verification')} htmlFor={`${uid}-${key}-auth`}>
                    <select id={`${uid}-${key}-auth`} className={clsx(selectCls, 'w-auto')} value={auth} disabled={workflow.locked.auth} onChange={(e) => setR(key, { auth_method: e.target.value as AuthMethod })}>
                      {AUTH_OPTIONS.map((a) => (
                        <option key={a} value={a}>
                          {AUTH_LABEL[a] ?? a}
                        </option>
                      ))}
                    </select>
                  </FormRow>
                  {auth === 'access_code' && (
                    <FormRow label={tr('common.accessCode')} htmlFor={`${uid}-${key}-code`}>
                      <input id={`${uid}-${key}-code`} className={inputCls} value={r?.access_code ?? ''} minLength={4} maxLength={64} onChange={(e) => setR(key, { access_code: e.target.value })} />
                    </FormRow>
                  )}
                  {auth === 'sms_otp' && (
                    <FormRow label={tr('esign.workflows.mobileNumber')} htmlFor={`${uid}-${key}-phone`}>
                      <input id={`${uid}-${key}-phone`} type="tel" className={inputCls} value={r?.phone ?? ''} onChange={(e) => setR(key, { phone: e.target.value })} />
                    </FormRow>
                  )}
                  {workflow.locked.auth && (
                    <span className="inline-flex items-center gap-1 pb-2 text-xs text-muted">
                      <Lock size={11} aria-hidden="true" /> {tr('esign.workflows.setByTheWorkflow')}
                    </span>
                  )}
                </div>
              </div>
            )
          })}
        </section>
        <section aria-label={tr('common.documents')} className="space-y-2">
          {workflow.document_slots.map((sl) => {
            const d = docs[sl.key]
            return (
              <div key={sl.key} className="flex flex-wrap items-center gap-2 rounded-xl border border-border p-3 text-sm">
                <span className="min-w-0 flex-1 font-medium">
                  {sl.label}
                  <span className="block text-xs font-normal text-muted">{sl.template_id ? tr('esign.workflows.fromItsTemplate') : d?.name ? d.name : tr('esign.workflows.attachAPdf')}</span>
                </span>
                {!sl.required && <Switch size="sm" checked={d?.include ?? !!sl.template_id} onChange={(include) => setDocs((x) => ({ ...x, [sl.key]: { ...x[sl.key], include } }))} label={tr('esign.workflows.include')} />}
                {!sl.template_id && (
                  <label className="inline-flex cursor-pointer items-center gap-1 rounded-lg border border-border px-2.5 py-1.5 text-xs font-medium hover:bg-surface-2 focus-within:outline-2 focus-within:outline-brand-500">
                    <FileUp size={13} aria-hidden="true" /> {uploading === sl.key ? tr('common.uploading') : d?.file_id ? tr('common.replace') : tr('esign.workflows.choosePdf')}
                    <input type="file" accept="application/pdf,.pdf" className="sr-only" onChange={(e) => void pick(sl.key, e.target.files?.[0])} />
                  </label>
                )}
              </div>
            )
          })}
        </section>
        <section className="grid gap-3 sm:grid-cols-[1fr_10rem]">
          <FormRow label={workflow.locked.message ? tr('esign.workflows.messageLocked') : tr('common.message')} htmlFor={`${uid}-msg`}>
            <textarea id={`${uid}-msg`} rows={3} className={textareaCls} value={message} disabled={workflow.locked.message} onChange={(e) => setMessage(e.target.value)} />
          </FormRow>
          <FormRow label={workflow.locked.expiry ? tr('esign.workflows.expiresLocked') : tr('common.expiresAfterDays')} htmlFor={`${uid}-exp`}>
            <input id={`${uid}-exp`} type="number" min={1} max={365} className={inputCls} value={expires ?? ''} disabled={workflow.locked.expiry} placeholder={tr('common.never')} onChange={(e) => setExpires(e.target.value ? Number(e.target.value) : null)} />
          </FormRow>
        </section>
      </div>
      <div className="flex flex-wrap justify-end gap-2 border-t border-border px-5 py-3">
        <Button variant="secondary" loading={busy === 'draft'} disabled={missing || !!busy} onClick={() => void go(false)}>
          {tr('esign.workflows.reviewFirst')}
        </Button>
        <Button leftIcon={<Play />} loading={busy === 'send'} disabled={missing || !!busy} onClick={() => void go(true)}>
          {tr('esign.workflows.sendNow')}
        </Button>
      </div>
    </Dialog>
  )
}
