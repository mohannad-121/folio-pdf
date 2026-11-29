/** Types and calls for the Action Wizard API (backend/app/tools/actions.py). */
import { getJob, getJson, sendJson, type JobOut, type ToolResult } from '../../../lib/api'

export type InputMode = 'each' | 'all'

export interface Step {
  endpoint: string
  options: Record<string, unknown>
  input_mode: InputMode
  stop_on_error: boolean
  label?: string | null
  enabled: boolean
}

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

export interface SavedAction extends ActionDef {
  id: string
  source: string | null
  created: string | null
  updated: string | null
  warnings: string[]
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
  mode: InputMode
  status: 'pass' | 'fail' | 'partial' | 'skipped'
  duration_ms: number
  calls: number
  outputs: string[]
  error: string | null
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
  status: 'pass' | 'fail' | 'partial'
  files_in: number
  files_out: number
  duration_ms: number
  zipped: boolean
  steps: StepResult[]
  per_file: PerFile[]
}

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
export const getCatalog = () => getJson<{ steps: CatalogEntry[] }>('/api/actions/catalog').then((r) => r.steps)
export const getSamples = () => getJson<{ samples: Sample[] }>('/api/actions/samples').then((r) => r.samples)
export const createAction = (a: ActionDef) => sendJson<SavedAction>('POST', '/api/actions', a)
export const updateAction = (id: string, a: ActionDef) => sendJson<SavedAction>('PUT', `/api/actions/${id}`, a)
export const deleteAction = (id: string) => sendJson<{ deleted: string }>('DELETE', `/api/actions/${id}`)
export const duplicateAction = (id: string) => sendJson<SavedAction>('POST', `/api/actions/${id}/duplicate`)
export const installSample = (id: string) => sendJson<SavedAction>('POST', `/api/actions/samples/${id}/install`)
export const importActions = (jsonFileId: string) =>
  sendJson<{ imported: SavedAction[]; count: number }>('POST', '/api/actions/import', { json_file_id: jsonFileId })

export const runSaved = (id: string, fileIds: string[], overrides?: Record<number, Record<string, unknown>>) =>
  sendJson<JobOut>('POST', `/api/actions/${id}/run`, { file_ids: fileIds, overrides: overrides ?? {} })
export const runAdhoc = (a: ActionDef, fileIds: string[]) =>
  sendJson<JobOut>('POST', '/api/actions/run-adhoc', { file_ids: fileIds, steps: a.steps, name: a.name || 'action', output: a.output })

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
  if (j.state === 'error') throw new Error(j.error ?? 'The action failed')
  onProgress(1, 'Done')
  return j.result as ToolResult
}

/** A step as the API expects it (drops empty option values the user cleared). */
export function cleanStep(s: Step): Step {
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
