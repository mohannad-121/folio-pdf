/**
 * Every script of the open document, keyed the way the runtime and the debugger name them:
 *
 *   doc:<name>               document-level script (name tree), run once when the document opens
 *   open                     the open action
 *   doc-event:<WillSave...>  document events
 *   page:<n>:<Open|Close>    page events (1-based page)
 *   field:<name>:<event>     field events (Keystroke, Format, Validate, Calculate, Mouse Up...)
 *
 * Read with pdf.js (getJSActions / getFieldObjects / page.getJSActions), which works offline and
 * on every plan; GET /api/scripting/{file_id} is the fallback.
 */
import type { PDFDocumentProxy } from 'pdfjs-dist'
import { getJson } from '../../lib/api'
import type { ScriptRef } from './protocol'

export const DOC_EVENTS = ['WillClose', 'WillSave', 'DidSave', 'WillPrint', 'DidPrint'] as const
export type DocEventName = (typeof DOC_EVENTS)[number]
export const FIELD_EVENTS = ['Keystroke', 'Format', 'Validate', 'Calculate', 'Mouse Up', 'Mouse Down', 'Mouse Enter', 'Mouse Exit', 'Focus', 'Blur'] as const
export type FieldEventName = (typeof FIELD_EVENTS)[number]

export interface DocScripts {
  named: ScriptRef[]
  openAction: ScriptRef[]
  docEvents: Partial<Record<DocEventName, ScriptRef[]>>
  pages: Record<number, { Open?: ScriptRef[]; Close?: ScriptRef[] }>
  fields: Record<string, Partial<Record<FieldEventName, ScriptRef[]>>>
  calcOrder: string[]
  count: number
}

export function emptyScripts(): DocScripts {
  return { named: [], openAction: [], docEvents: {}, pages: {}, fields: {}, calcOrder: [], count: 0 }
}

function entries(x: unknown): [string, unknown][] {
  if (!x) return []
  if (x instanceof Map) return [...x.entries()] as [string, unknown][]
  if (typeof x === 'object') return Object.entries(x as Record<string, unknown>)
  return []
}

function codes(v: unknown): string[] {
  const arr = Array.isArray(v) ? v : v == null ? [] : [v]
  return arr.filter((c): c is string => typeof c === 'string' && c.trim() !== '')
}

const PDFJS_FIELD_EVENT: Record<string, FieldEventName> = {
  Keystroke: 'Keystroke',
  Format: 'Format',
  Validate: 'Validate',
  Calculate: 'Calculate',
  Action: 'Mouse Up',
  'Mouse Up': 'Mouse Up',
  'Mouse Down': 'Mouse Down',
  'Mouse Enter': 'Mouse Enter',
  'Mouse Exit': 'Mouse Exit',
  Focus: 'Focus',
  Blur: 'Blur',
}

function add(list: ScriptRef[] | undefined, ref: ScriptRef): ScriptRef[] {
  const l = list ?? []
  if (!l.some((x) => x.code === ref.code)) l.push({ ...ref, key: l.length ? `${ref.key}#${l.length + 1}` : ref.key })
  return l
}

function count(s: DocScripts): number {
  let n = s.named.length + s.openAction.length
  for (const l of Object.values(s.docEvents)) n += l?.length ?? 0
  for (const p of Object.values(s.pages)) n += (p.Open?.length ?? 0) + (p.Close?.length ?? 0)
  for (const f of Object.values(s.fields)) for (const l of Object.values(f)) n += l?.length ?? 0
  return n
}

/** Collect with pdf.js. */
export async function scriptsFromPdfjs(doc: PDFDocumentProxy): Promise<DocScripts> {
  const s = emptyScripts()
  const loose = doc as unknown as {
    getJSActions(): Promise<unknown>
    getFieldObjects(): Promise<unknown>
    getCalculationOrderIds(): Promise<string[] | null>
  }
  for (const [key, val] of entries(await loose.getJSActions())) {
    for (const code of codes(val)) {
      if (key === 'OpenAction') s.openAction = add(s.openAction, { key: 'open', code, label: 'Open action' })
      else if ((DOC_EVENTS as readonly string[]).includes(key)) {
        const ev = key as DocEventName
        s.docEvents[ev] = add(s.docEvents[ev], { key: `doc-event:${ev}`, code, label: `Document ${ev.replace(/([a-z])([A-Z])/g, '$1 $2').toLowerCase()}` })
      } else s.named = add(s.named, { key: `doc:${key}`, code, label: `Document script "${key}"` })
    }
  }
  const idToName = new Map<string, string>()
  for (const [name, widgets] of entries(await loose.getFieldObjects())) {
    const list = Array.isArray(widgets) ? (widgets as { id?: string; actions?: unknown }[]) : []
    for (const w of list) {
      if (w.id) idToName.set(String(w.id), name)
      for (const [ev, val] of entries(w.actions)) {
        const fev = PDFJS_FIELD_EVENT[ev]
        if (!fev) continue
        for (const code of codes(val)) {
          const f = (s.fields[name] ??= {})
          f[fev] = add(f[fev], { key: `field:${name}:${fev}`, code, label: `${name}: ${fev.toLowerCase()}` })
        }
      }
    }
  }
  try {
    const ids = (await loose.getCalculationOrderIds()) ?? []
    s.calcOrder = ids.map((id) => idToName.get(String(id))).filter((n): n is string => !!n)
  } catch {
    // no calculation order
  }
  const pages = Math.min(doc.numPages, 500)
  await Promise.all(
    Array.from({ length: pages }, async (_, i) => {
      try {
        const page = await doc.getPage(i + 1)
        const acts = await (page as unknown as { getJSActions(): Promise<unknown> }).getJSActions()
        for (const [ev, val] of entries(acts)) {
          const which = ev === 'PageOpen' ? 'Open' : ev === 'PageClose' ? 'Close' : null
          if (!which) continue
          for (const code of codes(val)) {
            const p = (s.pages[i + 1] ??= {})
            p[which] = add(p[which], { key: `page:${i + 1}:${which}`, code, label: `Page ${i + 1} ${which.toLowerCase()}` })
          }
        }
      } catch {
        // unreadable page: no page scripts
      }
    }),
  )
  for (const name of Object.keys(s.fields)) if (s.fields[name]?.Calculate && !s.calcOrder.includes(name)) s.calcOrder.push(name)
  s.count = count(s)
  return s
}

interface InventoryRow {
  name?: string
  field?: string
  page?: number | null
  event?: string
  code?: string | null
  type?: string
}

interface Inventory {
  document_scripts: InventoryRow[]
  open_action: (InventoryRow & { chain?: InventoryRow[] }) | null
  document_actions: InventoryRow[]
  page_actions: InventoryRow[]
  field_actions: InventoryRow[]
  calc_order?: string[]
}

const API_FIELD_EVENT: Record<string, FieldEventName> = {
  keystroke: 'Keystroke',
  format: 'Format',
  validate: 'Validate',
  calculate: 'Calculate',
  'mouse-up': 'Mouse Up',
  'mouse-down': 'Mouse Down',
  'mouse-enter': 'Mouse Enter',
  'mouse-exit': 'Mouse Exit',
  focus: 'Focus',
  blur: 'Blur',
}
const API_DOC_EVENT: Record<string, DocEventName> = { 'will-close': 'WillClose', 'will-save': 'WillSave', 'did-save': 'DidSave', 'will-print': 'WillPrint', 'did-print': 'DidPrint' }

/** Collect from the server's inventory (GET /api/scripting/{file_id}). */
export async function scriptsFromApi(fileId: string, password?: string | null): Promise<DocScripts> {
  const q = password ? `?password=${encodeURIComponent(password)}` : ''
  const inv = await getJson<Inventory>(`/api/scripting/${fileId}${q}`)
  const s = emptyScripts()
  for (const r of inv.document_scripts ?? []) if (r.code) s.named = add(s.named, { key: `doc:${r.name}`, code: r.code, label: `Document script "${r.name}"` })
  const oa = inv.open_action
  for (const r of oa?.chain ?? (oa ? [oa] : [])) if (r.code) s.openAction = add(s.openAction, { key: 'open', code: r.code, label: 'Open action' })
  for (const r of inv.document_actions ?? []) {
    const ev = API_DOC_EVENT[r.event ?? '']
    if (ev && r.code) s.docEvents[ev] = add(s.docEvents[ev], { key: `doc-event:${ev}`, code: r.code, label: `Document ${r.event}` })
  }
  for (const r of inv.page_actions ?? []) {
    const which = r.event === 'open' ? 'Open' : r.event === 'close' ? 'Close' : null
    if (!which || !r.code || !r.page) continue
    const p = (s.pages[r.page] ??= {})
    p[which] = add(p[which], { key: `page:${r.page}:${which}`, code: r.code, label: `Page ${r.page} ${r.event}` })
  }
  for (const r of inv.field_actions ?? []) {
    const ev = API_FIELD_EVENT[r.event ?? '']
    if (!ev || !r.code || !r.field) continue
    const f = (s.fields[r.field] ??= {})
    f[ev] = add(f[ev], { key: `field:${r.field}:${ev}`, code: r.code, label: `${r.field}: ${ev.toLowerCase()}` })
  }
  s.calcOrder = inv.calc_order ?? Object.keys(s.fields).filter((n) => s.fields[n]?.Calculate)
  s.count = count(s)
  return s
}

/** pdf.js first, the server inventory if pdf.js cannot read the scripts. */
export async function loadDocScripts(doc: PDFDocumentProxy | null, fileId: string, password?: string | null): Promise<DocScripts> {
  if (doc) {
    try {
      return await scriptsFromPdfjs(doc)
    } catch {
      // fall through to the server
    }
  }
  return scriptsFromApi(fileId, password)
}

/** Scripts of one field event, joined (a chain of actions runs in order). */
export function fieldScripts(s: DocScripts | null, field: string, ev: FieldEventName): ScriptRef[] {
  return s?.fields[field]?.[ev] ?? []
}
