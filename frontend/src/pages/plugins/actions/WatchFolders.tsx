/** Watched folders: configured folders, add/edit form, recent events. */
import { useCallback, useEffect, useState } from 'react'
import { FolderInput, Pencil, Plus, RefreshCw, Trash2 } from 'lucide-react'
import { handleGatingError } from '../../../lib/upgrade'
import { Badge, Button, EmptyState, Switch, toast } from '../../../components/ui'
import {
  createWatchFolder,
  deleteWatchFolder,
  getWatchStatus,
  scanNow,
  updateWatchFolder,
  type Sample,
  type SavedAction,
  type WatchFolder,
  type WatchFolderIn,
  type WatchStatus,
} from './api'

interface Props {
  actions: SavedAction[]
  samples: Sample[]
}

const blank = (actionId: string): WatchFolderIn => ({ path: '', action_id: actionId, output_path: '', pattern: '*.pdf', delete_source: false, poll_seconds: 10, enabled: true })

export default function WatchFolders({ actions, samples }: Props) {
  const [status, setStatus] = useState<WatchStatus | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [form, setForm] = useState<WatchFolderIn | null>(null)
  const [editing, setEditing] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)

  const load = useCallback(async () => {
    try {
      setStatus(await getWatchStatus())
      setError(null)
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e))
    }
  }, [])

  useEffect(() => {
    const t = window.setTimeout(() => void load(), 0)
    const i = window.setInterval(() => void load(), 5000)
    return () => {
      window.clearTimeout(t)
      window.clearInterval(i)
    }
  }, [load])

  const actionName = (id: string) => {
    if (id.startsWith('sample:')) return `${samples.find((s) => s.id === id.slice(7))?.name ?? id} (sample)`
    return actions.find((a) => a.id === id)?.name ?? 'Unknown action'
  }

  const save = async () => {
    if (!form) return
    setBusy(true)
    try {
      if (editing) await updateWatchFolder(editing, form)
      else await createWatchFolder(form)
      toast.success(editing ? 'Watched folder updated' : 'Watching folder', form.path)
      setForm(null)
      setEditing(null)
      await load()
    } catch (e) {
      if (!handleGatingError(e)) toast.error('Could not save the watched folder', e instanceof Error ? e.message : String(e))
    } finally {
      setBusy(false)
    }
  }

  const toggle = async (f: WatchFolder, enabled: boolean) => {
    try {
      await updateWatchFolder(f.id, { path: f.path, action_id: f.action_id, output_path: f.output_path, pattern: f.pattern, delete_source: f.delete_source, poll_seconds: f.poll_seconds, enabled })
      await load()
    } catch (e) {
      if (!handleGatingError(e)) toast.error('Could not update the folder', e instanceof Error ? e.message : String(e))
    }
  }

  const remove = async (f: WatchFolder) => {
    if (!window.confirm(`Stop watching ${f.path}?`)) return
    try {
      await deleteWatchFolder(f.id)
      await load()
    } catch (e) {
      if (!handleGatingError(e)) toast.error('Could not remove the folder', e instanceof Error ? e.message : String(e))
    }
  }

  const canConfigure = !!status?.runtime_config
  const defaultAction = actions[0]?.id ?? (samples[0] ? `sample:${samples[0].id}` : '')

  return (
    <div className="space-y-5">
      <div className="flex flex-wrap items-start gap-3">
        <div className="min-w-0 flex-1">
          <h2 className="text-lg font-semibold">Watched folders</h2>
          <p className="text-sm text-muted">New files dropped into a watched folder run through an action automatically; results land in the output folder. Files are picked up once their size has been stable for two polls.</p>
        </div>
        <Button
          variant="secondary"
          size="sm"
          leftIcon={<RefreshCw />}
          onClick={async () => {
            try {
              const r = await scanNow()
              toast.info('Scanned', `${r.scanned} folder${r.scanned === 1 ? '' : 's'}, ${r.events.length} file${r.events.length === 1 ? '' : 's'} processed`)
              await load()
            } catch (e) {
              if (!handleGatingError(e)) toast.error('Scan failed', e instanceof Error ? e.message : String(e))
            }
          }}
        >
          Scan now
        </Button>
        {canConfigure && !form && (
          <Button size="sm" leftIcon={<Plus />} disabled={!defaultAction} onClick={() => (setEditing(null), setForm(blank(defaultAction)))}>
            Add folder
          </Button>
        )}
      </div>

      {error && <p className="text-sm text-red-600 dark:text-red-400">{error}</p>}
      {status?.settings_error && <p className="text-sm text-red-600 dark:text-red-400">{status.settings_error}</p>}
      {status && !status.runtime_config && status.runtime_config_reason && <p className="rounded-xl bg-surface-2 p-3 text-sm text-muted">{status.runtime_config_reason}</p>}
      {status && (
        <div className="flex flex-wrap gap-2 text-xs">
          <Badge tone={status.poller_running ? 'success' : 'warning'} dot>
            {status.poller_running ? 'Watcher running' : 'Watcher stopped'}
          </Badge>
          <Badge>{status.source === 'env' ? 'Configured by FOLIO_WATCH_FOLDERS' : 'Configured here'}</Badge>
          <span className="text-muted">Log: {status.log_path}</span>
        </div>
      )}

      {form && (
        <div className="space-y-4 rounded-2xl border border-border p-4">
          <div className="grid gap-4 sm:grid-cols-2">
            <TextInput id="wf-path" label="Folder to watch" value={form.path} placeholder="C:\Scans\Inbox or /srv/scans/in" onChange={(v) => setForm({ ...form, path: v })} />
            <TextInput id="wf-out" label="Output folder" value={form.output_path} placeholder="C:\Scans\Done" onChange={(v) => setForm({ ...form, output_path: v })} />
            <div>
              <label htmlFor="wf-action" className="mb-1 block text-sm font-medium">
                Action
              </label>
              <select id="wf-action" className="field" value={form.action_id} onChange={(e) => setForm({ ...form, action_id: e.target.value })}>
                {actions.length > 0 && (
                  <optgroup label="My actions">
                    {actions.map((a) => (
                      <option key={a.id} value={a.id}>
                        {a.name}
                      </option>
                    ))}
                  </optgroup>
                )}
                <optgroup label="Samples">
                  {samples.map((s) => (
                    <option key={s.id} value={`sample:${s.id}`}>
                      {s.name}
                    </option>
                  ))}
                </optgroup>
              </select>
            </div>
            <TextInput id="wf-pattern" label="File pattern" value={form.pattern} placeholder="*.pdf" help="Separate several with ;" onChange={(v) => setForm({ ...form, pattern: v })} />
            <div>
              <label htmlFor="wf-poll" className="mb-1 block text-sm font-medium">
                Check every (seconds)
              </label>
              <input id="wf-poll" type="number" min={2} max={86400} className="field tabular" value={form.poll_seconds} onChange={(e) => setForm({ ...form, poll_seconds: Math.max(2, e.target.valueAsNumber || 10) })} />
            </div>
          </div>
          <div className="grid gap-3 sm:grid-cols-2">
            <Switch size="sm" checked={form.delete_source} onChange={(c) => setForm({ ...form, delete_source: c })} label="Delete the source file after a successful run" />
            <Switch size="sm" checked={form.enabled} onChange={(c) => setForm({ ...form, enabled: c })} label="Enabled" />
          </div>
          <div className="flex gap-2">
            <Button onClick={() => void save()} loading={busy} disabled={!form.path.trim() || !form.output_path.trim() || !form.action_id}>
              {editing ? 'Save folder' : 'Start watching'}
            </Button>
            <Button variant="ghost" onClick={() => (setForm(null), setEditing(null))}>
              Cancel
            </Button>
          </div>
        </div>
      )}

      {status && status.folders.length === 0 && !form && (
        <EmptyState compact icon={<FolderInput />} title="No watched folders" description={canConfigure ? 'Add a folder to process files as soon as they appear.' : 'None are configured on this server.'} />
      )}

      {status && status.folders.length > 0 && (
        <div className="overflow-x-auto rounded-xl border border-border">
          <table className="w-full text-left text-sm">
            <thead className="bg-surface-2/60 text-xs text-muted">
              <tr>
                <th className="px-3 py-2 font-medium">Folder</th>
                <th className="px-3 py-2 font-medium">Action</th>
                <th className="px-3 py-2 font-medium">Output</th>
                <th className="px-3 py-2 font-medium">Status</th>
                <th className="px-3 py-2 font-medium">
                  <span className="sr-only">Actions</span>
                </th>
              </tr>
            </thead>
            <tbody className="divide-y divide-border">
              {status.folders.map((f) => (
                <tr key={f.id}>
                  <td className="px-3 py-2">
                    <span className="block font-medium break-all">{f.path}</span>
                    <span className="text-xs text-muted">
                      {f.pattern} · every {f.poll_seconds}s{f.delete_source ? ' · deletes sources' : ''}
                    </span>
                  </td>
                  <td className="px-3 py-2">{actionName(f.action_id)}</td>
                  <td className="px-3 py-2 break-all text-muted">{f.output_path}</td>
                  <td className="px-3 py-2">
                    {f.error ? <Badge tone="danger">{f.error}</Badge> : f.enabled ? <Badge tone="success">Watching</Badge> : <Badge>Paused</Badge>}
                    <span className="mt-0.5 block text-xs text-muted">
                      {f.processed ?? 0} done{f.pending ? ` · ${f.pending} waiting` : ''}
                    </span>
                  </td>
                  <td className="px-3 py-2">
                    {f.origin === 'db' && canConfigure && (
                      <div className="flex items-center justify-end gap-1">
                        <Switch size="sm" checked={f.enabled} onChange={(c) => void toggle(f, c)} />
                        <Button variant="ghost" size="xs" aria-label="Edit" onClick={() => (setEditing(f.id), setForm({ path: f.path, action_id: f.action_id, output_path: f.output_path, pattern: f.pattern, delete_source: f.delete_source, poll_seconds: f.poll_seconds, enabled: f.enabled }))}>
                          <Pencil />
                        </Button>
                        <Button variant="ghost" size="xs" aria-label="Remove" onClick={() => void remove(f)}>
                          <Trash2 />
                        </Button>
                      </div>
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}

      {status && status.events.length > 0 && (
        <div>
          <h3 className="mb-2 text-sm font-semibold">Recent activity</h3>
          <ul className="divide-y divide-border rounded-xl border border-border text-sm">
            {status.events.slice(0, 30).map((ev, i) => (
              <li key={`${ev.time}-${ev.file}-${i}`} className="flex flex-wrap items-center gap-2 px-3 py-2">
                <Badge tone={ev.status === 'pass' ? 'success' : ev.status === 'fail' ? 'danger' : 'warning'}>{ev.status}</Badge>
                <span className="font-medium">{ev.file ?? ev.folder}</span>
                {ev.outputs && ev.outputs.length > 0 && <span className="text-xs text-muted">→ {ev.outputs.join(', ')}</span>}
                <span className="ml-auto text-xs text-muted tabular">{new Date(ev.time).toLocaleString()}</span>
                {ev.error && <span className="w-full text-xs text-red-600 dark:text-red-400">{ev.error}</span>}
              </li>
            ))}
          </ul>
        </div>
      )}
    </div>
  )
}

function TextInput({ id, label, value, onChange, placeholder, help }: { id: string; label: string; value: string; onChange: (v: string) => void; placeholder?: string; help?: string }) {
  return (
    <div>
      <label htmlFor={id} className="mb-1 block text-sm font-medium">
        {label}
      </label>
      <input id={id} className="field" value={value} placeholder={placeholder} onChange={(e) => onChange(e.target.value)} />
      {help && <p className="mt-1 text-xs text-muted">{help}</p>}
    </div>
  )
}
