/**
 * Messages between the page and the sandbox worker (sandbox.worker.ts). Only plain JSON data
 * crosses the boundary: the worker never touches the DOM, the network or the viewer store.
 */

export type JsFieldType = 'text' | 'checkbox' | 'radio' | 'combobox' | 'listbox' | 'button' | 'signature' | 'other'

/** One field as the Acrobat object model sees it (this.getField(name)). */
export interface FieldSnap {
  type: JsFieldType
  /** Text: string; check box: boolean; radio: the chosen export value or ''; multi-select list: string[]. */
  value: string | boolean | string[]
  defaultValue: string
  readonly: boolean
  required: boolean
  /** display.visible = 0, hidden = 1, noPrint = 2, noView = 3. */
  display: number
  exportValue: string
  options: { value: string; label: string }[]
  /** 1-based page. */
  page: number
  rect: number[]
  tooltip: string
  caption: string
  multiline: boolean
  maxLen: number | null
  textColor: unknown[] | null
  fillColor: unknown[] | null
  borderColor: unknown[] | null
}

export interface DocSnap {
  numPages: number
  /** 0-based current page (Acrobat's this.pageNum). */
  pageNum: number
  fileName: string
  info: Record<string, string>
}

export type JsEventName =
  | 'Keystroke'
  | 'Format'
  | 'Validate'
  | 'Calculate'
  | 'Mouse Up'
  | 'Mouse Down'
  | 'Mouse Enter'
  | 'Mouse Exit'
  | 'Focus'
  | 'Blur'
  | 'Open'
  | 'Close'
  | 'Init'
  | 'WillClose'
  | 'WillSave'
  | 'DidSave'
  | 'WillPrint'
  | 'DidPrint'
  | 'Exec'

export interface JsEventInput {
  name: JsEventName
  /** 'Field' | 'Page' | 'Doc' | 'Console' (Acrobat's event.type). */
  type: 'Field' | 'Page' | 'Doc' | 'Console' | 'App'
  target?: string | null
  value?: string | boolean | string[]
  change?: string
  willCommit?: boolean
  selStart?: number
  selEnd?: number
  shift?: boolean
  modifier?: boolean
  commitKey?: number
}

/** Where a script lives; also the breakpoint namespace ("field:Total:Validate", "doc:helpers"...). */
export interface ScriptRef {
  key: string
  code: string
  label: string
}

export interface DebugConfig {
  /** Script key -> 1-based lines with a breakpoint. */
  breakpoints: Record<string, number[]>
  watches: string[]
  /** Pause on the first line (step into the event). */
  breakOnStart: boolean
}

export interface RunRequest {
  type: 'run'
  id: number
  script: ScriptRef
  /** Document-level scripts run in the global scope so their functions stay defined. */
  scope: 'global' | 'function'
  event: JsEventInput
  fields: Record<string, FieldSnap>
  doc: DocSnap
  debug: DebugConfig | null
  /** Console REPL: return a printable form of the result. */
  repl?: boolean
}

export type JsEffect =
  | { type: 'reset'; fields: string[] | null }
  | { type: 'submit'; url: string; format: 'fdf' | 'xfdf' | 'html' | 'pdf'; fields: string[] | null }
  | { type: 'goto'; page: number }
  | { type: 'print' }
  | { type: 'focus'; field: string }
  | { type: 'calculate' }

export interface FieldPropPatch {
  readonly?: boolean
  required?: boolean
  display?: number
  textColor?: unknown[]
  fillColor?: unknown[]
  borderColor?: unknown[]
  tooltip?: string
  caption?: string
  options?: { value: string; label: string }[]
}

export interface RunResult {
  ok: boolean
  rc: boolean
  value: string
  change: string
  selStart?: number
  selEnd?: number
  changes: { values: Record<string, string | boolean | string[]>; props: Record<string, FieldPropPatch> }
  effects: JsEffect[]
  error?: { kind: 'error' | 'timeout' | 'memory' | 'stopped' | 'internal'; message: string; line?: number }
  /** REPL: printable result. */
  output?: string
  ms: number
}

export interface PauseInfo {
  key: string
  line: number
  depth: number
  event: Record<string, string>
  globals: Record<string, string>
  watches: { expr: string; value: string }[]
}

export type DialogRequest =
  | { kind: 'alert'; msg: string; title: string; icon: number; type: number }
  | { kind: 'response'; question: string; title: string; default: string; password: boolean; label: string }
  | { kind: 'launch'; url: string }
  | { kind: 'pause'; info: PauseInfo }

export type DebugCommand = 'continue' | 'step' | 'over' | 'stop'

export type ToWorker =
  | RunRequest
  | { type: 'reply'; reqId: number; value: unknown }
  | { type: 'reset' }

export type FromWorker =
  | { type: 'ready' }
  | { type: 'fatal'; message: string }
  | { type: 'result'; id: number; result: RunResult }
  | { type: 'console'; text: string; level: 'log' | 'warn' | 'error' | 'info' }
  | { type: 'console-ctl'; action: 'show' | 'hide' | 'clear' }
  | { type: 'request'; reqId: number; request: DialogRequest }
