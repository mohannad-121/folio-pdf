/**
 * Filling forms in the viewer: the fillable widgets (from the field details when loaded, else
 * the plain field list), tab order, live AFSimple_Calculate and simplified-field-notation
 * results, range validation, "Clear form" (and ResetForm buttons) and "Next required field".
 * Values are pending `form_value` ops like every other edit.
 *
 * Everything here works without document JavaScript: simplified field notation is parsed by a
 * small expression parser (never eval). Custom scripts run in the sandboxed runtime
 * (viewer/jsRuntime) only when the user enables document JavaScript.
 */
import { useMemo } from 'react'
import { parseNumber, simpleCalculate } from './afFormat'
import type { FieldCalculation, FieldFormat, FieldValidation } from './designTypes'
import { keyOfExisting } from './formDesign'
import { newId } from './ops'
import { useViewer, type ViewerState } from './store'
import type { FieldAction, FieldVisibility, PendingOp, RectT } from './types'
import { translate } from '../lib/i18n'

export interface FillField {
  key: string
  name: string
  widget: number
  page: number
  rect: RectT
  type: string
  options: { value: string; label: string }[]
  exportValue: string
  required: boolean
  readonly: boolean
  multiline: boolean
  maxLen: number | null
  format: FieldFormat | null
  calculate: FieldCalculation | null
  validate: FieldValidation | null
  /** Push buttons: the mouse-up action. */
  action: FieldAction | { type: 'other'; action?: string } | null
  caption: string
  tooltip: string
  signed: boolean
  tabIndex: number | null
  visibility: FieldVisibility
  /** Saved value. */
  value: string | boolean | string[] | null
}

type Values = Record<string, string | boolean>

export function fillFieldsOf(s: Pick<ViewerState, 'fieldDetails' | 'fields' | 'fileId'>): FillField[] {
  const d = s.fieldDetails
  if (d.status === 'ready' && d.fileId === s.fileId && d.fields.length) {
    return d.fields.map((f) => ({
      key: keyOfExisting(f.name, f.widget),
      name: f.name,
      widget: f.widget,
      page: f.page,
      rect: f.rect,
      type: f.type,
      options: f.options ?? [],
      exportValue: f.export_value ?? 'Yes',
      required: f.required,
      readonly: f.readonly,
      multiline: f.multiline,
      maxLen: f.max_len,
      format: f.format,
      calculate: f.calculate,
      validate: f.validate ?? null,
      action: f.action ?? null,
      caption: f.caption ?? '',
      tooltip: f.tooltip,
      signed: !!f.signed,
      tabIndex: f.tab_index,
      visibility: f.visibility,
      value: f.value,
    }))
  }
  const counts = new Map<string, number>()
  return s.fields.map((f) => {
    const w = counts.get(f.name) ?? 0
    counts.set(f.name, w + 1)
    const extra = f as unknown as { on_state?: string; tooltip?: string }
    return {
      key: keyOfExisting(f.name, w),
      name: f.name,
      widget: w,
      page: f.page,
      rect: f.rect,
      type: f.type.toLowerCase(),
      options: (f.options ?? []).map((o) => ({ value: o, label: o })),
      exportValue: extra.on_state ?? 'Yes',
      required: f.required,
      readonly: f.readonly,
      multiline: f.multiline,
      maxLen: f.max_len,
      format: null,
      calculate: null,
      validate: null,
      action: null,
      caption: '',
      tooltip: extra.tooltip ?? '',
      signed: false,
      tabIndex: null,
      visibility: 'visible' as FieldVisibility,
      value: f.value,
    }
  })
}

export function useFillFields(): FillField[] {
  const details = useViewer((s) => s.fieldDetails)
  const fields = useViewer((s) => s.fields)
  const fileId = useViewer((s) => s.fileId)
  return useMemo(() => fillFieldsOf({ fieldDetails: details, fields, fileId }), [details, fields, fileId])
}

/** Field values: the saved ones, then pending `form_value` ops. Radio groups hold the chosen export value. */
export function valuesOf(fields: FillField[], s: Pick<ViewerState, 'ops'>): Values {
  const v: Values = {}
  for (const f of fields) {
    const raw = f.value
    if (f.type === 'checkbox') v[f.name] = v[f.name] === true || (raw != null && raw !== false && raw !== 'Off' && raw !== '')
    else if (f.type === 'radio') {
      if (raw != null && raw !== false && raw !== 'Off' && raw !== '' && !(f.name in v && v[f.name])) v[f.name] = typeof raw === 'string' && raw !== 'Yes' && raw !== 'true' ? raw : f.exportValue
      else v[f.name] ??= ''
    } else if (!(f.name in v)) v[f.name] = Array.isArray(raw) ? raw.join(', ') : raw == null || raw === false ? '' : String(raw)
  }
  for (const p of s.ops) if (p.op.type === 'form_value') v[p.op.field_name] = p.op.value
  return v
}

export function useFillValues(fields: FillField[]): Values {
  const ops = useViewer((s) => s.ops)
  return useMemo(() => valuesOf(fields, { ops }), [fields, ops])
}

// ---- simplified field notation ---------------------------------------------------------------

const SFN_FUNCS: Record<string, (...a: number[]) => number> = {
  min: Math.min,
  max: Math.max,
  abs: Math.abs,
  round: Math.round,
  floor: Math.floor,
  ceil: Math.ceil,
  sqrt: Math.sqrt,
  pow: Math.pow,
}

function numberOf(v: string | boolean | undefined): number {
  if (typeof v === 'boolean') return v ? 1 : 0
  if (v == null || v === '') return 0
  const n = Number(String(v).replace(/,/g, '').trim())
  if (Number.isFinite(n)) return n
  return parseNumber(String(v)) ?? 0
}

type SfnToken = { t: 'num' | 'name' | 'op'; v: string }

function sfnTokens(src: string): SfnToken[] | null {
  const re = /\s*(?:(\d+\.?\d*(?:[eE][+-]?\d+)?|\.\d+(?:[eE][+-]?\d+)?)|"((?:[^"\\]|\\.)*)"|([A-Za-z_][\w.]*)|([-+*/(),]))\s*/y
  const toks: SfnToken[] = []
  let pos = 0
  while (pos < src.length) {
    re.lastIndex = pos
    const m = re.exec(src)
    if (!m || re.lastIndex === pos) return null
    pos = re.lastIndex
    if (m[1] != null) toks.push({ t: 'num', v: m[1] })
    else if (m[2] != null) toks.push({ t: 'name', v: m[2].replace(/\\(.)/g, '$1') })
    else if (m[3] != null) toks.push({ t: 'name', v: m[3] })
    else if (m[4] != null) toks.push({ t: 'op', v: m[4] })
    if (toks.length > 2000) return null
  }
  return toks
}

/**
 * Evaluate simplified field notation (`(qty * price) - discount`, `"unit price" * 2`) with field
 * values. Supports + - * / ( ), unary minus, numbers, field names (dotted, or quoted when they
 * contain spaces) and min/max/abs/round/floor/ceil/sqrt/pow. Returns null for a malformed
 * expression. No eval.
 */
export function evaluateSfn(expr: string, valueOf: (name: string) => string | boolean | undefined): number | null {
  const toks = sfnTokens(expr.trim())
  if (!toks || !toks.length) return null
  let i = 0
  let depth = 0
  const isOp = (v: string) => toks[i]?.t === 'op' && toks[i].v === v
  const eat = (v: string) => {
    if (!isOp(v)) return false
    i++
    return true
  }
  const primary = (): number => {
    const tk = toks[i++]
    if (!tk) throw new Error('end')
    if (tk.t === 'num') return Number(tk.v)
    if (tk.t === 'op' && tk.v === '(') {
      const v = expression()
      if (!eat(')')) throw new Error(')')
      return v
    }
    if (tk.t === 'op' && (tk.v === '-' || tk.v === '+')) {
      const v = primary()
      return tk.v === '-' ? -v : v
    }
    if (tk.t === 'name') {
      const fname = tk.v.startsWith('Math.') ? tk.v.slice(5) : tk.v
      if (Object.hasOwn(SFN_FUNCS, fname) && isOp('(')) {
        i++
        const args: number[] = []
        if (!eat(')')) {
          do args.push(expression())
          while (eat(','))
          if (!eat(')')) throw new Error(')')
        }
        return SFN_FUNCS[fname](...args)
      }
      return numberOf(valueOf(tk.v))
    }
    throw new Error('token')
  }
  const term = (): number => {
    let v = primary()
    for (;;) {
      if (eat('*')) v *= primary()
      else if (eat('/')) {
        const d = primary()
        v = d === 0 ? 0 : v / d
      } else return v
    }
  }
  function expression(): number {
    if (++depth > 200) throw new Error('depth')
    let v = term()
    for (;;) {
      if (eat('+')) v += term()
      else if (eat('-')) v -= term()
      else break
    }
    depth--
    return v
  }
  try {
    const v = expression()
    return i === toks.length && Number.isFinite(v) ? v : null
  } catch {
    return null
  }
}

/** The field names a simplified-field-notation expression reads. */
export function sfnFieldNames(expr: string): string[] {
  const toks = sfnTokens(expr.trim()) ?? []
  const out: string[] = []
  toks.forEach((tk, i) => {
    if (tk.t !== 'name') return
    const fname = tk.v.startsWith('Math.') ? tk.v.slice(5) : tk.v
    if (Object.hasOwn(SFN_FUNCS, fname) && toks[i + 1]?.t === 'op' && toks[i + 1].v === '(') return
    if (!out.includes(tk.v)) out.push(tk.v)
  })
  return out
}

/** A failed numeric range check (AFRange_Validate) as a message, or null when `value` is fine. */
export function rangeError(f: Pick<FillField, 'validate' | 'name' | 'tooltip'>, value: string): string | null {
  const v = f.validate
  if (v?.kind !== 'range' || value.trim() === '') return null
  const n = numberOf(value)
  const lo = v.min ?? null
  const hi = v.max ?? null
  if ((lo != null && n < lo) || (hi != null && n > hi)) {
    const label = f.tooltip || f.name
    if (lo != null && hi != null) return translate('viewer.fillForm.labelTheValueMustBe', { label, lo, hi })
    if (lo != null) return translate('viewer.fillForm.labelTheValueMustBe2', { label, lo })
    return translate('viewer.fillForm.labelTheValueMustBe3', { label: String(label), hi: String(hi) })
  }
  return null
}

/** Calculated fields (AFSimple_Calculate and simplified field notation) recomputed from `values`. Returns only the changed ones. */
export function recalc(fields: FillField[], values: Values): Values {
  const out: Values = {}
  const cur = { ...values }
  // A few passes so totals of totals settle (the calculation order is usually short).
  for (let pass = 0; pass < 4; pass++) {
    let changed = false
    for (const f of fields) {
      const c = f.calculate
      if (f.widget !== 0 || !c) continue
      let next: string
      if (c.kind === 'predefined' && c.fields?.length) next = simpleCalculate(c.op ?? 'sum', c.fields.map((n) => cur[n]))
      else if (c.kind === 'sfn' && c.expression) {
        const r = evaluateSfn(c.expression, (n) => cur[n])
        if (r == null) continue
        next = String(Number(r.toFixed(8)))
      } else continue
      if (cur[f.name] !== next) {
        cur[f.name] = next
        out[f.name] = next
        changed = true
      }
    }
    if (!changed) break
  }
  return out
}

/**
 * Set several field values as one undo step, recalculating dependent totals (unless the
 * JavaScript runtime owns the calculations: `recalc: false`).
 */
export function setFieldValues(patch: Values, fields?: FillField[], opts: { recalc?: boolean } = {}): void {
  const s = useViewer.getState()
  const list = fields ?? fillFieldsOf(s)
  const values = { ...valuesOf(list, s), ...patch }
  const all = opts.recalc === false ? { ...patch } : { ...patch, ...recalc(list, values) }
  const pageOf = new Map(list.map((f) => [f.name, f.page]))
  const ops: PendingOp[] = s.ops.slice()
  for (const [name, value] of Object.entries(all)) {
    const i = ops.findIndex((p) => p.op.type === 'form_value' && p.op.field_name === name)
    const op = { type: 'form_value' as const, page: pageOf.get(name) ?? 1, field_name: name, value }
    if (i >= 0) ops[i] = { id: ops[i].id, op }
    else ops.push({ id: newId(), op })
  }
  s.commitOps(ops)
}

export const FILLABLE = new Set(['text', 'checkbox', 'radio', 'combobox', 'listbox'])

export function isEmptyValue(f: FillField, values: Values): boolean {
  const v = values[f.name]
  return v === '' || v === false || v == null || v === 'Off'
}

/**
 * Clear every fillable field, or only `names` (a ResetForm action; a name also clears its
 * children, e.g. "address" clears "address.city"). One undo step. Returns how many values changed.
 */
export function clearForm(names?: string[] | null, opts: { recalc?: boolean } = {}): number {
  const s = useViewer.getState()
  const list = fillFieldsOf(s)
  const values = valuesOf(list, s)
  const patch: Values = {}
  const wanted = names?.length ? names : null
  for (const f of list) {
    if (!FILLABLE.has(f.type) || f.readonly || f.name in patch) continue
    if (wanted && !wanted.some((n) => f.name === n || f.name.startsWith(n + '.'))) continue
    if (isEmptyValue(f, values)) continue
    patch[f.name] = f.type === 'checkbox' ? false : ''
  }
  const n = Object.keys(patch).length
  if (n) setFieldValues(patch, list, opts)
  return n
}

/** Fields in tab order: by page, then the page's widget order (else top-to-bottom, left-to-right). */
export function tabOrder(fields: FillField[]): FillField[] {
  return fields
    .filter((f) => f.visibility !== 'hidden' && f.visibility !== 'noview' && f.type !== 'button' && f.type !== 'unknown' && f.type !== 'image' && f.type !== 'barcode')
    .slice()
    .sort((a, b) => a.page - b.page || (a.tabIndex != null && b.tabIndex != null ? a.tabIndex - b.tabIndex : a.rect[1] - b.rect[1] || a.rect[0] - b.rect[0]))
}

/** Move the keyboard focus to a field (scrolling its page into view first). */
export function focusFieldKey(f: FillField): void {
  const s = useViewer.getState()
  s.scrollToPage(f.page, f.rect)
  s.setDesign({ focusField: { key: f.key, nonce: Date.now() + Math.random() } })
  s.select({ kind: 'field', name: f.name })
}

/** The field after (or before) `fromKey` in tab order, skipping read-only ones. */
export function neighbourField(fromKey: string | null, delta: 1 | -1): FillField | null {
  const order = tabOrder(fillFieldsOf(useViewer.getState())).filter((f) => !f.readonly)
  if (!order.length) return null
  const i = fromKey ? order.findIndex((f) => f.key === fromKey) : -1
  const j = i < 0 ? (delta > 0 ? 0 : order.length - 1) : (i + delta + order.length) % order.length
  return order[j]
}

/** The next required field that is still empty, after `fromKey` (wrapping). */
export function nextRequiredEmpty(fromKey: string | null): FillField | null {
  const s = useViewer.getState()
  const list = fillFieldsOf(s)
  const values = valuesOf(list, s)
  const order = tabOrder(list).filter((f) => f.required && !f.readonly && (f.type === 'signature' ? !f.signed && !hasPendingSignature(f, s.ops) : isEmptyValue(f, values)))
  if (!order.length) return null
  const all = tabOrder(list)
  const pos = fromKey ? all.findIndex((f) => f.key === fromKey) : -1
  return order.find((f) => all.indexOf(f) > pos) ?? order[0]
}

export function requiredEmptyCount(fields: FillField[], values: Values, ops: PendingOp[]): number {
  return fields.filter((f) => f.required && !f.readonly && f.widget === 0 && (f.type === 'signature' ? !f.signed && !hasPendingSignature(f, ops) : FILLABLE.has(f.type) && isEmptyValue(f, values))).length
}

/** A pending `signature` op was placed inside this signature field. */
export function hasPendingSignature(f: FillField, ops: PendingOp[]): boolean {
  return ops.some((p) => p.op.type === 'signature' && p.op.page === f.page && p.op.rect[0] >= f.rect[0] - 2 && p.op.rect[1] >= f.rect[1] - 2 && p.op.rect[2] <= f.rect[2] + 2 && p.op.rect[3] <= f.rect[3] + 2)
}

/** Fit an image of `aspect` (w/h) inside `rect`, centred. */
export function fitInRect(rect: RectT, aspect: number): RectT {
  const w = rect[2] - rect[0]
  const h = rect[3] - rect[1]
  let iw = w
  let ih = w / aspect
  if (ih > h) {
    ih = h
    iw = h * aspect
  }
  const x = rect[0] + (w - iw) / 2
  const y = rect[1] + (h - ih) / 2
  return [x, y, x + iw, y + ih].map((v) => Math.round(v * 100) / 100) as RectT
}
