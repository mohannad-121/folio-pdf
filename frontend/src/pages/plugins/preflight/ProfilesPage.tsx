import { useCallback, useEffect, useMemo, useState, type CSSProperties } from 'react'
import { Link } from 'react-router-dom'
import { ChevronRight, Copy, Pencil, Plus, Save, Trash2, X } from 'lucide-react'
import clsx from 'clsx'
import { ApiError, getJson, sendJson } from '../../../lib/api'
import { useEntitlement } from '../../../lib/auth'
import { CATEGORY_LABELS, TOOLS_BY_ID } from '../../../lib/tools'
import { categoryAccent } from '../../../lib/theme'
import ToolIcon from '../../../components/ToolIcon'
import UpgradeCard from '../../../components/UpgradeCard'
import { Badge, Button, Card, CardHeader, Dialog, EmptyState, Skeleton, toast } from '../../../components/ui'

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
}

interface ProfileCheck {
  check: string
  severity: Severity
  params: Record<string, unknown>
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
}

/** One row in the editor; `uid` keeps React keys stable when a check appears twice. */
interface DraftCheck {
  uid: number
  check: string
  severity: Severity
  params: Record<string, unknown>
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
  fonts: 'Fonts',
  text: 'Text',
  accessibility: 'Accessibility',
  images: 'Images',
  color: 'Colour',
  graphics: 'Graphics',
  pages: 'Pages and boxes',
  document: 'Document',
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
    checks: (p?.checks ?? []).map((c) => ({ uid: nextUid(), check: c.check, severity: c.severity, params: { ...c.params } })),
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
      toast.error('Name the profile first')
      return
    }
    if (draft.checks.length === 0) {
      toast.error('Add at least one check')
      return
    }
    const body = {
      name,
      description: draft.description.trim() || null,
      checks: draft.checks.map((c) => ({ check: c.check, severity: c.severity, params: cleanParams(catalog[c.check], c.params) })),
    }
    setSaving(true)
    try {
      const prof = await sendJson<Profile>(draft.id ? 'PUT' : 'POST', draft.id ? `/api/preflight/profiles/${draft.id}` : '/api/preflight/profiles', body)
      toast.success('Profile saved', prof.name)
      setDraft(null)
      await reload()
    } catch (e) {
      toast.error('Could not save the profile', message(e))
    } finally {
      setSaving(false)
    }
  }

  const remove = async (p: Profile) => {
    try {
      await sendJson('DELETE', `/api/preflight/profiles/${p.id}`)
      toast.success('Profile deleted', p.name)
      if (draft?.id === p.id) setDraft(null)
      await reload()
    } catch (e) {
      toast.error('Could not delete the profile', message(e))
    } finally {
      setConfirmDelete(null)
    }
  }

  return (
    <div className="mx-auto max-w-7xl px-4 py-8" style={acc.style as CSSProperties}>
      <header className="card-wash-strong relative mb-8 overflow-hidden rounded-3xl border border-border bg-surface p-6 shadow-card sm:p-8">
        <nav aria-label="Breadcrumb" className="relative mb-4 flex items-center gap-1 text-xs text-muted">
          <Link to="/" className="rounded transition hover:text-fg">
            All tools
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
            <h1 className="text-title text-[1.75rem] sm:text-4xl">{tool?.name ?? 'Preflight profiles'}</h1>
            <p className="mt-2 max-w-[60ch] text-[15px] leading-relaxed text-pretty text-muted">
              {tool?.description ?? 'Build your own preflight profiles.'} Saved profiles appear by name in{' '}
              <Link to="/tools/preflight" className={clsx('font-medium hover:underline', acc.text)}>
                Preflight
              </Link>{' '}
              and the preflight report.
            </p>
          </div>
        </div>
      </header>

      {!entitlement.allowed && <UpgradeCard tier={entitlement.requiredPlan} toolName={tool?.name ?? 'Preflight profiles'} className="mb-6" />}

      {loadError ? (
        <EmptyState title="Could not load profiles" description={loadError} action={<Button onClick={() => void reload()}>Try again</Button>} />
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
                title="Your profiles"
                description={saved.length ? `${saved.length} saved` : 'Nothing saved yet'}
                action={
                  <Button size="sm" variant="secondary" leftIcon={<Plus />} onClick={() => setDraft(toDraft(null))}>
                    New
                  </Button>
                }
              />
              {saved.length === 0 ? (
                <p className="text-sm text-muted">Start from an empty profile or copy a built-in one below.</p>
              ) : (
                <ul className="divide-y divide-border">
                  {saved.map((p) => (
                    <li key={p.id} className={clsx('flex items-center gap-2 py-2', draft?.id === p.id && 'font-semibold')}>
                      <div className="min-w-0 flex-1">
                        <div className="truncate text-sm">{p.name}</div>
                        <div className="text-xs text-muted">{p.checks.length} checks</div>
                      </div>
                      <Button size="xs" variant="ghost" aria-label={`Edit ${p.name}`} onClick={() => setDraft(toDraft(p))}>
                        <Pencil />
                      </Button>
                      <Button size="xs" variant="ghost" aria-label={`Copy ${p.name}`} onClick={() => setDraft(toDraft(p, `${p.name} copy`))}>
                        <Copy />
                      </Button>
                      <Button size="xs" variant="ghost" aria-label={`Delete ${p.name}`} onClick={() => setConfirmDelete(p)}>
                        <Trash2 />
                      </Button>
                    </li>
                  ))}
                </ul>
              )}
            </Card>
            <Card>
              <CardHeader title="Built-in profiles" description="Copy one to adjust its limits and severities." />
              <ul className="divide-y divide-border">
                {builtins.map((p) => (
                  <li key={p.id} className="flex items-center gap-2 py-2">
                    <div className="min-w-0 flex-1">
                      <div className="truncate text-sm">{p.name}</div>
                      <div className="truncate text-xs text-muted" title={p.description}>
                        {p.checks.length} checks{p.description ? ` · ${p.description}` : ''}
                      </div>
                    </div>
                    <Button size="xs" variant="ghost" leftIcon={<Copy />} onClick={() => setDraft(toDraft(p, `${p.name} (custom)`))}>
                      Copy
                    </Button>
                  </li>
                ))}
              </ul>
            </Card>
          </div>

          {draft ? (
            <Editor draft={draft} catalog={catalog} checks={listing.checks} onChange={setDraft} onCancel={() => setDraft(null)} onSave={() => void save()} saving={saving} />
          ) : (
            <EmptyState
              title="Pick a profile to edit"
              description="Create a new profile, edit one of yours, or copy a built-in profile to change its checks, limits and severities."
              action={
                <Button leftIcon={<Plus />} onClick={() => setDraft(toDraft(null))}>
                  New profile
                </Button>
              }
            />
          )}
        </div>
      )}

      <Dialog open={confirmDelete !== null} onClose={() => setConfirmDelete(null)} title="Delete profile?" description={confirmDelete ? `"${confirmDelete.name}" will be removed. This cannot be undone.` : undefined} size="sm">
        <div className="flex justify-end gap-2">
          <Button variant="secondary" onClick={() => setConfirmDelete(null)}>
            Cancel
          </Button>
          <Button variant="danger" onClick={() => confirmDelete && void remove(confirmDelete)}>
            Delete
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
  onChange: (d: Draft) => void
  onCancel: () => void
  onSave: () => void
  saving: boolean
}

function Editor({ draft, catalog, checks, onChange, onCancel, onSave, saving }: EditorProps) {
  const [adding, setAdding] = useState('')
  const setCheck = (uid: number, patch: Partial<DraftCheck>) => onChange({ ...draft, checks: draft.checks.map((c) => (c.uid === uid ? { ...c, ...patch } : c)) })
  const add = (id: string) => {
    const info = catalog[id]
    if (!info) return
    const params = Object.fromEntries(info.params.map((p) => [p.key, p.default]))
    onChange({ ...draft, checks: [...draft.checks, { uid: nextUid(), check: id, severity: info.default_severity, params }] })
    setAdding('')
  }
  const used = new Set(draft.checks.map((c) => c.check))
  const groups = [...new Set(checks.map((c) => c.group))]

  return (
    <Card>
      <CardHeader
        title={draft.id ? 'Edit profile' : 'New profile'}
        description={`${draft.checks.length} check${draft.checks.length === 1 ? '' : 's'}`}
        action={
          <div className="flex gap-2">
            <Button size="sm" variant="ghost" leftIcon={<X />} onClick={onCancel}>
              Cancel
            </Button>
            <Button size="sm" leftIcon={<Save />} loading={saving} onClick={onSave}>
              Save
            </Button>
          </div>
        }
      />
      <div className="mb-5 grid gap-3 sm:grid-cols-2">
        <label className="block text-sm">
          <span className="mb-1 block font-medium">Name</span>
          <input className={inputCls} value={draft.name} maxLength={120} onChange={(e) => onChange({ ...draft, name: e.target.value })} placeholder="e.g. House press, coated" />
        </label>
        <label className="block text-sm">
          <span className="mb-1 block font-medium">Description</span>
          <input className={inputCls} value={draft.description} maxLength={400} onChange={(e) => onChange({ ...draft, description: e.target.value })} placeholder="Optional" />
        </label>
      </div>

      {draft.checks.length === 0 ? (
        <p className="mb-4 rounded-lg border border-dashed border-border p-4 text-sm text-muted">No checks yet. Add the first one below.</p>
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
                  <select aria-label="Severity" className={clsx(inputCls, 'w-auto py-1')} value={c.severity} onChange={(e) => setCheck(c.uid, { severity: e.target.value as Severity })}>
                    {SEVERITIES.map((s) => (
                      <option key={s} value={s}>
                        {s}
                      </option>
                    ))}
                  </select>
                  <Button size="xs" variant="ghost" aria-label={`Remove ${info?.label ?? c.check}`} onClick={() => onChange({ ...draft, checks: draft.checks.filter((x) => x.uid !== c.uid) })}>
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
              </li>
            )
          })}
        </ul>
      )}

      <label className="block text-sm">
        <span className="mb-1 block font-medium">Add a check</span>
        <select className={inputCls} value={adding} onChange={(e) => add(e.target.value)}>
          <option value="">Choose a check…</option>
          {groups.map((g) => (
            <optgroup key={g} label={GROUP_LABELS[g] ?? g}>
              {checks
                .filter((c) => c.group === g)
                .map((c) => (
                  <option key={c.id} value={c.id}>
                    {c.label}
                    {used.has(c.id) ? ' (already added)' : ''}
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
          placeholder={param.type === 'list' ? (param.choices ? param.choices.join(', ') : 'Comma-separated values') : undefined}
          onChange={(e) => onChange(e.target.value)}
        />
      )}
      {param.type === 'list' && param.choices && <span className="mt-1 block text-muted">Any of: {param.choices.join(', ')}</span>}
    </label>
  )
}
