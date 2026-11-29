/**
 * UI state of the JavaScript runtime: per-document status, field overrides that scripts made
 * (display, readonly, required, colours, custom-format text), the console log and the debugger
 * (breakpoints, watches, the current pause). Kept outside the viewer store so the runtime never
 * creates undo steps for anything but field values.
 */
import { create } from 'zustand'
import type { DebugCommand, FieldPropPatch, PauseInfo } from './protocol'

export interface ConsoleLine {
  id: number
  level: 'log' | 'warn' | 'error' | 'info' | 'input' | 'result'
  text: string
  at: number
  /** Script key the line came from (errors). */
  source?: string
}

export interface JsDocState {
  status: 'off' | 'loading' | 'ready' | 'error'
  error: string | null
  /** Script-made property changes by field name. */
  props: Record<string, FieldPropPatch>
  /** Text a custom Format script produced, by field name. */
  display: Record<string, string>
}

export interface PausedState extends PauseInfo {
  reqId: number
  fileId: string
}

interface JsUiState {
  docs: Record<string, JsDocState>
  console: ConsoleLine[]
  consoleOpen: boolean
  paused: PausedState | null
  /** Script key -> lines. */
  breakpoints: Record<string, number[]>
  watches: string[]
  /** Instrument scripts and honour breakpoints. */
  debugEnabled: boolean
  /** Pause at the first line of the next event. */
  breakNext: boolean
  /** Script keys known to have run (for the debugger's script list). */
  seen: Record<string, { label: string; code: string }>
}

let nextLine = 1
const MAX_LINES = 1000
let resume: ((cmd: DebugCommand) => void) | null = null

export const useJsUi = create<JsUiState>()(() => ({
  docs: {},
  console: [],
  consoleOpen: false,
  paused: null,
  breakpoints: {},
  watches: [],
  debugEnabled: false,
  breakNext: false,
  seen: {},
}))

const EMPTY_DOC: JsDocState = { status: 'off', error: null, props: {}, display: {} }

export function docState(fileId: string | null): JsDocState {
  return (fileId && useJsUi.getState().docs[fileId]) || EMPTY_DOC
}

export function useJsDoc(fileId: string | null): JsDocState {
  return useJsUi((s) => (fileId && s.docs[fileId]) || EMPTY_DOC)
}

export function patchDoc(fileId: string, patch: Partial<JsDocState>): void {
  useJsUi.setState((s) => ({ docs: { ...s.docs, [fileId]: { ...(s.docs[fileId] ?? EMPTY_DOC), ...patch } } }))
}

export function applyProps(fileId: string, props: Record<string, FieldPropPatch>): void {
  if (!Object.keys(props).length) return
  const cur = docState(fileId).props
  const next = { ...cur }
  for (const [k, v] of Object.entries(props)) next[k] = { ...(cur[k] ?? {}), ...v }
  patchDoc(fileId, { props: next })
}

export function applyDisplay(fileId: string, display: Record<string, string>): void {
  if (!Object.keys(display).length) return
  patchDoc(fileId, { display: { ...docState(fileId).display, ...display } })
}

export function forgetDoc(fileId: string): void {
  useJsUi.setState((s) => {
    const docs = { ...s.docs }
    delete docs[fileId]
    return { docs }
  })
}

export function log(level: ConsoleLine['level'], text: string, source?: string): void {
  useJsUi.setState((s) => {
    const line: ConsoleLine = { id: nextLine++, level, text, at: Date.now(), source }
    const lines = s.console.length >= MAX_LINES ? s.console.slice(-MAX_LINES + 1) : s.console.slice()
    lines.push(line)
    return { console: lines }
  })
}

export function clearConsole(): void {
  useJsUi.setState({ console: [] })
}

export function setConsoleOpen(open: boolean): void {
  useJsUi.setState({ consoleOpen: open })
}

export function toggleBreakpoint(key: string, line: number): void {
  useJsUi.setState((s) => {
    const cur = s.breakpoints[key] ?? []
    const next = cur.includes(line) ? cur.filter((l) => l !== line) : [...cur, line].sort((a, b) => a - b)
    const bps = { ...s.breakpoints, [key]: next }
    if (!next.length) delete bps[key]
    return { breakpoints: bps }
  })
}

export function noteScript(key: string, label: string, code: string): void {
  const cur = useJsUi.getState().seen[key]
  if (cur && cur.code === code) return
  useJsUi.setState((s) => ({ seen: { ...s.seen, [key]: { label, code } } }))
}

/** Called by the runtime when the worker pauses; resolves with the user's command. */
export function waitForDebugCommand(p: PausedState): Promise<DebugCommand> {
  resume?.('continue')
  useJsUi.setState({ paused: p, consoleOpen: true })
  return new Promise((resolve) => {
    resume = (cmd) => {
      resume = null
      useJsUi.setState({ paused: null })
      resolve(cmd)
    }
  })
}

export function debugCommand(cmd: DebugCommand): void {
  resume?.(cmd)
}
