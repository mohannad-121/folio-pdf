/**
 * Form events, the way Acrobat fires them, on top of the sandbox:
 *
 * - opening the document runs the document-level scripts, then the open action, then formats
 *   every field with a custom Format script;
 * - typing runs the field's Keystroke script (event.change / event.rc can change or refuse it);
 * - committing a value runs Keystroke with event.willCommit, then Validate (event.rc = false
 *   rejects the value), stores it, recalculates every calculated field in the /CO order and
 *   re-runs Format scripts;
 * - push buttons run their Mouse Up script; page open / close run the page actions.
 *
 * Field values that scripts set are committed as one undo step per user action. Everything
 * else (visibility, read-only, colours, captions, format text) lives in the runtime UI state.
 */
import { fillFieldsOf, focusFieldKey, setFieldValues, valuesOf, type FillField } from '../fillForm'
import { useViewer } from '../store'
import { isFormatted } from '../afFormat'
import type { DebugConfig, DocSnap, FieldSnap, JsEffect, JsEventInput, JsFieldType, RunResult, ScriptRef } from './protocol'
import { JsRuntime } from './runtime'
import { DOC_EVENTS, emptyScripts, fieldScripts, loadDocScripts, type DocEventName, type DocScripts, type FieldEventName } from './scripts'
import { applyDisplay, applyProps, docState, log, noteScript, patchDoc, useJsUi } from './state'
import { submitForm, type SubmitFormat } from './submit'

type Value = string | boolean

interface Entry {
  fileId: string
  rt: JsRuntime
  scripts: DocScripts
  init: Promise<void>
  page: number | null
}

const entries = new Map<string, Entry>()
const scriptCache = new Map<string, Promise<DocScripts>>()
const MAX_RUNTIMES = 3

// ---- scripts (also used when JavaScript is off: badges) -------------------------------------------

/** The document's scripts (cached per version). */
export function documentScripts(fileId: string): Promise<DocScripts> {
  let p = scriptCache.get(fileId)
  if (!p) {
    const s = useViewer.getState()
    p = (s.fileId === fileId ? loadDocScripts(s.doc, fileId, s.password) : Promise.resolve(emptyScripts())).catch(() => emptyScripts())
    scriptCache.set(fileId, p)
    while (scriptCache.size > 8) scriptCache.delete(scriptCache.keys().next().value as string)
  }
  return p
}

// ---- runtime lifecycle -----------------------------------------------------------------------------

export function runtimeFor(fileId: string | null): Entry | null {
  return (fileId && entries.get(fileId)) || null
}

export function disposeRuntime(fileId: string): void {
  const e = entries.get(fileId)
  if (!e) return
  e.rt.dispose()
  entries.delete(fileId)
  patchDoc(fileId, { status: 'off', props: {}, display: {} })
}

export function disposeAllRuntimes(): void {
  for (const id of [...entries.keys()]) disposeRuntime(id)
}

/** Start (once) the sandbox for the active document and run its open-time scripts. */
export async function ensureRuntime(): Promise<Entry | null> {
  const s = useViewer.getState()
  const fileId = s.fileId
  if (!fileId) return null
  const have = entries.get(fileId)
  if (have) {
    await have.init
    return entries.get(fileId) ?? null
  }
  while (entries.size >= MAX_RUNTIMES) disposeRuntime(entries.keys().next().value as string)
  patchDoc(fileId, { status: 'loading', error: null })
  let rt: JsRuntime
  try {
    rt = new JsRuntime(fileId)
  } catch (e) {
    patchDoc(fileId, { status: 'error', error: String((e as Error).message ?? e) })
    return null
  }
  const entry: Entry = { fileId, rt, scripts: emptyScripts(), init: Promise.resolve(), page: null }
  entries.set(fileId, entry)
  entry.init = (async () => {
    try {
      entry.scripts = await documentScripts(fileId)
      await rt.ready
      patchDoc(fileId, { status: 'ready' })
      for (const ref of entry.scripts.named) await runOne(entry, ref, { name: 'Init', type: 'Doc' }, 'global')
      for (const ref of entry.scripts.openAction) await runOne(entry, ref, { name: 'Open', type: 'Doc' })
      await formatAll(entry)
    } catch (e) {
      patchDoc(fileId, { status: 'error', error: String((e as Error).message ?? e) })
      log('error', `JavaScript could not start: ${String((e as Error).message ?? e)}`)
    }
  })()
  await entry.init
  return entries.get(fileId) ?? null
}

// ---- snapshots --------------------------------------------------------------------------------------

function jsType(t: string): JsFieldType {
  if (t === 'radiobutton') return 'radio'
  return (['text', 'checkbox', 'radio', 'combobox', 'listbox', 'button', 'signature'] as const).find((x) => x === t) ?? 'other'
}

const VIS: Record<string, number> = { visible: 0, hidden: 1, noprint: 2, noview: 3 }

class Txn {
  values: Record<string, Value> = {}
  effects: JsEffect[] = []
  changed = false
  readonly entry: Entry
  constructor(entry: Entry) {
    this.entry = entry
  }

  snapshot(): { fields: Record<string, FieldSnap>; doc: DocSnap; list: FillField[] } {
    const s = useViewer.getState()
    const list = fillFieldsOf(s)
    const vals = { ...valuesOf(list, s), ...this.values }
    const props = docState(this.entry.fileId).props
    const fields: Record<string, FieldSnap> = {}
    for (const f of list) {
      if (fields[f.name]) continue
      const p = props[f.name] ?? {}
      fields[f.name] = {
        type: jsType(f.type),
        value: vals[f.name] ?? '',
        defaultValue: '',
        readonly: p.readonly ?? f.readonly,
        required: p.required ?? f.required,
        display: p.display ?? VIS[f.visibility] ?? 0,
        exportValue: f.exportValue,
        options: p.options ?? f.options,
        page: f.page,
        rect: [...f.rect],
        tooltip: p.tooltip ?? f.tooltip,
        caption: p.caption ?? f.caption,
        multiline: f.multiline,
        maxLen: f.maxLen,
        textColor: p.textColor ?? null,
        fillColor: p.fillColor ?? null,
        borderColor: p.borderColor ?? null,
      }
    }
    const meta = s.info?.metadata ?? {}
    const info: Record<string, string> = {}
    for (const [k, v] of Object.entries(meta)) if (v) info[k.charAt(0).toUpperCase() + k.slice(1)] = v
    const doc: DocSnap = { numPages: s.info?.page_count ?? s.doc?.numPages ?? 1, pageNum: Math.max(0, s.currentPage - 1), fileName: s.info?.file.name ?? 'document.pdf', info }
    return { fields, doc, list }
  }

  absorb(r: RunResult): void {
    for (const [k, v] of Object.entries(r.changes.values)) {
      this.values[k] = Array.isArray(v) ? String(v[0] ?? '') : v
      this.changed = true
    }
    applyProps(this.entry.fileId, r.changes.props)
    this.effects.push(...r.effects)
  }

  /** Commit collected values as one undo step. */
  commit(): void {
    if (!Object.keys(this.values).length) return
    const s = useViewer.getState()
    const list = fillFieldsOf(s)
    const cur = valuesOf(list, s)
    const patch: Record<string, Value> = {}
    for (const [k, v] of Object.entries(this.values)) if (cur[k] !== v && list.some((f) => f.name === k)) patch[k] = v
    if (Object.keys(patch).length) setFieldValues(patch, list, { recalc: false })
    this.values = {}
  }
}

function debugConfig(): DebugConfig | null {
  const ui = useJsUi.getState()
  if (!ui.debugEnabled && !ui.breakNext) return null
  if (ui.breakNext) useJsUi.setState({ breakNext: false })
  return { breakpoints: ui.breakpoints, watches: ui.watches, breakOnStart: ui.breakNext }
}

function reportError(ref: ScriptRef, r: RunResult): void {
  if (!r.error) return
  const where = r.error.line ? ` (line ${r.error.line})` : ''
  log(r.error.kind === 'stopped' ? 'info' : 'error', `${ref.label}${where}: ${r.error.message}`, ref.key)
}

async function runOne(entry: Entry, ref: ScriptRef, event: JsEventInput, scope: 'global' | 'function' = 'function', txn?: Txn): Promise<RunResult> {
  const t = txn ?? new Txn(entry)
  const snap = t.snapshot()
  noteScript(ref.key, ref.label, ref.code)
  const r = await entry.rt.run({ script: ref, scope, event, fields: snap.fields, doc: snap.doc, debug: debugConfig() })
  reportError(ref, r)
  t.absorb(r)
  if (!txn) {
    t.commit()
    await applyEffects(entry, t.effects)
    if (t.changed) await recalcAndFormat(entry)
  }
  return r
}

/** Run a chain of scripts for one event, carrying event.value / change / rc along. */
async function runChain(entry: Entry, refs: ScriptRef[], event: JsEventInput, txn: Txn): Promise<{ rc: boolean; value: string; change: string; errored: boolean }> {
  let ev = { ...event }
  let rc = true
  let errored = false
  let value = typeof event.value === 'string' ? event.value : String(event.value ?? '')
  let change = event.change ?? ''
  for (const ref of refs) {
    const r = await runOne(entry, ref, ev, 'function', txn)
    if (r.error) errored = true
    value = r.value
    change = r.change
    if (!r.rc) {
      rc = false
      break
    }
    ev = { ...ev, value, change }
  }
  return { rc, value, change, errored }
}

async function applyEffects(entry: Entry, effects: JsEffect[]): Promise<void> {
  const s = useViewer.getState()
  for (const e of effects) {
    if (e.type === 'goto') s.scrollToPage(e.page)
    else if (e.type === 'print') s.setDialog('print')
    else if (e.type === 'focus') {
      const f = fillFieldsOf(s).find((x) => x.name === e.field)
      if (f) focusFieldKey(f)
    } else if (e.type === 'calculate') await recalcAndFormat(entry)
    else if (e.type === 'reset') await recalcAndFormat(entry)
    else if (e.type === 'submit') {
      const r = await submitForm(e.url, e.format as SubmitFormat, e.fields)
      useViewer.getState().notify(r.ok ? 'success' : 'warning', r.message)
    }
  }
}

// ---- calculate and format ----------------------------------------------------------------------

function calcOrder(entry: Entry): string[] {
  const order = entry.scripts.calcOrder.filter((n) => entry.scripts.fields[n]?.Calculate)
  for (const n of Object.keys(entry.scripts.fields)) if (entry.scripts.fields[n]?.Calculate && !order.includes(n)) order.push(n)
  return order
}

async function calculate(entry: Entry, txn: Txn, source: string | null): Promise<void> {
  for (let pass = 0; pass < 2; pass++) {
    let changed = false
    for (const name of calcOrder(entry)) {
      const refs = fieldScripts(entry.scripts, name, 'Calculate')
      const cur = txn.snapshot().fields[name]
      if (!cur) continue
      const before = typeof cur.value === 'string' ? cur.value : String(cur.value)
      const r = await runChain(entry, refs, { name: 'Calculate', type: 'Field', target: name, value: before, change: source ?? '' }, txn)
      if (r.rc && !r.errored && r.value !== before) {
        txn.values[name] = r.value
        txn.changed = true
        changed = true
      }
    }
    if (!changed) break
  }
}

async function formatAll(entry: Entry): Promise<void> {
  const s = useViewer.getState()
  const list = fillFieldsOf(s)
  const vals = valuesOf(list, s)
  const out: Record<string, string> = {}
  for (const [name, evs] of Object.entries(entry.scripts.fields)) {
    if (!evs.Format?.length) continue
    const f = list.find((x) => x.name === name)
    if (!f || f.type !== 'text' || isFormatted(f.format)) continue // AF formats are handled natively
    const raw = String(vals[name] ?? '')
    const txn = new Txn(entry)
    const r = await runChain(entry, evs.Format, { name: 'Format', type: 'Field', target: name, value: raw, willCommit: true }, txn)
    out[name] = r.errored ? raw : r.value
  }
  applyDisplay(entry.fileId, out)
}

async function recalcAndFormat(entry: Entry, source: string | null = null): Promise<void> {
  const txn = new Txn(entry)
  await calculate(entry, txn, source)
  txn.commit()
  await formatAll(entry)
}

// ---- public event API -------------------------------------------------------------------------------

/** Field has scripts for the event (and the runtime is running for the active document). */
export function hasFieldScript(fileId: string | null, name: string, ev: FieldEventName): boolean {
  const e = runtimeFor(fileId)
  return !!e && fieldScripts(e.scripts, name, ev).length > 0
}

/** A keystroke (not committing). Resolves with the text to show, or null to refuse it. */
export async function keystroke(f: FillField, prev: string, next: string): Promise<string | null> {
  const entry = runtimeFor(useViewer.getState().fileId)
  const refs = entry ? fieldScripts(entry.scripts, f.name, 'Keystroke') : []
  if (!entry || !refs.length || isFormatted(f.format)) return next
  // Work out what was typed: the common prefix / suffix of the old and new text.
  let a = 0
  while (a < prev.length && a < next.length && prev[a] === next[a]) a++
  let b = 0
  while (b < prev.length - a && b < next.length - a && prev[prev.length - 1 - b] === next[next.length - 1 - b]) b++
  const change = next.slice(a, next.length - b)
  const txn = new Txn(entry)
  const r = await runChain(entry, refs, { name: 'Keystroke', type: 'Field', target: f.name, value: prev, change, selStart: a, selEnd: prev.length - b, willCommit: false }, txn)
  txn.commit()
  if (!r.rc) return null
  return prev.slice(0, a) + r.change + prev.slice(prev.length - b)
}

/**
 * Commit a value through Keystroke (willCommit), Validate, calculations and formats. Resolves
 * with ok: false (and the field keeps its old value) when a script rejects it.
 */
export async function commitField(f: FillField, value: Value): Promise<{ ok: boolean; value: Value }> {
  const entry = runtimeFor(useViewer.getState().fileId)
  if (!entry) return { ok: true, value }
  const txn = new Txn(entry)
  let v: Value = value
  if (typeof v === 'string' && !isFormatted(f.format)) {
    const k = fieldScripts(entry.scripts, f.name, 'Keystroke')
    if (k.length) {
      const r = await runChain(entry, k, { name: 'Keystroke', type: 'Field', target: f.name, value: v, change: '', willCommit: true }, txn)
      if (!r.rc) return { ok: false, value }
      v = r.value
    }
  }
  const val = fieldScripts(entry.scripts, f.name, 'Validate')
  if (val.length) {
    const r = await runChain(entry, val, { name: 'Validate', type: 'Field', target: f.name, value: v, willCommit: true }, txn)
    if (!r.rc) {
      txn.values = {}
      return { ok: false, value }
    }
    if (typeof v === 'string') v = r.value
  }
  txn.values[f.name] = v
  txn.changed = true
  await calculate(entry, txn, f.name)
  txn.commit()
  await applyEffects(entry, txn.effects)
  await formatAll(entry)
  return { ok: true, value: v }
}

/** A push button (or any widget) was clicked. Resolves false when it has no script. */
export async function mouseUp(f: FillField): Promise<boolean> {
  const entry = runtimeFor(useViewer.getState().fileId)
  const refs = entry ? fieldScripts(entry.scripts, f.name, 'Mouse Up') : []
  if (!entry || !refs.length) return false
  const txn = new Txn(entry)
  await runChain(entry, refs, { name: 'Mouse Up', type: 'Field', target: f.name }, txn)
  txn.commit()
  await applyEffects(entry, txn.effects)
  if (txn.changed) await recalcAndFormat(entry, f.name)
  return true
}

/** Focus / blur scripts (best effort, no value changes expected). */
export async function focusEvent(f: FillField, ev: 'Focus' | 'Blur'): Promise<void> {
  const entry = runtimeFor(useViewer.getState().fileId)
  const refs = entry ? fieldScripts(entry.scripts, f.name, ev) : []
  if (!entry || !refs.length) return
  const txn = new Txn(entry)
  await runChain(entry, refs, { name: ev, type: 'Field', target: f.name }, txn)
  txn.commit()
  await applyEffects(entry, txn.effects)
}

/** The current page changed: run the old page's close and the new page's open actions. */
export async function pageChanged(page: number): Promise<void> {
  const entry = runtimeFor(useViewer.getState().fileId)
  if (!entry || entry.page === page) return
  const prev = entry.page
  entry.page = page
  if (prev != null) for (const ref of entry.scripts.pages[prev]?.Close ?? []) await runOne(entry, ref, { name: 'Close', type: 'Page' })
  for (const ref of entry.scripts.pages[page]?.Open ?? []) await runOne(entry, ref, { name: 'Open', type: 'Page' })
}

/** Document events (will save, did print...). */
export async function documentEvent(ev: DocEventName): Promise<void> {
  if (!DOC_EVENTS.includes(ev)) return
  const entry = runtimeFor(useViewer.getState().fileId)
  for (const ref of entry?.scripts.docEvents[ev] ?? []) if (entry) await runOne(entry, ref, { name: ev, type: 'Doc' })
}

/** Console REPL: evaluate in the document's global scope. */
export async function evaluate(code: string): Promise<RunResult | null> {
  const entry = await ensureRuntime()
  if (!entry) return null
  const txn = new Txn(entry)
  const snap = txn.snapshot()
  const ref: ScriptRef = { key: 'console', code, label: 'Console' }
  noteScript(ref.key, ref.label, code)
  const r = await entry.rt.run({ script: ref, scope: 'global', event: { name: 'Exec', type: 'Console' }, fields: snap.fields, doc: snap.doc, debug: debugConfig(), repl: true })
  txn.absorb(r)
  txn.commit()
  await applyEffects(entry, txn.effects)
  if (txn.changed) await recalcAndFormat(entry)
  return r
}

/** Run one stored script by its key (the debugger's "Run" button). */
export async function runScriptByKey(key: string): Promise<RunResult | null> {
  const entry = await ensureRuntime()
  if (!entry) return null
  const all: ScriptRef[] = [
    ...entry.scripts.named,
    ...entry.scripts.openAction,
    ...Object.values(entry.scripts.docEvents).flat(),
    ...Object.values(entry.scripts.pages).flatMap((p) => [...(p.Open ?? []), ...(p.Close ?? [])]),
    ...Object.values(entry.scripts.fields).flatMap((f) => Object.values(f).flat()),
  ].filter((x): x is ScriptRef => !!x)
  const ref = all.find((r) => r.key === key)
  if (!ref) return null
  const field = key.startsWith('field:') ? key.slice(6, key.lastIndexOf(':')) : null
  const evName = (key.startsWith('field:') ? key.slice(key.lastIndexOf(':') + 1).replace(/#\d+$/, '') : key.startsWith('page:') ? key.split(':')[2] : 'Exec') as JsEventInput['name']
  return runOne(entry, ref, { name: evName, type: field ? 'Field' : key.startsWith('page:') ? 'Page' : 'Doc', target: field }, key.startsWith('doc:') ? 'global' : 'function')
}
