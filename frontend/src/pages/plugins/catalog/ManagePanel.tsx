import { useCallback, useEffect, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { Eraser, ExternalLink, RefreshCw, Settings2, Trash2, Upload } from 'lucide-react'
import clsx from 'clsx'
import { formatBytes, uploadFiles, type ToolResult } from '../../../lib/api'
import UploadDropzone from '../../../components/UploadDropzone'
import { Badge, Button, Card, CardHeader, Dialog, EmptyState, ProgressBar, Skeleton, toast } from '../../../components/ui'
import { OptionsEditor } from './CreateIndexDialog'
import {
  addFiles,
  deleteIndex,
  errorMessage,
  getIndex,
  openDocument,
  purgeIndex,
  rebuildIndex,
  removeDocs,
  SCOPES,
  updateFiles,
  updateIndex,
  type CatalogIndex,
  type IndexOptions,
  type IndexStats,
} from './catalogApi'
import { useT } from '../../../lib/i18n'

const PDF_ACCEPT = { 'application/pdf': ['.pdf'] }

const fmtDate = (iso: string | null) => {
  if (!iso) return '-'
  const d = new Date(iso)
  return Number.isNaN(d.getTime()) ? iso.slice(0, 10) : d.toLocaleDateString(undefined, { year: 'numeric', month: 'short', day: 'numeric' })
}

interface Progress {
  label: string
  frac: number | null
}

export function ManagePanel({ index, onChanged, onDeleted }: { index: CatalogIndex; onChanged: (ix: CatalogIndex) => void; onDeleted: (id: string) => void }) {
  const t = useT()
  const navigate = useNavigate()
  const [stats, setStats] = useState<IndexStats | null>(null)
  const [selected, setSelected] = useState<Set<string>>(new Set())
  const [progress, setProgress] = useState<Progress | null>(null)
  const [password, setPassword] = useState('')
  const [report, setReport] = useState<string[]>([])
  const [settingsOpen, setSettingsOpen] = useState(false)
  const [confirmDelete, setConfirmDelete] = useState(false)
  const [name, setName] = useState(index.name)
  const [description, setDescription] = useState(index.description)
  const [options, setOptions] = useState<IndexOptions>(index.options)
  const [saving, setSaving] = useState(false)

  const reload = useCallback(
    () =>
      getIndex(index.id).then(
        (s) => {
          setStats(s)
          onChanged(s.index)
          setSelected((cur) => new Set([...cur].filter((id) => s.documents.some((d) => d.doc_id === id && d.status !== 'removed'))))
        },
        (e: unknown) => {
          toast.error(t('catalog.managePanel.couldNotLoadTheIndex'), errorMessage(e))
        },
      ),
    [index.id, onChanged, t],
  )

  useEffect(() => {
    void reload()
  }, [reload])

  const busy = progress !== null

  const summarise = (res: ToolResult, verb: string) => {
    const d = res.data as Record<string, unknown>
    const count = (k: string) => (Array.isArray(d[k]) ? (d[k] as unknown[]).length : typeof d[k] === 'number' ? (d[k] as number) : 0)
    const parts = [`${count(verb)} ${verb}`]
    for (const k of ['updated', 'unchanged', 'skipped', 'failed', 'purged']) if (k !== verb && count(k)) parts.push(`${count(k)} ${k}`)
    toast.success(t('catalog.managePanel.indexUpdated'), parts.join(', '))
    setReport(res.warnings)
  }

  const runJob = async (label: string, job: (onProgress: (f: number, m: string) => void) => Promise<ToolResult>, verb: string) => {
    setProgress({ label, frac: null })
    setReport([])
    try {
      const res = await job((f, m) => setProgress({ label: m || label, frac: f }))
      summarise(res, verb)
    } catch (e) {
      toast.error(t('catalog.managePanel.labelFailed', { label }), errorMessage(e))
    } finally {
      setProgress(null)
      void reload()
    }
  }

  const uploadThen = async (files: File[], kind: 'add' | 'update') => {
    if (!files.length) return
    setProgress({ label: t('common.uploading2'), frac: 0 })
    let ids: string[]
    try {
      ids = (await uploadFiles(files, (f) => setProgress({ label: t('common.uploading2'), frac: f }))).map((f) => f.file_id)
    } catch (e) {
      setProgress(null)
      toast.error(t('common.uploadFailed'), errorMessage(e))
      return
    }
    if (kind === 'add') await runJob(t('catalog.managePanel.indexing'), (p) => addFiles(index.id, ids, password, p), 'added')
    else await runJob(t('catalog.managePanel.updating'), (p) => updateFiles(index.id, ids, password, p), 'updated')
  }

  const removeSelected = async () => {
    try {
      const res = await removeDocs(index.id, [...selected])
      onChanged(res.index)
      toast.success(t('catalog.managePanel.removedValueRemoved', { removed: res.removed, value: res.removed === 1 ? 'document' : 'documents' }), t('catalog.managePanel.theyNoLongerAppearIn'))
      setSelected(new Set())
    } catch (e) {
      toast.error(t('catalog.managePanel.couldNotRemoveDocuments'), errorMessage(e))
    }
    void reload()
  }

  const purge = async () => {
    setProgress({ label: t('catalog.managePanel.purging'), frac: null })
    try {
      const res = await purgeIndex(index.id)
      onChanged(res.index)
      toast.success(t('catalog.managePanel.indexPurged'), t('catalog.managePanel.purgedRemovedValueDroppedDatabase', { purged: res.purged, value: res.purged === 1 ? 'document' : 'documents', bytes: formatBytes(res.database_bytes_before), bytes2: formatBytes(res.database_bytes_after) }))
    } catch (e) {
      toast.error(t('catalog.managePanel.purgeFailed'), errorMessage(e))
    } finally {
      setProgress(null)
      void reload()
    }
  }

  const saveSettings = async () => {
    setSaving(true)
    try {
      const res = await updateIndex(index.id, { name: name.trim(), description: description.trim(), options })
      onChanged(res.index)
      setSettingsOpen(false)
      if (res.warnings.length) toast.info(t('common.settingsSaved'), res.warnings.join(' '))
      else toast.success(t('common.settingsSaved'))
    } catch (e) {
      toast.error(t('catalog.managePanel.couldNotSaveSettings'), errorMessage(e))
    } finally {
      setSaving(false)
    }
  }

  const doDelete = async () => {
    try {
      await deleteIndex(index.id)
      toast.success(t('catalog.managePanel.indexDeleted'))
      setConfirmDelete(false)
      onDeleted(index.id)
    } catch (e) {
      toast.error(t('catalog.managePanel.couldNotDeleteTheIndex'), errorMessage(e))
    }
  }

  const open = async (docId: string) => {
    try {
      const res = await openDocument(docId, 1)
      navigate(`/view/${res.file.file_id}?page=1`)
    } catch (e) {
      toast.error(t('catalog.managePanel.couldNotOpenTheDocument'), errorMessage(e))
    }
  }

  const docs = stats?.documents ?? []
  const active = docs.filter((d) => d.status !== 'removed')
  const allSelected = active.length > 0 && active.every((d) => selected.has(d.doc_id))

  return (
    <div className="space-y-4">
      <Card padding="md">
        <CardHeader
          title={index.name}
          description={index.description || t('catalog.managePanel.dropPdfsHereToMake')}
          action={
            <div className="flex flex-wrap gap-2">
              <Button
                size="sm"
                variant="secondary"
                leftIcon={<Settings2 />}
                onClick={() => {
                  setName(index.name)
                  setDescription(index.description)
                  setOptions(index.options)
                  setSettingsOpen(true)
                }}
              >
                {t('common.settings')}
              </Button>
              <Button size="sm" variant="ghost" leftIcon={<Trash2 />} onClick={() => setConfirmDelete(true)} aria-label={t('catalog.managePanel.deleteIndex')}>
                {t('common.delete')}
              </Button>
            </div>
          }
        />
        <dl className="mb-4 grid grid-cols-2 gap-3 text-sm sm:grid-cols-4">
          {[
            ['Documents', index.doc_count],
            ['Pages', index.page_count],
            ['Stored', formatBytes(index.size_bytes)],
            ['Index file', stats ? formatBytes(stats.database_bytes) : '-'],
          ].map(([k, v]) => (
            <div key={k} className="rounded-xl bg-surface-2/60 px-3 py-2 ring-1 ring-inset ring-border">
              <dt className="text-xs text-muted">{k}</dt>
              <dd className="font-semibold tabular">{v}</dd>
            </div>
          ))}
        </dl>
        {stats && (
          <div className="mb-4 flex flex-wrap gap-1.5">
            {SCOPES.map((s) => (
              <Badge key={s.value}>
                {s.label}: <span className="tabular">{stats.segments[s.value] ?? 0}</span>
              </Badge>
            ))}
            {index.built && <Badge tone="info">{t('catalog.managePanel.lastBuiltDate', { date: fmtDate(index.built) })}</Badge>}
          </div>
        )}
        {index.needs_rebuild && (
          <p className="mb-4 rounded-lg bg-amber-50 px-3 py-2 text-xs text-amber-800 ring-1 ring-inset ring-amber-200 dark:bg-amber-500/10 dark:text-amber-300 dark:ring-amber-500/30">
            {t('catalog.managePanel.theIndexingOptionsChangedSince')}
          </p>
        )}

        <div className="grid gap-3 md:grid-cols-[minmax(0,2fr)_minmax(0,1fr)]">
          <UploadDropzone
            size="sm"
            accept={PDF_ACCEPT}
            disabled={busy}
            onFiles={(f) => void uploadThen(f, 'add')}
            title={t('catalog.managePanel.addPdfsToThisIndex')}
            hint={t('catalog.managePanel.dropFilesOrClickTo')}
            label={t('catalog.managePanel.addPdfsToTheIndex')}
          />
          <UploadDropzone
            size="sm"
            accept={PDF_ACCEPT}
            disabled={busy}
            onFiles={(f) => void uploadThen(f, 'update')}
            title={t('catalog.managePanel.updateChangedFiles')}
            hint={t('catalog.managePanel.matchedByFileNameUnchanged')}
            label={t('catalog.managePanel.updateChangedPdfs')}
          />
        </div>
        <div className="mt-3 flex flex-wrap items-end gap-3">
          <label className="min-w-48 flex-1 text-sm">
            <span className="mb-1 block text-xs font-medium text-muted">{t('catalog.managePanel.passwordForProtectedPdfsOptional')}</span>
            <input type="password" className="field" value={password} autoComplete="off" onChange={(e) => setPassword(e.target.value)} />
          </label>
          <Button
            variant="secondary"
            leftIcon={<RefreshCw />}
            disabled={busy || index.doc_count + index.deleted_count === 0}
            onClick={() => void runJob(t('catalog.managePanel.rebuilding'), (p) => rebuildIndex(index.id, password, p), 'rebuilt')}
          >
            {t('catalog.managePanel.rebuild')}
          </Button>
          <Button variant="secondary" leftIcon={<Eraser />} disabled={busy || index.deleted_count === 0} onClick={() => void purge()}>
            {t('catalog.managePanel.purgeValue', { value: index.deleted_count ? ` (${index.deleted_count})` : '' })}
          </Button>
        </div>
        {progress && (
          <div className="mt-4">
            <p className="mb-1.5 truncate text-xs text-muted">{progress.label}</p>
            <ProgressBar value={progress.frac} showValue={progress.frac !== null} />
          </div>
        )}
        {report.length > 0 && (
          <ul className="mt-4 space-y-1 rounded-lg bg-amber-50 px-3 py-2 text-xs text-amber-800 ring-1 ring-inset ring-amber-200 dark:bg-amber-500/10 dark:text-amber-300 dark:ring-amber-500/30">
            {report.map((w) => (
              <li key={w}>{w}</li>
            ))}
          </ul>
        )}
      </Card>

      <Card padding="none" className="overflow-hidden">
        <div className="flex flex-wrap items-center justify-between gap-2 border-b border-border px-4 py-3">
          <h3 className="text-sm font-semibold">{t('common.documents')}</h3>
          <Button size="xs" variant="secondary" leftIcon={<Trash2 />} disabled={selected.size === 0 || busy} onClick={() => void removeSelected()}>
            {t('catalog.managePanel.removeSelectedValue', { value: selected.size ? ` (${selected.size})` : '' })}
          </Button>
        </div>
        {stats === null ? (
          <div className="space-y-2 p-4">
            <Skeleton className="h-8" />
            <Skeleton className="h-8" />
          </div>
        ) : docs.length === 0 ? (
          <EmptyState compact icon={<Upload />} title={t('catalog.managePanel.noDocumentsYet')} description={t('catalog.managePanel.addPdfsWithTheDrop')} />
        ) : (
          <div className="overflow-x-auto">
            <table className="w-full text-left text-sm">
              <thead className="bg-surface-2/60 text-xs text-muted">
                <tr>
                  <th className="w-10 px-4 py-2">
                    <input
                      type="checkbox"
                      className="size-4 accent-brand-600"
                      aria-label={t('catalog.managePanel.selectAllDocuments')}
                      checked={allSelected}
                      onChange={() => setSelected(allSelected ? new Set() : new Set(active.map((d) => d.doc_id)))}
                    />
                  </th>
                  <th className="px-2 py-2 font-medium">{t('common.name')}</th>
                  <th className="px-2 py-2 font-medium">{t('common.pages')}</th>
                  <th className="hidden px-2 py-2 font-medium sm:table-cell">{t('common.size')}</th>
                  <th className="hidden px-2 py-2 font-medium md:table-cell">{t('common.modified')}</th>
                  <th className="px-2 py-2 font-medium">{t('common.status')}</th>
                  <th className="w-10 px-2 py-2">
                    <span className="sr-only">{t('common.open')}</span>
                  </th>
                </tr>
              </thead>
              <tbody className="divide-y divide-border">
                {docs.map((d) => {
                  const removed = d.status === 'removed'
                  return (
                    <tr key={d.doc_id} className={clsx(removed && 'text-muted')}>
                      <td className="px-4 py-2">
                        <input
                          type="checkbox"
                          className="size-4 accent-brand-600"
                          disabled={removed}
                          aria-label={t('catalog.managePanel.selectName', { name: d.name })}
                          checked={selected.has(d.doc_id)}
                          onChange={() =>
                            setSelected((cur) => {
                              const next = new Set(cur)
                              if (next.has(d.doc_id)) next.delete(d.doc_id)
                              else next.add(d.doc_id)
                              return next
                            })
                          }
                        />
                      </td>
                      <td className="max-w-72 px-2 py-2">
                        <div className={clsx('truncate font-medium', removed && 'line-through')}>{d.name}</div>
                        {(d.title || d.author) && <div className="truncate text-xs text-muted">{[d.title, d.author].filter(Boolean).join(' - ')}</div>}
                      </td>
                      <td className="px-2 py-2 tabular">{d.pages}</td>
                      <td className="hidden px-2 py-2 tabular sm:table-cell">{formatBytes(d.size)}</td>
                      <td className="hidden px-2 py-2 md:table-cell">{fmtDate(d.modified || d.created)}</td>
                      <td className="px-2 py-2">
                        {removed ? (
                          <Badge tone="warning">{t('catalog.managePanel.removed')}</Badge>
                        ) : d.status === 'ok' ? (
                          d.text_pages === 0 ? (
                            <Badge tone="warning" title={t('catalog.managePanel.noPageHasAText')}>
                              {t('catalog.managePanel.noText')}
                            </Badge>
                          ) : (
                            <Badge tone="success">{t('catalog.managePanel.indexed')}</Badge>
                          )
                        ) : (
                          <Badge tone="danger" title={d.note}>
                            {d.status === 'needs_password' ? t('catalog.managePanel.needsPassword') : t('catalog.managePanel.error')}
                          </Badge>
                        )}
                        {d.encrypted && !removed && (
                          <Badge className="ml-1" tone="neutral">
                            {t('catalog.managePanel.protected')}
                          </Badge>
                        )}
                      </td>
                      <td className="px-2 py-2">
                        <button type="button" className="rounded p-1 text-muted hover:bg-surface-2 hover:text-fg" onClick={() => void open(d.doc_id)} aria-label={t('catalog.managePanel.openName', { name: d.name })}>
                          <ExternalLink size={15} />
                        </button>
                      </td>
                    </tr>
                  )
                })}
              </tbody>
            </table>
          </div>
        )}
      </Card>

      <Dialog open={settingsOpen} onClose={() => setSettingsOpen(false)} title={t('catalog.managePanel.indexSettings')} description={t('catalog.managePanel.changingWhatIsIndexedOr')} size="lg">
        <div className="space-y-4">
          <div className="grid gap-4 sm:grid-cols-2">
            <label className="text-sm">
              <span className="mb-1.5 block font-medium">{t('common.name')}</span>
              <input className="field" value={name} maxLength={120} onChange={(e) => setName(e.target.value)} />
            </label>
            <label className="text-sm">
              <span className="mb-1.5 block font-medium">{t('common.description')}</span>
              <input className="field" value={description} maxLength={1000} onChange={(e) => setDescription(e.target.value)} />
            </label>
          </div>
          <OptionsEditor value={options} onChange={setOptions} />
          <div className="flex justify-end gap-2 pt-2">
            <Button variant="ghost" onClick={() => setSettingsOpen(false)}>
              {t('common.cancel')}
            </Button>
            <Button loading={saving} disabled={!name.trim()} onClick={() => void saveSettings()}>
              {t('common.save')}
            </Button>
          </div>
        </div>
      </Dialog>

      <Dialog open={confirmDelete} onClose={() => setConfirmDelete(false)} title={t('catalog.managePanel.deleteName', { name: index.name })} description={t('catalog.managePanel.theIndexAndItsStored')} size="sm">
        <div className="flex justify-end gap-2">
          <Button variant="ghost" onClick={() => setConfirmDelete(false)}>
            {t('common.cancel')}
          </Button>
          <Button variant="danger" leftIcon={<Trash2 />} onClick={() => void doDelete()}>
            {t('catalog.managePanel.deleteIndex')}
          </Button>
        </div>
      </Dialog>
    </div>
  )
}
