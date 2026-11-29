/**
 * The PDF JavaScript sandbox: QuickJS (compiled to WebAssembly, asyncify build) in a dedicated
 * Web Worker. Document code never runs on the page and never sees the DOM, the network or the
 * viewer: it only gets the Acrobat object model from acroApi.ts, whose `__host` functions post
 * messages back to the page (dialogs, console output) or call pure helpers (AF formats, printf).
 *
 * Limits: a memory cap and a stack cap on the runtime, and an interrupt handler that stops any
 * event after 1 s of CPU time (time spent waiting for a dialog or paused in the debugger does
 * not count). Requests are processed one at a time.
 */
import { newQuickJSAsyncWASMModuleFromVariant, newVariant, type QuickJSAsyncContext, type QuickJSAsyncRuntime, type QuickJSAsyncVariant, type QuickJSHandle } from 'quickjs-emscripten-core'
import { QuickJSAsyncFFI } from '@jitl/quickjs-wasmfile-release-asyncify/ffi'
import moduleLoader from '@jitl/quickjs-wasmfile-release-asyncify/emscripten-module'
import wasmLocation from '@jitl/quickjs-wasmfile-release-asyncify/wasm?url'
import { hostAf, hostPrintd, hostPrintf, hostScand, hostSimple, PRELUDE } from './acroApi'
import { instrument } from './instrument'
import type { DebugCommand, DialogRequest, FromWorker, RunRequest, RunResult, ToWorker } from './protocol'

const scope = self as unknown as { postMessage(msg: unknown): void; onmessage: ((ev: MessageEvent<ToWorker>) => void) | null }

const TIME_LIMIT_MS = 1000
const MEMORY_LIMIT = 64 * 1024 * 1024
const STACK_LIMIT = 1024 * 1024
const STOP = '__folio_stop__'

const variant: QuickJSAsyncVariant = {
  type: 'async',
  importFFI: () => Promise.resolve(QuickJSAsyncFFI as unknown as Awaited<ReturnType<QuickJSAsyncVariant['importFFI']>>),
  importModuleLoader: () => Promise.resolve(moduleLoader as unknown as Awaited<ReturnType<QuickJSAsyncVariant['importModuleLoader']>>),
}

function post(msg: FromWorker): void {
  scope.postMessage(msg)
}

let rt: QuickJSAsyncRuntime | null = null
let ctx: QuickJSAsyncContext | null = null
let deadline = 0
let running = false
let stopping = false

// ---- page requests (dialogs, debugger pauses) --------------------------------------------------

let nextReq = 1
const pending = new Map<number, (v: unknown) => void>()

async function ask(request: DialogRequest): Promise<unknown> {
  const reqId = nextReq++
  const started = Date.now()
  const value = await new Promise<unknown>((resolve) => {
    pending.set(reqId, resolve)
    post({ type: 'request', reqId, request })
  })
  // Waiting for the user does not count against the time limit.
  deadline += Date.now() - started
  // "Stop scripts" in a dialog: interrupt the script as soon as control returns to it.
  if (value && typeof value === 'object' && (value as { __stop?: unknown }).__stop === true) stopping = true
  return value
}

// ---- context setup -----------------------------------------------------------------------------

function str(c: QuickJSAsyncContext, h: QuickJSHandle | undefined): string {
  return h === undefined ? '' : c.getString(h)
}

async function createContext(): Promise<void> {
  const mod = await newQuickJSAsyncWASMModuleFromVariant(newVariant(variant, { wasmLocation }))
  rt = mod.newRuntime()
  rt.setMemoryLimit(MEMORY_LIMIT)
  rt.setMaxStackSize(STACK_LIMIT)
  rt.setInterruptHandler(() => stopping || (running && Date.now() > deadline))
  const c = rt.newContext()
  ctx = c
  const host = c.newObject()
  const fn = (name: string, impl: (...args: QuickJSHandle[]) => QuickJSHandle | undefined) => {
    const h = c.newFunction(name, impl)
    c.setProp(host, name, h)
    h.dispose()
  }
  const asyncFn = (name: string, impl: (...args: QuickJSHandle[]) => Promise<QuickJSHandle | undefined>) => {
    const h = c.newAsyncifiedFunction(name, impl)
    c.setProp(host, name, h)
    h.dispose()
  }
  fn('print', (s) => {
    post({ type: 'console', text: str(c, s).slice(0, 10000), level: 'log' })
    return undefined
  })
  fn('consoleCtl', (a) => {
    const action = str(c, a)
    if (action === 'show' || action === 'hide' || action === 'clear') post({ type: 'console-ctl', action })
    return undefined
  })
  fn('af', (name, args, ev) => {
    try {
      const r = hostAf(str(c, name), JSON.parse(str(c, args)) as unknown[], JSON.parse(str(c, ev)))
      return c.newString(JSON.stringify(r))
    } catch {
      return c.newString('{}')
    }
  })
  fn('simple', (op, vals) => {
    try {
      return c.newString(hostSimple(str(c, op), JSON.parse(str(c, vals)) as unknown[]))
    } catch {
      return c.newString('0')
    }
  })
  fn('printf', (j) => {
    try {
      const o = JSON.parse(str(c, j)) as { fmt: string; args: unknown[] }
      return c.newString(hostPrintf(o.fmt, o.args))
    } catch {
      return c.newString('')
    }
  })
  fn('printd', (j) => {
    try {
      const o = JSON.parse(str(c, j)) as { fmt: unknown; ms: number }
      return c.newString(hostPrintd(o.fmt, o.ms))
    } catch {
      return c.newString('')
    }
  })
  fn('scand', (j) => {
    try {
      const o = JSON.parse(str(c, j)) as { fmt: unknown; text: string }
      return c.newNumber(hostScand(o.fmt, o.text))
    } catch {
      return c.newNumber(-1)
    }
  })
  asyncFn('alert', async (j) => {
    const o = JSON.parse(str(c, j)) as { msg: string; title: string; icon: number; type: number }
    const v = await ask({ kind: 'alert', msg: o.msg.slice(0, 5000), title: o.title.slice(0, 200), icon: o.icon, type: o.type })
    return c.newNumber(typeof v === 'number' ? v : 1)
  })
  asyncFn('response', async (j) => {
    const o = JSON.parse(str(c, j)) as { question: string; title: string; default: string; password: boolean; label: string }
    const v = await ask({ kind: 'response', question: o.question.slice(0, 5000), title: o.title.slice(0, 200), default: o.default.slice(0, 5000), password: o.password, label: o.label.slice(0, 200) })
    return typeof v === 'string' ? c.newString(v) : c.null
  })
  asyncFn('launch', async (u) => {
    await ask({ kind: 'launch', url: str(c, u).slice(0, 4000) })
    return undefined
  })
  asyncFn('pause', async (j) => {
    const v = (await ask({ kind: 'pause', info: JSON.parse(str(c, j)) })) as DebugCommand
    if (v === 'stop') stopping = true
    return c.newString(v)
  })
  c.setProp(c.global, '__host', host)
  host.dispose()
  const r = c.evalCode(PRELUDE, 'prelude.js')
  if (r.error) {
    const err = c.dump(r.error)
    r.error.dispose()
    throw new Error(`Prelude failed: ${JSON.stringify(err)}`)
  }
  r.value.dispose()
}

// ---- running scripts -----------------------------------------------------------------------------

function callGlobal(c: QuickJSAsyncContext, name: string, arg?: string): string {
  const f = c.getProp(c.global, name)
  const a = arg === undefined ? [] : [c.newString(arg)]
  const res = c.callFunction(f, c.global, ...a)
  f.dispose()
  a.forEach((h) => h.dispose())
  if (res.error) {
    const e = c.dump(res.error)
    res.error.dispose()
    throw new Error(typeof e === 'object' && e && 'message' in e ? String((e as { message: unknown }).message) : String(e))
  }
  const out = c.typeof(res.value) === 'string' ? c.getString(res.value) : c.typeof(res.value) === 'boolean' ? String(c.dump(res.value)) : ''
  res.value.dispose()
  return out
}

function describeError(e: unknown, lineOffset: number, file: string): RunResult['error'] {
  if (stopping) return { kind: 'stopped', message: 'The script was stopped' }
  const o = (e && typeof e === 'object' ? e : { message: String(e) }) as { name?: string; message?: string; stack?: string }
  const msg = String(o.message ?? e)
  if (msg.includes(STOP)) return { kind: 'stopped', message: 'Stopped by the debugger' }
  if (/interrupted/i.test(msg)) return { kind: 'timeout', message: `The script ran longer than ${TIME_LIMIT_MS / 1000} s and was stopped` }
  if (/out of memory/i.test(msg)) return { kind: 'memory', message: 'The script ran out of memory and was stopped' }
  // The first stack frame in the script itself (not in the prelude's helpers).
  const frame = (o.stack ?? '').split('\n').find((l) => l.includes(`(${file}:`))
  const m = (frame ? /:(\d+)(?::\d+)?\)/.exec(frame) : null) ?? /line (\d+)/.exec(msg)
  const line = m ? Math.max(1, Number(m[1]) - lineOffset) : undefined
  return { kind: 'error', message: `${o.name && !msg.startsWith(o.name) ? o.name + ': ' : ''}${msg}`, line }
}

async function run(req: RunRequest): Promise<RunResult> {
  const c = ctx
  const started = Date.now()
  const empty: RunResult = { ok: false, rc: true, value: '', change: '', changes: { values: {}, props: {} }, effects: [], ms: 0 }
  if (!c) return { ...empty, error: { kind: 'internal', message: 'The sandbox is not ready' } }
  stopping = false
  try {
    callGlobal(c, '__begin', JSON.stringify({ fields: req.fields, doc: req.doc, event: req.event, debug: req.debug }))
  } catch (e) {
    return { ...empty, error: { kind: 'internal', message: String((e as Error).message ?? e) } }
  }
  let src = req.script.code
  if (req.debug) {
    const inst = instrument(src, req.script.key).code
    if (callGlobal(c, '__compiles', inst) === 'true') src = inst
  }
  const wrapped = req.repl ? `__inspect((0, eval)(${JSON.stringify(src)}))` : req.scope === 'global' ? src : `(function () {\n${src}\n}).call(globalThis)`
  const lineOffset = req.repl || req.scope === 'global' ? 0 : 1
  const file = `${req.script.key.replace(/[^\w:.#-]/g, '_')}.js`
  deadline = Date.now() + TIME_LIMIT_MS
  running = true
  let error: RunResult['error']
  let output: string | undefined
  try {
    const res = await c.evalCodeAsync(wrapped, file)
    if (res.error) {
      error = describeError(c.dump(res.error), lineOffset, file)
      res.error.dispose()
    } else {
      if (req.repl) output = c.typeof(res.value) === 'string' ? c.getString(res.value) : String(c.dump(res.value))
      res.value.dispose()
    }
  } catch (e) {
    error = describeError(e, lineOffset, file)
  } finally {
    running = false
    stopping = false
  }
  rt?.executePendingJobs(100)
  let fin: Omit<RunResult, 'ok' | 'ms' | 'error' | 'output'>
  try {
    fin = JSON.parse(callGlobal(c, '__finish'))
  } catch {
    fin = { rc: true, value: '', change: '', changes: { values: {}, props: {} }, effects: [] }
  }
  return { ...fin, ok: !error, error, output, ms: Date.now() - started }
}

// ---- message loop ---------------------------------------------------------------------------------

let queue: Promise<void> = Promise.resolve()
const ready = createContext()
  .then(() => post({ type: 'ready' }))
  .catch((e) => post({ type: 'fatal', message: String((e as Error).message ?? e) }))

scope.onmessage = (ev: MessageEvent<ToWorker>) => {
  const msg = ev.data
  if (!msg || typeof msg !== 'object') return
  if (msg.type === 'reply') {
    const resolve = pending.get(msg.reqId)
    pending.delete(msg.reqId)
    resolve?.(msg.value)
    return
  }
  if (msg.type === 'reset') {
    queue = queue.then(async () => {
      ctx?.dispose()
      rt?.dispose()
      ctx = null
      rt = null
      await createContext()
    })
    return
  }
  if (msg.type === 'run') {
    queue = queue.then(async () => {
      await ready
      const result = await run(msg)
      post({ type: 'result', id: msg.id, result })
      if (result.error?.kind === 'memory') {
        // A context that hit the memory cap may be unusable: start a fresh one.
        ctx?.dispose()
        rt?.dispose()
        ctx = null
        rt = null
        await createContext()
      }
    })
  }
}
