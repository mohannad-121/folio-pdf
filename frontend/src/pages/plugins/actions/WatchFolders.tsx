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
import { useT } from '../../../lib/i18n'

interface Props {
  actions: SavedAction[]
  samples: Sample[]
}

const blank = (actionId: string): WatchFolderIn => ({ path: '', action_id: actionId, output_path: '', pattern: '*.pdf', delete_source: false, poll_seconds: 10, enabled: true })

export default function WatchFolders({ actions, samples }: Props) {
  const tr = useT()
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
    if (id.startsWith('sample:')) return tr('actions.watchFolders.nameSample', { name: samples.find((s) => s.id === id.slice(7))?.name ?? id })
    return actions.find((a) => a.id === id)?.name ?? tr('actions.watchFolders.unknownAction')
  }

  const save = async () => {
    if (!form) return
    setBusy(true)
    try {
      if (editing) await updateWatchFolder(editing, form)
      else await createWatchFolder(form)
      toast.success(editing ? tr('actions.watchFolders.watchedFolderUpdated') : tr('actions.watchFolders.watchingFolder'), form.path)
      setForm(null)
      setEditing(null)
      await load()
    } catch (e) {
      if (!handleGatingError(e)) toast.error(tr('actions.watchFolders.couldNotSaveTheWatched'), e instanceof Error ? e.message : String(e))
    } finally {
      setBusy(false)
    }
  }

  const toggle = async (f: WatchFolder, enabled: boolean) => {
    try {
      await updateWatchFolder(f.id, { path: f.path, action_id: f.action_id, output_path: f.output_path, pattern: f.pattern, delete_source: f.delete_source, poll_seconds: f.poll_seconds, enabled })
      await load()
    } catch (e) {
      if (!handleGatingError(e)) toast.error(tr('actions.watchFolders.couldNotUpdateTheFolder'), e instanceof Error ? e.message : String(e))
    }
  }

  const remove = async (f: WatchFolder) => {
    if (!window.confirm(tr('actions.watchFolders.stopWatchingPath', { path: f.path }))) return
    try {
      await deleteWatchFolder(f.id)
      await load()
    } catch (e) {
      if (!handleGatingError(e)) toast.error(tr('actions.watchFolders.couldNotRemoveTheFolder'), e instanceof Error ? e.message : String(e))
    }
  }

  const canConfigure = !!status?.runtime_config
  const defaultAction = actions[0]?.id ?? (samples[0] ? `sample:${samples[0].id}` : '')

  return (
    <div className="space-y-5">
      <div className="flex flex-wrap items-start gap-3">
        <div className="min-w-0 flex-1">
          <h2 className="text-lg font-semibold">{tr('actions.watchFolders.watchedFolders')}</h2>
          <p className="text-sm text-muted">{tr('actions.watchFolders.newFilesDroppedIntoA')}</p>
        </div>
        <Button
          variant="secondary"
          size="sm"
          leftIcon={<RefreshCw />}
          onClick={async () => {
            try {
              const r = await scanNow()
              toast.info(tr('actions.watchFolders.scanned'), tr('actions.watchFolders.scannedFolderValueLengthFile', { scanned: r.scanned, value: r.scanned === 1 ? '' : 's', length: r.events.length, value2: r.events.length === 1 ? '' : 's' }))
              await load()
            } catch (e) {
              if (!handleGatingError(e)) toast.error(tr('actions.watchFolders.scanFailed'), e instanceof Error ? e.message : String(e))
            }
          }}
        >
          {tr('actions.watchFolders.scanNow')}
        </Button>
        {canConfigure && !form && (
          <Button size="sm" leftIcon={<Plus />} disabled={!defaultAction} onClick={() => (setEditing(null), setForm(blank(defaultAction)))}>
            {tr('actions.watchFolders.addFolder')}
          </Button>
        )}
      </div>

      {error && <p className="text-sm text-red-600 dark:text-red-400">{error}</p>}
      {status?.settings_error && <p className="text-sm text-red-600 dark:text-red-400">{status.settings_error}</p>}
      {status && !status.runtime_config && status.runtime_config_reason && <p className="rounded-xl bg-surface-2 p-3 text-sm text-muted">{status.runtime_config_reason}</p>}
      {status && (
        <div className="flex flex-wrap gap-2 text-xs">
          <Badge tone={status.poller_running ? 'success' : 'warning'} dot>
            {status.poller_running ? tr('actions.watchFolders.watcherRunning') : tr('actions.watchFolders.watcherStopped')}
          </Badge>
          <Badge>{status.source === 'env' ? tr('actions.watchFolders.configuredByFolioWatchFolders') : tr('actions.watchFolders.configuredHere')}</Badge>
          <span className="text-muted">{tr('actions.watchFolders.logLogPath', { log_path: status.log_path })}</span>
        </div>
      )}

      {form && (
        <div className="space-y-4 rounded-2xl border border-border p-4">
          <div className="grid gap-4 sm:grid-cols-2">
            <TextInput id="wf-path" label={tr('actions.watchFolders.folderToWatch')} value={form.path} placeholder={tr('actions.watchFolders.cScansInboxOrSrv')} onChange={(v) => setForm({ ...form, path: v })} />
            <TextInput id="wf-out" label={tr('actions.watchFolders.outputFolder')} value={form.output_path} placeholder="C:\Scans\Done" onChange={(v) => setForm({ ...form, output_path: v })} />
            <div>
              <label htmlFor="wf-action" className="mb-1 block text-sm font-medium">
                {tr('common.action')}
              </label>
              <select id="wf-action" className="field" value={form.action_id} onChange={(e) => setForm({ ...form, action_id: e.target.value })}>
                {actions.length > 0 && (
                  <optgroup label={tr('actions.watchFolders.myActions')}>
                    {actions.map((a) => (
                      <option key={a.id} value={a.id}>
                        {a.name}
                      </option>
                    ))}
                  </optgroup>
                )}
                <optgroup label={tr('actions.watchFolders.samples')}>
                  {samples.map((s) => (
                    <option key={s.id} value={`sample:${s.id}`}>
                      {s.name}
                    </option>
                  ))}
                </optgroup>
              </select>
            </div>
            <TextInput id="wf-pattern" label={tr('actions.watchFolders.filePattern')} value={form.pattern} placeholder="*.pdf" help={tr('actions.watchFolders.separateSeveralWith')} onChange={(v) => setForm({ ...form, pattern: v })} />
            <div>
              <label htmlFor="wf-poll" className="mb-1 block text-sm font-medium">
                {tr('actions.watchFolders.checkEverySeconds')}
              </label>
              <input id="wf-poll" type="number" min={2} max={86400} className="field tabular" value={form.poll_seconds} onChange={(e) => setForm({ ...form, poll_seconds: Math.max(2, e.target.valueAsNumber || 10) })} />
            </div>
          </div>
          <div className="grid gap-3 sm:grid-cols-2">
            <Switch size="sm" checked={form.delete_source} onChange={(c) => setForm({ ...form, delete_source: c })} label={tr('actions.watchFolders.deleteTheSourceFileAfter')} />
            <Switch size="sm" checked={form.enabled} onChange={(c) => setForm({ ...form, enabled: c })} label={tr('actions.watchFolders.enabled')} />
          </div>
          <div className="flex gap-2">
            <Button onClick={() => void save()} loading={busy} disabled={!form.path.trim() || !form.output_path.trim() || !form.action_id}>
              {editing ? tr('actions.watchFolders.saveFolder') : tr('actions.watchFolders.startWatching')}
            </Button>
            <Button variant="ghost" onClick={() => (setForm(null), setEditing(null))}>
              {tr('common.cancel')}
            </Button>
          </div>
        </div>
      )}

      {status && status.folders.length === 0 && !form && (
        <EmptyState compact icon={<FolderInput />} title={tr('actions.watchFolders.noWatchedFolders')} description={canConfigure ? tr('actions.watchFolders.addAFolderToProcess') : tr('actions.watchFolders.noneAreConfiguredOnThis')} />
      )}

      {status && status.folders.length > 0 && (
        <div className="overflow-x-auto rounded-xl border border-border">
          <table className="w-full text-left text-sm">
            <thead className="bg-surface-2/60 text-xs text-muted">
              <tr>
                <th className="px-3 py-2 font-medium">{tr('actions.watchFolders.folder')}</th>
                <th className="px-3 py-2 font-medium">{tr('common.action')}</th>
                <th className="px-3 py-2 font-medium">{tr('common.output')}</th>
                <th className="px-3 py-2 font-medium">{tr('common.status')}</th>
                <th className="px-3 py-2 font-medium">
                  <span className="sr-only">{tr('common.actions')}</span>
                </th>
              </tr>
            </thead>
            <tbody className="divide-y divide-border">
              {status.folders.map((f) => (
                <tr key={f.id}>
                  <td className="px-3 py-2">
                    <span className="block font-medium break-all">{f.path}</span>
                    <span className="text-xs text-muted">
                      {tr('actions.watchFolders.patternEveryPollSecondsS', { pattern: f.pattern, poll_seconds: f.poll_seconds })}{f.delete_source ? tr('actions.watchFolders.deletesSources') : ''}
                    </span>
                  </td>
                  <td className="px-3 py-2">{actionName(f.action_id)}</td>
                  <td className="px-3 py-2 break-all text-muted">{f.output_path}</td>
                  <td className="px-3 py-2">
                    {f.error ? <Badge tone="danger">{f.error}</Badge> : f.enabled ? <Badge tone="success">{tr('actions.watchFolders.watching')}</Badge> : <Badge>{tr('common.paused')}</Badge>}
                    <span className="mt-0.5 block text-xs text-muted">
                      {tr('actions.watchFolders.processedDone', { processed: f.processed ?? 0 })}{f.pending ? tr('actions.watchFolders.pendingWaiting', { pending: f.pending }) : ''}
                    </span>
                  </td>
                  <td className="px-3 py-2">
                    {f.origin === 'db' && canConfigure && (
                      <div className="flex items-center justify-end gap-1">
                        <Switch size="sm" checked={f.enabled} onChange={(c) => void toggle(f, c)} />
                        <Button variant="ghost" size="xs" aria-label={tr('common.edit')} onClick={() => (setEditing(f.id), setForm({ path: f.path, action_id: f.action_id, output_path: f.output_path, pattern: f.pattern, delete_source: f.delete_source, poll_seconds: f.poll_seconds, enabled: f.enabled }))}>
                          <Pencil />
                        </Button>
                        <Button variant="ghost" size="xs" aria-label={tr('common.remove')} onClick={() => void remove(f)}>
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
          <h3 className="mb-2 text-sm font-semibold">{tr('actions.watchFolders.recentActivity')}</h3>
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
