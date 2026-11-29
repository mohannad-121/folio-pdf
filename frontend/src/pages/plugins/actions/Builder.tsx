/** Action builder: name, ordered steps with per-step options, output naming. */
import { useMemo, useState, type ReactNode } from 'react'
import { ArrowDown, ArrowUp, ChevronDown, ChevronUp, CircleExclamationPoint, Copy, Plus, Save, Search, Trash2, X } from 'lucide-react'
import clsx from 'clsx'
import { Badge, Button, Segmented, Switch } from '../../../components/ui'
import StepOptions from './StepOptions'
import { areaLabel, newStep, type CatalogEntry, type InputMode, type Step } from './api'
import { uid, type Draft, type DraftStep } from './draft'

interface Props {
  draft: Draft
  onChange: (d: Draft) => void
  catalog: Map<string, CatalogEntry>
  onSave: () => void
  saving: boolean
  dirty: boolean
  isNew: boolean
  warnings: string[]
}

export default function Builder({ draft, onChange, catalog, onSave, saving, dirty, isNew, warnings }: Props) {
  const [open, setOpen] = useState<string | null>(draft.steps[0]?.uid ?? null)
  const [picking, setPicking] = useState(draft.steps.length === 0)

  const setSteps = (steps: DraftStep[]) => onChange({ ...draft, steps })
  const patchStep = (u: string, patch: Partial<Step>) => setSteps(draft.steps.map((s) => (s.uid === u ? { ...s, ...patch } : s)))
  const move = (i: number, d: -1 | 1) => {
    const j = i + d
    if (j < 0 || j >= draft.steps.length) return
    const next = [...draft.steps]
    ;[next[i], next[j]] = [next[j], next[i]]
    setSteps(next)
  }
  const add = (entry: CatalogEntry) => {
    const s = { ...newStep(entry), uid: uid() }
    setSteps([...draft.steps, s])
    setOpen(s.uid)
    setPicking(false)
  }

  return (
    <div className="space-y-5">
      <div className="grid gap-4 sm:grid-cols-[1fr_auto] sm:items-end">
        <div className="grid gap-4 sm:grid-cols-2">
          <div>
            <label htmlFor="action-name" className="mb-1 block text-sm font-medium">
              Action name
            </label>
            <input id="action-name" className="field" value={draft.name} maxLength={120} placeholder="e.g. Prepare for client" onChange={(e) => onChange({ ...draft, name: e.target.value })} />
          </div>
          <div>
            <label htmlFor="action-desc" className="mb-1 block text-sm font-medium">
              Description
            </label>
            <input id="action-desc" className="field" value={draft.description} maxLength={2000} placeholder="What this action is for" onChange={(e) => onChange({ ...draft, description: e.target.value })} />
          </div>
        </div>
        <Button leftIcon={<Save />} onClick={onSave} loading={saving} disabled={!draft.name.trim() || !draft.steps.length || (!dirty && !isNew)}>
          {isNew ? 'Save action' : dirty ? 'Save changes' : 'Saved'}
        </Button>
      </div>

      {warnings.length > 0 && (
        <ul className="space-y-1 rounded-xl bg-amber-50 p-3 text-sm text-amber-800 ring-1 ring-inset ring-amber-200 dark:bg-amber-500/10 dark:text-amber-300 dark:ring-amber-500/30">
          {warnings.map((w) => (
            <li key={w} className="flex gap-2">
              <CircleExclamationPoint size={16} className="mt-0.5 shrink-0" aria-hidden="true" /> {w}
            </li>
          ))}
        </ul>
      )}

      <div>
        <h3 className="mb-2 text-sm font-semibold">Steps</h3>
        {draft.steps.length === 0 && <p className="mb-3 text-sm text-muted">Add the first step. Steps run in order; each step's output files feed the next step.</p>}
        <ol className="space-y-2">
          {draft.steps.map((s, i) => {
            const entry = catalog.get(s.endpoint)
            const expanded = open === s.uid
            return (
              <li key={s.uid} className={clsx('rounded-xl border bg-surface', s.enabled ? 'border-border' : 'border-dashed border-border opacity-70')}>
                <div className="flex items-center gap-2 p-3">
                  <span className="grid size-7 shrink-0 place-items-center rounded-full bg-surface-2 text-xs font-semibold tabular">{i + 1}</span>
                  <button type="button" className="min-w-0 flex-1 text-left" onClick={() => setOpen(expanded ? null : s.uid)} aria-expanded={expanded}>
                    <span className="block truncate text-sm font-medium">{s.label || entry?.label || s.endpoint}</span>
                    <span className="block truncate text-xs text-muted">
                      {s.endpoint} · {s.input_mode === 'all' ? 'all files at once' : 'each file'}
                      {Object.keys(s.options).length > 0 && ` · ${Object.keys(s.options).length} option${Object.keys(s.options).length === 1 ? '' : 's'}`}
                    </span>
                  </button>
                  {!entry && <Badge tone="warning">Unavailable</Badge>}
                  {entry?.async && <Badge tone="info">Job</Badge>}
                  <div className="flex shrink-0 items-center">
                    <IconBtn label="Move up" onClick={() => move(i, -1)} disabled={i === 0}>
                      <ArrowUp size={15} />
                    </IconBtn>
                    <IconBtn label="Move down" onClick={() => move(i, 1)} disabled={i === draft.steps.length - 1}>
                      <ArrowDown size={15} />
                    </IconBtn>
                    <IconBtn
                      label="Duplicate step"
                      onClick={() => {
                        const copy = { ...s, options: { ...s.options }, uid: uid() }
                        setSteps([...draft.steps.slice(0, i + 1), copy, ...draft.steps.slice(i + 1)])
                      }}
                    >
                      <Copy size={15} />
                    </IconBtn>
                    <IconBtn label="Remove step" onClick={() => setSteps(draft.steps.filter((x) => x.uid !== s.uid))}>
                      <Trash2 size={15} />
                    </IconBtn>
                    <IconBtn label={expanded ? 'Collapse' : 'Expand'} onClick={() => setOpen(expanded ? null : s.uid)}>
                      {expanded ? <ChevronUp size={15} /> : <ChevronDown size={15} />}
                    </IconBtn>
                  </div>
                </div>
                {expanded && (
                  <div className="space-y-4 border-t border-border p-4">
                    <div className="grid gap-4 sm:grid-cols-2">
                      <div>
                        <label htmlFor={`${s.uid}-label`} className="mb-1 block text-sm font-medium">
                          Step label
                        </label>
                        <input id={`${s.uid}-label`} className="field" value={s.label ?? ''} placeholder={entry?.label ?? s.endpoint} onChange={(e) => patchStep(s.uid, { label: e.target.value })} />
                      </div>
                      <div>
                        <span className="mb-1 block text-sm font-medium">Input</span>
                        <Segmented<InputMode>
                          size="sm"
                          value={s.input_mode}
                          onChange={(v) => patchStep(s.uid, { input_mode: v })}
                          aria-label="Input mode"
                          options={[
                            { value: 'each', label: 'Each file', disabled: entry ? !entry.input_modes.includes('each') : false },
                            { value: 'all', label: 'All files at once', disabled: entry ? !entry.accepts.multiple : false },
                          ]}
                        />
                        <p className="mt-1 text-xs text-muted">{s.input_mode === 'all' ? 'One call with every file (merge, Bates across a set).' : 'One call per file; multi-file outputs fan out.'}</p>
                      </div>
                    </div>
                    <div className="grid gap-3 sm:grid-cols-2">
                      <Switch size="sm" checked={s.stop_on_error} onChange={(c) => patchStep(s.uid, { stop_on_error: c })} label="Stop the action if this step fails" description="Off: failed files continue unchanged." />
                      <Switch size="sm" checked={s.enabled} onChange={(c) => patchStep(s.uid, { enabled: c })} label="Step enabled" description="Disabled steps are skipped." />
                    </div>
                    {entry ? (
                      <StepOptions key={s.uid} fields={entry.fields} values={s.options} onChange={(options) => patchStep(s.uid, { options })} />
                    ) : (
                      <RawOptions step={s} onChange={(options) => patchStep(s.uid, { options })} />
                    )}
                  </div>
                )}
              </li>
            )
          })}
        </ol>
        <div className="mt-3">
          {picking ? (
            <StepPicker catalog={catalog} onPick={add} onClose={() => setPicking(false)} closable={draft.steps.length > 0} />
          ) : (
            <Button variant="secondary" size="sm" leftIcon={<Plus />} onClick={() => setPicking(true)}>
              Add step
            </Button>
          )}
        </div>
      </div>

      <div className="rounded-xl border border-border p-4">
        <h3 className="mb-3 text-sm font-semibold">Output</h3>
        <div className="grid gap-4 sm:grid-cols-2">
          <div>
            <label htmlFor="out-naming" className="mb-1 block text-sm font-medium">
              File names
            </label>
            <input id="out-naming" className="field font-mono text-sm" value={draft.output.naming} placeholder="(keep tool names)" onChange={(e) => onChange({ ...draft, output: { ...draft.output, naming: e.target.value } })} />
            <p className="mt-1 text-xs text-muted">
              Tokens: <code>{'{name}'}</code> source name, <code>{'{action}'}</code>, <code>{'{index}'}</code>, <code>{'{date}'}</code>, <code>{'{time}'}</code>, <code>{'{output}'}</code> tool output name. Empty keeps tool names.
            </p>
          </div>
          <div className="space-y-3">
            <Switch checked={draft.output.zip} onChange={(c) => onChange({ ...draft, output: { ...draft.output, zip: c } })} label="Package outputs in one ZIP" />
            {draft.output.zip && (
              <div>
                <label htmlFor="out-zip" className="mb-1 block text-sm font-medium">
                  ZIP name
                </label>
                <input id="out-zip" className="field font-mono text-sm" value={draft.output.zip_name} onChange={(e) => onChange({ ...draft, output: { ...draft.output, zip_name: e.target.value } })} />
              </div>
            )}
          </div>
        </div>
      </div>
    </div>
  )
}

function IconBtn({ label, onClick, disabled, children }: { label: string; onClick: () => void; disabled?: boolean; children: ReactNode }) {
  return (
    <button type="button" aria-label={label} title={label} disabled={disabled} onClick={onClick} className="grid size-8 place-items-center rounded-lg text-muted hover:bg-surface-2 hover:text-fg disabled:pointer-events-none disabled:opacity-40">
      {children}
    </button>
  )
}

function StepPicker({ catalog, onPick, onClose, closable }: { catalog: Map<string, CatalogEntry>; onPick: (e: CatalogEntry) => void; onClose: () => void; closable: boolean }) {
  const [q, setQ] = useState('')
  const groups = useMemo(() => {
    const needle = q.trim().toLowerCase()
    const out = new Map<string, CatalogEntry[]>()
    for (const e of catalog.values()) {
      if (needle && !`${e.label} ${e.endpoint} ${e.summary} ${e.area}`.toLowerCase().includes(needle)) continue
      const list = out.get(e.area) ?? []
      list.push(e)
      out.set(e.area, list)
    }
    return [...out.entries()].sort(([a], [b]) => a.localeCompare(b))
  }, [catalog, q])
  return (
    <div className="rounded-xl border border-border bg-surface-2/50 p-3">
      <div className="mb-2 flex items-center gap-2">
        <div className="relative flex-1">
          <Search size={15} className="pointer-events-none absolute top-1/2 left-3 -translate-y-1/2 text-muted" aria-hidden="true" />
          <input autoFocus className="field pl-9" placeholder="Search tools (rotate, compress, watermark…)" value={q} onChange={(e) => setQ(e.target.value)} aria-label="Search tools" />
        </div>
        {closable && (
          <Button variant="ghost" size="sm" onClick={onClose} aria-label="Close step picker">
            <X />
          </Button>
        )}
      </div>
      <div className="max-h-80 space-y-3 overflow-y-auto pr-1">
        {groups.length === 0 && <p className="p-2 text-sm text-muted">No matching tools.</p>}
        {groups.map(([area, entries]) => (
          <div key={area}>
            <div className="text-eyebrow mb-1 px-1 text-muted">{areaLabel(area)}</div>
            <div className="grid gap-1 sm:grid-cols-2">
              {entries.map((e) => (
                <button key={e.endpoint} type="button" onClick={() => onPick(e)} className="rounded-lg px-2.5 py-2 text-left hover:bg-surface">
                  <span className="block truncate text-sm font-medium">{e.label}</span>
                  <span className="block truncate text-xs text-muted">{e.endpoint}</span>
                </button>
              ))}
            </div>
          </div>
        ))}
      </div>
    </div>
  )
}

function RawOptions({ step, onChange }: { step: Step; onChange: (o: Record<string, unknown>) => void }) {
  const [text, setText] = useState(JSON.stringify(step.options, null, 2))
  const [error, setError] = useState<string | null>(null)
  return (
    <div>
      <label htmlFor={`${step.endpoint}-raw`} className="mb-1 block text-sm font-medium">
        Options (JSON)
      </label>
      <textarea
        id={`${step.endpoint}-raw`}
        rows={5}
        className="field font-mono text-xs"
        value={text}
        onChange={(e) => setText(e.target.value)}
        onBlur={() => {
          try {
            const v = JSON.parse(text || '{}') as unknown
            if (!v || typeof v !== 'object' || Array.isArray(v)) throw new Error('not an object')
            onChange(v as Record<string, unknown>)
            setError(null)
          } catch {
            setError('Enter a JSON object, e.g. {"angle": 90}')
          }
        }}
      />
      <p className={clsx('mt-1 text-xs', error ? 'text-red-600 dark:text-red-400' : 'text-muted')}>{error ?? 'This endpoint is not available on this server, so its options cannot be listed.'}</p>
    </div>
  )
}
