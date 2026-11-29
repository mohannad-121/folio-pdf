/** Run an action over dropped files: upload, start the job, follow progress, show per-step results. */
import { useEffect, useRef, useState } from 'react'
import { Link } from 'react-router-dom'
import { CircleCheck, CircleExclamationPoint, CircleX, Download, FileText, Play, X } from 'lucide-react'
import clsx from 'clsx'
import { downloadUrl, formatBytes, uploadFiles, type ToolResult } from '../../../lib/api'
import { handleGatingError } from '../../../lib/upgrade'
import UploadDropzone from '../../../components/UploadDropzone'
import DataView from '../../../tools/DataView'
import { Badge, Button, ProgressBar, toast } from '../../../components/ui'
import { cleanAction, runAdhoc, runSaved, waitForJob, type ActionDef, type RunData, type StepResult } from './api'

interface Props {
  action: ActionDef
  /** Saved id when the draft matches what is stored; otherwise the steps run ad hoc. */
  savedId: string | null
}

const tone = (s: string) => (s === 'pass' ? 'success' : s === 'fail' ? 'danger' : s === 'partial' ? 'warning' : 'neutral') as 'success' | 'danger' | 'warning' | 'neutral'
const statusLabel: Record<string, string> = { pass: 'Done', fail: 'Failed', partial: 'Partly failed', skipped: 'Skipped' }

export default function RunPanel({ action, savedId }: Props) {
  const [files, setFiles] = useState<File[]>([])
  const [phase, setPhase] = useState<'idle' | 'uploading' | 'running' | 'done' | 'error'>('idle')
  const [progress, setProgress] = useState(0)
  const [message, setMessage] = useState('')
  const [result, setResult] = useState<ToolResult | null>(null)
  const [error, setError] = useState<string | null>(null)
  const cancel = useRef({ cancelled: false })
  useEffect(() => () => void (cancel.current.cancelled = true), [])

  const run = async () => {
    if (!files.length) return
    cancel.current = { cancelled: false }
    setResult(null)
    setError(null)
    setPhase('uploading')
    setProgress(0)
    setMessage('Uploading files')
    try {
      const uploaded = await uploadFiles(files, (f) => setProgress(f * 0.15))
      const ids = uploaded.map((u) => u.file_id)
      setPhase('running')
      const job = savedId ? await runSaved(savedId, ids) : await runAdhoc(cleanAction(action), ids)
      const res = await waitForJob(
        job,
        (f, m) => {
          setProgress(0.15 + f * 0.85)
          if (m) setMessage(m)
        },
        cancel.current,
      )
      setResult(res)
      setPhase('done')
      const data = res.data as unknown as RunData
      if (data.status === 'pass') toast.success('Action finished', `${res.outputs.length} file${res.outputs.length === 1 ? '' : 's'} ready`)
      else toast.error(data.status === 'fail' ? 'Action failed' : 'Action finished with errors')
    } catch (e) {
      if (cancel.current.cancelled) return
      if (handleGatingError(e)) {
        setPhase('idle')
        return
      }
      setError(e instanceof Error ? e.message : String(e))
      setPhase('error')
    }
  }

  const busy = phase === 'uploading' || phase === 'running'
  const data = result?.data as unknown as RunData | undefined

  return (
    <div className="space-y-4">
      <UploadDropzone
        size="sm"
        multiple
        disabled={busy}
        onFiles={(f) => setFiles((prev) => [...prev, ...f.filter((x) => !prev.some((p) => p.name === x.name && p.size === x.size))])}
        title="Drop files to run this action on"
        hint="PDFs (or any input the first step accepts). Each file runs through every step."
        label="Choose files to process"
      />
      {files.length > 0 && (
        <ul className="divide-y divide-border rounded-xl border border-border">
          {files.map((f, i) => (
            <li key={`${f.name}-${i}`} className="flex items-center gap-3 px-3 py-2 text-sm">
              <FileText size={15} className="shrink-0 text-muted" aria-hidden="true" />
              <span className="min-w-0 flex-1 truncate">{f.name}</span>
              <span className="text-xs text-muted tabular">{formatBytes(f.size)}</span>
              <button type="button" aria-label={`Remove ${f.name}`} disabled={busy} className="text-muted hover:text-fg disabled:opacity-40" onClick={() => setFiles(files.filter((_, j) => j !== i))}>
                <X size={15} />
              </button>
            </li>
          ))}
        </ul>
      )}
      <div className="flex flex-wrap items-center gap-3">
        <Button leftIcon={<Play />} onClick={() => void run()} loading={busy} loadingLabel={`${Math.round(progress * 100)}%`} disabled={!files.length || !action.steps.length}>
          Run on {files.length || ''} file{files.length === 1 ? '' : 's'}
        </Button>
        {files.length > 0 && !busy && (
          <Button variant="ghost" size="sm" onClick={() => setFiles([])}>
            Clear files
          </Button>
        )}
        {!savedId && action.steps.length > 0 && <span className="text-xs text-muted">Runs the current (unsaved) steps.</span>}
      </div>
      {busy && (
        <div className="space-y-1.5" aria-live="polite">
          <ProgressBar value={progress} showValue label="Action progress" />
          <p className="truncate text-xs text-muted">{message}</p>
        </div>
      )}
      {error && (
        <p className="flex items-start gap-2 rounded-xl bg-red-50 p-3 text-sm text-red-700 ring-1 ring-inset ring-red-200 dark:bg-red-500/10 dark:text-red-300 dark:ring-red-500/30" role="alert">
          <CircleX size={16} className="mt-0.5 shrink-0" aria-hidden="true" /> {error}
        </p>
      )}
      {result && data && <Results result={result} data={data} />}
    </div>
  )
}

function Results({ result, data }: { result: ToolResult; data: RunData }) {
  return (
    <div className="space-y-4 rounded-2xl border border-border p-4">
      <div className="flex flex-wrap items-center gap-2">
        {data.status === 'pass' ? <CircleCheck className="text-emerald-600 dark:text-emerald-400" size={20} aria-hidden="true" /> : <CircleExclamationPoint className={data.status === 'fail' ? 'text-red-600 dark:text-red-400' : 'text-amber-600 dark:text-amber-400'} size={20} aria-hidden="true" />}
        <h3 className="text-base font-semibold">{data.action}</h3>
        <Badge tone={tone(data.status)}>{statusLabel[data.status] ?? data.status}</Badge>
        <span className="text-xs text-muted tabular">
          {data.files_in} in → {data.files_out} out · {(data.duration_ms / 1000).toFixed(1)} s
        </span>
      </div>

      {result.outputs.length > 0 && (
        <ul className="divide-y divide-border rounded-xl border border-border">
          {result.outputs.map((o) => (
            <li key={o.file_id} className="flex items-center gap-3 px-3 py-2 text-sm">
              <FileText size={15} className="shrink-0 text-muted" aria-hidden="true" />
              <span className="min-w-0 flex-1 truncate font-medium">{o.name}</span>
              <span className="text-xs text-muted tabular">{formatBytes(o.size)}</span>
              {o.name.toLowerCase().endsWith('.pdf') && (
                <Link to={`/view/${o.file_id}`} className="text-xs font-medium text-brand-600 hover:underline dark:text-brand-300">
                  Open
                </Link>
              )}
              <a href={downloadUrl(o)} download={o.name} className="inline-flex items-center gap-1 text-xs font-medium text-brand-600 hover:underline dark:text-brand-300">
                <Download size={13} aria-hidden="true" /> Download
              </a>
            </li>
          ))}
        </ul>
      )}

      <div className="overflow-x-auto">
        <table className="w-full text-left text-sm">
          <thead className="text-xs text-muted">
            <tr>
              <th className="py-1.5 pr-3 font-medium">#</th>
              <th className="py-1.5 pr-3 font-medium">Step</th>
              <th className="py-1.5 pr-3 font-medium">Status</th>
              <th className="py-1.5 pr-3 font-medium">Calls</th>
              <th className="py-1.5 pr-3 font-medium">Time</th>
              <th className="py-1.5 font-medium">Details</th>
            </tr>
          </thead>
          <tbody className="divide-y divide-border">
            {data.steps.map((s) => (
              <StepRow key={s.index} s={s} />
            ))}
          </tbody>
        </table>
      </div>

      {data.per_file.length > 1 && (
        <details className="rounded-xl border border-border p-3">
          <summary className="cursor-pointer text-sm font-medium">Per file</summary>
          <ul className="mt-2 space-y-1.5 text-sm">
            {data.per_file.map((p) => (
              <li key={p.source} className="flex flex-wrap items-center gap-2">
                <Badge tone={tone(p.status)}>{statusLabel[p.status] ?? p.status}</Badge>
                <span className="font-medium">{p.source}</span>
                <span className="text-xs text-muted">→ {p.outputs.join(', ') || 'no files'}</span>
                {p.error && <span className="w-full text-xs text-red-600 dark:text-red-400">{p.error}</span>}
              </li>
            ))}
          </ul>
        </details>
      )}

      {result.warnings.length > 0 && (
        <ul className="space-y-1 text-xs text-amber-700 dark:text-amber-300">
          {result.warnings.map((w) => (
            <li key={w}>{w}</li>
          ))}
        </ul>
      )}
    </div>
  )
}

function StepRow({ s }: { s: StepResult }) {
  const [open, setOpen] = useState(false)
  return (
    <>
      <tr className={clsx(s.status === 'skipped' && 'text-muted')}>
        <td className="py-2 pr-3 tabular">{s.index}</td>
        <td className="py-2 pr-3">
          <span className="block font-medium">{s.step}</span>
          <span className="block text-xs text-muted">{s.endpoint}</span>
        </td>
        <td className="py-2 pr-3">
          <Badge tone={tone(s.status)}>{statusLabel[s.status] ?? s.status}</Badge>
        </td>
        <td className="py-2 pr-3 tabular">{s.calls}</td>
        <td className="py-2 pr-3 tabular">{s.duration_ms < 1000 ? `${s.duration_ms} ms` : `${(s.duration_ms / 1000).toFixed(1)} s`}</td>
        <td className="py-2 text-xs">
          {s.error && <span className="text-red-600 dark:text-red-400">{s.error}</span>}
          {!s.error && s.outputs.length > 0 && <span className="text-muted">{s.outputs.length} file{s.outputs.length === 1 ? '' : 's'}</span>}
          {s.data !== undefined && (
            <button type="button" className="ml-2 font-medium text-brand-600 hover:underline dark:text-brand-300" onClick={() => setOpen(!open)}>
              {open ? 'Hide report' : 'Report'}
            </button>
          )}
        </td>
      </tr>
      {open && s.data !== undefined && (
        <tr>
          <td colSpan={6} className="pb-3">
            <div className="rounded-xl bg-surface-2/60 p-3">
              <DataView data={s.data} />
            </div>
          </td>
        </tr>
      )}
    </>
  )
}
