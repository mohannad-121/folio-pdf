/**
 * Run an action over dropped files: answer the steps that ask for options, upload, start the job,
 * follow progress, pause at instruction steps until the person continues, show per-step results.
 *
 * Also exports the pieces the viewer's "Run action" menu reuses: {@link ViewerActionRun} (prompt,
 * run on one file, instruction dialog, progress card), {@link PromptForm} and {@link InstructionDialog}.
 * The run loop itself is `useActionRunner` in ./api.
 */
import { useEffect, useRef, useState } from 'react'
import { Link } from 'react-router-dom'
import { CircleCheck, CircleExclamationPoint, CircleX, Download, ExternalLink, FileText, MessageSquareText, Play, SlidersHorizontal, Square, X } from 'lucide-react'
import clsx from 'clsx'
import { downloadUrl, formatBytes, uploadFiles, type FileOut, type ToolResult } from '../../../lib/api'
import UploadDropzone from '../../../components/UploadDropzone'
import DataView from '../../../tools/DataView'
import { Badge, Button, Dialog, ProgressBar, toast } from '../../../components/ui'
import StepOptions from './StepOptions'
import {
  cleanAction,
  getCatalog,
  hasInstructions,
  initialAnswers,
  promptSteps,
  runAdhoc,
  runSaved,
  useActionRunner,
  type ActionDef,
  type CatalogEntry,
  type Overrides,
  type RunData,
  type StepResult,
} from './api'
import { translate, useT } from '../../../lib/i18n'

interface Props {
  action: ActionDef
  /** Saved id when the draft matches what is stored; otherwise the steps run ad hoc. */
  savedId: string | null
  /** The tool catalog (fetched on demand when the action has prompt steps and it is not given). */
  catalog?: Map<string, CatalogEntry>
}

const tone = (s: string) => (s === 'pass' ? 'success' : s === 'fail' ? 'danger' : s === 'partial' || s === 'paused' ? 'warning' : 'neutral') as 'success' | 'danger' | 'warning' | 'neutral'
const statusLabel: Record<string, string> = { get pass() { return translate('common.done') }, get fail() { return translate('actions.runPanel.failed') }, get partial() { return translate('actions.runPanel.partlyFailed') }, get skipped() { return translate('actions.runPanel.skipped') }, get paused() { return translate('actions.runPanel.waiting') } }
const isPdf = (f: FileOut) => f.content_type === 'application/pdf' || /\.pdf$/i.test(f.name)

// ---- prompts ---------------------------------------------------------------------------------------

/** The options form of every step that asks before a run. */
export function PromptForm({ action, catalog, values, onChange }: { action: ActionDef; catalog: Map<string, CatalogEntry> | null; values: Overrides; onChange: (v: Overrides) => void }) {
  const t = useT()
  const steps = promptSteps(action)
  if (!steps.length) return null
  return (
    <div className="space-y-3">
      {steps.map(({ s, index }) => {
        const entry = catalog?.get(s.endpoint)
        return (
          <fieldset key={index} className="rounded-xl border border-border p-3">
            <legend className="px-1 text-sm font-medium">
              {t('actions.runPanel.stepCountLabel', { count: index + 1, label: s.label || entry?.label || s.endpoint })}
            </legend>
            {catalog === null ? (
              <p className="text-sm text-muted" aria-live="polite">
                {t('actions.runPanel.loadingOptions')}
              </p>
            ) : entry ? (
              <StepOptions fields={entry.fields} values={values[index] ?? {}} onChange={(v) => onChange({ ...values, [index]: v })} />
            ) : (
              <p className="text-sm text-amber-700 dark:text-amber-300">{t('actions.runPanel.thisToolIsNotAvailable')}</p>
            )}
          </fieldset>
        )
      })}
    </div>
  )
}

/** Fetch the catalog once when the action asks for options and none was passed in. */
function useCatalogFor(action: ActionDef, given?: Map<string, CatalogEntry>) {
  const needs = promptSteps(action).length > 0
  const [fetched, setFetched] = useState<Map<string, CatalogEntry> | null>(null)
  useEffect(() => {
    if (given || !needs || fetched) return
    let live = true
    getCatalog()
      .then((c) => live && setFetched(new Map(c.map((e) => [e.endpoint, e]))))
      .catch(() => live && setFetched(new Map()))
    return () => {
      live = false
    }
  }, [given, needs, fetched])
  return given ?? fetched
}

// ---- instruction dialog ------------------------------------------------------------------------------

export function InstructionDialog({ data, open, onContinue, onStop, onHide, external }: { data: RunData; open: boolean; onContinue: () => void; onStop: () => void; onHide: () => void; external?: boolean }) {
  const t = useT()
  const files = data.current ?? []
  return (
    <Dialog open={open} onClose={onHide} title={data.label || t('common.instruction')} description={t('actions.runPanel.actionStepStepNumberOf', { action: data.action, step_number: data.step_number ?? '', step_count: data.step_count ?? '' })}>
      <div className="space-y-4">
        <p className="flex gap-2 rounded-xl bg-amber-50 p-3 text-sm whitespace-pre-wrap text-amber-900 ring-1 ring-inset ring-amber-200 dark:bg-amber-500/10 dark:text-amber-200 dark:ring-amber-500/30">
          <MessageSquareText size={16} className="mt-0.5 shrink-0" aria-hidden="true" />
          <span>{data.instruction}</span>
        </p>
        {files.length > 0 && (
          <div>
            <p className="mb-1.5 text-xs font-medium text-muted">{t('actions.runPanel.filesSoFar')}</p>
            <ul className="max-h-48 divide-y divide-border overflow-y-auto rounded-xl border border-border">
              {files.map((f) => (
                <li key={f.file_id} className="flex items-center gap-2 px-3 py-2 text-sm">
                  <FileText size={14} className="shrink-0 text-muted" aria-hidden="true" />
                  <span className="min-w-0 flex-1 truncate">{f.name}</span>
                  {isPdf(f) &&
                    (external ? (
                      <a href={`/view/${f.file_id}`} target="_blank" rel="noopener noreferrer" className="inline-flex items-center gap-1 text-xs font-medium text-brand-600 hover:underline dark:text-brand-300">
                        {t('common.open')} <ExternalLink size={12} aria-hidden="true" />
                      </a>
                    ) : (
                      <Link to={`/view/${f.file_id}`} target="_blank" className="inline-flex items-center gap-1 text-xs font-medium text-brand-600 hover:underline dark:text-brand-300">
                        {t('common.open')} <ExternalLink size={12} aria-hidden="true" />
                      </Link>
                    ))}
                  <a href={downloadUrl(f)} download={f.name} className="text-xs font-medium text-brand-600 hover:underline dark:text-brand-300">
                    {t('common.download')}
                  </a>
                </li>
              ))}
            </ul>
          </div>
        )}
        <div className="flex flex-wrap justify-end gap-2">
          <Button variant="ghost" leftIcon={<Square />} onClick={onStop}>
            {t('actions.runPanel.stopRun')}
          </Button>
          <Button leftIcon={<Play />} onClick={onContinue} data-autofocus>
            {t('common.continue')}
          </Button>
        </div>
      </div>
    </Dialog>
  )
}

// ---- the panel ---------------------------------------------------------------------------------------

export default function RunPanel({ action, savedId, catalog: given }: Props) {
  const t = useT()
  const [files, setFiles] = useState<File[]>([])
  const [dialogOpen, setDialogOpen] = useState(true)
  const runner = useActionRunner({ onPaused: () => setDialogOpen(true) })
  const catalog = useCatalogFor(action, given)
  const prompts = promptSteps(action)
  const promptKey = JSON.stringify(prompts.map(({ s, index }) => [index, s.endpoint, s.options]))
  const [answers, setAnswers] = useState<Overrides>(() => initialAnswers(action))
  // re-seed the answers when the prompt steps (or their saved options) change
  const [answersFor, setAnswersFor] = useState(promptKey)
  if (answersFor !== promptKey) {
    setAnswersFor(promptKey)
    setAnswers(initialAnswers(action))
  }

  const pause = hasInstructions(action)
  const run = () => {
    if (!files.length) return
    const overrides = prompts.length ? answers : undefined
    void runner.run(async (onUpload) => {
      const uploaded = await uploadFiles(files, onUpload)
      const ids = uploaded.map((u) => u.file_id)
      return savedId ? runSaved(savedId, ids, overrides, pause) : runAdhoc(cleanAction(action), ids, overrides, pause)
    }, 0.15)
  }

  const { busy, phase, progress, message, result, error, paused } = runner
  const data = result?.data as unknown as RunData | undefined

  return (
    <div className="space-y-4">
      <UploadDropzone
        size="sm"
        multiple
        disabled={busy || phase === 'paused'}
        onFiles={(f) => setFiles((prev) => [...prev, ...f.filter((x) => !prev.some((p) => p.name === x.name && p.size === x.size))])}
        title={t('actions.runPanel.dropFilesToRunThis')}
        hint={t('actions.runPanel.pdfsOrAnyInputThe')}
        label={t('actions.runPanel.chooseFilesToProcess')}
      />
      {files.length > 0 && (
        <ul className="divide-y divide-border rounded-xl border border-border">
          {files.map((f, i) => (
            <li key={`${f.name}-${i}`} className="flex items-center gap-3 px-3 py-2 text-sm">
              <FileText size={15} className="shrink-0 text-muted" aria-hidden="true" />
              <span className="min-w-0 flex-1 truncate">{f.name}</span>
              <span className="text-xs text-muted tabular">{formatBytes(f.size)}</span>
              <button type="button" aria-label={t('actions.runPanel.removeName', { name: f.name })} disabled={busy} className="text-muted hover:text-fg disabled:opacity-40" onClick={() => setFiles(files.filter((_, j) => j !== i))}>
                <X size={15} />
              </button>
            </li>
          ))}
        </ul>
      )}
      {prompts.length > 0 && (
        <details open className="rounded-xl bg-surface-2/50 p-3 ring-1 ring-inset ring-border">
          <summary className="flex cursor-pointer items-center gap-2 text-sm font-medium">
            <SlidersHorizontal size={15} aria-hidden="true" /> {t('actions.runPanel.optionsForThisRun')}
            <span className="text-xs font-normal text-muted">
              {t('actions.runPanel.lengthStepValueAskValue2', { length: prompts.length, value: prompts.length === 1 ? '' : 's', value2: prompts.length === 1 ? 's' : '' })}
            </span>
          </summary>
          <div className="mt-3">
            <PromptForm action={action} catalog={catalog} values={answers} onChange={setAnswers} />
          </div>
        </details>
      )}
      <div className="flex flex-wrap items-center gap-3">
        <Button leftIcon={<Play />} onClick={run} loading={busy} loadingLabel={`${Math.round(progress * 100)}%`} disabled={!files.length || !action.steps.length || phase === 'paused'}>
          {t('actions.runPanel.runOnLengthFileValue', { length: files.length || '', value: files.length === 1 ? '' : 's' })}
        </Button>
        {files.length > 0 && !busy && phase !== 'paused' && (
          <Button variant="ghost" size="sm" onClick={() => setFiles([])}>
            {t('actions.runPanel.clearFiles')}
          </Button>
        )}
        {!savedId && action.steps.length > 0 && <span className="text-xs text-muted">{t('actions.runPanel.runsTheCurrentUnsavedSteps')}</span>}
        {pause && <span className="text-xs text-muted">{t('actions.runPanel.pausesAtInstructionSteps')}</span>}
      </div>
      {(busy || phase === 'paused') && (
        <div className="space-y-1.5" aria-live="polite">
          <ProgressBar value={progress} showValue label={t('actions.runPanel.actionProgress')} />
          <p className="truncate text-xs text-muted">{phase === 'paused' ? t('actions.runPanel.waitingAtStepStepNumber', { step_number: String(paused?.step_number), label: String(paused?.label) }) : message}</p>
        </div>
      )}
      {phase === 'paused' && paused && (
        <div className="flex flex-wrap items-center gap-3 rounded-xl bg-amber-50 p-3 text-sm text-amber-900 ring-1 ring-inset ring-amber-200 dark:bg-amber-500/10 dark:text-amber-200 dark:ring-amber-500/30" role="status">
          <MessageSquareText size={16} className="shrink-0" aria-hidden="true" />
          <span className="min-w-0 flex-1">
            <span className="font-medium">{t('actions.runPanel.paused')}</span> {paused.instruction}
          </span>
          <Button size="sm" variant="secondary" onClick={() => setDialogOpen(true)}>
            {t('common.review')}
          </Button>
          <Button size="sm" leftIcon={<Play />} onClick={() => void runner.proceed()}>
            {t('common.continue')}
          </Button>
        </div>
      )}
      {paused && (
        <InstructionDialog
          data={paused}
          open={phase === 'paused' && dialogOpen}
          onHide={() => setDialogOpen(false)}
          onContinue={() => void runner.proceed()}
          onStop={() => void runner.stop()}
        />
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
  const t = useT()
  return (
    <div className="space-y-4 rounded-2xl border border-border p-4">
      <div className="flex flex-wrap items-center gap-2">
        {data.status === 'pass' ? <CircleCheck className="text-emerald-600 dark:text-emerald-400" size={20} aria-hidden="true" /> : <CircleExclamationPoint className={data.status === 'fail' ? 'text-red-600 dark:text-red-400' : 'text-amber-600 dark:text-amber-400'} size={20} aria-hidden="true" />}
        <h3 className="text-base font-semibold">{data.action}</h3>
        <Badge tone={tone(data.status)}>{statusLabel[data.status] ?? data.status}</Badge>
        <span className="text-xs text-muted tabular">
          {t('actions.runPanel.filesInInFilesOut', { files_in: data.files_in, files_out: data.files_out, count: (data.duration_ms / 1000).toFixed(1) })}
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
                  {t('common.open')}
                </Link>
              )}
              <a href={downloadUrl(o)} download={o.name} className="inline-flex items-center gap-1 text-xs font-medium text-brand-600 hover:underline dark:text-brand-300">
                <Download size={13} aria-hidden="true" /> {t('common.download')}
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
              <th className="py-1.5 pr-3 font-medium">{t('actions.runPanel.step')}</th>
              <th className="py-1.5 pr-3 font-medium">{t('common.status')}</th>
              <th className="py-1.5 pr-3 font-medium">{t('actions.runPanel.calls')}</th>
              <th className="py-1.5 pr-3 font-medium">{t('actions.runPanel.time')}</th>
              <th className="py-1.5 font-medium">{t('common.details')}</th>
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
          <summary className="cursor-pointer text-sm font-medium">{t('actions.runPanel.perFile')}</summary>
          <ul className="mt-2 space-y-1.5 text-sm">
            {data.per_file.map((p) => (
              <li key={p.source} className="flex flex-wrap items-center gap-2">
                <Badge tone={tone(p.status)}>{statusLabel[p.status] ?? p.status}</Badge>
                <span className="font-medium">{p.source}</span>
                <span className="text-xs text-muted">→ {p.outputs.join(', ') || t('actions.runPanel.noFiles')}</span>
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
  const t = useT()
  const [open, setOpen] = useState(false)
  const instruction = s.kind === 'instruction'
  return (
    <>
      <tr className={clsx(s.status === 'skipped' && 'text-muted')}>
        <td className="py-2 pr-3 tabular">{s.index}</td>
        <td className="py-2 pr-3">
          <span className="block font-medium">{s.step}</span>
          <span className="block text-xs text-muted">{instruction ? s.message : s.endpoint}</span>
        </td>
        <td className="py-2 pr-3">
          <Badge tone={tone(s.status)}>{instruction && s.confirmed ? t('actions.runPanel.confirmed') : (statusLabel[s.status] ?? s.status)}</Badge>
        </td>
        <td className="py-2 pr-3 tabular">{s.calls}</td>
        <td className="py-2 pr-3 tabular">{s.duration_ms < 1000 ? t('actions.runPanel.durationMsMs', { duration_ms: s.duration_ms }) : `${(s.duration_ms / 1000).toFixed(1)} s`}</td>
        <td className="py-2 text-xs">
          {s.error && <span className={instruction ? 'text-muted' : 'text-red-600 dark:text-red-400'}>{s.error}</span>}
          {!s.error && s.outputs.length > 0 && <span className="text-muted">{t('actions.runPanel.lengthFileValue', { length: s.outputs.length, value: s.outputs.length === 1 ? '' : 's' })}</span>}
          {s.data !== undefined && (
            <button type="button" className="ml-2 font-medium text-brand-600 hover:underline dark:text-brand-300" onClick={() => setOpen(!open)}>
              {open ? t('actions.runPanel.hideReport') : t('actions.runPanel.report')}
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

// ---- running from the viewer ----------------------------------------------------------------------

export interface ViewerRunProps {
  action: ActionDef & { id: string }
  fileId: string
  onOutputs: (outs: FileOut[]) => void
  onClose: () => void
}

/** Prompt (if needed), run on one file, pause at instructions, then hand the PDF outputs to the viewer. */
export function ViewerActionRun({ action, fileId, onOutputs, onClose }: ViewerRunProps) {
  const t = useT()
  const prompts = promptSteps(action)
  const catalog = useCatalogFor(action)
  const [asking, setAsking] = useState(prompts.length > 0)
  const [answers, setAnswers] = useState<Overrides>(() => initialAnswers(action))
  const [dialogOpen, setDialogOpen] = useState(true)
  const started = useRef(false)
  const runner = useActionRunner({
    onPaused: () => setDialogOpen(true),
    onFinished: (res) => {
      const pdfs = res.outputs.filter(isPdf)
      if (pdfs.length) onOutputs(pdfs)
      else if (res.outputs.length) toast.info(t('actions.runPanel.theActionProducedNoPdf'), t('actions.runPanel.openTheActionWizardTo'))
      onClose()
    },
  })

  const start = (overrides?: Overrides) => {
    started.current = true
    setAsking(false)
    void runner.run(() => runSaved(action.id, [fileId], overrides, hasInstructions(action)))
  }
  useEffect(() => {
    if (!prompts.length && !started.current) start()
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])
  const active = useRef(false)
  useEffect(() => {
    if (runner.phase === 'running' || runner.phase === 'uploading' || runner.phase === 'paused') active.current = true
    if (runner.phase === 'error' && runner.error) {
      toast.error(translate('actions.runPanel.nameFailed', { name: action.name }), runner.error)
      onClose()
    } else if (runner.phase === 'idle' && active.current) onClose() // stopped, or an upgrade prompt took over
  }, [runner.phase, runner.error, action.name, onClose])

  if (asking) {
    return (
      <Dialog open onClose={onClose} title={t('actions.runPanel.runName', { name: action.name })} description={t('actions.runPanel.theseStepsAskForTheir')} size="lg">
        <div className="max-h-[60vh] space-y-4 overflow-y-auto pr-1">
          <PromptForm action={action} catalog={catalog} values={answers} onChange={setAnswers} />
        </div>
        <div className="mt-4 flex justify-end gap-2">
          <Button variant="ghost" onClick={onClose}>
            {t('common.cancel')}
          </Button>
          <Button leftIcon={<Play />} onClick={() => start(answers)} disabled={catalog === null} data-autofocus>
            {t('common.run')}
          </Button>
        </div>
      </Dialog>
    )
  }
  return (
    <>
      {(runner.busy || runner.phase === 'paused') && (
        <div role="status" aria-live="polite" className="fixed right-4 bottom-4 z-50 w-[min(22rem,calc(100vw-2rem))] rounded-2xl border border-border bg-surface p-3 text-fg shadow-lg">
          <div className="mb-2 flex items-center gap-2 text-sm font-medium">
            <Play size={14} aria-hidden="true" />
            <span className="min-w-0 flex-1 truncate">{action.name}</span>
            {runner.phase === 'paused' && (
              <Button size="xs" variant="secondary" onClick={() => setDialogOpen(true)}>
                {t('common.review')}
              </Button>
            )}
          </div>
          <ProgressBar value={runner.progress} label={t('actions.runPanel.actionProgress')} />
          <p className="mt-1 truncate text-xs text-muted">{runner.phase === 'paused' ? t('actions.runPanel.waitingForYouToContinue') : runner.message}</p>
        </div>
      )}
      {runner.paused && (
        <InstructionDialog
          external
          data={runner.paused}
          open={runner.phase === 'paused' && dialogOpen}
          onHide={() => setDialogOpen(false)}
          onContinue={() => void runner.proceed()}
          onStop={() => void runner.stop()}
        />
      )}
    </>
  )
}
