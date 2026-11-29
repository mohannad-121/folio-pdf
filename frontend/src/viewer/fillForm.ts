/**
 * Filling forms in the viewer: the fillable widgets (from the field details when loaded, else
 * the plain field list), tab order, live AFSimple_Calculate results, "Clear form" and
 * "Next required field". Values are pending `form_value` ops like every other edit.
 */
import { useMemo } from 'react'
import { simpleCalculate } from './afFormat'
import type { FieldCalculation, FieldFormat } from './designTypes'
import { keyOfExisting } from './formDesign'
import { newId } from './ops'
import { useViewer, type ViewerState } from './store'
import type { FieldVisibility, PendingOp, RectT } from './types'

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

/** Calculated fields (AFSimple_Calculate) recomputed from `values`. Returns only the changed ones. */
export function recalc(fields: FillField[], values: Values): Values {
  const out: Values = {}
  const cur = { ...values }
  // A few passes so totals of totals settle (the calculation order is usually short).
  for (let pass = 0; pass < 4; pass++) {
    let changed = false
    for (const f of fields) {
      const c = f.calculate
      if (c?.kind !== 'predefined' || !c.fields?.length || f.widget !== 0) continue
      const next = simpleCalculate(c.op ?? 'sum', c.fields.map((n) => cur[n]))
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

/** Set several field values as one undo step, recalculating dependent totals. */
export function setFieldValues(patch: Values, fields?: FillField[]): void {
  const s = useViewer.getState()
  const list = fields ?? fillFieldsOf(s)
  const values = { ...valuesOf(list, s), ...patch }
  const all = { ...patch, ...recalc(list, values) }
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

const FILLABLE = new Set(['text', 'checkbox', 'radio', 'combobox', 'listbox'])

export function isEmptyValue(f: FillField, values: Values): boolean {
  const v = values[f.name]
  return v === '' || v === false || v == null || v === 'Off'
}

/** Clear every fillable field (one undo step). Returns how many values changed. */
export function clearForm(): number {
  const s = useViewer.getState()
  const list = fillFieldsOf(s)
  const values = valuesOf(list, s)
  const patch: Values = {}
  for (const f of list) {
    if (!FILLABLE.has(f.type) || f.readonly || f.name in patch) continue
    if (isEmptyValue(f, values)) continue
    patch[f.name] = f.type === 'checkbox' ? false : ''
  }
  const n = Object.keys(patch).length
  if (n) setFieldValues(patch, list)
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
