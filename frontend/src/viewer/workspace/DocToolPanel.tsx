/**
 * A catalog tool run on the OPEN document from the left panel: the tool's options (catalog
 * OptionField defs), a primary button, progress, then the result: a new version replaces the open
 * document (with Undo), a separate PDF or other files can be opened / downloaded / saved, and
 * report tools show their findings.
 */
import clsx from 'clsx'
import { AlertTriangle, CheckCircle2, Download, FileWarning, RotateCcw, Upload, X } from 'lucide-react'
import { useMemo, useState } from 'react'
import { downloadUrl, formatBytes, getPdfInfo, runTool, uploadFiles, type FileOut, type ToolResult } from '../../lib/api'
import { TOOLS_BY_ID, type ToolDef } from '../../lib/tools'
import { isVisible } from '../../tools/visibility'
import { openOutput, requestSave } from '../docSwap'
import { dirtyCountOf, useViewer } from '../store'
import { Spinner } from '../components/ui'
import { buildBody, defaultValues, keepsResult, resultKindFor, sizeChange, summariseReport, type OptionValue, type ResultKind, type WsTool } from './catalog'
import OptionInput from './OptionInput'
import { primaryBtn, Progress, ResultFiles, secondaryBtn } from './parts'
import { errorOf, isPdf, runInPlace, undoInPlace } from './run'
import { useW } from './text'

export default function DocToolPanel({ row }: { row: WsTool }) {
  const ids = useMemo(() => (row.action.kind === 'doc' ? row.action.tools : []).filter((id) => TOOLS_BY_ID[id]), [row])
  const [toolId, setToolId] = useState(ids[0])
  const w = useW()
  const tool = toolId ? TOOLS_BY_ID[toolId] : undefined
  if (!tool) return <p className="p-4 text-xs text-neutral-500">{w('ws.toolMissing', 'This tool is not available on this server.')}</p>
  return (
    <div className="flex flex-col gap-3 p-3">
      {ids.length > 1 && (
        <div role="tablist" aria-label={row.label} className="flex flex-wrap gap-1">
          {ids.map((id) => (
            <button
              key={id}
              type="button"
              role="tab"
              aria-selected={id === toolId}
              onClick={() => setToolId(id)}
              className={clsx('rounded-full border px-2.5 py-1 text-[11px] font-medium transition focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand-500', id === toolId ? 'border-brand-500 bg-brand-50 text-brand-700 dark:border-brand-400 dark:bg-brand-900/40 dark:text-brand-200' : 'border-neutral-200 text-neutral-600 hover:bg-neutral-50 dark:border-neutral-700 dark:text-neutral-300 dark:hover:bg-neutral-800')}
            >
              {TOOLS_BY_ID[id].name}
            </button>
          ))}
        </div>
      )}
      <ToolRunner key={tool.id} tool={tool} kind={resultKindFor(tool.id, row.action)} />
    </div>
  )
}

type Phase = { k: 'idle' } | { k: 'running'; frac: number | null; message: string } | { k: 'error'; message: string } | { k: 'done'; result: ToolResult; previous?: string; current?: string; sizeBefore?: number; sizeAfter?: number; undone?: boolean }

/** Verb of the primary button. */
function actionLabel(t: ToolDef, kind: ResultKind, w: ReturnType<typeof useW>): string {
  if (kind === 'report') return w('ws.runCheck', 'Run {name}', { name: t.name.replace(/ PDFs?$/i, '') })
  if (t.input.kind === 'pdf-pair') return w('ws.compareNow', 'Compare')
  return w('ws.apply', 'Apply {name}', { name: t.name.replace(/ PDFs?$/i, '') })
}

export function ToolRunner({ tool, kind }: { tool: ToolDef; kind: ResultKind }) {
  const w = useW()
  const fileId = useViewer((s) => s.fileId)
  const pageCount = useViewer((s) => s.info?.page_count)
  const sizeNow = useViewer((s) => s.info?.file.size)
  const dirty = useViewer((s) => dirtyCountOf(s))
  const [values, setValues] = useState<Record<string, OptionValue>>(() => defaultValues(tool))
  const [second, setSecond] = useState<FileOut | null>(null)
  const [phase, setPhase] = useState<Phase>({ k: 'idle' })
  const pair = tool.input.kind === 'pdf-pair'
  const visible = (key: string) => isVisible(tool.id, key, values)
  const fields = (tool.options ?? []).filter((f) => visible(f.key))
  const inputs = fields.filter((f) => f.type !== 'checkbox')
  const toggles = fields.filter((f) => f.type === 'checkbox')
  const running = phase.k === 'running'
  const canRun = !!fileId && !running && (!pair || !!second)

  // A new document in this tab (another tool, Save...) makes an old result stale.
  // An in-place result (with its Undo) stays only while the open document is still exactly the
  // version this tool produced (or, after Undo, the version it restored): otherwise Undo would
  // silently discard later changes too.
  const [forFile, setForFile] = useState(fileId)
  if (forFile !== fileId && phase.k !== 'running') {
    setForFile(fileId)
    if (phase.k !== 'idle' && !keepsResult(phase, kind, fileId)) setPhase({ k: 'idle' })
  }

  const onProgress = (frac: number, message: string) => setPhase({ k: 'running', frac, message: message || w('ws.working', 'Working…') })

  const run = async () => {
    if (!fileId || !canRun) return
    setPhase({ k: 'running', frac: null, message: w('ws.starting', 'Starting…') })
    if (kind === 'replace') {
      const before = sizeNow
      const out = await runInPlace(tool.endpoint, (fid, pw) => buildBody(tool, fid, values, { visible, second: second?.file_id, password: pw ?? null }), w('ws.runningTool', 'Running {name}…', { name: tool.name }), onProgress)
      if (out.ok) {
        const pdfOut = out.result.outputs.find(isPdf)
        let after: number | undefined = pdfOut?.size
        if (!after && pdfOut) after = await getPdfInfo(pdfOut.file_id).then((i) => i.file.size).catch(() => undefined)
        setPhase({ k: 'done', result: out.result, previous: pdfOut && out.previous !== pdfOut.file_id ? out.previous : undefined, current: useViewer.getState().fileId ?? out.current, sizeBefore: before, sizeAfter: after })
      } else if (out.reason === 'refused') setPhase({ k: 'error', message: w('ws.saveFirst', 'Save or discard your pending edits first: this tool changes the saved document.') })
      else setPhase({ k: 'error', message: out.message })
      return
    }
    try {
      const pw = useViewer.getState().password
      const r = await runTool(tool.endpoint, buildBody(tool, fileId, values, { visible, second: second?.file_id, password: pw ?? null }), onProgress)
      setPhase({ k: 'done', result: r })
    } catch (e) {
      setPhase({ k: 'error', message: errorOf(e).message })
    }
  }

  return (
    <div className="flex flex-col gap-3">
      <p className="text-xs leading-relaxed text-neutral-600 dark:text-neutral-400">{tool.description}</p>
      {dirty > 0 && (
        <div className="flex items-start gap-2 rounded-lg border border-amber-200 bg-amber-50 p-2 text-[11px] text-amber-900 dark:border-amber-900/60 dark:bg-amber-950/40 dark:text-amber-200">
          <AlertTriangle size={13} className="mt-0.5 shrink-0" />
          <span className="flex-1">{kind === 'replace' ? w('ws.dirtyReplace', 'You have unsaved edits. Save them first, then run this tool on the saved document.') : w('ws.dirtyCopy', 'Unsaved edits are not included. Save first to include them.')}</span>
          <button type="button" onClick={requestSave} className="shrink-0 rounded bg-amber-600 px-1.5 py-0.5 font-medium text-white hover:bg-amber-700">
            {w('ws.saveNow', 'Save')}
          </button>
        </div>
      )}
      {pair && <SecondFile file={second} onChange={setSecond} />}
      {inputs.length > 0 && (
        <div className="flex flex-col gap-3">
          {inputs.map((f) => (
            <OptionInput key={f.key} field={f} value={values[f.key]} pageCount={pageCount} onChange={(v) => setValues((s) => ({ ...s, [f.key]: v }))} />
          ))}
        </div>
      )}
      {toggles.length > 0 && (
        <fieldset className="flex flex-col gap-2 rounded-lg bg-neutral-50 p-2.5 ring-1 ring-inset ring-neutral-200 dark:bg-neutral-900 dark:ring-neutral-800">
          <legend className="sr-only">{w('ws.options', 'Options')}</legend>
          {toggles.map((f) => (
            <OptionInput key={f.key} field={f} value={values[f.key]} onChange={(v) => setValues((s) => ({ ...s, [f.key]: v }))} />
          ))}
        </fieldset>
      )}
      <button type="button" className={primaryBtn} disabled={!canRun} onClick={() => void run()}>
        {running ? <Spinner className="size-4 border-white/40 border-t-white" /> : null}
        {actionLabel(tool, kind, w)}
      </button>
      {kind === 'replace' && phase.k === 'idle' && <p className="-mt-1 text-center text-[11px] text-neutral-500">{w('ws.replaceNote', 'Updates the open document. You can undo it.')}</p>}
      {phase.k === 'running' && <Progress frac={phase.frac} message={phase.message} />}
      {phase.k === 'error' && (
        <div role="alert" className="flex items-start gap-2 rounded-lg border border-red-200 bg-red-50 p-2.5 text-xs text-red-800 dark:border-red-900/60 dark:bg-red-950/40 dark:text-red-200">
          <FileWarning size={14} className="mt-0.5 shrink-0" />
          <span className="min-w-0 flex-1 break-words">{phase.message}</span>
          <button type="button" aria-label={w('ws.dismiss', 'Dismiss')} onClick={() => setPhase({ k: 'idle' })} className="shrink-0 opacity-60 hover:opacity-100">
            <X size={13} />
          </button>
        </div>
      )}
      {phase.k === 'done' && <ResultView phase={phase} kind={kind} onUndone={() => setPhase({ ...phase, undone: true })} />}
    </div>
  )
}

function ResultView({ phase, kind, onUndone }: { phase: Extract<Phase, { k: 'done' }>; kind: ResultKind; onUndone: () => void }) {
  const w = useW()
  const [undoing, setUndoing] = useState(false)
  const r = phase.result
  const pdfs = r.outputs.filter(isPdf)
  const others = r.outputs.filter((f) => !isPdf(f))
  const report = useMemo(() => summariseReport(r.data ?? {}), [r.data])
  const replaced = kind === 'replace' && !!phase.previous
  const fileId = useViewer((s) => s.fileId)
  return (
    <div className="flex flex-col gap-2.5" aria-live="polite">
      {replaced ? (
        <div className="rounded-lg border border-emerald-200 bg-emerald-50 p-2.5 text-xs text-emerald-900 dark:border-emerald-900/60 dark:bg-emerald-950/40 dark:text-emerald-200">
          <div className="flex items-center gap-2 font-medium">
            <CheckCircle2 size={14} /> {phase.undone ? w('ws.undoneShort', 'Undone: the previous version is back.') : w('ws.applied', 'Done. The open document was updated.')}
          </div>
          {!phase.undone && phase.sizeBefore && phase.sizeAfter ? (
            <p className="mt-1 tabular-nums">
              {formatBytes(phase.sizeBefore)} → {formatBytes(phase.sizeAfter)} <span className="font-semibold">({sizeChange(phase.sizeBefore, phase.sizeAfter)})</span>
            </p>
          ) : null}
          {!phase.undone && (
            <div className="mt-2 flex flex-wrap gap-1.5">
              <button
                type="button"
                className={secondaryBtn}
                disabled={undoing}
                onClick={() => {
                  setUndoing(true)
                  if (useViewer.getState().fileId !== phase.current) {
                    setUndoing(false)
                    return
                  }
                  void undoInPlace(phase.previous!).then((ok) => ok && onUndone()).finally(() => setUndoing(false))
                }}
              >
                {undoing ? <Spinner className="size-3" /> : <RotateCcw size={12} />} {w('ws.undo', 'Undo')}
              </button>
              {fileId && (
                <button type="button" className={secondaryBtn} onClick={() => openOutput(downloadUrl(fileId), true)}>
                  <Download size={12} /> {w('ws.download', 'Download')}
                </button>
              )}
            </div>
          )}
        </div>
      ) : (
        r.outputs.length > 0 && (
          <div className="flex items-center gap-2 text-xs font-medium text-emerald-700 dark:text-emerald-300">
            <CheckCircle2 size={14} /> {r.outputs.length === 1 ? w('ws.readyOne', 'Your file is ready') : w('ws.readyMany', '{n} files are ready', { n: r.outputs.length })}
          </div>
        )
      )}
      {!replaced && (pdfs.length > 0 || others.length > 0) && <ResultFiles files={[...pdfs, ...others]} />}
      {(report.facts.length > 0 || report.issues.length > 0) && (
        <div className="rounded-lg border border-neutral-200 dark:border-neutral-700">
          {report.facts.length > 0 && (
            <dl className="grid grid-cols-[auto_1fr] gap-x-3 gap-y-1 p-2.5 text-[11px]">
              {report.facts.map(([k, v]) => (
                <div key={k} className="contents">
                  <dt className="text-neutral-500">{k}</dt>
                  <dd className="min-w-0 truncate text-end font-medium tabular-nums" title={v}>
                    {v}
                  </dd>
                </div>
              ))}
            </dl>
          )}
          {report.issues.length > 0 && (
            <div className="border-t border-neutral-200 dark:border-neutral-700">
              <div className="px-2.5 pt-2 text-[10px] font-semibold uppercase tracking-wide text-neutral-400">{w('ws.findings', 'Findings ({n})', { n: report.total })}</div>
              <ul className="max-h-72 overflow-auto p-1.5">
                {report.issues.map((it, i) => (
                  <li key={i}>
                    <button
                      type="button"
                      disabled={!it.page}
                      onClick={() => it.page && useViewer.getState().scrollToPage(it.page)}
                      className="flex w-full items-start gap-2 rounded-md px-1.5 py-1 text-start text-[11px] hover:bg-neutral-50 disabled:cursor-default disabled:hover:bg-transparent dark:hover:bg-neutral-800"
                    >
                      <span className={clsx('mt-1 size-1.5 shrink-0 rounded-full', /error|fail|critical|high/i.test(it.level ?? '') ? 'bg-red-500' : /warn|medium/i.test(it.level ?? '') ? 'bg-amber-500' : /pass|ok|info/i.test(it.level ?? '') ? 'bg-emerald-500' : 'bg-neutral-400')} aria-hidden />
                      <span className="min-w-0 flex-1">{it.text}</span>
                      {it.page ? <span className="shrink-0 tabular-nums text-neutral-400">p.{it.page}</span> : null}
                    </button>
                  </li>
                ))}
              </ul>
            </div>
          )}
        </div>
      )}
      {r.outputs.length === 0 && report.facts.length === 0 && report.issues.length === 0 && <p className="text-xs text-neutral-500">{w('ws.noFindings', 'Finished. Nothing to report.')}</p>}
      {(r.warnings ?? []).map((m, i) => (
        <p key={i} className="flex items-start gap-1.5 text-[11px] text-amber-700 dark:text-amber-300">
          <AlertTriangle size={12} className="mt-0.5 shrink-0" /> {m}
        </p>
      ))}
    </div>
  )
}

/** The second document of a pair tool (Compare): upload one. */
function SecondFile({ file, onChange }: { file: FileOut | null; onChange: (f: FileOut | null) => void }) {
  const w = useW()
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  return (
    <div>
      <div className="mb-1 text-xs font-medium text-neutral-700 dark:text-neutral-300">{w('ws.compareWith', 'Compare the open document with')}</div>
      {file ? (
        <div className="flex items-center gap-2 rounded-md border border-neutral-200 px-2 py-1.5 text-xs dark:border-neutral-700">
          <span className="min-w-0 flex-1 truncate">{file.name}</span>
          <button type="button" aria-label={w('ws.removeFile', 'Remove file')} onClick={() => onChange(null)} className="text-neutral-400 hover:text-red-600">
            <X size={13} />
          </button>
        </div>
      ) : (
        <label className="flex cursor-pointer flex-col items-center gap-1 rounded-lg border border-dashed border-neutral-300 px-2 py-3 text-center text-xs text-neutral-600 hover:border-brand-400 hover:text-brand-700 focus-within:ring-2 focus-within:ring-brand-500 dark:border-neutral-600 dark:text-neutral-300">
          {busy ? <Spinner /> : <Upload size={16} />}
          <span className="font-medium">{busy ? w('ws.uploading', 'Uploading…') : w('ws.chooseOther', 'Choose the other version (PDF)')}</span>
          <input
            type="file"
            accept="application/pdf,.pdf"
            className="sr-only"
            onChange={(e) => {
              const f = e.target.files?.[0]
              e.target.value = ''
              if (!f) return
              setBusy(true)
              setError(null)
              uploadFiles([f])
                .then(([out]) => onChange(out))
                .catch((err: Error) => setError(err.message))
                .finally(() => setBusy(false))
            }}
          />
        </label>
      )}
      {error && <p className="mt-1 text-[11px] text-red-600 dark:text-red-400">{error}</p>}
    </div>
  )
}
