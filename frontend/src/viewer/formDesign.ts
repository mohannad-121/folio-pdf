/**
 * Form designer model (Prepare Form).
 *
 * The designer shows one list of fields built from two sources:
 *  - existing widgets (GET /api/edit/field-details), with their pending `update_field` /
 *    `delete_field` ops applied on top, and
 *  - new fields: pending client-side `add_field` ops, created on Save through
 *    /api/forms/add-fields (or /api/forms-pro/add-fields for buttons, image buttons and barcodes).
 *
 * Moving, resizing, aligning and editing properties are ordinary pending ops (undoable, saved with
 * the other edits). Features the server owns (formats, calculations, tab order, duplicating a
 * saved field, importing data) run as server changes (docSwap.ts) and need a saved document.
 */
import { useMemo } from 'react'
import { getJson, runTool, type ToolResult } from '../lib/api'
import { roundRect } from './coords'
import type { FieldDetail, FieldProposal } from './designTypes'
import { newId, sameRect } from './ops'
import { docStore, useViewer, type DocStore } from './store'
import type { Align, BarcodeSpec, BorderStyle, DesignKind, EditOp, FieldAction, FieldFontName, FieldPatch, FieldVisibility, NewFieldSpec, PendingOp, RectT } from './types'
import { translate } from '../lib/i18n'

export type AddFieldOp = Extract<EditOp, { type: 'add_field' }>
type UpdateFieldOp = Extract<EditOp, { type: 'update_field' }>

/** Resolved, displayable properties of a designer field. */
export interface DesignProps {
  tooltip: string
  required: boolean
  readonly: boolean
  visibility: FieldVisibility
  border_color: string | null
  fill_color: string | null
  text_color: string
  border_width: number
  border_style: BorderStyle
  font: FieldFontName
  font_size: number
  align: Align
  multiline: boolean
  max_len: number
  options: [string, string][]
  caption: string
  action: FieldAction | null
  export_value: string
  date_format: string
  barcode: BarcodeSpec | null
}

export interface DesignField {
  key: string
  source: 'existing' | 'new'
  /** add_field op (new) or update_field op (existing, when edited). */
  opId?: string
  page: number
  rect: RectT
  name: string
  /** Original name in the saved file (existing fields). */
  origName: string
  widget: number
  kind: DesignKind | 'unknown'
  props: DesignProps
  detail?: FieldDetail
  deleted: boolean
  /** Has unsaved designer changes. */
  dirty: boolean
}

export const keyOfExisting = (name: string, widget: number) => `e:${widget}:${name}`
export const keyOfNew = (opId: string) => `n:${opId}`

export const FIELD_KINDS: DesignKind[] = ['text', 'multiline', 'checkbox', 'radio', 'combobox', 'listbox', 'date', 'signature', 'initials', 'button', 'image', 'barcode']
const PRO_KINDS = new Set<DesignKind>(['button', 'image', 'barcode'])
export const isProKind = (k: DesignKind | 'unknown') => k !== 'unknown' && PRO_KINDS.has(k)

const DEFAULT_BARCODE: BarcodeSpec = { symbology: 'qr', format: 'tab-delimited', encode_fields: 'all', include_field_names: true }

function detailKind(d: FieldDetail): DesignKind | 'unknown' {
  switch (d.type) {
    case 'text':
      if (d.format?.kind === 'date') return 'date'
      return d.multiline ? 'multiline' : 'text'
    case 'checkbox':
    case 'radio':
    case 'combobox':
    case 'listbox':
    case 'signature':
    case 'button':
    case 'image':
    case 'barcode':
      return d.type
    default:
      return 'unknown'
  }
}

function detailProps(d: FieldDetail): DesignProps {
  return {
    tooltip: d.tooltip,
    required: d.required,
    readonly: d.readonly,
    visibility: d.visibility,
    border_color: d.border_color,
    fill_color: d.fill_color,
    text_color: d.text_color,
    border_width: d.border_width,
    border_style: d.border_style,
    font: d.font,
    font_size: d.font_size,
    align: d.align,
    multiline: d.multiline,
    max_len: d.max_len ?? 0,
    options: (d.options ?? []).map((o) => [o.value, o.label]),
    caption: d.caption ?? '',
    action: d.action && d.action.type !== 'other' ? (d.action as FieldAction) : null,
    export_value: d.export_value ?? '',
    date_format: d.format?.kind === 'date' ? d.format.date_format ?? 'mm/dd/yyyy' : 'mm/dd/yyyy',
    barcode: d.barcode ? { ...DEFAULT_BARCODE, ...d.barcode } : null,
  }
}

const normOptions = (o: (string | [string, string])[] | undefined): [string, string][] => (o ?? []).map((x) => (typeof x === 'string' ? [x, x] : x))

function applyPatch(p: DesignProps, patch: FieldPatch): DesignProps {
  const out = { ...p }
  for (const [k, v] of Object.entries(patch)) {
    if (v === undefined || k === 'rect' || k === 'name') continue
    if (k === 'options') out.options = normOptions(v as FieldPatch['options'])
    else if ((k === 'border_color' || k === 'fill_color') && v === 'none') (out as Record<string, unknown>)[k] = null
    else (out as Record<string, unknown>)[k] = v
  }
  return out
}

function newProps(op: AddFieldOp): DesignProps {
  const base: DesignProps = {
    tooltip: '',
    required: false,
    readonly: false,
    visibility: 'visible',
    border_color: '#000000',
    fill_color: null,
    text_color: '#000000',
    border_width: 1,
    border_style: 'solid',
    font: 'helv',
    font_size: 0,
    align: 'left',
    multiline: op.kind === 'multiline',
    max_len: 0,
    options: [],
    caption: '',
    action: null,
    export_value: op.export_value ?? '',
    date_format: op.date_format ?? 'mm/dd/yyyy',
    barcode: op.barcode ?? null,
  }
  const { type: _t, page: _p, rect: _r, kind: _k, name: _n, export_value: _e, date_format: _d, default: _df, barcode: _b, ...rest } = op
  return applyPatch(base, rest)
}

/** All designer fields (existing + new) for the current state. */
export function designFields(details: FieldDetail[], ops: PendingOp[]): DesignField[] {
  const updates = new Map<string, PendingOp>()
  const deletes = new Set<string>()
  const deletedWhole = new Set<string>()
  for (const p of ops) {
    if (p.op.type === 'update_field') updates.set(keyOfExisting(p.op.field_name, p.op.widget), p)
    else if (p.op.type === 'delete_field') {
      if (p.op.widget == null) deletedWhole.add(p.op.field_name)
      else deletes.add(keyOfExisting(p.op.field_name, p.op.widget))
    }
  }
  const out: DesignField[] = []
  for (const d of details) {
    const key = keyOfExisting(d.name, d.widget)
    const up = updates.get(key)
    const op = up?.op as UpdateFieldOp | undefined
    out.push({
      key,
      source: 'existing',
      opId: up?.id,
      page: d.page,
      rect: op?.rect ?? d.rect,
      name: op?.name ?? d.name,
      origName: d.name,
      widget: d.widget,
      kind: detailKind(d),
      props: op ? applyPatch(detailProps(d), op) : detailProps(d),
      detail: d,
      deleted: deletes.has(key) || deletedWhole.has(d.name),
      dirty: !!op || deletes.has(key) || deletedWhole.has(d.name),
    })
  }
  for (const p of ops) {
    if (p.op.type !== 'add_field') continue
    out.push({ key: keyOfNew(p.id), source: 'new', opId: p.id, page: p.op.page, rect: p.op.rect, name: p.op.name, origName: p.op.name, widget: 0, kind: p.op.kind, props: newProps(p.op), deleted: false, dirty: true })
  }
  return out
}

export function useDesignFields(): DesignField[] {
  const details = useViewer((s) => s.fieldDetails.fields)
  const ops = useViewer((s) => s.ops)
  return useMemo(() => designFields(details, ops), [details, ops])
}

export function currentDesignFields(): DesignField[] {
  const s = useViewer.getState()
  return designFields(s.fieldDetails.fields, s.ops)
}

// ---- edits ------------------------------------------------------------------------------------

function originalValue(d: FieldDetail, k: keyof FieldPatch): unknown {
  const p = detailProps(d)
  switch (k) {
    case 'rect':
      return d.rect
    case 'name':
      return d.name
    case 'max_len':
      return d.max_len ?? 0
    case 'border_color':
      return d.border_color ?? 'none'
    case 'fill_color':
      return d.fill_color ?? 'none'
    case 'options':
      return p.options
    default:
      return (p as unknown as Record<string, unknown>)[k]
  }
}

function sameValue(a: unknown, b: unknown): boolean {
  if (Array.isArray(a) && Array.isArray(b) && a.length === 4 && b.length === 4 && typeof a[0] === 'number') return sameRect(a as RectT, b as RectT, 0.05)
  return JSON.stringify(a) === JSON.stringify(b)
}

/**
 * Apply property patches to several fields as one undo step (or, with `coalesce`, folded into
 * the previous step: live slider / typing changes).
 */
export function patchFields(entries: { key: string; patch: FieldPatch }[], coalesce = false): void {
  const s = useViewer.getState()
  const fields = new Map(designFields(s.fieldDetails.fields, s.ops).map((f) => [f.key, f]))
  let ops = s.ops.slice()
  for (const { key, patch } of entries) {
    const f = fields.get(key)
    if (!f) continue
    const clean: FieldPatch = { ...patch }
    if (clean.rect) clean.rect = roundRect(clean.rect)
    if (f.source === 'new') {
      const i = ops.findIndex((p) => p.id === f.opId)
      if (i < 0) continue
      const cur = ops[i].op as AddFieldOp
      const next: AddFieldOp = { ...cur, ...clean, rect: clean.rect ?? cur.rect, name: clean.name ?? cur.name }
      if (clean.border_color === 'none') next.border_color = undefined
      if (clean.fill_color === 'none') next.fill_color = undefined
      ops[i] = { id: ops[i].id, op: next }
      continue
    }
    const d = f.detail!
    const i = ops.findIndex((p) => p.op.type === 'update_field' && p.op.field_name === d.name && p.op.widget === d.widget)
    const prev = i >= 0 ? (ops[i].op as UpdateFieldOp) : ({ type: 'update_field', page: d.page, field_name: d.name, widget: d.widget } as UpdateFieldOp)
    const merged: Record<string, unknown> = { ...prev, ...clean }
    for (const k of Object.keys(clean) as (keyof FieldPatch)[]) if (sameValue(merged[k], originalValue(d, k))) delete merged[k]
    const meaningful = Object.keys(merged).some((k) => !['type', 'page', 'field_name', 'widget'].includes(k))
    if (!meaningful) {
      if (i >= 0) ops = ops.filter((_, j) => j !== i)
    } else if (i >= 0) ops[i] = { id: ops[i].id, op: merged as unknown as UpdateFieldOp }
    else ops.push({ id: newId(), op: merged as unknown as UpdateFieldOp })
  }
  if (coalesce) useViewer.setState({ ops, future: [] })
  else s.commitOps(ops)
}

/** Delete fields (pending): new ones disappear, existing ones get a `delete_field` op. */
export function deleteFields(keys: string[]): void {
  const s = useViewer.getState()
  const fields = designFields(s.fieldDetails.fields, s.ops).filter((f) => keys.includes(f.key))
  if (!fields.length) return
  const dropNew = new Set(fields.filter((f) => f.source === 'new').map((f) => f.opId))
  const existing = fields.filter((f) => f.source === 'existing' && !f.deleted)
  const dropUpdates = new Set(existing.map((f) => f.opId).filter(Boolean))
  const ops = s.ops.filter((p) => !dropNew.has(p.id) && !dropUpdates.has(p.id))
  for (const f of existing) ops.push({ id: newId(), op: { type: 'delete_field', page: f.page, field_name: f.origName, widget: f.widget } })
  s.commitOps(ops)
  s.setDesign({ fieldSel: s.fieldSel.filter((k) => !keys.includes(k)) })
}

/** Undo a pending deletion of an existing field. */
export function restoreField(key: string): void {
  const s = useViewer.getState()
  s.commitOps(s.ops.filter((p) => !(p.op.type === 'delete_field' && keyOfExisting(p.op.field_name, p.op.widget ?? -1) === key)))
}

export function defaultFieldSize(kind: DesignKind): [number, number] {
  switch (kind) {
    case 'checkbox':
    case 'radio':
      return [14, 14]
    case 'signature':
      return [170, 40]
    case 'initials':
      return [70, 30]
    case 'listbox':
      return [140, 60]
    case 'multiline':
      return [220, 60]
    case 'button':
      return [90, 24]
    case 'image':
      return [100, 80]
    case 'barcode':
      return [90, 90]
    default:
      return [150, 20]
  }
}

const NAME_STEM: Record<DesignKind, string> = {
  get text() { return translate('common.text') },
  multiline: 'Text',
  checkbox: 'Check Box',
  radio: 'Group',
  combobox: 'Dropdown',
  listbox: 'List Box',
  date: 'Date',
  signature: 'Signature',
  initials: 'Initials',
  button: 'Button',
  image: 'Image',
  barcode: 'Barcode',
}

/** Field names in use (saved and pending). */
export function usedNames(): Set<string> {
  return new Set(currentDesignFields().map((f) => f.name))
}

export function uniqueName(stem: string, taken: Set<string> = usedNames()): string {
  let n = 1
  while (taken.has(`${stem}${n}`)) n++
  return `${stem}${n}`
}

/** Build a new field op with sensible defaults for its kind. */
export function newFieldOp(kind: DesignKind, page: number, rect: RectT, taken?: Set<string>, extra: Partial<NewFieldSpec> = {}): AddFieldOp {
  const name = extra.name ?? uniqueName(NAME_STEM[kind], taken)
  const op: AddFieldOp = { type: 'add_field', kind, page, rect: roundRect(rect), name, border_color: '#000000' }
  if (kind === 'combobox' || kind === 'listbox') op.options = ['Option 1', 'Option 2', 'Option 3']
  if (kind === 'radio') op.export_value = 'Choice1'
  if (kind === 'checkbox') op.export_value = 'Yes'
  if (kind === 'date') op.date_format = 'mm/dd/yyyy'
  if (kind === 'button') {
    op.caption = 'Button'
    op.fill_color = '#e5e7eb'
    op.action = { type: 'none' }
  }
  if (kind === 'image') op.fill_color = '#f3f4f6'
  if (kind === 'barcode') op.barcode = { ...DEFAULT_BARCODE }
  if (kind === 'multiline') op.multiline = true
  return { ...op, ...extra, type: 'add_field', kind, page }
}

export function addDesignField(kind: DesignKind, page: number, rect: RectT): string {
  const s = useViewer.getState()
  const id = s.addOp(newFieldOp(kind, page, rect), false)
  s.setDesign({ fieldSel: [keyOfNew(id)] })
  s.setPropsOpen(true)
  return id
}

// ---- arrange ----------------------------------------------------------------------------------

export type ArrangeAction = 'align-left' | 'align-right' | 'align-top' | 'align-bottom' | 'align-center-h' | 'align-center-v' | 'distribute-h' | 'distribute-v' | 'same-width' | 'same-height' | 'same-size'

/** Same geometry as the server's /api/forms-pro/arrange (the first rect is the reference). */
export function arrangeRects(rects: RectT[], action: ArrangeAction): RectT[] {
  const ref = rects[0]
  const w = (r: RectT) => r[2] - r[0]
  const h = (r: RectT) => r[3] - r[1]
  if (action === 'distribute-h' || action === 'distribute-v') {
    if (rects.length < 3) return rects.slice()
    const hor = action === 'distribute-h'
    const order = rects.map((_, i) => i).sort((a, b) => (hor ? rects[a][0] - rects[b][0] : rects[a][1] - rects[b][1]))
    const first = rects[order[0]]
    const last = rects[order[order.length - 1]]
    const total = hor ? last[2] - first[0] : last[3] - first[1]
    const occupied = order.reduce((acc, i) => acc + (hor ? w(rects[i]) : h(rects[i])), 0)
    const gap = (total - occupied) / (order.length - 1)
    const out = rects.slice()
    let cursor = hor ? first[0] : first[1]
    for (const i of order) {
      const r = rects[i]
      out[i] = hor ? [cursor, r[1], cursor + w(r), r[3]] : [r[0], cursor, r[2], cursor + h(r)]
      cursor += (hor ? w(r) : h(r)) + gap
    }
    return out
  }
  return rects.map((r): RectT => {
    switch (action) {
      case 'align-left':
        return [ref[0], r[1], ref[0] + w(r), r[3]]
      case 'align-right':
        return [ref[2] - w(r), r[1], ref[2], r[3]]
      case 'align-top':
        return [r[0], ref[1], r[2], ref[1] + h(r)]
      case 'align-bottom':
        return [r[0], ref[3] - h(r), r[2], ref[3]]
      case 'align-center-h': {
        const cx = (ref[0] + ref[2]) / 2
        return [cx - w(r) / 2, r[1], cx + w(r) / 2, r[3]]
      }
      case 'align-center-v': {
        const cy = (ref[1] + ref[3]) / 2
        return [r[0], cy - h(r) / 2, r[2], cy + h(r) / 2]
      }
      case 'same-width':
        return [r[0], r[1], r[0] + w(ref), r[3]]
      case 'same-height':
        return [r[0], r[1], r[2], r[1] + h(ref)]
      case 'same-size':
        return [r[0], r[1], r[0] + w(ref), r[1] + h(ref)]
      default:
        return r
    }
  })
}

/** Align / distribute / equalise the selected fields (client side; saved with the other edits). */
export function arrangeSelected(action: ArrangeAction): void {
  const s = useViewer.getState()
  const all = designFields(s.fieldDetails.fields, s.ops)
  // The first selected field is the reference, like Acrobat's "anchor" field.
  const sel = s.fieldSel.map((k) => all.find((f) => f.key === k)).filter((f): f is DesignField => !!f && !f.deleted)
  if (sel.length < 2) return
  const next = arrangeRects(
    sel.map((f) => f.rect),
    action,
  )
  patchFields(sel.map((f, i) => ({ key: f.key, patch: { rect: next[i] } })))
}

/** Move the selected fields by (dx, dy) points. */
export function nudgeSelected(dx: number, dy: number, coalesce = false): void {
  const s = useViewer.getState()
  const all = designFields(s.fieldDetails.fields, s.ops)
  const sel = all.filter((f) => s.fieldSel.includes(f.key) && !f.deleted)
  patchFields(
    sel.map((f) => ({ key: f.key, patch: { rect: [f.rect[0] + dx, f.rect[1] + dy, f.rect[2] + dx, f.rect[3] + dy] as RectT } })),
    coalesce,
  )
}

/** Copy pending (new) fields onto other pages at the same position; existing ones go through the server. */
export function duplicateNewFields(keys: string[], pages: number[]): number {
  const s = useViewer.getState()
  const all = designFields(s.fieldDetails.fields, s.ops)
  const ops = s.ops.slice()
  let n = 0
  for (const f of all) {
    if (!keys.includes(f.key) || f.source !== 'new') continue
    const src = ops.find((p) => p.id === f.opId)?.op as AddFieldOp | undefined
    if (!src) continue
    for (const page of pages) {
      if (page === src.page) continue
      // Same name: Acrobat's "Duplicate" keeps one value shared by every copy.
      ops.push({ id: newId(), op: { ...src, page } })
      n++
    }
  }
  if (n) s.commitOps(ops)
  return n
}

/** Copy the selected fields on the same page, offset by `dy` points (new names). */
export function copySelectedBelow(dy = 28): void {
  const s = useViewer.getState()
  const all = designFields(s.fieldDetails.fields, s.ops)
  const taken = new Set(all.map((f) => f.name))
  const ops = s.ops.slice()
  const keys: string[] = []
  for (const f of all) {
    if (!s.fieldSel.includes(f.key) || f.deleted || f.kind === 'unknown') continue
    const rect: RectT = [f.rect[0], f.rect[1] + dy, f.rect[2], f.rect[3] + dy]
    const props = f.props
    const op = newFieldOp(f.kind, f.page, rect, taken, {
      tooltip: props.tooltip || undefined,
      required: props.required || undefined,
      readonly: props.readonly || undefined,
      border_color: props.border_color ?? undefined,
      fill_color: props.fill_color ?? undefined,
      text_color: props.text_color,
      font: props.font,
      font_size: props.font_size || undefined,
      align: props.align,
      options: props.options.length ? props.options : undefined,
      caption: props.caption || undefined,
      action: props.action ?? undefined,
      export_value: props.export_value || undefined,
      // a radio copy joins its group
      ...(f.kind === 'radio' ? { name: f.name, export_value: uniqueName('Choice', new Set(all.filter((x) => x.name === f.name).map((x) => x.props.export_value))) } : {}),
    })
    taken.add(op.name)
    const id = newId()
    ops.push({ id, op })
    keys.push(keyOfNew(id))
  }
  if (!keys.length) return
  s.commitOps(ops)
  s.setDesign({ fieldSel: keys })
}

// ---- save: new fields -> forms endpoints ---------------------------------------------------------

/** An action the server accepts (an incomplete one, e.g. a submit without a URL, becomes "none"). */
export function validAction(a: FieldAction | undefined | null): FieldAction {
  if (!a) return { type: 'none' }
  if ((a.type === 'submit' || a.type === 'uri') && !a.url?.trim()) return { type: 'none' }
  if (a.type === 'javascript' && !a.script?.trim()) return { type: 'none' }
  if (a.type === 'goto' && !a.page) return { ...a, page: 1 }
  return a
}

function standardType(kind: DesignKind): string {
  switch (kind) {
    case 'multiline':
      return 'text'
    case 'initials':
      return 'signature'
    default:
      return kind
  }
}

const colorOrNull = (c: string | undefined) => (c && c !== 'none' ? c : null)

/**
 * Split the pending ops for Save: new standard fields (POST /api/forms/add-fields), new
 * buttons / image buttons / barcodes (POST /api/forms-pro/add-fields), and `update_field` ops
 * that give new fields the properties add-fields does not take (font, alignment, visibility...).
 */
export function newFieldsForSave(ops: PendingOp[]): { standard: Record<string, unknown>[]; pro: Record<string, unknown>[]; followUps: EditOp[] } {
  const standard: Record<string, unknown>[] = []
  const pro: Record<string, unknown>[] = []
  const followUps: EditOp[] = []
  const nameCount = new Map<string, number>()
  for (const p of ops) if (p.op.type === 'add_field') nameCount.set(p.op.name, (nameCount.get(p.op.name) ?? 0) + 1)
  for (const p of ops) {
    const op = p.op
    if (op.type !== 'add_field') continue
    if (isProKind(op.kind)) {
      pro.push({
        type: op.kind,
        name: op.name,
        page: op.page,
        rect: op.rect,
        caption: op.caption ?? (op.kind === 'button' ? op.name : null),
        tooltip: op.tooltip || null,
        action: validAction(op.action),
        appearance: {
          bg: colorOrNull(op.fill_color),
          border: colorOrNull(op.border_color),
          text_color: op.text_color ?? '#111827',
          font_size: op.font_size ?? 11,
          border_width: op.border_width ?? 1,
        },
        barcode: op.barcode ?? DEFAULT_BARCODE,
      })
    } else {
      standard.push({
        type: standardType(op.kind),
        name: op.name,
        page: op.page,
        rect: op.rect,
        options: op.kind === 'radio' ? [op.export_value || 'Choice1'] : op.options ? normOptions(op.options).map((o) => o[1]) : null,
        default: op.default ?? null,
        required: !!op.required,
        readonly: !!op.readonly,
        multiline: op.kind === 'multiline' || !!op.multiline,
        font_size: op.font_size ?? 0,
        border_color: colorOrNull(op.border_color),
        fill_color: colorOrNull(op.fill_color),
        text_color: op.text_color ?? '#000000',
        max_len: op.max_len || null,
        tooltip: op.tooltip || null,
        date_format: op.date_format ?? 'mm/dd/yyyy',
      })
    }
    // Properties the add-fields endpoints do not set: one follow-up edit (unique names only).
    if ((nameCount.get(op.name) ?? 0) > 1) continue
    const extra: FieldPatch = {}
    if (op.visibility && op.visibility !== 'visible') extra.visibility = op.visibility
    if (op.font && op.font !== 'helv') extra.font = op.font
    if (op.align && op.align !== 'left') extra.align = op.align
    if (op.border_style && op.border_style !== 'solid') extra.border_style = op.border_style
    if (op.border_width != null && op.border_width !== 1 && !isProKind(op.kind)) extra.border_width = op.border_width
    if (op.options && op.options.some((o) => typeof o !== 'string' && o[0] !== o[1])) extra.options = op.options
    if (Object.keys(extra).length) followUps.push({ type: 'update_field', page: op.page, field_name: op.name, widget: 0, ...extra })
  }
  return { standard, pro, followUps }
}

// ---- server calls -----------------------------------------------------------------------------

interface FieldDetailsResponse {
  fields: FieldDetail[]
  tabs: Record<string, 'rows' | 'columns' | 'structure' | null>
  calc_order: string[]
}

/** Load (or reload) the field details of a document version into its store. */
export async function loadFieldDetails(store: DocStore, force = false): Promise<void> {
  const st = store.getState()
  const fid = st.fileId
  if (!fid) return
  const cur = st.fieldDetails
  if (!force && cur.fileId === fid && (cur.status === 'ready' || cur.status === 'loading')) return
  store.setState({ fieldDetails: { ...cur, status: 'loading', fileId: fid, error: null } })
  try {
    const q = st.password ? `?password=${encodeURIComponent(st.password)}` : ''
    const r = await getJson<FieldDetailsResponse>(`/api/edit/field-details/${fid}${q}`)
    if (store.getState().fileId !== fid) return
    store.setState({ fieldDetails: { status: 'ready', fileId: fid, fields: r.fields, tabs: r.tabs, calcOrder: r.calc_order, error: null } })
  } catch (e) {
    if (store.getState().fileId !== fid) return
    store.setState({ fieldDetails: { ...store.getState().fieldDetails, status: 'error', error: (e as Error).message } })
  }
}

export function activeDocStore(): DocStore | undefined {
  const id = useViewer.getState().fileId
  return id ? docStore(id) : undefined
}

export function formsPro(path: string, body: Record<string, unknown>): Promise<ToolResult> {
  return runTool(`/api/forms-pro/${path}`, body)
}

export function detectFields(fileId: string, password: string | undefined): Promise<ToolResult> {
  return runTool('/api/forms-pro/detect', { file_id: fileId, password: password ?? null })
}

export function proposalsFrom(r: ToolResult): FieldProposal[] {
  const raw = (r.data?.proposals as Record<string, unknown>[] | undefined) ?? []
  return raw.map((p) => ({
    id: newId(),
    page: Number(p.page),
    rect: (p.rect as number[]).map(Number) as RectT,
    type: (p.type as FieldProposal['type']) ?? 'text',
    suggested_name: String(p.suggested_name ?? 'field'),
    label: String(p.label ?? ''),
    confidence: Number(p.confidence ?? 0.5),
  }))
}

/** Turn accepted proposals into pending new fields. */
export function acceptProposals(ids: string[]): number {
  const s = useViewer.getState()
  const taken = usedNames()
  const ops = s.ops.slice()
  let n = 0
  for (const p of s.proposals) {
    if (!ids.includes(p.id)) continue
    const kind: DesignKind = p.type
    const stem = p.suggested_name.replace(/[^\w -]+/g, '').trim() || 'Field'
    const name = taken.has(stem) ? uniqueName(`${stem}_`, taken) : stem
    taken.add(name)
    ops.push({ id: newId(), op: newFieldOp(kind, p.page, p.rect, taken, { name, tooltip: p.label || undefined }) })
    n++
  }
  if (n) s.commitOps(ops)
  s.setDesign({ proposals: s.proposals.filter((p) => !ids.includes(p.id)) })
  return n
}
