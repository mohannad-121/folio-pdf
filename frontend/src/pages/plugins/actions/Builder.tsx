/** Action builder: name, ordered steps (tool calls and instructions) with per-step options, output naming. */
import { useMemo, useState, type ReactNode } from 'react'
import { ArrowDown, ArrowUp, ChevronDown, ChevronUp, CircleExclamationPoint, Copy, MessageSquareText, Plus, Save, Search, Trash2, X } from 'lucide-react'
import clsx from 'clsx'
import { Badge, Button, Segmented, Switch } from '../../../components/ui'
import StepOptions from './StepOptions'
import { areaLabel, isInstruction, newInstruction, newStep, type CatalogEntry, type InputMode, type Step } from './api'
import { uid, type Draft, type DraftStep } from './draft'
import { useT } from '../../../lib/i18n'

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
  const t = useT()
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
  const addInstruction = () => {
    const s = { ...newInstruction(), uid: uid() }
    setSteps([...draft.steps, s])
    setOpen(s.uid)
    setPicking(false)
  }
  const emptyInstruction = draft.steps.some((s) => isInstruction(s) && !(s.message ?? '').trim())

  return (
    <div className="space-y-5">
      <div className="grid gap-4 sm:grid-cols-[1fr_auto] sm:items-end">
        <div className="grid gap-4 sm:grid-cols-2">
          <div>
            <label htmlFor="action-name" className="mb-1 block text-sm font-medium">
              {t('actions.builder.actionName')}
            </label>
            <input id="action-name" className="field" value={draft.name} maxLength={120} placeholder={t('actions.builder.eGPrepareForClient')} onChange={(e) => onChange({ ...draft, name: e.target.value })} />
          </div>
          <div>
            <label htmlFor="action-desc" className="mb-1 block text-sm font-medium">
              {t('common.description')}
            </label>
            <input id="action-desc" className="field" value={draft.description} maxLength={2000} placeholder={t('actions.builder.whatThisActionIsFor')} onChange={(e) => onChange({ ...draft, description: e.target.value })} />
          </div>
        </div>
        <Button leftIcon={<Save />} onClick={onSave} loading={saving} disabled={!draft.name.trim() || !draft.steps.length || emptyInstruction || (!dirty && !isNew)} title={emptyInstruction ? t('actions.builder.writeTheMessageOfEvery') : undefined}>
          {isNew ? t('actions.builder.saveAction') : dirty ? t('common.saveChanges') : t('common.saved')}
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
        <h3 className="mb-2 text-sm font-semibold">{t('common.steps')}</h3>
        {draft.steps.length === 0 && <p className="mb-3 text-sm text-muted">{t('actions.builder.addTheFirstStepSteps')}</p>}
        <ol className="space-y-2">
          {draft.steps.map((s, i) => {
            const instruction = isInstruction(s)
            const entry = instruction ? undefined : catalog.get(s.endpoint)
            const expanded = open === s.uid
            return (
              <li key={s.uid} className={clsx('rounded-xl border bg-surface', s.enabled ? 'border-border' : 'border-dashed border-border opacity-70')}>
                <div className="flex items-center gap-2 p-3">
                  <span className={clsx('grid size-7 shrink-0 place-items-center rounded-full text-xs font-semibold tabular', instruction ? 'bg-amber-100 text-amber-800 dark:bg-amber-500/15 dark:text-amber-300' : 'bg-surface-2')}>
                    {instruction ? <MessageSquareText size={14} aria-label={t('common.instruction')} /> : i + 1}
                  </span>
                  <button type="button" className="min-w-0 flex-1 text-left" onClick={() => setOpen(expanded ? null : s.uid)} aria-expanded={expanded}>
                    {instruction ? (
                      <>
                        <span className="block truncate text-sm font-medium">{s.label || t('common.instruction')}</span>
                        <span className={clsx('block truncate text-xs', (s.message ?? '').trim() ? 'text-muted' : 'text-red-600 dark:text-red-400')}>{(s.message ?? '').trim() || t('actions.builder.writeTheMessageToShow')}</span>
                      </>
                    ) : (
                      <>
                        <span className="block truncate text-sm font-medium">{s.label || entry?.label || s.endpoint}</span>
                        <span className="block truncate text-xs text-muted">
                          {s.endpoint} · {s.input_mode === 'all' ? t('actions.builder.allFilesAtOnce') : t('actions.builder.eachFile')}
                          {Object.keys(s.options).length > 0 && t('actions.builder.lengthOptionValue', { length: Object.keys(s.options).length, value: Object.keys(s.options).length === 1 ? '' : 's' })}
                        </span>
                      </>
                    )}
                  </button>
                  {instruction && <Badge tone="warning">{t('actions.builder.pauses')}</Badge>}
                  {!instruction && s.prompt_user && <Badge tone="info">{t('actions.builder.asks')}</Badge>}
                  {!instruction && !entry && <Badge tone="warning">{t('actions.builder.unavailable')}</Badge>}
                  {entry?.async && <Badge tone="info">{t('actions.builder.job')}</Badge>}
                  <div className="flex shrink-0 items-center">
                    <IconBtn label={t('common.moveUp')} onClick={() => move(i, -1)} disabled={i === 0}>
                      <ArrowUp size={15} />
                    </IconBtn>
                    <IconBtn label={t('common.moveDown')} onClick={() => move(i, 1)} disabled={i === draft.steps.length - 1}>
                      <ArrowDown size={15} />
                    </IconBtn>
                    <IconBtn
                      label={t('actions.builder.duplicateStep')}
                      onClick={() => {
                        const copy = { ...s, options: { ...s.options }, uid: uid() }
                        setSteps([...draft.steps.slice(0, i + 1), copy, ...draft.steps.slice(i + 1)])
                      }}
                    >
                      <Copy size={15} />
                    </IconBtn>
                    <IconBtn label={t('actions.builder.removeStep')} onClick={() => setSteps(draft.steps.filter((x) => x.uid !== s.uid))}>
                      <Trash2 size={15} />
                    </IconBtn>
                    <IconBtn label={expanded ? t('actions.builder.collapse') : t('common.expand')} onClick={() => setOpen(expanded ? null : s.uid)}>
                      {expanded ? <ChevronUp size={15} /> : <ChevronDown size={15} />}
                    </IconBtn>
                  </div>
                </div>
                {expanded && instruction && (
                  <div className="space-y-4 border-t border-border p-4">
                    <div className="grid gap-4 sm:grid-cols-2">
                      <div>
                        <label htmlFor={`${s.uid}-label`} className="mb-1 block text-sm font-medium">
                          {t('actions.builder.stepLabel')}
                        </label>
                        <input id={`${s.uid}-label`} className="field" value={s.label ?? ''} maxLength={120} placeholder={t('common.instruction')} onChange={(e) => patchStep(s.uid, { label: e.target.value })} />
                      </div>
                      <Switch size="sm" checked={s.enabled} onChange={(c) => patchStep(s.uid, { enabled: c })} label={t('actions.builder.stepEnabled')} description={t('actions.builder.disabledStepsAreSkipped')} />
                    </div>
                    <div>
                      <label htmlFor={`${s.uid}-message`} className="mb-1 block text-sm font-medium">
                        {t('common.message')}<span className="ml-0.5 text-red-600 dark:text-red-400">*</span>
                      </label>
                      <textarea id={`${s.uid}-message`} rows={3} maxLength={4000} className="field" value={s.message ?? ''} placeholder={t('actions.builder.eGCheckThatEvery')} onChange={(e) => patchStep(s.uid, { message: e.target.value })} />
                      <p className="mt-1 text-xs text-muted">{t('actions.builder.theRunPausesHereAnd')}</p>
                    </div>
                  </div>
                )}
                {expanded && !instruction && (
                  <div className="space-y-4 border-t border-border p-4">
                    <div className="grid gap-4 sm:grid-cols-2">
                      <div>
                        <label htmlFor={`${s.uid}-label`} className="mb-1 block text-sm font-medium">
                          {t('actions.builder.stepLabel')}
                        </label>
                        <input id={`${s.uid}-label`} className="field" value={s.label ?? ''} placeholder={entry?.label ?? s.endpoint} onChange={(e) => patchStep(s.uid, { label: e.target.value })} />
                      </div>
                      <div>
                        <span className="mb-1 block text-sm font-medium">{t('actions.builder.input')}</span>
                        <Segmented<InputMode>
                          size="sm"
                          value={s.input_mode}
                          onChange={(v) => patchStep(s.uid, { input_mode: v })}
                          aria-label={t('actions.builder.inputMode')}
                          options={[
                            { value: 'each', label: t('actions.builder.eachFile2'), disabled: entry ? !entry.input_modes.includes('each') : false },
                            { value: 'all', label: t('actions.builder.allFilesAtOnce2'), disabled: entry ? !entry.accepts.multiple : false },
                          ]}
                        />
                        <p className="mt-1 text-xs text-muted">{s.input_mode === 'all' ? t('actions.builder.oneCallWithEveryFile') : t('actions.builder.oneCallPerFileMulti')}</p>
                      </div>
                    </div>
                    <div className="grid gap-3 sm:grid-cols-2">
                      <Switch size="sm" checked={s.stop_on_error} onChange={(c) => patchStep(s.uid, { stop_on_error: c })} label={t('actions.builder.stopTheActionIfThis')} description={t('actions.builder.offFailedFilesContinueUnchanged')} />
                      <Switch size="sm" checked={s.enabled} onChange={(c) => patchStep(s.uid, { enabled: c })} label={t('actions.builder.stepEnabled')} description={t('actions.builder.disabledStepsAreSkipped')} />
                      <Switch
                        size="sm"
                        checked={!!s.prompt_user}
                        disabled={!entry || entry.fields.length === 0}
                        onChange={(c) => patchStep(s.uid, { prompt_user: c })}
                        label={t('actions.builder.askForTheseOptionsWhen')}
                        description={t('actions.builder.theValuesBelowArePre')}
                      />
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
            <div className="flex flex-wrap gap-2">
              <Button variant="secondary" size="sm" leftIcon={<Plus />} onClick={() => setPicking(true)}>
                {t('actions.builder.addStep')}
              </Button>
              <Button variant="ghost" size="sm" leftIcon={<MessageSquareText />} onClick={addInstruction}>
                {t('actions.builder.addInstruction')}
              </Button>
            </div>
          )}
        </div>
      </div>

      <div className="rounded-xl border border-border p-4">
        <h3 className="mb-3 text-sm font-semibold">{t('common.output')}</h3>
        <div className="grid gap-4 sm:grid-cols-2">
          <div>
            <label htmlFor="out-naming" className="mb-1 block text-sm font-medium">
              {t('actions.builder.fileNames')}
            </label>
            <input id="out-naming" className="field font-mono text-sm" value={draft.output.naming} placeholder={t('actions.builder.keepToolNames')} onChange={(e) => onChange({ ...draft, output: { ...draft.output, naming: e.target.value } })} />
            <p className="mt-1 text-xs text-muted">
              {t('actions.builder.tokens')} <code>{'{name}'}</code> {t('actions.builder.sourceName')} <code>{'{action}'}</code>, <code>{'{index}'}</code>, <code>{'{date}'}</code>, <code>{'{time}'}</code>, <code>{'{output}'}</code> {t('actions.builder.toolOutputNameEmptyKeeps')}
            </p>
          </div>
          <div className="space-y-3">
            <Switch checked={draft.output.zip} onChange={(c) => onChange({ ...draft, output: { ...draft.output, zip: c } })} label={t('actions.builder.packageOutputsInOneZip')} />
            {draft.output.zip && (
              <div>
                <label htmlFor="out-zip" className="mb-1 block text-sm font-medium">
                  {t('actions.builder.zipName')}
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
  const t = useT()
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
          <input autoFocus className="field pl-9" placeholder={t('actions.builder.searchToolsRotateCompressWatermark')} value={q} onChange={(e) => setQ(e.target.value)} aria-label={t('common.searchTools')} />
        </div>
        {closable && (
          <Button variant="ghost" size="sm" onClick={onClose} aria-label={t('actions.builder.closeStepPicker')}>
            <X />
          </Button>
        )}
      </div>
      <div className="max-h-80 space-y-3 overflow-y-auto pr-1">
        {groups.length === 0 && <p className="p-2 text-sm text-muted">{t('actions.builder.noMatchingTools')}</p>}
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
  const t = useT()
  const [text, setText] = useState(JSON.stringify(step.options, null, 2))
  const [error, setError] = useState<string | null>(null)
  return (
    <div>
      <label htmlFor={`${step.endpoint}-raw`} className="mb-1 block text-sm font-medium">
        {t('actions.builder.optionsJson')}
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
            if (!v || typeof v !== 'object' || Array.isArray(v)) throw new Error(t('actions.builder.notAnObject'))
            onChange(v as Record<string, unknown>)
            setError(null)
          } catch {
            setError(t('actions.builder.enterAJsonObjectE'))
          }
        }}
      />
      <p className={clsx('mt-1 text-xs', error ? 'text-red-600 dark:text-red-400' : 'text-muted')}>{error ?? t('actions.builder.thisEndpointIsNotAvailable')}</p>
    </div>
  )
}
