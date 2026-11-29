import { useCallback, useEffect, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { ArrowRight, Save, Trash2, Upload } from 'lucide-react'
import { TOOLS_BY_ID } from '../../../lib/tools'
import { categoryAccent } from '../../../lib/theme'
import { getJson, sendJson, type ToolResult } from '../../../lib/api'
import { handleGatingError, isGatingError } from '../../../lib/upgrade'
import OptionsForm from '../../../tools/OptionsForm'
import ResultsStep from '../../../tools/ResultsStep'
import type { OptionValues } from '../../../tools/types'
import { Badge, Button, Skeleton, toast } from '../../../components/ui'
import ProductionShell, { ErrorNote, Section, Warnings } from './Shell'
import { usePdfInput } from './usePdfInput'
import { useT } from '../../../lib/i18n'

const TOOL_ID = 'trap-presets'

/** Keys of a stored preset (everything else in the form is about this run). */
const PRESET_KEYS = [
  'name', 'width_pt', 'black_width_pt', 'join_style', 'end_style', 'step_threshold', 'black_color_limit', 'black_density_limit',
  'sliding_trap_limit', 'trap_color_reduction', 'image_trap_placement', 'trap_objects_to_images', 'trap_images_to_images',
  'trap_images_internally', 'trap_1bit_images',
]

interface Preset {
  id: string
  name: string
  width_pt: number
  black_width_pt: number
  join_style: string
  end_style: string
  updated_at?: string | null
  [k: string]: unknown
}

function defaults(): OptionValues {
  const out: OptionValues = {}
  for (const f of TOOLS_BY_ID[TOOL_ID].options ?? []) {
    if ('default' in f && f.default !== undefined) out[f.key] = f.default
  }
  return out
}

function pick(values: OptionValues, keys?: string[]): Record<string, unknown> {
  const body: Record<string, unknown> = {}
  for (const [k, v] of Object.entries(values)) {
    if (v === undefined || v === '') continue
    if (keys && !keys.includes(k)) continue
    body[k] = v
  }
  return body
}

/** Trap presets: manage stored presets and record one in a PDF for the RIP. */
export default function TrapPresetsPage() {
  const t = useT()
  const tool = TOOLS_BY_ID[TOOL_ID]
  const acc = categoryAccent(tool.category)
  const navigate = useNavigate()
  const input = usePdfInput()
  const [values, setValues] = useState<OptionValues>(defaults)
  const [invalid, setInvalid] = useState<Record<string, boolean>>({})
  const [presets, setPresets] = useState<Preset[] | null>(null)
  const [listError, setListError] = useState<string | null>(null)
  const [saving, setSaving] = useState(false)
  const [running, setRunning] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [result, setResult] = useState<ToolResult | null>(null)
  const [elapsed, setElapsed] = useState<number | undefined>()

  const load = useCallback(
    () =>
      getJson<{ presets: Preset[] }>('/api/production/trap-presets').then(
        (res) => {
          setPresets(res.presets)
          setListError(null)
        },
        (e: unknown) => {
          setPresets([])
          // A plan gate is shown by the upgrade card already (no dialog on page load); report real failures.
          if (!isGatingError(e)) setListError(e instanceof Error ? e.message : String(e))
        },
      ),
    [],
  )

  useEffect(() => {
    void load()
  }, [load])

  const blocked = Object.values(invalid).some(Boolean)

  const save = async () => {
    setSaving(true)
    try {
      const saved = await sendJson<Preset>('POST', '/api/production/trap-presets', pick(values, PRESET_KEYS))
      toast.success(t('production.trapPresetsPage.savedPresetName', { name: saved.name }))
      await load()
    } catch (e) {
      if (!handleGatingError(e)) toast.error(t('production.trapPresetsPage.couldNotSaveThePreset'), e instanceof Error ? e.message : String(e))
    } finally {
      setSaving(false)
    }
  }

  const remove = async (p: Preset) => {
    if (!window.confirm(t('production.trapPresetsPage.deleteTheTrapPresetName', { name: p.name }))) return
    try {
      await sendJson<void>('DELETE', `/api/production/trap-presets/${encodeURIComponent(p.id)}`)
      setPresets((cur) => (cur ?? []).filter((x) => x.id !== p.id))
    } catch (e) {
      if (!handleGatingError(e)) toast.error(t('production.trapPresetsPage.couldNotDeleteThePreset'), e instanceof Error ? e.message : String(e))
    }
  }

  const use = (p: Preset) => {
    setValues((cur) => {
      const next: OptionValues = { ...cur }
      for (const k of PRESET_KEYS) {
        const v = p[k]
        if (typeof v === 'string' || typeof v === 'number' || typeof v === 'boolean') next[k] = v
      }
      return next
    })
    toast.success(t('production.trapPresetsPage.loadedName', { name: p.name }))
  }

  const assign = async () => {
    if (!input.file) return
    setRunning(true)
    setError(null)
    const started = performance.now()
    try {
      const res = await sendJson<ToolResult>('POST', tool.endpoint, { file_id: input.file.file_id, ...pick(values) })
      setElapsed(performance.now() - started)
      setResult(res)
      if (values.save_preset) void load()
      window.scrollTo({ top: 0, behavior: 'smooth' })
    } catch (e) {
      if (!handleGatingError(e)) setError(e instanceof Error ? e.message : String(e))
    } finally {
      setRunning(false)
    }
  }

  if (result) {
    return (
      <ProductionShell toolId={TOOL_ID}>
        <ResultsStep
          tool={tool}
          result={result}
          inputs={[]}
          elapsedMs={elapsed}
          onStartOver={() => setResult(null)}
          onContinue={(id, fileId) => navigate(`/tools/${id}?file=${encodeURIComponent(fileId)}`)}
        />
      </ProductionShell>
    )
  }

  return (
    <ProductionShell toolId={TOOL_ID}>
      <div className="grid gap-6 lg:grid-cols-[minmax(0,1fr)_minmax(0,22rem)]">
        <div className="min-w-0 space-y-6">
          <Section title={t('common.document')}>{input.view}</Section>
          <Section
            title={t('production.trapPresetsPage.trapParameters')}
            actions={
              <Button size="sm" variant="secondary" onClick={() => void save()} loading={saving} disabled={blocked} leftIcon={<Save />}>
                {t('production.trapPresetsPage.saveAsPreset')}
              </Button>
            }
          >
            <OptionsForm
              tool={tool}
              values={values}
              onChange={(k, v) => setValues((cur) => ({ ...cur, [k]: v }))}
              pageCount={input.file?.page_count ?? null}
              onValidity={(k, ok) => setInvalid((cur) => (cur[k] === !ok ? cur : { ...cur, [k]: !ok }))}
            />
          </Section>
          {error && <ErrorNote message={error} />}
          <div className="flex flex-wrap items-center gap-3">
            <Button size="lg" variant="accent" className={acc.gradient} onClick={() => void assign()} disabled={!input.file || blocked || input.uploading} loading={running} rightIcon={<ArrowRight />}>
              {t('production.trapPresetsPage.recordInPdf')}
            </Button>
            <span className="text-xs text-muted">{t('production.trapPresetsPage.folioDoesNotTrapThe')}</span>
          </div>
        </div>

        <Section title={t('production.trapPresetsPage.myPresets')} className="lg:self-start" actions={presets && presets.length > 0 && <Badge tone="neutral">{presets.length}</Badge>}>
          {listError && <Warnings items={[listError]} />}
          {presets === null ? (
            <div className="space-y-2">
              <Skeleton className="h-12 w-full rounded-xl" />
              <Skeleton className="h-12 w-full rounded-xl" />
            </div>
          ) : presets.length === 0 ? (
            <p className="text-sm text-muted">{t('production.trapPresetsPage.noSavedPresetsYetSet')}</p>
          ) : (
            <ul className="divide-y divide-border rounded-xl border border-border">
              {presets.map((p) => (
                <li key={p.id} className="flex items-center gap-2 px-3 py-2 text-sm">
                  <div className="min-w-0 flex-1">
                    <div className="truncate font-medium">{p.name}</div>
                    <div className="text-xs text-muted">
                      {t('production.trapPresetsPage.widthPtPtBlackBlack', { width_pt: p.width_pt, black_width_pt: p.black_width_pt, join_style: p.join_style, end_style: p.end_style })}
                    </div>
                  </div>
                  <Button size="xs" variant="secondary" onClick={() => use(p)} leftIcon={<Upload />} aria-label={t('production.trapPresetsPage.usePresetName', { name: p.name })}>
                    {t('common.use')}
                  </Button>
                  <Button size="xs" variant="ghost" onClick={() => void remove(p)} aria-label={t('production.trapPresetsPage.deletePresetName', { name: p.name })}>
                    <Trash2 size={14} />
                  </Button>
                </li>
              ))}
            </ul>
          )}
        </Section>
      </div>
    </ProductionShell>
  )
}
