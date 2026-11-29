/** Types and calls for the Action Wizard API (backend/app/tools/actions.py). */
import { useEffect, useRef, useState } from 'react'
import { getJob, getJson, sendJson, type FileOut, type JobOut, type ToolResult } from '../../../lib/api'
import { handleGatingError } from '../../../lib/upgrade'
import { toast } from '../../../components/ui'
import { translate, useT } from '../../../lib/i18n'

export type InputMode = 'each' | 'all'
export type StepKind = 'tool' | 'instruction'

export interface Step {
  /** 'instruction' steps show `message` and pause a run until the person continues. */
  kind?: StepKind
  endpoint: string
  options: Record<string, unknown>
  input_mode: InputMode
  stop_on_error: boolean
  label?: string | null
  enabled: boolean
  /** Ask for this step's options before every run (pre-filled with the saved ones). */
  prompt_user?: boolean
  message?: string
}

export const isInstruction = (s: Pick<Step, 'kind'>) => s.kind === 'instruction'

export interface OutputSpec {
  naming: string
  zip: boolean
  zip_name: string
}

export interface ActionDef {
  name: string
  description: string
  steps: Step[]
  output: OutputSpec
}

export interface SharedInfo {
  org_id: string
  org_name: string
  shared_by: string
  label: string | null
}

export interface SavedAction extends ActionDef {
  id: string
  source: string | null
  created: string | null
  updated: string | null
  warnings: string[]
  /** Set for an action shared with one of your organizations (read-only). */
  shared?: SharedInfo | null
  read_only?: boolean
}

export type FieldKind = 'string' | 'integer' | 'number' | 'boolean' | 'enum' | 'file' | 'json'

export interface CatalogField {
  name: string
  title: string
  kind: FieldKind
  required: boolean
  nullable: boolean
  default?: unknown
  description?: string
  options?: (string | number | boolean | null)[]
  minimum?: number
  maximum?: number
  exclusiveMinimum?: number
  exclusiveMaximum?: number
  minLength?: number
  maxLength?: number
  schema?: unknown
}

export interface CatalogEntry {
  endpoint: string
  area: string
  tool_id: string | null
  label: string
  summary: string
  description: string
  tier: string | null
  accepts: { single: boolean; multiple: boolean }
  input_modes: InputMode[]
  async: boolean
  fields: CatalogField[]
  required: string[]
}

export interface SampleStep extends Step {
  available: boolean
}

export interface Sample {
  id: string
  name: string
  description: string
  steps: SampleStep[]
  output: OutputSpec
  available: boolean
}

export interface StepResult {
  index: number
  step: string
  endpoint: string
  kind?: StepKind
  mode: InputMode
  status: 'pass' | 'fail' | 'partial' | 'skipped' | 'paused'
  duration_ms: number
  calls: number
  outputs: string[]
  error: string | null
  message?: string
  confirmed?: boolean
  data?: unknown
}

export interface PerFile {
  source: string
  status: 'pass' | 'fail' | 'partial'
  outputs: string[]
  error: string | null
}

export interface RunData {
  action: string
  status: 'pass' | 'fail' | 'partial' | 'paused'
  files_in: number
  files_out: number
  duration_ms: number
  zipped: boolean
  steps: StepResult[]
  per_file: PerFile[]
  // set while a step-wise run waits at an instruction step
  paused_at?: number
  step_number?: number
  step_count?: number
  label?: string
  instruction?: string
  resume_token?: string
  current?: FileOut[]
}

export type Overrides = Record<number, Record<string, unknown>>

export interface WatchFolder {
  id: string
  origin: 'env' | 'db'
  path: string
  action_id: string
  output_path: string
  pattern: string
  delete_source: boolean
  poll_seconds: number
  enabled: boolean
  pending?: number
  processed?: number
  error?: string | null
}

export interface WatchEvent {
  time: string
  folder_id: string
  folder: string
  file: string | null
  status: string
  outputs?: string[]
  duration_ms?: number
  error?: string | null
}

export interface WatchStatus {
  enabled: boolean
  poller_running: boolean
  source: 'env' | 'db'
  runtime_config: boolean
  runtime_config_reason: string | null
  settings_error: string | null
  log_path: string
  folders: WatchFolder[]
  events: WatchEvent[]
}

export interface WatchFolderIn {
  path: string
  action_id: string
  output_path: string
  pattern: string
  delete_source: boolean
  poll_seconds: number
  enabled: boolean
}

export const emptyOutput = (): OutputSpec => ({ naming: '{name}_{action}', zip: false, zip_name: '{action}' })

export const newStep = (entry: CatalogEntry): Step => ({
  endpoint: entry.endpoint,
  options: {},
  input_mode: entry.accepts.single ? 'each' : 'all',
  stop_on_error: true,
  label: null,
  enabled: true,
})

export const listActions = () => getJson<{ actions: SavedAction[] }>('/api/actions').then((r) => r.actions)
export const getAction = (id: string) => getJson<SavedAction>(`/api/actions/${id}`)
export const newInstruction = (): Step => ({ kind: 'instruction', endpoint: '', options: {}, input_mode: 'each', stop_on_error: true, label: null, enabled: true, prompt_user: false, message: '' })
export const getCatalog = () => getJson<{ steps: CatalogEntry[] }>('/api/actions/catalog').then((r) => r.steps)
export const getSamples = () => getJson<{ samples: Sample[] }>('/api/actions/samples').then((r) => r.samples)
export const createAction = (a: ActionDef) => sendJson<SavedAction>('POST', '/api/actions', a)
export const updateAction = (id: string, a: ActionDef) => sendJson<SavedAction>('PUT', `/api/actions/${id}`, a)
export const deleteAction = (id: string) => sendJson<{ deleted: string }>('DELETE', `/api/actions/${id}`)
export const duplicateAction = (id: string) => sendJson<SavedAction>('POST', `/api/actions/${id}/duplicate`)
export const installSample = (id: string) => sendJson<SavedAction>('POST', `/api/actions/samples/${id}/install`)
export const importActions = (jsonFileId: string) =>
  sendJson<{ imported: SavedAction[]; count: number }>('POST', '/api/actions/import', { json_file_id: jsonFileId })

export const runSaved = (id: string, fileIds: string[], overrides?: Overrides, pause = false) =>
  sendJson<JobOut>('POST', `/api/actions/${id}/run`, { file_ids: fileIds, overrides: overrides ?? {}, pause_at_instructions: pause })
export const runAdhoc = (a: ActionDef, fileIds: string[], overrides?: Overrides, pause = false) =>
  sendJson<JobOut>('POST', '/api/actions/run-adhoc', { file_ids: fileIds, steps: a.steps, name: a.name || 'action', output: a.output, overrides: overrides ?? {}, pause_at_instructions: pause })
/** Continue a step-wise run past the instruction it is waiting at. */
export const resumeRun = (token: string) => sendJson<JobOut>('POST', '/api/actions/runs/resume', { resume_token: token })
export const discardRun = (token: string) => sendJson<{ discarded: boolean }>('POST', '/api/actions/runs/discard', { resume_token: token })

/** Steps that ask for their options before a run, with their 0-based index. */
export const promptSteps = (a: ActionDef) => a.steps.map((s, index) => ({ s, index })).filter(({ s }) => s.enabled && !isInstruction(s) && s.prompt_user)
export const hasInstructions = (a: ActionDef) => a.steps.some((s) => s.enabled && isInstruction(s))

export const getWatchStatus = () => getJson<WatchStatus>('/api/actions/watch/status')
export const createWatchFolder = (f: WatchFolderIn) => sendJson<WatchFolder>('POST', '/api/actions/watch/folders', f)
export const updateWatchFolder = (id: string, f: WatchFolderIn) => sendJson<WatchFolder>('PUT', `/api/actions/watch/folders/${id}`, f)
export const deleteWatchFolder = (id: string) => sendJson<{ deleted: string }>('DELETE', `/api/actions/watch/folders/${id}`)
export const scanNow = () => sendJson<{ scanned: number; events: WatchEvent[] }>('POST', '/api/actions/watch/scan')

/** Poll a job until it finishes. Resolves with the result, rejects with the job error. */
export async function waitForJob(job: JobOut, onProgress: (frac: number, message: string) => void, signal?: { cancelled: boolean }): Promise<ToolResult> {
  let j = job
  while (j.state === 'queued' || j.state === 'running') {
    onProgress(j.progress, j.message)
    await new Promise((r) => setTimeout(r, 500))
    if (signal?.cancelled) throw new Error('cancelled')
    j = await getJob(j.job_id)
  }
  if (j.state === 'error') throw new Error(j.error ?? translate('actions.api.theActionFailed'))
  onProgress(1, 'Done')
  return j.result as ToolResult
}

/** A step as the API expects it (drops empty option values the user cleared). */
export function cleanStep(s: Step): Step {
  if (isInstruction(s)) return { ...s, endpoint: '', options: {}, prompt_user: false, message: (s.message ?? '').trim(), label: s.label?.trim() ? s.label.trim() : null }
  const options: Record<string, unknown> = {}
  for (const [k, v] of Object.entries(s.options)) {
    if (v === undefined || v === '') continue
    options[k] = v
  }
  return { ...s, options, label: s.label?.trim() ? s.label.trim() : null }
}

export function cleanAction(a: ActionDef): ActionDef {
  return { ...a, name: a.name.trim(), steps: a.steps.map(cleanStep) }
}

export function areaLabel(area: string): string {
  return area.replace(/[-_]/g, ' ').replace(/\b\w/g, (c) => c.toUpperCase())
}

/** Pre-filled answers for every prompt step (its saved options). */
export function initialAnswers(action: ActionDef): Overrides {
  const out: Overrides = {}
  for (const { s, index } of promptSteps(action)) out[index] = { ...s.options }
  return out
}

// ---- the run loop (shared by the Action Wizard page and the viewer's "Run action" menu) ------------

export type RunPhase = 'idle' | 'uploading' | 'running' | 'paused' | 'done' | 'error'

interface RunnerEvents {
  onFinished?: (res: ToolResult) => void
  onPaused?: (data: RunData) => void
}

/** Start a run, follow its job, stop at instruction steps (continue / stop) and keep the result. */
export function useActionRunner(events: RunnerEvents = {}) {
  const t = useT()
  const [phase, setPhase] = useState<RunPhase>('idle')
  const [progress, setProgress] = useState(0)
  const [message, setMessage] = useState('')
  const [result, setResult] = useState<ToolResult | null>(null)
  const [paused, setPaused] = useState<RunData | null>(null)
  const [error, setError] = useState<string | null>(null)
  const cancel = useRef({ cancelled: false })
  const handlers = useRef(events)
  useEffect(() => {
    handlers.current = events
  })
  useEffect(() => () => void (cancel.current.cancelled = true), [])

  const fail = (e: unknown) => {
    if (cancel.current.cancelled) return
    if (handleGatingError(e)) {
      setPhase('idle')
      return
    }
    setError(e instanceof Error ? e.message : String(e))
    setPhase('error')
  }

  const follow = async (job: JobOut, base: number) => {
    setPhase('running')
    const res = await waitForJob(
      job,
      (f, m) => {
        setProgress(base + f * (1 - base))
        if (m) setMessage(m)
      },
      cancel.current,
    )
    const data = res.data as unknown as RunData
    if (data.status === 'paused') {
      setPaused(data)
      setPhase('paused')
      setProgress(((data.step_number ?? 1) - 1) / Math.max(1, data.step_count ?? 1))
      handlers.current.onPaused?.(data)
      return
    }
    setResult(res)
    setPhase('done')
    if (data.status === 'pass') toast.success(t('actions.api.actionFinished'), t('actions.api.lengthFileValueReady', { length: res.outputs.length, value: res.outputs.length === 1 ? '' : 's' }))
    else toast.error(data.status === 'fail' ? t('actions.api.actionFailed') : t('actions.api.actionFinishedWithErrors'))
    handlers.current.onFinished?.(res)
  }

  /** `start` returns the run's job; it may upload first and report through its callback (`uploadShare` of the bar). */
  const run = async (start: (onUpload: (f: number) => void) => Promise<JobOut>, uploadShare = 0) => {
    cancel.current = { cancelled: false }
    setResult(null)
    setPaused(null)
    setError(null)
    setProgress(0)
    setPhase(uploadShare ? 'uploading' : 'running')
    setMessage(uploadShare ? t('actions.api.uploadingFiles') : t('common.starting'))
    try {
      const job = await start((f) => setProgress(f * uploadShare))
      await follow(job, uploadShare)
    } catch (e) {
      fail(e)
    }
  }

  const proceed = async () => {
    const token = paused?.resume_token
    if (!token) return
    const base = progress
    setPaused(null)
    setPhase('running')
    setMessage(t('actions.api.continuing'))
    try {
      await follow(await resumeRun(token), base)
    } catch (e) {
      fail(e)
    }
  }

  const stop = async () => {
    const token = paused?.resume_token
    setPaused(null)
    setPhase('idle')
    if (token) await discardRun(token).catch(() => undefined)
    toast.info(t('actions.api.actionStopped'), t('actions.api.theRemainingStepsWereNot'))
  }

  return { phase, progress, message, result, paused, error, run, proceed, stop, busy: phase === 'uploading' || phase === 'running' }
}
