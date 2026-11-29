import { useCallback, useEffect, useState } from 'react'
import { Download, Eye, Layers, Save, Trash2 } from 'lucide-react'
import clsx from 'clsx'
import { TOOLS_BY_ID } from '../../../lib/tools'
import { categoryAccent } from '../../../lib/theme'
import { ApiError, downloadUrl, getJson, sendJson, type ToolResult } from '../../../lib/api'
import { handleGatingError } from '../../../lib/upgrade'
import { Badge, Button, Skeleton, toast } from '../../../components/ui'
import ProductionShell, { ErrorNote, Section, Warnings } from './Shell'
import { usePdfInput } from './usePdfInput'
import { translate, useT } from '../../../lib/i18n'

const TOOL_ID = 'flattener-preview'

type Highlight = 'transparent-objects' | 'affected-objects' | 'rasterized-regions' | 'text-outlined'

interface FlattenSettings {
  raster_dpi: number
  line_art_dpi: number
  gradient_dpi: number
  convert_text_to_outlines: boolean
  clip_complex_regions: boolean
  raster_colorspace: 'auto' | 'rgb' | 'cmyk'
}

interface Preset {
  id: string
  name: string
  description?: string
  builtin: boolean
  settings: FlattenSettings
}

interface PreviewData {
  page: number
  png: string
  counts: Record<Highlight, number>
  analysis_ok: boolean
  reasons: string[]
  transparent_kinds: Record<string, number>
  preset: string
}

interface ApplyPage {
  page: number
  mode: 'regions' | 'full-page' | 'none' | 'failed'
  regions: number
  text_kept_vector: number
  text_hidden: number
  dpi: number[]
  note: string
}

const HIGHLIGHTS: { id: Highlight; label: string; help: string; color: string }[] = [
  { id: 'transparent-objects', get label() { return translate('production.flattenerPreviewPage.transparentObjects') }, get help() { return translate('production.flattenerPreviewPage.objectsPaintedWithOpacitySoft') }, color: '#dc2626' },
  { id: 'affected-objects', get label() { return translate('production.flattenerPreviewPage.allAffectedObjects') }, get help() { return translate('production.flattenerPreviewPage.opaqueObjectsThatOverlapA') }, color: '#eab308' },
  { id: 'rasterized-regions', get label() { return translate('production.flattenerPreviewPage.rasterisedComplexRegions') }, get help() { return translate('production.flattenerPreviewPage.theAreasThatBecomeAn') }, color: '#2563eb' },
  { id: 'text-outlined', get label() { return translate('production.flattenerPreviewPage.textThatBecomesArtwork') }, get help() { return translate('production.flattenerPreviewPage.textWhosePixelsComeFrom') }, color: '#c026d3' },
]

const inputCls =
  'w-full rounded-lg border border-border-strong bg-surface px-2.5 py-1.5 text-sm text-fg focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-brand-500 disabled:opacity-50'

const message = (e: unknown) => (e instanceof ApiError || e instanceof Error ? e.message : String(e))

/** Flattener Preview: highlight what flattening touches, tune or save a preset, apply it to pages. */
export default function FlattenerPreviewPage() {
  const t = useT()
  const tool = TOOLS_BY_ID[TOOL_ID]
  const acc = categoryAccent(tool.category)
  const input = usePdfInput()
  const [presets, setPresets] = useState<Preset[] | null>(null)
  const [presetId, setPresetId] = useState('high')
  const [settings, setSettings] = useState<FlattenSettings | null>(null)
  const [page, setPage] = useState(1)
  const [highlight, setHighlight] = useState<Highlight>('transparent-objects')
  const [preview, setPreview] = useState<PreviewData | null>(null)
  const [warnings, setWarnings] = useState<string[]>([])
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [saveName, setSaveName] = useState('')
  const [pages, setPages] = useState('all')
  const [applying, setApplying] = useState(false)
  const [applied, setApplied] = useState<ToolResult | null>(null)

  const loadPresets = useCallback(
    (select = 'high') =>
      getJson<{ presets: Preset[] }>('/api/production/flattener-presets').then(
        (r) => {
          setPresets(r.presets)
          const pick = r.presets.find((p) => p.id === select) ?? r.presets.find((p) => p.id === 'high') ?? r.presets[0]
          if (pick) {
            setPresetId(pick.id)
            setSettings({ ...pick.settings })
          }
        },
        (e: unknown) => {
          if (!handleGatingError(e)) setError(message(e))
        },
      ),
    [],
  )

  useEffect(() => {
    void loadPresets()
  }, [loadPresets])

  const current = presets?.find((p) => p.id === presetId) ?? null
  const fileId = input.file?.file_id
  const pageCount = input.file?.page_count ?? 1

  const refresh = useCallback(
    async (hl: Highlight) => {
      if (!fileId || !settings) return
      setBusy(true)
      setError(null)
      try {
        const res = await sendJson<ToolResult>('POST', '/api/production/flattener-preview', { file_id: fileId, page, preset: presetId, settings, highlight: hl, dpi: 96 })
        setPreview(res.data as unknown as PreviewData)
        setWarnings(res.warnings)
      } catch (e) {
        if (!handleGatingError(e)) setError(message(e))
      } finally {
        setBusy(false)
      }
    },
    [fileId, page, presetId, settings],
  )

  const [seenFile, setSeenFile] = useState(fileId)
  if (seenFile !== fileId) {
    setSeenFile(fileId)
    setApplied(null)
    setPreview(null)
  }

  // Re-render the preview when the document, page or highlight changes.
  useEffect(() => {
    if (!fileId) return
    // Deferred (and debounced) so rapid page or highlight changes send one request.
    const timer = window.setTimeout(() => void refresh(highlight), 120)
    return () => window.clearTimeout(timer)
    // eslint-disable-next-line react-hooks/exhaustive-deps -- settings changes are applied with the Refresh button
  }, [fileId, page, highlight, settings === null])

  const pickPreset = (id: string) => {
    const p = presets?.find((x) => x.id === id)
    if (!p) return
    setPresetId(id)
    setSettings({ ...p.settings })
  }

  const setField = <K extends keyof FlattenSettings>(k: K, v: FlattenSettings[K]) => setSettings((s) => (s ? { ...s, [k]: v } : s))

  const savePreset = async () => {
    if (!settings || !saveName.trim()) return
    try {
      const row = await sendJson<Preset>('POST', '/api/production/flattener-presets', { ...settings, name: saveName.trim() })
      toast.success(t('production.flattenerPreviewPage.flattenerPresetSaved'), row.name)
      setSaveName('')
      await loadPresets(row.id)
    } catch (e) {
      if (!handleGatingError(e)) toast.error(t('production.flattenerPreviewPage.couldNotSaveThePreset'), message(e))
    }
  }

  const deletePreset = async () => {
    if (!current || current.builtin) return
    try {
      await sendJson('DELETE', `/api/production/flattener-presets/${current.id}`)
      toast.success(t('production.flattenerPreviewPage.presetDeleted'), current.name)
      await loadPresets('high')
    } catch (e) {
      toast.error(t('production.flattenerPreviewPage.couldNotDeleteThePreset'), message(e))
    }
  }

  const apply = async () => {
    if (!fileId || !settings) return
    setApplying(true)
    setError(null)
    try {
      const res = await sendJson<ToolResult>('POST', '/api/production/flattener-presets/apply', { file_id: fileId, preset: presetId, settings, pages })
      setApplied(res)
    } catch (e) {
      if (!handleGatingError(e)) setError(message(e))
    } finally {
      setApplying(false)
    }
  }

  const changed = !!(current && settings && JSON.stringify(current.settings) !== JSON.stringify(settings))
  const appliedPages = ((applied?.data as { pages?: ApplyPage[] } | undefined)?.pages ?? []) as ApplyPage[]

  return (
    <ProductionShell toolId={TOOL_ID}>
      <div className="grid gap-6 lg:grid-cols-[minmax(0,22rem)_minmax(0,1fr)]">
        <div className="min-w-0 space-y-6">
          <Section title={t('common.document')}>
            {input.view}
            {input.file && pageCount > 1 && (
              <label className="mt-3 block text-sm">
                <span className="mb-1 block font-medium">{t('common.page')}</span>
                <input type="number" className={inputCls} min={1} max={pageCount} value={page} onChange={(e) => setPage(Math.min(pageCount, Math.max(1, Number(e.target.value) || 1)))} />
              </label>
            )}
          </Section>
          <Section title={t('production.flattenerPreviewPage.flattenerSettings')} actions={changed ? <Badge tone="warning">{t('common.modified')}</Badge> : null}>
            {!presets || !settings ? (
              <Skeleton className="h-48" />
            ) : (
              <div className="space-y-3">
                <label className="block text-sm">
                  <span className="mb-1 block font-medium">{t('production.flattenerPreviewPage.preset')}</span>
                  <select className={inputCls} value={presetId} onChange={(e) => pickPreset(e.target.value)}>
                    {presets.map((p) => (
                      <option key={p.id} value={p.id}>
                        {p.name}
                        {p.builtin ? '' : ' (saved)'}
                      </option>
                    ))}
                  </select>
                </label>
                {current?.description && <p className="text-xs text-muted">{current.description}</p>}
                <div className="grid grid-cols-3 gap-2">
                  {(
                    [
                      ['raster_dpi', 'Raster', 36, 1200],
                      ['line_art_dpi', 'Line art', 72, 2400],
                      ['gradient_dpi', 'Gradients', 36, 1200],
                    ] as const
                  ).map(([k, label, min, max]) => (
                    <label key={k} className="block text-xs">
                      <span className="mb-1 block font-medium text-muted">{t('production.flattenerPreviewPage.labelPpi', { label })}</span>
                      <input type="number" className={inputCls} min={min} max={max} value={settings[k]} onChange={(e) => setField(k, Math.min(max, Math.max(min, Number(e.target.value) || min)))} />
                    </label>
                  ))}
                </div>
                <label className="flex items-start gap-2 text-sm">
                  <input type="checkbox" className="mt-0.5 size-4 accent-[var(--accent)]" checked={settings.convert_text_to_outlines} onChange={(e) => setField('convert_text_to_outlines', e.target.checked)} />
                  <span>
                    {t('production.flattenerPreviewPage.convertAllTextToOutlines')}
                    <span className="block text-xs text-muted">{t('production.flattenerPreviewPage.textInFlattenedAreasBecomes')}</span>
                  </span>
                </label>
                <label className="flex items-start gap-2 text-sm">
                  <input type="checkbox" className="mt-0.5 size-4 accent-[var(--accent)]" checked={settings.clip_complex_regions} onChange={(e) => setField('clip_complex_regions', e.target.checked)} />
                  <span>
                    {t('production.flattenerPreviewPage.clipComplexRegions')}
                    <span className="block text-xs text-muted">{t('production.flattenerPreviewPage.rasteriseEachTransparentClusterOn')}</span>
                  </span>
                </label>
                <label className="block text-sm">
                  <span className="mb-1 block font-medium">{t('production.flattenerPreviewPage.rasterColour')}</span>
                  <select className={inputCls} value={settings.raster_colorspace} onChange={(e) => setField('raster_colorspace', e.target.value as FlattenSettings['raster_colorspace'])}>
                    <option value="auto">{t('production.flattenerPreviewPage.documentBlendingSpace')}</option>
                    <option value="rgb">RGB</option>
                    <option value="cmyk">{t('production.flattenerPreviewPage.cmykForPdfX1a')}</option>
                  </select>
                </label>
                <Button size="sm" variant="secondary" block leftIcon={<Eye />} onClick={() => void refresh(highlight)} disabled={!fileId} loading={busy}>
                  {t('production.flattenerPreviewPage.refreshPreview')}
                </Button>
                <div className="flex gap-2 border-t border-border pt-3">
                  <input className={inputCls} value={saveName} maxLength={100} placeholder={t('production.flattenerPreviewPage.saveAsPreset')} aria-label={t('production.flattenerPreviewPage.newPresetName')} onChange={(e) => setSaveName(e.target.value)} />
                  <Button size="sm" variant="secondary" leftIcon={<Save />} disabled={!saveName.trim()} onClick={() => void savePreset()}>
                    {t('common.save')}
                  </Button>
                </div>
                {current && !current.builtin && (
                  <Button size="xs" variant="ghost" leftIcon={<Trash2 />} onClick={() => void deletePreset()}>
                    {t('production.flattenerPreviewPage.deleteName', { name: current.name })}
                  </Button>
                )}
              </div>
            )}
          </Section>
          <Section title={t('production.flattenerPreviewPage.applyToPages')}>
            <label className="block text-sm">
              <span className="mb-1 block font-medium">{t('common.pages')}</span>
              <input className={inputCls} value={pages} placeholder="all, 1-3, 5" onChange={(e) => setPages(e.target.value)} />
            </label>
            <Button className={clsx('mt-3', acc.gradient)} variant="accent" block leftIcon={<Layers />} disabled={!fileId || !settings} loading={applying} onClick={() => void apply()}>
              {t('production.flattenerPreviewPage.flattenTransparency')}
            </Button>
          </Section>
        </div>

        <div className="min-w-0 space-y-6">
          <Section title={t('common.preview')} className="lg:self-start" actions={preview && <Badge tone={preview.analysis_ok ? 'neutral' : 'warning'}>{preview.analysis_ok ? t('production.flattenerPreviewPage.pagePage', { page: preview.page }) : t('production.flattenerPreviewPage.wholePageWouldBeRasterised')}</Badge>}>
            <div className="mb-4 grid gap-2 sm:grid-cols-2" role="radiogroup" aria-label={t('common.highlight')}>
              {HIGHLIGHTS.map((h) => (
                <button
                  key={h.id}
                  type="button"
                  role="radio"
                  aria-checked={highlight === h.id}
                  onClick={() => setHighlight(h.id)}
                  className={clsx(
                    'flex items-start gap-2.5 rounded-xl border p-3 text-left text-sm transition',
                    highlight === h.id ? 'border-[var(--accent)] bg-[color-mix(in_oklab,var(--accent)_8%,transparent)]' : 'border-border hover:bg-surface-2',
                  )}
                >
                  <span className="mt-1 size-3 shrink-0 rounded-sm" style={{ background: h.color }} aria-hidden="true" />
                  <span className="min-w-0 flex-1">
                    <span className="flex items-center justify-between gap-2 font-medium">
                      {h.label}
                      {preview && <span className="tabular-nums text-muted">{preview.counts[h.id]}</span>}
                    </span>
                    <span className="block text-xs text-muted">{h.help}</span>
                  </span>
                </button>
              ))}
            </div>
            {error && <ErrorNote message={error} />}
            <Warnings items={warnings} />
            {!fileId ? (
              <p className="text-sm text-muted">{t('production.flattenerPreviewPage.chooseAPdfToSee')}</p>
            ) : !preview ? (
              <Skeleton className="aspect-[3/4] w-full rounded-xl" />
            ) : (
              <figure className={clsx('min-w-0', busy && 'opacity-60 transition-opacity')}>
                <div className="overflow-hidden rounded-xl border border-border bg-white">
                  <img src={preview.png} alt={t('production.flattenerPreviewPage.pagePageWithLabelHighlighted', { page: String(preview.page), label: String(HIGHLIGHTS.find((h) => h.id === highlight)?.label.toLowerCase()) })} className="mx-auto block h-auto max-h-[75vh] w-auto max-w-full" />
                </div>
                {preview.reasons.length > 0 && (
                  <figcaption className="mt-2 text-xs text-muted">
                    {t('production.flattenerPreviewPage.transparencyFoundReasons', { reasons: preview.reasons.join(', ') })}
                  </figcaption>
                )}
                {preview.counts['transparent-objects'] === 0 && <figcaption className="mt-2 text-xs text-muted">{t('production.flattenerPreviewPage.thisPageUsesNoTransparency')}</figcaption>}
              </figure>
            )}
          </Section>
          {applied && (
            <Section title={t('production.flattenerPreviewPage.flattened')} actions={applied.outputs[0] && (
              <a href={downloadUrl(applied.outputs[0])} className="inline-flex items-center gap-1.5 rounded-lg bg-[var(--accent)] px-3 py-1.5 text-sm font-medium text-white hover:opacity-90">
                <Download size={15} /> {t('common.download')}
              </a>
            )}>
              <Warnings items={applied.warnings} />
              {appliedPages.length > 0 && (
                <div className="mt-3 overflow-x-auto">
                  <table className="w-full text-sm">
                    <thead>
                      <tr className="border-b border-border text-left text-xs text-muted">
                        <th className="py-1.5 pr-3 font-medium">{t('common.page')}</th>
                        <th className="py-1.5 pr-3 font-medium">{t('production.flattenerPreviewPage.result')}</th>
                        <th className="py-1.5 pr-3 text-right font-medium">{t('production.flattenerPreviewPage.regions')}</th>
                        <th className="py-1.5 pr-3 text-right font-medium">{t('production.flattenerPreviewPage.liveText')}</th>
                        <th className="py-1.5 text-right font-medium">{t('common.resolution')}</th>
                      </tr>
                    </thead>
                    <tbody>
                      {appliedPages.map((p) => (
                        <tr key={p.page} className="border-b border-border/60 last:border-0">
                          <td className="py-1.5 pr-3 tabular-nums">{p.page}</td>
                          <td className="py-1.5 pr-3">
                            <Badge tone={p.mode === 'regions' ? 'success' : p.mode === 'full-page' ? 'warning' : 'neutral'}>{p.mode === 'regions' ? t('production.flattenerPreviewPage.regionsFlattened') : p.mode === 'full-page' ? t('production.flattenerPreviewPage.wholePageRasterised') : t('production.flattenerPreviewPage.noTransparency')}</Badge>
                          </td>
                          <td className="py-1.5 pr-3 text-right tabular-nums">{p.regions}</td>
                          <td className="py-1.5 pr-3 text-right tabular-nums">{p.text_kept_vector}</td>
                          <td className="py-1.5 text-right text-muted tabular-nums">{p.dpi.length ? t('production.flattenerPreviewPage.maxPpi', { max: Math.max(...p.dpi) }) : '—'}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}
              {appliedPages.length === 0 && <p className="text-sm text-muted">{t('production.flattenerPreviewPage.noPageUsedTransparency')}</p>}
            </Section>
          )}
        </div>
      </div>
    </ProductionShell>
  )
}
