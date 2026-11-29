import { useCallback, useEffect, useMemo, useState, type CSSProperties } from 'react'
import { Link } from 'react-router-dom'
import { ChevronRight, Copy, Pencil, Plus, Save, Trash2, X } from 'lucide-react'
import clsx from 'clsx'
import { ApiError, downloadUrl, getJson, getPdfInfo, renderUrl, sendJson, type PdfPageInfo, type ToolResult } from '../../../lib/api'
import { handleGatingError } from '../../../lib/upgrade'
import { usePdfInput } from '../production/usePdfInput'
import { useEntitlement } from '../../../lib/auth'
import { CATEGORY_LABELS, TOOLS_BY_ID } from '../../../lib/tools'
import { categoryAccent } from '../../../lib/theme'
import ToolIcon from '../../../components/ToolIcon'
import UpgradeCard from '../../../components/UpgradeCard'
import { Badge, Button, Card, CardHeader, Dialog, EmptyState, Skeleton, toast } from '../../../components/ui'
import { translate, useT } from '../../../lib/i18n'

type Severity = 'error' | 'warning' | 'info'

interface CheckParam {
  key: string
  type: 'number' | 'int' | 'bool' | 'str' | 'list'
  default: unknown
  label: string
  min: number | null
  max: number | null
  choices: string[] | null
}

interface CheckInfo {
  id: string
  label: string
  description: string
  group: string
  default_severity: Severity
  scope: 'page' | 'document'
  params: CheckParam[]
  default_fixups?: string[]
}

interface FixupInfo {
  id: string
  label: string
  description: string
}

interface ProfileCheck {
  check: string
  severity: Severity
  params: Record<string, unknown>
  fixups?: string[]
  label?: string
}

interface Profile {
  id: string
  name: string
  description: string
  builtin: boolean
  checks: ProfileCheck[]
  updated_at?: string
}

interface Listing {
  profiles: Profile[]
  checks: CheckInfo[]
  fixups?: FixupInfo[]
}

/** One row in the editor; `uid` keeps React keys stable when a check appears twice. */
interface DraftCheck {
  uid: number
  check: string
  severity: Severity
  params: Record<string, unknown>
  fixups: string[]
}

interface Draft {
  id: string | null
  name: string
  description: string
  checks: DraftCheck[]
}

const SEVERITIES: Severity[] = ['error', 'warning', 'info']
const SEVERITY_TONE = { error: 'danger', warning: 'warning', info: 'info' } as const
const GROUP_LABELS: Record<string, string> = {
  get fonts() { return translate('common.fonts') },
  get text() { return translate('common.text') },
  get accessibility() { return translate('preflight.profilesPage.accessibility') },
  get images() { return translate('common.images') },
  get color() { return translate('common.colour') },
  get graphics() { return translate('preflight.profilesPage.graphics') },
  get pages() { return translate('preflight.profilesPage.pagesAndBoxes') },
  get document() { return translate('common.document') },
  pdfa: 'PDF/A',
}

let uidSeq = 0
const nextUid = () => ++uidSeq

const message = (e: unknown) => (e instanceof ApiError || e instanceof Error ? e.message : String(e))

const inputCls =
  'w-full rounded-lg border border-border-strong bg-surface px-3 py-2 text-sm text-fg shadow-[0_1px_2px_rgb(15_23_42/0.04)] focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-brand-500'

function toDraft(p: Profile | null, copyName?: string): Draft {
  return {
    id: p && !p.builtin && !copyName ? p.id : null,
    name: copyName ?? p?.name ?? '',
    description: p?.description ?? '',
    checks: (p?.checks ?? []).map((c) => ({ uid: nextUid(), check: c.check, severity: c.severity, params: { ...c.params }, fixups: [...(c.fixups ?? [])] })),
  }
}

/** Values as the API expects them: numbers as numbers, lists as arrays. */
function cleanParams(info: CheckInfo | undefined, params: Record<string, unknown>): Record<string, unknown> {
  const out: Record<string, unknown> = {}
  for (const p of info?.params ?? []) {
    const v = params[p.key] ?? p.default
    if (p.type === 'number' || p.type === 'int') out[p.key] = typeof v === 'string' && v.trim() !== '' ? Number(v) : v
    else if (p.type === 'list')
      out[p.key] = Array.isArray(v)
        ? v
        : String(v ?? '')
            .split(',')
            .map((s) => s.trim())
            .filter(Boolean)
    else out[p.key] = v
  }
  return out
}

export default function ProfilesPage() {
  const t = useT()
  const tool = TOOLS_BY_ID['preflight-profiles']
  const entitlement = useEntitlement('preflight-profiles')
  const acc = categoryAccent(tool?.category ?? 'production')
  const [listing, setListing] = useState<Listing | null>(null)
  const [loadError, setLoadError] = useState<string | null>(null)
  const [draft, setDraft] = useState<Draft | null>(null)
  const [saving, setSaving] = useState(false)
  const [confirmDelete, setConfirmDelete] = useState<Profile | null>(null)

  const reload = useCallback(
    () =>
      getJson<Listing>('/api/preflight/profiles').then(
        (l) => {
          setListing(l)
          setLoadError(null)
        },
        (e: unknown) => setLoadError(message(e)),
      ),
    [],
  )

  useEffect(() => {
    void reload()
  }, [reload])

  const catalog = useMemo(() => Object.fromEntries((listing?.checks ?? []).map((c) => [c.id, c])), [listing])
  const builtins = listing?.profiles.filter((p) => p.builtin) ?? []
  const saved = listing?.profiles.filter((p) => !p.builtin) ?? []

  const save = async () => {
    if (!draft) return
    const name = draft.name.trim()
    if (!name) {
      toast.error(t('preflight.profilesPage.nameTheProfileFirst'))
      return
    }
    if (draft.checks.length === 0) {
      toast.error(t('preflight.profilesPage.addAtLeastOneCheck'))
      return
    }
    const body = {
      name,
      description: draft.description.trim() || null,
      checks: draft.checks.map((c) => ({ check: c.check, severity: c.severity, params: cleanParams(catalog[c.check], c.params), fixups: c.fixups })),
    }
    setSaving(true)
    try {
      const prof = await sendJson<Profile>(draft.id ? 'PUT' : 'POST', draft.id ? `/api/preflight/profiles/${draft.id}` : '/api/preflight/profiles', body)
      toast.success(t('preflight.profilesPage.profileSaved'), prof.name)
      setDraft(null)
      await reload()
    } catch (e) {
      toast.error(t('preflight.profilesPage.couldNotSaveTheProfile'), message(e))
    } finally {
      setSaving(false)
    }
  }

  const remove = async (p: Profile) => {
    try {
      await sendJson('DELETE', `/api/preflight/profiles/${p.id}`)
      toast.success(t('preflight.profilesPage.profileDeleted'), p.name)
      if (draft?.id === p.id) setDraft(null)
      await reload()
    } catch (e) {
      toast.error(t('preflight.profilesPage.couldNotDeleteTheProfile'), message(e))
    } finally {
      setConfirmDelete(null)
    }
  }

  return (
    <div className="mx-auto max-w-7xl px-4 py-8" style={acc.style as CSSProperties}>
      <header className="card-wash-strong relative mb-8 overflow-hidden rounded-3xl border border-border bg-surface p-6 shadow-card sm:p-8">
        <nav aria-label={t('common.breadcrumb')} className="relative mb-4 flex items-center gap-1 text-xs text-muted">
          <Link to="/" className="rounded transition hover:text-fg">
            {t('common.allTools')}
          </Link>
          <ChevronRight size={12} aria-hidden="true" />
          <Link to={`/#cat-${tool?.category ?? 'production'}`} className={clsx('rounded font-medium transition hover:underline', acc.text)}>
            {CATEGORY_LABELS[tool?.category ?? 'production']}
          </Link>
        </nav>
        <div className="relative flex items-start gap-4 sm:gap-5">
          <span className={clsx('grid size-14 shrink-0 place-items-center rounded-2xl sm:size-16', acc.tile)}>
            <ToolIcon name={tool?.icon ?? 'ListChecks'} size={30} />
          </span>
          <div className="min-w-0">
            <h1 className="text-title text-[1.75rem] sm:text-4xl">{tool?.name ?? t('preflight.profilesPage.preflightProfiles')}</h1>
            <p className="mt-2 max-w-[60ch] text-[15px] leading-relaxed text-pretty text-muted">
              {tool?.description ?? t('preflight.profilesPage.buildYourOwnPreflightProfiles')} {t('preflight.profilesPage.savedProfilesAppearByName')}
              <Link to="/tools/preflight" className={clsx('font-medium hover:underline', acc.text)}>
                {t('preflight.profilesPage.preflight')}
              </Link> {t('preflight.profilesPage.andThePreflightReport')}
            </p>
          </div>
        </div>
      </header>

      {!entitlement.allowed && <UpgradeCard tier={entitlement.requiredPlan} toolName={tool?.name ?? 'Preflight profiles'} className="mb-6" />}

      {loadError ? (
        <EmptyState title={t('preflight.profilesPage.couldNotLoadProfiles')} description={loadError} action={<Button onClick={() => void reload()}>{t('common.tryAgain')}</Button>} />
      ) : !listing ? (
        <div className="grid gap-6 lg:grid-cols-[22rem_1fr]">
          <Skeleton className="h-96" />
          <Skeleton className="h-96" />
        </div>
      ) : (
        <div className="grid items-start gap-6 lg:grid-cols-[22rem_1fr]">
          <div className="space-y-6">
            <Card>
              <CardHeader
                title={t('preflight.profilesPage.yourProfiles')}
                description={saved.length ? t('preflight.profilesPage.lengthSaved', { length: saved.length }) : t('preflight.profilesPage.nothingSavedYet')}
                action={
                  <Button size="sm" variant="secondary" leftIcon={<Plus />} onClick={() => setDraft(toDraft(null))}>
                    {t('common.new')}
                  </Button>
                }
              />
              {saved.length === 0 ? (
                <p className="text-sm text-muted">{t('preflight.profilesPage.startFromAnEmptyProfile')}</p>
              ) : (
                <ul className="divide-y divide-border">
                  {saved.map((p) => (
                    <li key={p.id} className={clsx('flex items-center gap-2 py-2', draft?.id === p.id && 'font-semibold')}>
                      <div className="min-w-0 flex-1">
                        <div className="truncate text-sm">{p.name}</div>
                        <div className="text-xs text-muted">{t('preflight.profilesPage.lengthChecks', { length: p.checks.length })}</div>
                      </div>
                      <Button size="xs" variant="ghost" aria-label={t('preflight.profilesPage.editName', { name: p.name })} onClick={() => setDraft(toDraft(p))}>
                        <Pencil />
                      </Button>
                      <Button size="xs" variant="ghost" aria-label={t('preflight.profilesPage.copyName', { name: p.name })} onClick={() => setDraft(toDraft(p, `${p.name} copy`))}>
                        <Copy />
                      </Button>
                      <Button size="xs" variant="ghost" aria-label={t('preflight.profilesPage.deleteName', { name: p.name })} onClick={() => setConfirmDelete(p)}>
                        <Trash2 />
                      </Button>
                    </li>
                  ))}
                </ul>
              )}
            </Card>
            <Card>
              <CardHeader title={t('preflight.profilesPage.builtInProfiles')} description={t('preflight.profilesPage.copyOneToAdjustIts')} />
              <ul className="divide-y divide-border">
                {builtins.map((p) => (
                  <li key={p.id} className="flex items-center gap-2 py-2">
                    <div className="min-w-0 flex-1">
                      <div className="truncate text-sm">{p.name}</div>
                      <div className="truncate text-xs text-muted" title={p.description}>
                        {t('preflight.profilesPage.lengthChecksValue', { length: p.checks.length, value: p.description ? ` · ${p.description}` : '' })}
                      </div>
                    </div>
                    <Button size="xs" variant="ghost" leftIcon={<Copy />} onClick={() => setDraft(toDraft(p, `${p.name} (custom)`))}>
                      {t('common.copy')}
                    </Button>
                  </li>
                ))}
              </ul>
            </Card>
          </div>

          <div className="min-w-0 space-y-6">
            {draft ? (
              <Editor draft={draft} catalog={catalog} checks={listing.checks} fixups={listing.fixups ?? []} onChange={setDraft} onCancel={() => setDraft(null)} onSave={() => void save()} saving={saving} />
            ) : (
              <EmptyState
                title={t('preflight.profilesPage.pickAProfileToEdit')}
                description={t('preflight.profilesPage.createANewProfileEdit')}
                action={
                  <Button leftIcon={<Plus />} onClick={() => setDraft(toDraft(null))}>
                    {t('preflight.profilesPage.newProfile')}
                  </Button>
                }
              />
            )}
            <TestPanel
              profiles={listing.profiles.map((p) => ({ id: p.id, name: p.name, builtin: p.builtin }))}
              draftChecks={draft && draft.checks.length ? draft.checks.map((c) => ({ check: c.check, severity: c.severity, params: cleanParams(catalog[c.check], c.params), fixups: c.fixups })) : null}
              draftName={draft?.name || 'Unsaved profile'}
            />
          </div>
        </div>
      )}

      <Dialog open={confirmDelete !== null} onClose={() => setConfirmDelete(null)} title={t('preflight.profilesPage.deleteProfile')} description={confirmDelete ? t('preflight.profilesPage.nameWillBeRemovedThis', { name: confirmDelete.name }) : undefined} size="sm">
        <div className="flex justify-end gap-2">
          <Button variant="secondary" onClick={() => setConfirmDelete(null)}>
            {t('common.cancel')}
          </Button>
          <Button variant="danger" onClick={() => confirmDelete && void remove(confirmDelete)}>
            {t('common.delete')}
          </Button>
        </div>
      </Dialog>
    </div>
  )
}

interface EditorProps {
  draft: Draft
  catalog: Record<string, CheckInfo>
  checks: CheckInfo[]
  fixups: FixupInfo[]
  onChange: (d: Draft) => void
  onCancel: () => void
  onSave: () => void
  saving: boolean
}

function Editor({ draft, catalog, checks, fixups, onChange, onCancel, onSave, saving }: EditorProps) {
  const t = useT()
  const [adding, setAdding] = useState('')
  const setCheck = (uid: number, patch: Partial<DraftCheck>) => onChange({ ...draft, checks: draft.checks.map((c) => (c.uid === uid ? { ...c, ...patch } : c)) })
  const add = (id: string) => {
    const info = catalog[id]
    if (!info) return
    const params = Object.fromEntries(info.params.map((p) => [p.key, p.default]))
    onChange({ ...draft, checks: [...draft.checks, { uid: nextUid(), check: id, severity: info.default_severity, params, fixups: [...(info.default_fixups ?? [])] }] })
    setAdding('')
  }
  const used = new Set(draft.checks.map((c) => c.check))
  const groups = [...new Set(checks.map((c) => c.group))]

  return (
    <Card>
      <CardHeader
        title={draft.id ? t('preflight.profilesPage.editProfile') : t('preflight.profilesPage.newProfile')}
        description={t('preflight.profilesPage.lengthCheckValue', { length: draft.checks.length, value: draft.checks.length === 1 ? '' : 's' })}
        action={
          <div className="flex gap-2">
            <Button size="sm" variant="ghost" leftIcon={<X />} onClick={onCancel}>
              {t('common.cancel')}
            </Button>
            <Button size="sm" leftIcon={<Save />} loading={saving} onClick={onSave}>
              {t('common.save')}
            </Button>
          </div>
        }
      />
      <div className="mb-5 grid gap-3 sm:grid-cols-2">
        <label className="block text-sm">
          <span className="mb-1 block font-medium">{t('common.name')}</span>
          <input className={inputCls} value={draft.name} maxLength={120} onChange={(e) => onChange({ ...draft, name: e.target.value })} placeholder={t('preflight.profilesPage.eGHousePressCoated')} />
        </label>
        <label className="block text-sm">
          <span className="mb-1 block font-medium">{t('common.description')}</span>
          <input className={inputCls} value={draft.description} maxLength={400} onChange={(e) => onChange({ ...draft, description: e.target.value })} placeholder={t('common.optional')} />
        </label>
      </div>

      {draft.checks.length === 0 ? (
        <p className="mb-4 rounded-lg border border-dashed border-border p-4 text-sm text-muted">{t('preflight.profilesPage.noChecksYetAddThe')}</p>
      ) : (
        <ul className="mb-4 space-y-2">
          {draft.checks.map((c) => {
            const info = catalog[c.check]
            return (
              <li key={c.uid} className="rounded-xl border border-border bg-surface-2/40 p-3">
                <div className="flex flex-wrap items-start gap-2">
                  <div className="min-w-0 flex-1">
                    <div className="flex items-center gap-2 text-sm font-medium">
                      {info?.label ?? c.check}
                      <Badge tone={SEVERITY_TONE[c.severity]}>{c.severity}</Badge>
                    </div>
                    {info && <p className="text-xs text-muted">{info.description}</p>}
                  </div>
                  <select aria-label={t('preflight.profilesPage.severity')} className={clsx(inputCls, 'w-auto py-1')} value={c.severity} onChange={(e) => setCheck(c.uid, { severity: e.target.value as Severity })}>
                    {SEVERITIES.map((s) => (
                      <option key={s} value={s}>
                        {s}
                      </option>
                    ))}
                  </select>
                  <Button size="xs" variant="ghost" aria-label={t('preflight.profilesPage.removeLabel', { label: info?.label ?? c.check })} onClick={() => onChange({ ...draft, checks: draft.checks.filter((x) => x.uid !== c.uid) })}>
                    <Trash2 />
                  </Button>
                </div>
                {info && info.params.length > 0 && (
                  <div className="mt-3 grid gap-3 sm:grid-cols-2">
                    {info.params.map((p) => (
                      <ParamInput key={p.key} param={p} value={c.params[p.key] ?? p.default} onChange={(v) => setCheck(c.uid, { params: { ...c.params, [p.key]: v } })} />
                    ))}
                  </div>
                )}
                {fixups.length > 0 && (
                  <details className="mt-3 rounded-lg border border-border bg-surface px-3 py-2" open={c.fixups.length > 0}>
                    <summary className="cursor-pointer text-xs font-medium text-muted">
                      {t('preflight.profilesPage.fixupsWhenThisCheckFails')}{c.fixups.length ? `: ${c.fixups.map((f) => fixups.find((x) => x.id === f)?.label ?? f).join(', ')}` : ' (none)'}
                    </summary>
                    <div className="mt-2 grid gap-x-4 gap-y-1 sm:grid-cols-2">
                      {fixups.map((f) => (
                        <label key={f.id} className="flex items-start gap-2 text-xs" title={f.description}>
                          <input
                            type="checkbox"
                            className="mt-0.5 size-3.5 accent-brand-600"
                            checked={c.fixups.includes(f.id)}
                            onChange={(e) => setCheck(c.uid, { fixups: e.target.checked ? [...c.fixups, f.id] : c.fixups.filter((x) => x !== f.id) })}
                          />
                          <span>
                            {f.label}
                            <span className="block text-muted">{f.description}</span>
                          </span>
                        </label>
                      ))}
                    </div>
                  </details>
                )}
              </li>
            )
          })}
        </ul>
      )}

      <label className="block text-sm">
        <span className="mb-1 block font-medium">{t('preflight.profilesPage.addACheck')}</span>
        <select className={inputCls} value={adding} onChange={(e) => add(e.target.value)}>
          <option value="">{t('preflight.profilesPage.chooseACheck')}</option>
          {groups.map((g) => (
            <optgroup key={g} label={GROUP_LABELS[g] ?? g}>
              {checks
                .filter((c) => c.group === g)
                .map((c) => (
                  <option key={c.id} value={c.id}>
                    {c.label}
                    {used.has(c.id) ? t('preflight.profilesPage.alreadyAdded') : ''}
                  </option>
                ))}
            </optgroup>
          ))}
        </select>
      </label>
    </Card>
  )
}

function ParamInput({ param, value, onChange }: { param: CheckParam; value: unknown; onChange: (v: unknown) => void }) {
  const t = useT()
  if (param.type === 'bool') {
    return (
      <label className="flex items-center gap-2 text-sm">
        <input type="checkbox" className="size-4 accent-brand-600" checked={value === true || value === 'true'} onChange={(e) => onChange(e.target.checked)} />
        {param.label}
      </label>
    )
  }
  const range = param.min !== null && param.max !== null ? ` (${param.min}–${param.max})` : ''
  return (
    <label className="block text-xs">
      <span className="mb-1 block font-medium text-muted">
        {param.label}
        {param.type === 'number' || param.type === 'int' ? range : ''}
      </span>
      {param.type === 'number' || param.type === 'int' ? (
        <input
          type="number"
          className={clsx(inputCls, 'py-1.5')}
          value={value === null || value === undefined ? '' : String(value)}
          min={param.min ?? undefined}
          max={param.max ?? undefined}
          step={param.type === 'int' ? 1 : 'any'}
          onChange={(e) => onChange(e.target.value)}
        />
      ) : param.type === 'str' && param.choices ? (
        <select className={clsx(inputCls, 'py-1.5')} value={String(value ?? '')} onChange={(e) => onChange(e.target.value)}>
          {param.choices.map((ch) => (
            <option key={ch} value={ch}>
              {ch || '(none)'}
            </option>
          ))}
        </select>
      ) : (
        <input
          className={clsx(inputCls, 'py-1.5')}
          value={Array.isArray(value) ? value.join(', ') : String(value ?? '')}
          placeholder={param.type === 'list' ? (param.choices ? param.choices.join(', ') : t('preflight.profilesPage.commaSeparatedValues')) : undefined}
          onChange={(e) => onChange(e.target.value)}
        />
      )}
      {param.type === 'list' && param.choices && <span className="mt-1 block text-muted">{t('preflight.profilesPage.anyOfChoices', { choices: param.choices.join(', ') })}</span>}
    </label>
  )
}

interface RunHit {
  page: number | null
  detail: string
  bbox?: [number, number, number, number]
}

interface RunResult {
  check: string
  name: string
  severity: Severity
  status: 'fail' | 'warn' | 'info' | 'pass'
  message: string
  count: number
  hits: RunHit[]
}

interface RunData {
  verdict: 'pass' | 'warn' | 'fail'
  summary: { errors: number; warnings: number; infos: number; passed: number }
  results: RunResult[]
}

interface FixData {
  before?: RunData
  preflight?: RunData | null
  linked?: { check: string; fixup: string; label: string }[]
  fixes?: { fixup: string; changed: number; detail: string }[]
}

const STATUS_TONE = { fail: 'danger', warn: 'warning', info: 'info', pass: 'success' } as const

/** Run a profile on a PDF, show each finding on its page, and run the fixups linked to failing checks. */
function TestPanel({ profiles, draftChecks, draftName }: { profiles: { id: string; name: string; builtin: boolean }[]; draftChecks: Record<string, unknown>[] | null; draftName: string }) {
  const t = useT()
  const input = usePdfInput()
  const [target, setTarget] = useState<string>('draft')
  const [running, setRunning] = useState(false)
  const [fixing, setFixing] = useState(false)
  const [run, setRun] = useState<RunData | null>(null)
  const [fix, setFix] = useState<ToolResult | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [shown, setShown] = useState<{ hit: RunHit; check: string } | null>(null)
  const [pages, setPages] = useState<PdfPageInfo[] | null>(null)
  const fileId = input.file?.file_id
  const useDraft = target === 'draft' && !!draftChecks
  const effective = useDraft ? 'draft' : target === 'draft' ? (profiles[0]?.id ?? '') : target

  const [seenFile, setSeenFile] = useState(fileId)
  if (seenFile !== fileId) {
    setSeenFile(fileId)
    setRun(null)
    setFix(null)
    setShown(null)
    setPages(null)
  }
  useEffect(() => {
    if (fileId) getPdfInfo(fileId).then((i) => setPages(i.pages), () => setPages(null))
  }, [fileId])

  const body = () => (useDraft ? { checks: draftChecks } : { profile_id: effective })

  const doRun = async () => {
    if (!fileId) return
    setRunning(true)
    setError(null)
    setFix(null)
    try {
      const res = await sendJson<ToolResult>('POST', '/api/preflight/run', { file_id: fileId, ...body() })
      setRun(res.data as unknown as RunData)
    } catch (e) {
      if (!handleGatingError(e)) setError(message(e))
    } finally {
      setRunning(false)
    }
  }

  const doFix = async () => {
    if (!fileId) return
    setFixing(true)
    setError(null)
    try {
      const res = await sendJson<ToolResult>('POST', '/api/preflight/fix-profile', { file_id: fileId, ...body() })
      setFix(res)
      const d = res.data as unknown as FixData
      if (d.preflight) setRun(d.preflight)
    } catch (e) {
      if (!handleGatingError(e)) setError(message(e))
    } finally {
      setFixing(false)
    }
  }

  const fixData = (fix?.data ?? null) as unknown as FixData | null
  const pageInfo = shown?.hit.page && pages ? pages[shown.hit.page - 1] : null

  return (
    <Card>
      <CardHeader title={t('preflight.profilesPage.testOnAPdf')} description={t('preflight.profilesPage.runAProfileSeeEach')} />
      <div className="grid gap-4 md:grid-cols-[minmax(0,1fr)_minmax(0,14rem)]">
        <div>{input.view}</div>
        <div className="space-y-2">
          <label className="block text-sm">
            <span className="mb-1 block font-medium">{t('preflight.profilesPage.profile')}</span>
            <select className={inputCls} value={target} onChange={(e) => setTarget(e.target.value)}>
              {draftChecks && <option value="draft">{t('preflight.profilesPage.draftnameBeingEdited', { draftName })}</option>}
              {!draftChecks && <option value="draft" disabled>{t('preflight.profilesPage.editAProfileToTest')}</option>}
              {profiles.map((p) => (
                <option key={p.id} value={p.id}>
                  {p.name}
                  {p.builtin ? '' : ' (saved)'}
                </option>
              ))}
            </select>
          </label>
          <div className="flex gap-2">
            <Button size="sm" block loading={running} disabled={!fileId || !effective} onClick={() => void doRun()}>
              {t('common.run')}
            </Button>
            <Button size="sm" variant="secondary" block loading={fixing} disabled={!fileId || !effective || !run || run.verdict === 'pass'} onClick={() => void doFix()} title={t('preflight.profilesPage.runsOnlyTheFixupsLinked')}>
              {t('preflight.profilesPage.fix')}
            </Button>
          </div>
        </div>
      </div>
      {error && <p className="mt-3 rounded-lg bg-red-50 px-3 py-2 text-sm text-red-800 dark:bg-red-500/10 dark:text-red-200" role="alert">{error}</p>}
      {fix && fixData && (
        <div className="mt-4 rounded-xl border border-border p-3 text-sm">
          <div className="mb-2 flex flex-wrap items-center gap-2">
            <span className="font-medium">{t('preflight.profilesPage.fixups')}</span>
            {fix.outputs[0] && (
              <a className="ml-auto text-sm font-medium text-brand-600 hover:underline dark:text-brand-400" href={downloadUrl(fix.outputs[0])}>
                {t('preflight.profilesPage.downloadFixedPdf')}
              </a>
            )}
          </div>
          {(fixData.fixes ?? []).length === 0 ? (
            <p className="text-muted">{fix.warnings[0] ?? t('preflight.profilesPage.nothingWasFixed')}</p>
          ) : (
            <ul className="space-y-1">
              {(fixData.fixes ?? []).map((f) => (
                <li key={f.fixup} className="text-xs">
                  <span className="font-medium">{f.fixup.replaceAll('_', ' ')}</span>: <span className="text-muted">{f.detail}</span>
                </li>
              ))}
            </ul>
          )}
          {fix.warnings.length > 0 && (fixData.fixes ?? []).length > 0 && (
            <ul className="mt-2 space-y-1 text-xs text-amber-700 dark:text-amber-300">
              {fix.warnings.map((w) => (
                <li key={w}>{w}</li>
              ))}
            </ul>
          )}
        </div>
      )}
      {run && (
        <div className="mt-4 space-y-2">
          <div className="flex flex-wrap items-center gap-2 text-sm">
            <Badge tone={run.verdict === 'pass' ? 'success' : run.verdict === 'warn' ? 'warning' : 'danger'}>{run.verdict === 'pass' ? t('preflight.profilesPage.passed') : run.verdict === 'warn' ? t('preflight.profilesPage.warnings') : t('preflight.profilesPage.errors')}</Badge>
            <span className="text-muted">
              {t('preflight.profilesPage.errorsErrorsWarningsWarningsInfos', { errors: run.summary.errors, warnings: run.summary.warnings, infos: run.summary.infos, passed: run.summary.passed })}
              {fixData?.before ? t('preflight.profilesPage.afterFixing') : ''}
            </span>
          </div>
          <ul className="divide-y divide-border rounded-xl border border-border">
            {run.results
              .filter((r) => r.status !== 'pass')
              .map((r) => (
                <li key={r.check} className="px-3 py-2">
                  <details>
                    <summary className="flex cursor-pointer flex-wrap items-center gap-2 text-sm">
                      <Badge tone={STATUS_TONE[r.status]}>{r.status}</Badge>
                      <span className="font-medium">{r.name}</span>
                      <span className="text-xs text-muted">{r.message}</span>
                    </summary>
                    <ul className="mt-2 space-y-1">
                      {r.hits.slice(0, 50).map((h, i) => (
                        <li key={i} className="flex items-start gap-2 text-xs">
                          <span className="w-12 shrink-0 text-muted tabular-nums">{h.page ? `p. ${h.page}` : 'doc'}</span>
                          <span className="min-w-0 flex-1 break-words">{h.detail}</span>
                          {h.page && h.bbox && (
                            <button type="button" className="shrink-0 rounded px-1.5 py-0.5 font-medium text-brand-600 hover:bg-surface-2 dark:text-brand-400" onClick={() => setShown({ hit: h, check: r.name })}>
                              {t('preflight.profilesPage.showInPage')}
                            </button>
                          )}
                        </li>
                      ))}
                    </ul>
                  </details>
                </li>
              ))}
            {run.results.every((r) => r.status === 'pass') && <li className="px-3 py-2 text-sm text-muted">{t('preflight.profilesPage.everyCheckPassed')}</li>}
          </ul>
        </div>
      )}
      <Dialog open={shown !== null} onClose={() => setShown(null)} title={shown ? t('preflight.profilesPage.checkPagePage', { check: String(shown.check), page: String(shown.hit.page) }) : ''} description={shown?.hit.detail} size="lg">
        {shown && fileId && shown.hit.page && shown.hit.bbox && (
          <div className="relative mx-auto w-fit max-w-full overflow-hidden rounded-lg border border-border bg-white">
            <img src={renderUrl(fileId, shown.hit.page, 1.25)} alt={t('preflight.profilesPage.pagePage', { page: shown.hit.page })} className="block h-auto max-h-[70vh] w-auto max-w-full" />
            {pageInfo && (
              <span
                className="pointer-events-none absolute rounded-sm border-2 border-red-600 bg-red-500/20 ring-4 ring-red-500/20"
                aria-hidden="true"
                style={{
                  left: `${(shown.hit.bbox[0] / pageInfo.width) * 100}%`,
                  top: `${(shown.hit.bbox[1] / pageInfo.height) * 100}%`,
                  width: `${Math.max(0.5, ((shown.hit.bbox[2] - shown.hit.bbox[0]) / pageInfo.width) * 100)}%`,
                  height: `${Math.max(0.5, ((shown.hit.bbox[3] - shown.hit.bbox[1]) / pageInfo.height) * 100)}%`,
                }}
              />
            )}
          </div>
        )}
      </Dialog>
    </Card>
  )
}
