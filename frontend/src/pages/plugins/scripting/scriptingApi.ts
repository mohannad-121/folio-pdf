/** Typed client for /api/scripting (backend/app/tools/scripting.py). */
import { ApiError, getJson, postJson, runTool, type ToolResult } from '../../../lib/api'
import { translate } from '../../../lib/i18n'

export function errorMessage(e: unknown): string {
  if (e instanceof ApiError || e instanceof Error) return e.message
  return String(e)
}

export interface ActionRow {
  type: string
  target?: string
  code: string | null
  event?: string
  name?: string
  field?: string
  page?: number | null
  trigger?: string
  calc_order?: number | null
}

export interface Risk {
  location: string
  check: string
  severity: 'info' | 'low' | 'medium' | 'high'
  status: string
  detail: string
  line?: number | null
}

export interface Inventory {
  file_id: string
  name: string
  page_count: number
  risk_level: 'none' | 'low' | 'medium' | 'high' | string
  javascript_count: number
  open_action: (ActionRow & { chain?: ActionRow[] }) | null
  document_scripts: { name: string; type: string; length: number; syntax: string; code: string }[]
  document_actions: ActionRow[]
  page_actions: ActionRow[]
  field_actions: ActionRow[]
  calc_order: string[]
  risks: Risk[]
  xfa_scripts: number
}

export interface FormField {
  name: string
  type: string
  page: number
}

export interface LintProblem {
  line: number
  col: number
  severity: 'error' | 'warning' | 'info'
  message: string
}

export interface Snippet {
  id: string
  name: string
  attach_to: string
  description: string
  code: string
}

export const DOC_EVENTS = [
  { value: 'will-close', get label() { return translate('scripting.scriptingApi.documentWillClose') } },
  { value: 'will-save', get label() { return translate('scripting.scriptingApi.documentWillSave') } },
  { value: 'did-save', get label() { return translate('scripting.scriptingApi.documentDidSave') } },
  { value: 'will-print', get label() { return translate('scripting.scriptingApi.documentWillPrint') } },
  { value: 'did-print', get label() { return translate('scripting.scriptingApi.documentDidPrint') } },
] as const
export type DocEvent = (typeof DOC_EVENTS)[number]['value']

export const FIELD_EVENTS = [
  { value: 'keystroke', get label() { return translate('scripting.scriptingApi.keystroke') } },
  { value: 'format', get label() { return translate('common.format') } },
  { value: 'validate', get label() { return translate('scripting.scriptingApi.validate') } },
  { value: 'calculate', get label() { return translate('scripting.scriptingApi.calculate') } },
  { value: 'mouse-up', get label() { return translate('scripting.scriptingApi.mouseUp') } },
  { value: 'mouse-down', get label() { return translate('scripting.scriptingApi.mouseDown') } },
  { value: 'mouse-enter', get label() { return translate('scripting.scriptingApi.mouseEnter') } },
  { value: 'mouse-exit', get label() { return translate('scripting.scriptingApi.mouseExit') } },
  { value: 'focus', get label() { return translate('scripting.scriptingApi.onFocus') } },
  { value: 'blur', get label() { return translate('scripting.scriptingApi.onBlur') } },
] as const
export type FieldEvent = (typeof FIELD_EVENTS)[number]['value']

/** What one node of the script tree edits. */
export type ScriptTarget =
  | { kind: 'doc'; name: string }
  | { kind: 'open' }
  | { kind: 'doc-event'; event: DocEvent }
  | { kind: 'page'; page: number; event: 'open' | 'close' }
  | { kind: 'field'; field: string; event: FieldEvent }

export function targetKey(t: ScriptTarget): string {
  switch (t.kind) {
    case 'doc':
      return `doc:${t.name}`
    case 'open':
      return 'open'
    case 'doc-event':
      return `doc-event:${t.event}`
    case 'page':
      return `page:${t.page}:${t.event}`
    case 'field':
      return `field:${t.field}:${t.event}`
  }
}

export function getInventory(fileId: string): Promise<Inventory> {
  return getJson<Inventory>(`/api/scripting/${encodeURIComponent(fileId)}`)
}

export async function getFormFields(fileId: string): Promise<FormField[]> {
  const r = await getJson<{ fields: FormField[] }>(`/api/forms/fields/${encodeURIComponent(fileId)}`)
  const seen = new Set<string>()
  return r.fields.filter((f) => (seen.has(f.name) ? false : (seen.add(f.name), true)))
}

export async function getSnippets(): Promise<Snippet[]> {
  return (await getJson<{ snippets: Snippet[] }>('/api/scripting/snippets')).snippets
}

export async function lint(code: string, fileId: string | null): Promise<LintProblem[]> {
  const r = await postJson<ToolResult>('/api/scripting/lint', { code, file_id: fileId })
  return ((r.data as { problems?: LintProblem[] }).problems ?? []).map((p) => ({ ...p, col: p.col ?? 1 }))
}

/** The current code of a target (a chain of JavaScript actions is shown joined). */
export function codeOf(inv: Inventory, t: ScriptTarget): { code: string; rows: number; exists: boolean } {
  const join = (rows: ActionRow[]) => {
    const js = rows.filter((r) => r.code)
    return { code: js.map((r) => r.code).join('\n'), rows: rows.length, exists: rows.length > 0 }
  }
  switch (t.kind) {
    case 'doc': {
      const s = inv.document_scripts.find((x) => x.name === t.name)
      return { code: s?.code ?? '', rows: s ? 1 : 0, exists: !!s }
    }
    case 'open': {
      const oa = inv.open_action
      if (!oa) return { code: '', rows: 0, exists: false }
      return join(oa.chain ?? [oa])
    }
    case 'doc-event':
      return join(inv.document_actions.filter((r) => r.event === t.event))
    case 'page':
      return join(inv.page_actions.filter((r) => r.page === t.page && r.event === t.event))
    case 'field':
      return join(inv.field_actions.filter((r) => r.field === t.field && r.event === t.event))
  }
}

/** Save a script through the fine-grained endpoints; resolves with the new file id. */
export async function saveScript(fileId: string, t: ScriptTarget, code: string): Promise<ToolResult> {
  switch (t.kind) {
    case 'doc':
      return runTool('/api/scripting/document', { file_id: fileId, scripts: { [t.name]: code } })
    case 'open':
      return runTool('/api/scripting/open-action', { file_id: fileId, js: code })
    case 'doc-event':
      return runTool('/api/scripting/document-actions', { file_id: fileId, event: t.event, js: code, mode: 'replace' })
    case 'page':
      return runTool('/api/scripting/page-actions', { file_id: fileId, page: t.page, event: t.event, js: code, mode: 'replace' })
    case 'field':
      return runTool('/api/scripting/field-actions', { file_id: fileId, field: t.field, event: t.event, js: code, mode: 'replace' })
  }
}

export async function removeScript(fileId: string, t: ScriptTarget): Promise<ToolResult> {
  switch (t.kind) {
    case 'doc':
      return runTool('/api/scripting/document/remove', { file_id: fileId, names: [t.name] })
    case 'open':
      return runTool('/api/scripting/open-action/remove', { file_id: fileId })
    case 'doc-event':
      return runTool('/api/scripting/document-actions/remove', { file_id: fileId, event: t.event })
    case 'page':
      return runTool('/api/scripting/page-actions/remove', { file_id: fileId, pages: String(t.page), event: t.event })
    case 'field':
      return runTool('/api/scripting/field-actions/remove', { file_id: fileId, field: t.field, event: t.event })
  }
}

export function saveCalcOrder(fileId: string, order: string[]): Promise<ToolResult> {
  return runTool('/api/scripting/calc-order', { file_id: fileId, order })
}
