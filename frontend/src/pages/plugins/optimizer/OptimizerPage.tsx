import { useCallback, useEffect, useMemo, useRef, useState, type KeyboardEvent } from 'react'
import { Link } from 'react-router-dom'
import { ChartPie, Download, Eraser, FolderOpen, Image as ImageIcon, Layers, Play, RotateCcw, Save, SlidersHorizontal, Trash2, Type, UserRoundX } from 'lucide-react'
import clsx from 'clsx'
import { ApiError, downloadUrl, formatBytes, getJson, postJson, runTool, sendJson, type ToolResult } from '../../../lib/api'
import { handleGatingError } from '../../../lib/upgrade'
import { categoryAccent } from '../../../lib/theme'
import { TOOLS_BY_ID } from '../../../lib/tools'
import { Badge, Button, Dialog, ProgressBar, Skeleton, toast } from '../../../components/ui'
import ProductionShell, { ErrorNote, Section, Warnings } from '../production/Shell'
import { usePdfInput } from '../production/usePdfInput'
import { AuditView, CleanUpPanel, DiscardPanel, FontsPanel, ImagesPanel, TransparencyPanel, inputCls, type PanelId } from './panels'
import { clone, settingsSummary, type AuditData, type BuiltinPreset, type CustomPreset, type FlattenPreset, type OptimizeData, type Settings } from './types'
import { translate, useT } from '../../../lib/i18n'

const TOOL_ID = 'pdf-optimizer'

const PANELS: { id: PanelId; label: string; icon: typeof ImageIcon }[] = [
  { id: 'images', get label() { return translate('common.images') }, icon: ImageIcon },
  { id: 'fonts', get label() { return translate('common.fonts') }, icon: Type },
  { id: 'transparency', get label() { return translate('optimizer.optimizerPage.transparency') }, icon: Layers },
  { id: 'discard_objects', get label() { return translate('optimizer.optimizerPage.discardObjects') }, icon: Eraser },
  { id: 'discard_user_data', get label() { return translate('optimizer.optimizerPage.discardUserData') }, icon: UserRoundX },
  { id: 'clean_up', get label() { return translate('optimizer.optimizerPage.cleanUp') }, icon: SlidersHorizontal },
  { id: 'audit', get label() { return translate('optimizer.optimizerPage.auditSpaceUsage') }, icon: ChartPie },
]

const message = (e: unknown) => (e instanceof ApiError || e instanceof Error ? e.message : String(e))

/** Acrobat-style PDF Optimizer: settings panels, saved custom settings, space audit and a run. */
export default function OptimizerPage() {
  const t = useT()
  const tool = TOOLS_BY_ID[TOOL_ID]
  const acc = categoryAccent(tool.category)
  const input = usePdfInput()
  const [builtins, setBuiltins] = useState<BuiltinPreset[] | null>(null)
  const [flatten, setFlatten] = useState<FlattenPreset[]>([])
  const [customs, setCustoms] = useState<CustomPreset[]>([])
  const [loadError, setLoadError] = useState<string | null>(null)
  const [preset, setPreset] = useState('standard')
  const [settings, setSettings] = useState<Settings | null>(null)
  const [dirty, setDirty] = useState(false)
  const [panel, setPanel] = useState<PanelId>('images')
  const [password, setPassword] = useState('')
  const [audit, setAudit] = useState<AuditData | null>(null)
  const [auditing, setAuditing] = useState(false)
  const [running, setRunning] = useState<{ frac: number; msg: string } | null>(null)
  const [result, setResult] = useState<ToolResult | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [saveOpen, setSaveOpen] = useState(false)
  const [saveName, setSaveName] = useState('')
  const [saving, setSaving] = useState(false)
  const [confirmDelete, setConfirmDelete] = useState(false)
  const tabRefs = useRef<Record<string, HTMLButtonElement | null>>({})

  const loadCustoms = useCallback(() => getJson<{ presets: CustomPreset[] }>('/api/optimizer/presets/custom').then((r) => setCustoms(r.presets), () => setCustoms([])), [])

  useEffect(() => {
    getJson<{ presets: BuiltinPreset[]; transparency_presets: FlattenPreset[]; default: string }>('/api/optimizer/presets').then(
      (r) => {
        setBuiltins(r.presets)
        setFlatten(r.transparency_presets ?? [])
        const def = r.presets.find((p) => p.id === r.default) ?? r.presets[0]
        if (def) {
          setPreset(def.id)
          setSettings(clone(def.settings))
        }
      },
      (e: unknown) => setLoadError(message(e)),
    )
    void loadCustoms()
  }, [loadCustoms])

  // A new document invalidates the previous audit and result.
  const fileId = input.file?.file_id
  const [seenFile, setSeenFile] = useState(fileId)
  if (seenFile !== fileId) {
    setSeenFile(fileId)
    setAudit(null)
    setResult(null)
    setError(null)
  }

  const current = useMemo(() => customs.find((c) => c.preset === preset) ?? null, [customs, preset])

  const choose = (id: string) => {
    const b = builtins?.find((p) => p.id === id)
    const c = customs.find((p) => p.preset === id)
    const s = b?.settings ?? c?.settings
    if (!s) {
      toast.error(t('optimizer.optimizerPage.theseSavedSettingsAreNo'))
      return
    }
    setPreset(id)
    setSettings(clone(s))
    setDirty(false)
  }

  const update = <K extends keyof Settings>(key: K, value: Settings[K]) => {
    setSettings((s) => (s ? { ...s, [key]: value } : s))
    setDirty(true)
  }

  const runAudit = async () => {
    if (!input.file) return
    setAuditing(true)
    try {
      const res = await postJson<ToolResult>('/api/optimizer/audit', { file_id: input.file.file_id, password: password || undefined })
      setAudit(res.data as unknown as AuditData)
    } catch (e) {
      if (!handleGatingError(e)) toast.error(t('optimizer.optimizerPage.couldNotAuditTheDocument'), message(e))
    } finally {
      setAuditing(false)
    }
  }

  const run = async () => {
    if (!input.file || !settings) return
    setError(null)
    setResult(null)
    setRunning({ frac: 0, msg: t('common.starting') })
    try {
      const body = { file_id: input.file.file_id, password: password || undefined, preset, ...settings }
      const res = await runTool('/api/optimizer/optimize', body, (frac, msg) => setRunning({ frac, msg }))
      setResult(res)
    } catch (e) {
      if (!handleGatingError(e)) setError(message(e))
    } finally {
      setRunning(null)
    }
  }

  const saveAs = async () => {
    if (!settings || !saveName.trim()) return
    setSaving(true)
    try {
      const row = await sendJson<CustomPreset>('POST', '/api/optimizer/presets/custom', { name: saveName.trim(), settings })
      toast.success(t('common.settingsSaved'), row.name)
      await loadCustoms()
      setPreset(row.preset)
      setDirty(false)
      setSaveOpen(false)
    } catch (e) {
      if (!handleGatingError(e)) toast.error(t('optimizer.optimizerPage.couldNotSaveTheSettings'), message(e))
    } finally {
      setSaving(false)
    }
  }

  const saveChanges = async () => {
    if (!settings || !current) return
    setSaving(true)
    try {
      await sendJson('PUT', `/api/optimizer/presets/custom/${current.id}`, { name: current.name, settings })
      toast.success(t('optimizer.optimizerPage.settingsUpdated'), current.name)
      await loadCustoms()
      setDirty(false)
    } catch (e) {
      if (!handleGatingError(e)) toast.error(t('optimizer.optimizerPage.couldNotUpdateTheSettings'), message(e))
    } finally {
      setSaving(false)
    }
  }

  const remove = async () => {
    if (!current) return
    try {
      await sendJson('DELETE', `/api/optimizer/presets/custom/${current.id}`)
      toast.success(t('optimizer.optimizerPage.settingsDeleted'), current.name)
      await loadCustoms()
      choose('standard')
    } catch (e) {
      toast.error(t('optimizer.optimizerPage.couldNotDeleteTheSettings'), message(e))
    } finally {
      setConfirmDelete(false)
    }
  }

  const onTabKey = (e: KeyboardEvent<HTMLButtonElement>, idx: number) => {
    const delta = e.key === 'ArrowDown' || e.key === 'ArrowRight' ? 1 : e.key === 'ArrowUp' || e.key === 'ArrowLeft' ? -1 : 0
    if (!delta && e.key !== 'Home' && e.key !== 'End') return
    e.preventDefault()
    const next = e.key === 'Home' ? 0 : e.key === 'End' ? PANELS.length - 1 : (idx + delta + PANELS.length) % PANELS.length
    setPanel(PANELS[next].id)
    tabRefs.current[PANELS[next].id]?.focus()
  }

  const data = (result?.data ?? null) as unknown as OptimizeData | null

  return (
    <ProductionShell toolId={TOOL_ID}>
      {loadError ? (
        <ErrorNote message={t('optimizer.optimizerPage.couldNotLoadTheOptimizer', { loadError })} />
      ) : !builtins || !settings ? (
        <div className="grid gap-6 lg:grid-cols-[22rem_1fr]">
          <Skeleton className="h-80" />
          <Skeleton className="h-[28rem]" />
        </div>
      ) : (
        <div className="grid items-start gap-6 lg:grid-cols-[minmax(0,22rem)_minmax(0,1fr)]">
          <div className="min-w-0 space-y-6">
            <Section title={t('common.document')}>
              {input.view}
              <label className="mt-3 block text-sm">
                <span className="mb-1 block font-medium">{t('common.password')}</span>
                <input type="password" className={inputCls} value={password} autoComplete="off" placeholder={t('optimizer.optimizerPage.onlyForProtectedPdfs')} onChange={(e) => setPassword(e.target.value)} />
              </label>
            </Section>
            <Section title={t('common.settings')} actions={dirty ? <Badge tone="warning">{t('common.modified')}</Badge> : null}>
              <label className="block text-sm">
                <span className="mb-1 block font-medium">{t('optimizer.optimizerPage.startFrom')}</span>
                <select className={inputCls} value={preset} onChange={(e) => choose(e.target.value)}>
                  <optgroup label={t('optimizer.optimizerPage.presets')}>
                    {builtins.map((p) => (
                      <option key={p.id} value={p.id}>
                        {p.name}
                      </option>
                    ))}
                  </optgroup>
                  {customs.length > 0 && (
                    <optgroup label={t('optimizer.optimizerPage.savedSettings')}>
                      {customs.map((c) => (
                        <option key={c.id} value={c.preset}>
                          {c.name}
                        </option>
                      ))}
                    </optgroup>
                  )}
                </select>
              </label>
              <p className="mt-2 text-xs text-muted">{builtins.find((p) => p.id === preset)?.description ?? (current ? t('optimizer.optimizerPage.savedSettingsSettingssummary', { settingsSummary: settingsSummary(settings) }) : '')}</p>
              <div className="mt-4 flex flex-wrap gap-2">
                <Button size="sm" variant="secondary" leftIcon={<Save />} onClick={() => {
                  setSaveName(current ? `${current.name} copy` : '')
                  setSaveOpen(true)
                }}>
                  {t('optimizer.optimizerPage.saveAs')}
                </Button>
                {current && (
                  <Button size="sm" variant="secondary" leftIcon={<FolderOpen />} disabled={!dirty} loading={saving && !saveOpen} onClick={() => void saveChanges()}>
                    {t('common.saveChanges')}
                  </Button>
                )}
                {current && (
                  <Button size="sm" variant="ghost" leftIcon={<Trash2 />} onClick={() => setConfirmDelete(true)}>
                    {t('common.delete')}
                  </Button>
                )}
                {dirty && (
                  <Button size="sm" variant="ghost" leftIcon={<RotateCcw />} onClick={() => choose(preset)}>
                    {t('optimizer.optimizerPage.revert')}
                  </Button>
                )}
              </div>
            </Section>
            <Button size="lg" variant="accent" className={acc.gradient} block onClick={() => void run()} disabled={!input.file || input.uploading || running !== null} loading={running !== null} leftIcon={<Play />}>
              {t('optimizer.optimizerPage.optimizePdf')}
            </Button>
            {running && (
              <div aria-live="polite">
                <ProgressBar value={running.frac} size="sm" />
                <p className="mt-1 text-xs text-muted">{running.msg}</p>
              </div>
            )}
          </div>

          <div className="min-w-0 space-y-6">
            <section className="overflow-hidden rounded-2xl border border-border bg-surface shadow-card">
              <div className="grid md:grid-cols-[13rem_minmax(0,1fr)]">
                <div role="tablist" aria-label={t('optimizer.optimizerPage.optimizerPanels')} aria-orientation="vertical" className="flex gap-1 overflow-x-auto border-b border-border bg-surface-2/50 p-2 md:flex-col md:border-r md:border-b-0">
                  {PANELS.map((p, i) => {
                    const Icon = p.icon
                    const active = panel === p.id
                    return (
                      <button
                        key={p.id}
                        ref={(el) => {
                          tabRefs.current[p.id] = el
                        }}
                        id={`opt-tab-${p.id}`}
                        type="button"
                        role="tab"
                        aria-selected={active}
                        aria-controls={`opt-panel-${p.id}`}
                        tabIndex={active ? 0 : -1}
                        onKeyDown={(e) => onTabKey(e, i)}
                        onClick={() => setPanel(p.id)}
                        className={clsx(
                          'flex shrink-0 items-center gap-2 rounded-lg px-3 py-2 text-left text-sm whitespace-nowrap transition',
                          active ? 'bg-surface font-semibold text-fg shadow-sm ring-1 ring-border' : 'text-muted hover:bg-surface hover:text-fg',
                        )}
                      >
                        <Icon size={15} aria-hidden="true" className={active ? acc.text : undefined} />
                        {p.label}
                      </button>
                    )
                  })}
                </div>
                <div role="tabpanel" id={`opt-panel-${panel}`} aria-labelledby={`opt-tab-${panel}`} className="min-w-0 p-5 sm:p-6">
                  <h2 className="text-title mb-4 text-lg">{PANELS.find((p) => p.id === panel)?.label}</h2>
                  {panel === 'images' && <ImagesPanel value={settings.images} onChange={(v) => update('images', v)} />}
                  {panel === 'fonts' && <FontsPanel value={settings.fonts} onChange={(v) => update('fonts', v)} audit={audit} onAudit={() => void runAudit()} auditing={auditing} hasFile={!!input.file} />}
                  {panel === 'transparency' && <TransparencyPanel value={settings.transparency} onChange={(v) => update('transparency', v)} presets={flatten} />}
                  {panel === 'discard_objects' && <DiscardPanel kind="objects" value={settings.discard_objects} onChange={(v) => update('discard_objects', v)} />}
                  {panel === 'discard_user_data' && <DiscardPanel kind="user" value={settings.discard_user_data} onChange={(v) => update('discard_user_data', v)} />}
                  {panel === 'clean_up' && <CleanUpPanel value={settings.clean_up} onChange={(v) => update('clean_up', v)} />}
                  {panel === 'audit' &&
                    (audit ? (
                      <>
                        <AuditView audit={audit} />
                        <Button className="mt-4" size="sm" variant="secondary" onClick={() => void runAudit()} loading={auditing}>
                          {t('optimizer.optimizerPage.auditAgain')}
                        </Button>
                      </>
                    ) : (
                      <div className="space-y-3">
                        <p className="text-sm text-muted">{t('optimizer.optimizerPage.seeHowManyBytesImages')}</p>
                        <Button leftIcon={<ChartPie />} onClick={() => void runAudit()} loading={auditing} disabled={!input.file}>
                          {t('optimizer.optimizerPage.auditSpaceUsage')}
                        </Button>
                        {!input.file && <p className="text-xs text-muted">{t('optimizer.optimizerPage.chooseAPdfFirst')}</p>}
                      </div>
                    ))}
                </div>
              </div>
            </section>

            {(error || data) && (
              <Section title={t('optimizer.optimizerPage.result')}>
                {error && <ErrorNote message={error} />}
                {data && result && (
                  <div className="space-y-4">
                    <div className="flex flex-wrap items-center gap-3">
                      <span className="text-2xl font-semibold tabular-nums">{formatBytes(data.optimized_size)}</span>
                      <span className="text-sm text-muted">
                        {t('optimizer.optimizerPage.fromBytes', { bytes: formatBytes(data.original_size) })}
                      </span>
                      <Badge tone={data.saved_bytes > 0 ? 'success' : 'warning'}>{data.saved_bytes > 0 ? `−${data.saved_percent}%` : t('optimizer.optimizerPage.noReduction')}</Badge>
                      {result.outputs[0] && (
                        <a href={downloadUrl(result.outputs[0])} className="ml-auto inline-flex items-center gap-1.5 rounded-lg bg-[var(--accent)] px-3 py-1.5 text-sm font-medium text-white hover:opacity-90">
                          <Download size={15} /> {t('common.download')}
                        </a>
                      )}
                    </div>
                    <Warnings items={result.warnings} />
                    <ul className="divide-y divide-border rounded-xl border border-border">
                      {data.actions.map((a, i) => (
                        <li key={`${a.action}-${i}`} className="flex flex-wrap items-start gap-2 px-3 py-2 text-sm">
                          <Badge tone={a.status === 'ok' ? 'success' : a.status === 'warning' ? 'warning' : 'neutral'}>{a.status === 'ok' ? 'done' : a.status}</Badge>
                          <span className="font-medium">{a.action}</span>
                          {a.detail && <span className="min-w-0 basis-full text-xs text-muted sm:basis-auto">{a.detail}</span>}
                        </li>
                      ))}
                    </ul>
                    <div className="overflow-x-auto">
                      <table className="w-full text-sm">
                        <thead>
                          <tr className="border-b border-border text-left text-xs text-muted">
                            <th className="py-1.5 pr-3 font-medium">{t('common.category')}</th>
                            <th className="py-1.5 pr-3 text-right font-medium">{t('common.before')}</th>
                            <th className="py-1.5 pr-3 text-right font-medium">{t('common.after')}</th>
                            <th className="py-1.5 text-right font-medium">{t('common.saved')}</th>
                          </tr>
                        </thead>
                        <tbody>
                          {data.categories
                            .filter((c) => c.before || c.after)
                            .map((c) => (
                              <tr key={c.name} className="border-b border-border/60 last:border-0">
                                <td className="py-1.5 pr-3">{c.name}</td>
                                <td className="py-1.5 pr-3 text-right tabular-nums">{formatBytes(c.before)}</td>
                                <td className="py-1.5 pr-3 text-right tabular-nums">{formatBytes(c.after)}</td>
                                <td className="py-1.5 text-right text-muted tabular-nums">{c.saved > 0 ? `${c.saved_percent}%` : '—'}</td>
                              </tr>
                            ))}
                        </tbody>
                      </table>
                    </div>
                    <p className="text-xs text-muted">
                      {t('optimizer.optimizerPage.needAQuickOneOff')} <Link to="/tools/space-audit" className="font-medium hover:underline">{t('optimizer.optimizerPage.spaceAudit')}</Link> {t('optimizer.optimizerPage.worksOnItsOwnToo')}
                    </p>
                  </div>
                )}
              </Section>
            )}
          </div>
        </div>
      )}

      <Dialog open={saveOpen} onClose={() => setSaveOpen(false)} title={t('optimizer.optimizerPage.saveSettings')} description={t('optimizer.optimizerPage.savedSettingsAppearUnderStart')} size="sm">
        <form
          onSubmit={(e) => {
            e.preventDefault()
            void saveAs()
          }}
          className="space-y-4"
        >
          <label className="block text-sm">
            <span className="mb-1 block font-medium">{t('common.name')}</span>
            <input className={inputCls} value={saveName} maxLength={120} required onChange={(e) => setSaveName(e.target.value)} placeholder={t('optimizer.optimizerPage.eGScansForEmail')} />
          </label>
          <div className="flex justify-end gap-2">
            <Button type="button" variant="secondary" onClick={() => setSaveOpen(false)}>
              {t('common.cancel')}
            </Button>
            <Button type="submit" loading={saving} disabled={!saveName.trim()} leftIcon={<Save />}>
              {t('common.save')}
            </Button>
          </div>
        </form>
      </Dialog>
      <Dialog open={confirmDelete} onClose={() => setConfirmDelete(false)} title={t('optimizer.optimizerPage.deleteSavedSettings')} description={current ? t('optimizer.optimizerPage.nameWillBeRemovedThis', { name: current.name }) : undefined} size="sm">
        <div className="flex justify-end gap-2">
          <Button variant="secondary" onClick={() => setConfirmDelete(false)}>
            {t('common.cancel')}
          </Button>
          <Button variant="danger" onClick={() => void remove()}>
            {t('common.delete')}
          </Button>
        </div>
      </Dialog>
    </ProductionShell>
  )
}
