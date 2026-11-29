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
          toast.error('Could not load the index', errorMessage(e))
        },
      ),
    [index.id, onChanged],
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
    toast.success('Index updated', parts.join(', '))
    setReport(res.warnings)
  }

  const runJob = async (label: string, job: (onProgress: (f: number, m: string) => void) => Promise<ToolResult>, verb: string) => {
    setProgress({ label, frac: null })
    setReport([])
    try {
      const res = await job((f, m) => setProgress({ label: m || label, frac: f }))
      summarise(res, verb)
    } catch (e) {
      toast.error(`${label} failed`, errorMessage(e))
    } finally {
      setProgress(null)
      void reload()
    }
  }

  const uploadThen = async (files: File[], kind: 'add' | 'update') => {
    if (!files.length) return
    setProgress({ label: 'Uploading', frac: 0 })
    let ids: string[]
    try {
      ids = (await uploadFiles(files, (f) => setProgress({ label: 'Uploading', frac: f }))).map((f) => f.file_id)
    } catch (e) {
      setProgress(null)
      toast.error('Upload failed', errorMessage(e))
      return
    }
    if (kind === 'add') await runJob('Indexing', (p) => addFiles(index.id, ids, password, p), 'added')
    else await runJob('Updating', (p) => updateFiles(index.id, ids, password, p), 'updated')
  }

  const removeSelected = async () => {
    try {
      const res = await removeDocs(index.id, [...selected])
      onChanged(res.index)
      toast.success(`${res.removed} ${res.removed === 1 ? 'document' : 'documents'} removed`, 'They no longer appear in results. Purge to reclaim space.')
      setSelected(new Set())
    } catch (e) {
      toast.error('Could not remove documents', errorMessage(e))
    }
    void reload()
  }

  const purge = async () => {
    setProgress({ label: 'Purging', frac: null })
    try {
      const res = await purgeIndex(index.id)
      onChanged(res.index)
      toast.success('Index purged', `${res.purged} removed ${res.purged === 1 ? 'document' : 'documents'} dropped; database ${formatBytes(res.database_bytes_before)} -> ${formatBytes(res.database_bytes_after)}.`)
    } catch (e) {
      toast.error('Purge failed', errorMessage(e))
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
      if (res.warnings.length) toast.info('Settings saved', res.warnings.join(' '))
      else toast.success('Settings saved')
    } catch (e) {
      toast.error('Could not save settings', errorMessage(e))
    } finally {
      setSaving(false)
    }
  }

  const doDelete = async () => {
    try {
      await deleteIndex(index.id)
      toast.success('Index deleted')
      setConfirmDelete(false)
      onDeleted(index.id)
    } catch (e) {
      toast.error('Could not delete the index', errorMessage(e))
    }
  }

  const open = async (docId: string) => {
    try {
      const res = await openDocument(docId, 1)
      navigate(`/view/${res.file.file_id}?page=1`)
    } catch (e) {
      toast.error('Could not open the document', errorMessage(e))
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
          description={index.description || 'Drop PDFs here to make them searchable. Files are copied into the index, so it keeps working after uploads expire.'}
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
                Settings
              </Button>
              <Button size="sm" variant="ghost" leftIcon={<Trash2 />} onClick={() => setConfirmDelete(true)} aria-label="Delete index">
                Delete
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
            {index.built && <Badge tone="info">Last built {fmtDate(index.built)}</Badge>}
          </div>
        )}
        {index.needs_rebuild && (
          <p className="mb-4 rounded-lg bg-amber-50 px-3 py-2 text-xs text-amber-800 ring-1 ring-inset ring-amber-200 dark:bg-amber-500/10 dark:text-amber-300 dark:ring-amber-500/30">
            The indexing options changed since this index was built. Rebuild it to apply them to existing documents.
          </p>
        )}

        <div className="grid gap-3 md:grid-cols-[minmax(0,2fr)_minmax(0,1fr)]">
          <UploadDropzone
            size="sm"
            accept={PDF_ACCEPT}
            disabled={busy}
            onFiles={(f) => void uploadThen(f, 'add')}
            title="Add PDFs to this index"
            hint="Drop files or click to choose. Identical files are skipped."
            label="Add PDFs to the index"
          />
          <UploadDropzone
            size="sm"
            accept={PDF_ACCEPT}
            disabled={busy}
            onFiles={(f) => void uploadThen(f, 'update')}
            title="Update changed files"
            hint="Matched by file name; unchanged files are left alone."
            label="Update changed PDFs"
          />
        </div>
        <div className="mt-3 flex flex-wrap items-end gap-3">
          <label className="min-w-48 flex-1 text-sm">
            <span className="mb-1 block text-xs font-medium text-muted">Password for protected PDFs (optional)</span>
            <input type="password" className="field" value={password} autoComplete="off" onChange={(e) => setPassword(e.target.value)} />
          </label>
          <Button
            variant="secondary"
            leftIcon={<RefreshCw />}
            disabled={busy || index.doc_count + index.deleted_count === 0}
            onClick={() => void runJob('Rebuilding', (p) => rebuildIndex(index.id, password, p), 'rebuilt')}
          >
            Rebuild
          </Button>
          <Button variant="secondary" leftIcon={<Eraser />} disabled={busy || index.deleted_count === 0} onClick={() => void purge()}>
            Purge{index.deleted_count ? ` (${index.deleted_count})` : ''}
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
          <h3 className="text-sm font-semibold">Documents</h3>
          <Button size="xs" variant="secondary" leftIcon={<Trash2 />} disabled={selected.size === 0 || busy} onClick={() => void removeSelected()}>
            Remove selected{selected.size ? ` (${selected.size})` : ''}
          </Button>
        </div>
        {stats === null ? (
          <div className="space-y-2 p-4">
            <Skeleton className="h-8" />
            <Skeleton className="h-8" />
          </div>
        ) : docs.length === 0 ? (
          <EmptyState compact icon={<Upload />} title="No documents yet" description="Add PDFs with the drop zone above." />
        ) : (
          <div className="overflow-x-auto">
            <table className="w-full text-left text-sm">
              <thead className="bg-surface-2/60 text-xs text-muted">
                <tr>
                  <th className="w-10 px-4 py-2">
                    <input
                      type="checkbox"
                      className="size-4 accent-brand-600"
                      aria-label="Select all documents"
                      checked={allSelected}
                      onChange={() => setSelected(allSelected ? new Set() : new Set(active.map((d) => d.doc_id)))}
                    />
                  </th>
                  <th className="px-2 py-2 font-medium">Name</th>
                  <th className="px-2 py-2 font-medium">Pages</th>
                  <th className="hidden px-2 py-2 font-medium sm:table-cell">Size</th>
                  <th className="hidden px-2 py-2 font-medium md:table-cell">Modified</th>
                  <th className="px-2 py-2 font-medium">Status</th>
                  <th className="w-10 px-2 py-2">
                    <span className="sr-only">Open</span>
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
                          aria-label={`Select ${d.name}`}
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
                          <Badge tone="warning">Removed</Badge>
                        ) : d.status === 'ok' ? (
                          d.text_pages === 0 ? (
                            <Badge tone="warning" title="No page has a text layer; run OCR or enable 'OCR pages without text'">
                              No text
                            </Badge>
                          ) : (
                            <Badge tone="success">Indexed</Badge>
                          )
                        ) : (
                          <Badge tone="danger" title={d.note}>
                            {d.status === 'needs_password' ? 'Needs password' : 'Error'}
                          </Badge>
                        )}
                        {d.encrypted && !removed && (
                          <Badge className="ml-1" tone="neutral">
                            Protected
                          </Badge>
                        )}
                      </td>
                      <td className="px-2 py-2">
                        <button type="button" className="rounded p-1 text-muted hover:bg-surface-2 hover:text-fg" onClick={() => void open(d.doc_id)} aria-label={`Open ${d.name}`}>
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

      <Dialog open={settingsOpen} onClose={() => setSettingsOpen(false)} title="Index settings" description="Changing what is indexed or the word matching takes effect after a rebuild." size="lg">
        <div className="space-y-4">
          <div className="grid gap-4 sm:grid-cols-2">
            <label className="text-sm">
              <span className="mb-1.5 block font-medium">Name</span>
              <input className="field" value={name} maxLength={120} onChange={(e) => setName(e.target.value)} />
            </label>
            <label className="text-sm">
              <span className="mb-1.5 block font-medium">Description</span>
              <input className="field" value={description} maxLength={1000} onChange={(e) => setDescription(e.target.value)} />
            </label>
          </div>
          <OptionsEditor value={options} onChange={setOptions} />
          <div className="flex justify-end gap-2 pt-2">
            <Button variant="ghost" onClick={() => setSettingsOpen(false)}>
              Cancel
            </Button>
            <Button loading={saving} disabled={!name.trim()} onClick={() => void saveSettings()}>
              Save
            </Button>
          </div>
        </div>
      </Dialog>

      <Dialog open={confirmDelete} onClose={() => setConfirmDelete(false)} title={`Delete "${index.name}"?`} description="The index and its stored copies of the documents are deleted. Your original files are not affected." size="sm">
        <div className="flex justify-end gap-2">
          <Button variant="ghost" onClick={() => setConfirmDelete(false)}>
            Cancel
          </Button>
          <Button variant="danger" leftIcon={<Trash2 />} onClick={() => void doDelete()}>
            Delete index
          </Button>
        </div>
      </Dialog>
    </div>
  )
}
