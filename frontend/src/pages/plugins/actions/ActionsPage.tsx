/**
 * Action Wizard page (/actions and /tools/run-action): saved actions, actions shared by your
 * organization (read-only; run them or duplicate them into your own), samples, the step builder,
 * runs over dropped files with live progress, import/export and watched folders.
 */
import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { Building, Copy, Download, FolderSync, MessageSquareText, Package, Plus, Upload, Workflow } from 'lucide-react'
import clsx from 'clsx'
import { apiErrorFrom, apiFetch, uploadFiles } from '../../../lib/api'
import { handleGatingError } from '../../../lib/upgrade'
import { categoryAccent } from '../../../lib/theme'
import { Badge, Button, Card, EmptyState, Segmented, Skeleton, toast } from '../../../components/ui'
import Builder from './Builder'
import { fromDraft, toDraft, type Draft } from './draft'
import RunPanel from './RunPanel'
import WatchFolders from './WatchFolders'
import {
  cleanAction,
  createAction,
  deleteAction,
  duplicateAction,
  emptyOutput,
  getCatalog,
  getSamples,
  importActions,
  installSample,
  listActions,
  updateAction,
  isInstruction,
  type CatalogEntry,
  type Sample,
  type SavedAction,
} from './api'
import { useT } from '../../../lib/i18n'

type Tab = 'actions' | 'watch'

const blankDraft = (): Draft => ({ name: 'New action', description: '', steps: [], output: emptyOutput() })
const snapshot = (d: Draft) => JSON.stringify(cleanAction(fromDraft(d)))

export default function ActionsPage() {
  const t = useT()
  const [tab, setTab] = useState<Tab>('actions')
  const [actions, setActions] = useState<SavedAction[] | null>(null)
  const [catalog, setCatalog] = useState<CatalogEntry[]>([])
  const [samples, setSamples] = useState<Sample[]>([])
  const [loadError, setLoadError] = useState<string | null>(null)
  const [selected, setSelected] = useState<string | null>(null) // saved id, or null for a new draft
  const [sharedView, setSharedView] = useState<SavedAction | null>(null) // an org-shared action (read-only)
  const [draft, setDraft] = useState<Draft>(blankDraft)
  const [baseline, setBaseline] = useState<string>('')
  const [warnings, setWarnings] = useState<string[]>([])
  const [saving, setSaving] = useState(false)
  const importInput = useRef<HTMLInputElement>(null)
  const accent = categoryAccent('automate')

  const reload = useCallback(async () => {
    try {
      const [a, c, s] = await Promise.all([listActions(), getCatalog(), getSamples()])
      setActions(a)
      setCatalog(c)
      setSamples(s)
      setLoadError(null)
      return a
    } catch (e) {
      setLoadError(e instanceof Error ? e.message : String(e))
      setActions([])
      return []
    }
  }, [])

  useEffect(() => {
    let live = true
    Promise.all([listActions(), getCatalog(), getSamples()])
      .then(([a, c, s]) => {
        if (!live) return
        setActions(a)
        setCatalog(c)
        setSamples(s)
      })
      .catch((e: unknown) => {
        if (!live) return
        setLoadError(e instanceof Error ? e.message : String(e))
        setActions([])
      })
    return () => {
      live = false
    }
  }, [])

  const catalogMap = useMemo(() => new Map(catalog.map((c) => [c.endpoint, c])), [catalog])
  const mine = useMemo(() => (actions ?? []).filter((a) => !a.read_only), [actions])
  const shared = useMemo(() => (actions ?? []).filter((a) => a.read_only), [actions])
  const sharedByOrg = useMemo(() => {
    const out = new Map<string, SavedAction[]>()
    for (const a of shared) {
      const key = a.shared?.org_name || 'Organization'
      out.set(key, [...(out.get(key) ?? []), a])
    }
    return [...out.entries()].sort(([x], [y]) => x.localeCompare(y))
  }, [shared])
  const dirty = snapshot(draft) !== baseline

  const confirmDiscard = () => !dirty || window.confirm(t('actions.actionsPage.discardUnsavedChangesToThis'))

  const open = (a: SavedAction) => {
    if (!confirmDiscard()) return
    if (a.read_only) {
      setSharedView(a)
      return
    }
    setSharedView(null)
    const d = toDraft(a)
    setSelected(a.id)
    setDraft(d)
    setBaseline(snapshot(d))
    setWarnings(a.warnings ?? [])
  }

  const startNew = () => {
    if (!confirmDiscard()) return
    setSharedView(null)
    setSelected(null)
    setDraft(blankDraft())
    setBaseline('')
    setWarnings([])
  }

  const guard = (e: unknown, title: string) => {
    if (!handleGatingError(e)) toast.error(title, e instanceof Error ? e.message : String(e))
  }

  const save = async () => {
    setSaving(true)
    try {
      const body = cleanAction(fromDraft(draft))
      const saved = selected ? await updateAction(selected, body) : await createAction(body)
      const list = await reload()
      const fresh = list.find((a) => a.id === saved.id) ?? saved
      const d = toDraft(fresh)
      setSelected(saved.id)
      setDraft(d)
      setBaseline(snapshot(d))
      setWarnings(saved.warnings ?? [])
      toast.success(t('actions.actionsPage.actionSaved'), saved.name)
    } catch (e) {
      guard(e, 'Could not save the action')
    } finally {
      setSaving(false)
    }
  }

  const onInstall = async (s: Sample) => {
    try {
      const a = await installSample(s.id)
      await reload()
      setSelected(a.id)
      const d = toDraft(a)
      setDraft(d)
      setBaseline(snapshot(d))
      setWarnings(a.warnings ?? [])
      toast.success(t('actions.actionsPage.sampleAddedToYourActions'), a.name)
    } catch (e) {
      guard(e, 'Could not install the sample')
    }
  }

  const onDelete = async (a: SavedAction) => {
    if (!window.confirm(t('actions.actionsPage.deleteName', { name: a.name }))) return
    try {
      await deleteAction(a.id)
      if (selected === a.id) {
        setSelected(null)
        setDraft(blankDraft())
        setBaseline('')
      }
      await reload()
    } catch (e) {
      guard(e, 'Could not delete the action')
    }
  }

  const onDuplicate = async (a: SavedAction) => {
    try {
      const copy = await duplicateAction(a.id)
      const list = await reload()
      if (a.read_only) {
        // "Duplicate to mine": open the editable copy
        const fresh = list.find((x) => x.id === copy.id) ?? copy
        setSharedView(null)
        const d = toDraft(fresh)
        setSelected(fresh.id)
        setDraft(d)
        setBaseline(snapshot(d))
        setWarnings(fresh.warnings ?? [])
        toast.success(t('actions.actionsPage.copiedToYourActions'), copy.name)
      } else toast.success(t('actions.actionsPage.actionDuplicated'), copy.name)
    } catch (e) {
      guard(e, 'Could not duplicate the action')
    }
  }

  const onImport = async (file: File) => {
    try {
      const [up] = await uploadFiles([file])
      const r = await importActions(up.file_id)
      await reload()
      toast.success(t('actions.actionsPage.importedCountActionValue', { count: r.count, value: r.count === 1 ? '' : 's' }))
      if (r.imported[0]) open(r.imported[0])
    } catch (e) {
      guard(e, 'Import failed')
    }
  }

  const onExport = async (a: SavedAction) => {
    try {
      const res = await apiFetch(`/api/actions/${a.id}/export`)
      if (!res.ok) throw apiErrorFrom(res.status, await res.json().catch(() => null), 'Export failed')
      const name = /filename="([^"]+)"/.exec(res.headers.get('content-disposition') ?? '')?.[1] ?? 'action.folio-action.json'
      const url = URL.createObjectURL(await res.blob())
      const link = document.createElement('a')
      link.href = url
      link.download = name
      link.click()
      window.setTimeout(() => URL.revokeObjectURL(url), 1000)
    } catch (e) {
      guard(e, 'Export failed')
    }
  }

  return (
    <div className="mx-auto max-w-6xl px-4 py-8 sm:py-10" style={accent.style}>
      <header className="mb-6 flex flex-wrap items-center gap-4">
        <span className={clsx('grid size-12 place-items-center rounded-2xl', accent.tile)}>
          <Workflow size={24} aria-hidden="true" />
        </span>
        <div className="min-w-0 flex-1">
          <h1 className="text-title text-2xl">{t('actions.actionsPage.actionWizard')}</h1>
          <p className="text-sm text-muted">{t('actions.actionsPage.chainToolsIntoReusableActions')}</p>
        </div>
        <Segmented<Tab>
          value={tab}
          onChange={setTab}
          aria-label={t('common.section')}
          options={[
            { value: 'actions', label: t('common.actions'), icon: <Workflow size={14} /> },
            { value: 'watch', label: t('actions.actionsPage.watchedFolders'), icon: <FolderSync size={14} /> },
          ]}
        />
      </header>

      {loadError && <p className="mb-4 rounded-xl bg-red-50 p-3 text-sm text-red-700 ring-1 ring-inset ring-red-200 dark:bg-red-500/10 dark:text-red-300 dark:ring-red-500/30">{loadError}</p>}

      {tab === 'watch' ? (
        <Card>
          <WatchFolders actions={mine} samples={samples} />
        </Card>
      ) : (
        <div className="grid gap-6 lg:grid-cols-[18rem_1fr]">
          <aside className="space-y-5">
            <div className="flex gap-2">
              <Button size="sm" leftIcon={<Plus />} onClick={startNew} block>
                {t('actions.actionsPage.newAction')}
              </Button>
              <Button size="sm" variant="secondary" leftIcon={<Upload />} onClick={() => importInput.current?.click()} title={t('actions.actionsPage.importAJsonActionFile')}>
                {t('common.import')}
              </Button>
              <input
                ref={importInput}
                type="file"
                accept=".json,application/json"
                className="sr-only"
                aria-label={t('actions.actionsPage.importActionFile')}
                onChange={(e) => {
                  const f = e.target.files?.[0]
                  e.target.value = ''
                  if (f) void onImport(f)
                }}
              />
            </div>

            <section>
              <h2 className="text-eyebrow mb-2 text-muted">{t('actions.actionsPage.myActions')}</h2>
              {actions === null ? (
                <div className="space-y-2">
                  <Skeleton className="h-14 rounded-xl" />
                  <Skeleton className="h-14 rounded-xl" />
                </div>
              ) : mine.length === 0 ? (
                <p className="text-sm text-muted">{t('actions.actionsPage.noSavedActionsYetBuild')}</p>
              ) : (
                <ul className="space-y-1.5">
                  {mine.map((a) => (
                    <li key={a.id}>
                      <div className={clsx('group rounded-xl border p-2.5 transition-colors', selected === a.id ? 'border-[var(--accent)] bg-[color-mix(in_oklab,var(--accent)_7%,var(--color-surface))]' : 'border-border bg-surface hover:bg-surface-2')}>
                        <button type="button" className="block w-full text-left" onClick={() => open(a)}>
                          <span className="block truncate text-sm font-medium">{a.name}</span>
                          <span className="block text-xs text-muted">
                            {t('actions.actionsPage.lengthStepValue', { length: a.steps.length, value: a.steps.length === 1 ? '' : 's' })}
                            {a.output.zip ? t('actions.actionsPage.zip') : ''}
                          </span>
                        </button>
                        <div className="mt-1.5 flex gap-1">
                          <button type="button" className="inline-flex h-7 items-center gap-1 rounded-md px-2 text-xs text-muted hover:bg-surface-2 hover:text-fg" title={t('actions.actionsPage.exportAsJson')} onClick={() => void onExport(a)}>
                            <Download size={13} aria-hidden="true" /> {t('common.export')}
                          </button>
                          <button type="button" className="inline-flex h-7 items-center gap-1 rounded-md px-2 text-xs text-muted hover:bg-surface-2 hover:text-fg" onClick={() => void onDuplicate(a)}>
                            <Copy size={13} aria-hidden="true" /> {t('common.duplicate')}
                          </button>
                          <button type="button" className="ml-auto inline-flex h-7 items-center rounded-md px-2 text-xs text-red-600 hover:bg-red-50 dark:text-red-400 dark:hover:bg-red-500/10" onClick={() => void onDelete(a)}>
                            {t('common.delete')}
                          </button>
                        </div>
                      </div>
                    </li>
                  ))}
                </ul>
              )}
            </section>

            {sharedByOrg.length > 0 && (
              <section aria-labelledby="org-actions">
                <h2 id="org-actions" className="text-eyebrow mb-2 flex items-center gap-1.5 text-muted">
                  <Building size={13} aria-hidden="true" /> {t('common.organization')}
                </h2>
                <div className="space-y-3">
                  {sharedByOrg.map(([org, list]) => (
                    <div key={org}>
                      {sharedByOrg.length > 1 && <p className="mb-1 px-1 text-xs font-medium text-muted">{org}</p>}
                      <ul className="space-y-1.5">
                        {list.map((a) => (
                          <li key={a.id}>
                            <div className={clsx('rounded-xl border p-2.5 transition-colors', sharedView?.id === a.id ? 'border-[var(--accent)] bg-[color-mix(in_oklab,var(--accent)_7%,var(--color-surface))]' : 'border-border bg-surface hover:bg-surface-2')}>
                              <button type="button" className="block w-full text-left" onClick={() => open(a)}>
                                <span className="block truncate text-sm font-medium">{a.name}</span>
                                <span className="block text-xs text-muted">
                                  {t('actions.actionsPage.lengthStepValueSharedBy', { length: a.steps.length, value: a.steps.length === 1 ? '' : 's' })} {a.shared?.org_name ?? t('actions.actionsPage.yourOrganization')}
                                </span>
                              </button>
                              <div className="mt-1.5 flex gap-1">
                                <button type="button" className="inline-flex h-7 items-center gap-1 rounded-md px-2 text-xs text-muted hover:bg-surface-2 hover:text-fg" onClick={() => void onDuplicate(a)}>
                                  <Copy size={13} aria-hidden="true" /> {t('common.duplicateToMine')}
                                </button>
                                <button type="button" className="inline-flex h-7 items-center gap-1 rounded-md px-2 text-xs text-muted hover:bg-surface-2 hover:text-fg" title={t('actions.actionsPage.exportAsJson')} onClick={() => void onExport(a)}>
                                  <Download size={13} aria-hidden="true" /> {t('common.export')}
                                </button>
                              </div>
                            </div>
                          </li>
                        ))}
                      </ul>
                    </div>
                  ))}
                </div>
              </section>
            )}

            <section>
              <h2 className="text-eyebrow mb-2 text-muted">{t('actions.actionsPage.samples')}</h2>
              <ul className="space-y-1.5">
                {samples.map((s) => (
                  <li key={s.id} className="rounded-xl border border-border bg-surface p-2.5">
                    <div className="flex items-start gap-2">
                      <Package size={15} className="mt-0.5 shrink-0 text-muted" aria-hidden="true" />
                      <div className="min-w-0 flex-1">
                        <span className="block text-sm font-medium">{s.name}</span>
                        <span className="block text-xs text-muted">{s.description}</span>
                        {!s.available && (
                          <Badge tone="warning" className="mt-1">
                            {t('actions.actionsPage.someStepsUnavailableHere')}
                          </Badge>
                        )}
                      </div>
                    </div>
                    <Button size="xs" variant="secondary" className="mt-2" onClick={() => void onInstall(s)}>
                      {t('actions.actionsPage.addToMyActions')}
                    </Button>
                  </li>
                ))}
              </ul>
            </section>
          </aside>

          {sharedView ? (
            <div className="min-w-0 space-y-6">
              <Card>
                <SharedActionView action={sharedView} catalog={catalogMap} onDuplicate={() => void onDuplicate(sharedView)} />
              </Card>
              <Card>
                <h2 className="mb-3 text-base font-semibold">{t('common.run')}</h2>
                <RunPanel action={sharedView} savedId={sharedView.id} catalog={catalogMap} />
              </Card>
            </div>
          ) : (
          <div className="min-w-0 space-y-6">
            <Card>
              {catalog.length === 0 && !loadError ? (
                <div className="space-y-3">
                  <Skeleton className="h-10 rounded-lg" />
                  <Skeleton className="h-24 rounded-xl" />
                </div>
              ) : (
                <Builder key={selected ?? 'new'} draft={draft} onChange={setDraft} catalog={catalogMap} onSave={() => void save()} saving={saving} dirty={dirty} isNew={!selected} warnings={warnings} />
              )}
            </Card>
            <Card>
              <h2 className="mb-3 text-base font-semibold">{t('common.run')}</h2>
              {draft.steps.length === 0 ? (
                <EmptyState compact icon={<Workflow />} title={t('actions.actionsPage.addStepsToRunThis')} description={t('actions.actionsPage.pickToolsAboveThenDrop')} />
              ) : (
                <RunPanel action={cleanAction(fromDraft(draft))} savedId={selected && !dirty ? selected : null} catalog={catalogMap} />
              )}
            </Card>
          </div>
          )}
        </div>
      )}
    </div>
  )
}

/** Read-only view of an action shared by your organization. */
function SharedActionView({ action, catalog, onDuplicate }: { action: SavedAction; catalog: Map<string, CatalogEntry>; onDuplicate: () => void }) {
  const t = useT()
  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-start gap-3">
        <div className="min-w-0 flex-1">
          <h2 className="text-lg font-semibold">{action.name}</h2>
          {action.description && <p className="text-sm text-muted">{action.description}</p>}
          <p className="mt-1 flex items-center gap-1.5 text-xs text-muted">
            <Building size={13} aria-hidden="true" /> {t('actions.actionsPage.sharedBy')} {action.shared?.org_name ?? t('actions.actionsPage.yourOrganization')} {t('actions.actionsPage.readOnly')}
          </p>
        </div>
        <Button leftIcon={<Copy />} onClick={onDuplicate}>
          {t('common.duplicateToMine')}
        </Button>
      </div>
      <ol className="space-y-2">
        {action.steps.map((s, i) => {
          const instruction = isInstruction(s)
          const entry = instruction ? undefined : catalog.get(s.endpoint)
          return (
            <li key={i} className={clsx('flex items-start gap-3 rounded-xl border p-3', s.enabled ? 'border-border' : 'border-dashed border-border opacity-70')}>
              <span className="grid size-7 shrink-0 place-items-center rounded-full bg-surface-2 text-xs font-semibold tabular">{instruction ? <MessageSquareText size={14} aria-label={t('common.instruction')} /> : i + 1}</span>
              <div className="min-w-0 flex-1">
                <span className="block text-sm font-medium">{s.label || (instruction ? t('common.instruction') : entry?.label || s.endpoint)}</span>
                <span className="block text-xs text-muted">{instruction ? s.message : `${s.endpoint} · ${s.input_mode === 'all' ? t('actions.actionsPage.allFilesAtOnce') : t('actions.actionsPage.eachFile')}`}</span>
              </div>
              {s.prompt_user && <Badge tone="info">{t('actions.actionsPage.asks')}</Badge>}
              {instruction && <Badge tone="warning">{t('actions.actionsPage.pauses')}</Badge>}
              {!instruction && !entry && <Badge tone="warning">{t('actions.actionsPage.unavailable')}</Badge>}
            </li>
          )
        })}
      </ol>
    </div>
  )
}
