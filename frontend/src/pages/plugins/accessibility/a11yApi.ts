/**
 * Types and fetchers for the accessibility workspace. Backend: app/tools/accessibility_fix.py
 * (/api/a11y/*), the audit in app/tools/review.py (/api/review/accessibility) and the PDF/UA rules in
 * app/tools/standards.py (/api/standards/check, /api/standards/pdfua/declare).
 *
 * Every bounding box the a11y endpoints report is in PDF points from the top-left of the *unrotated*
 * page (PyMuPDF space); `toDisplay` / `fromDisplay` convert to and from the rendered (rotated) page.
 */
import { createContext, useContext } from 'react'
import { ApiError, getJson } from '../../../lib/api'
import { translate } from '../../../lib/i18n'

export type BBox = [number, number, number, number]

export interface TagNode {
  id: string
  type: string
  role: string
  title: string | null
  alt: string | null
  actual_text: string | null
  lang: string | null
  expansion: string | null
  page: number | null
  pages: number[]
  bbox: BBox | null
  /** The element's /ID (header cells are referenced by it from data cells' Headers). */
  element_id?: string | null
  /** Class names (/C) from the class map. */
  classes?: string[]
  /** Table attributes (cells and tables only). */
  rowspan?: number
  colspan?: number
  scope?: 'Row' | 'Column' | 'Both' | null
  headers?: string[]
  summary?: string | null
  text?: string
  children: TagNode[]
}

/** An attribute object of the class map, e.g. { O: 'Layout', TextAlign: 'Center' }. */
export type AttrObject = Record<string, string | number | boolean | (string | number)[]>

export interface TagsReport {
  tagged: boolean
  marked: boolean
  language: string | null
  title: string | null
  role_map: Record<string, string>
  class_map?: Record<string, AttrObject[]>
  element_counts: Record<string, number>
  untagged_total: number
  untagged: { page: number; untagged: number; tagged: number; artifacts: number }[]
  tree: TagNode[]
}

export interface OrderElement {
  order: number
  id: string
  type: string
  role: string
  bbox: BBox | null
  text: string
}

export interface ReadingOrder {
  page: number
  tagged: boolean
  elements: OrderElement[]
}

export interface Figure {
  id: string
  number: number
  tagged: boolean
  page: number | null
  xref: number | null
  form_xref?: number
  bbox: BBox | null
  alt: string | null
  actual_text: string | null
  thumbnail?: string | null
}

export interface FiguresReport {
  figures: Figure[]
  without_alt: number
}

export interface PageDims {
  /** Displayed (rotated) size in points, as /pdf-info reports it. */
  width: number
  height: number
  rotation: number
}

export const enc = encodeURIComponent

export const fetchTags = (fileId: string) => getJson<TagsReport>(`/api/a11y/tags/${enc(fileId)}?include_text=true`)
export const fetchOrder = (fileId: string, page: number) => getJson<ReadingOrder>(`/api/a11y/reading-order/${enc(fileId)}/${page}`)
export const fetchFigures = (fileId: string) => getJson<FiguresReport>(`/api/a11y/figures/${enc(fileId)}?thumbnails=true`)

export const message = (e: unknown) => (e instanceof ApiError || e instanceof Error ? e.message : String(e))

/** Unrotated page size (the space bboxes are reported in). */
export function unrotatedSize(d: PageDims): { w: number; h: number } {
  const r = ((d.rotation % 360) + 360) % 360
  return r === 90 || r === 270 ? { w: d.height, h: d.width } : { w: d.width, h: d.height }
}

function rotPoint(x: number, y: number, d: PageDims): [number, number] {
  const { w, h } = unrotatedSize(d)
  switch (((d.rotation % 360) + 360) % 360) {
    case 90:
      return [h - y, x]
    case 180:
      return [w - x, h - y]
    case 270:
      return [y, w - x]
    default:
      return [x, y]
  }
}

/** Unrotated bbox -> displayed rect {x, y, w, h}. */
export function toDisplay(b: BBox, d: PageDims): { x: number; y: number; w: number; h: number } {
  const [ax, ay] = rotPoint(b[0], b[1], d)
  const [bx, by] = rotPoint(b[2], b[3], d)
  const x = Math.min(ax, bx)
  const y = Math.min(ay, by)
  return { x, y, w: Math.abs(bx - ax), h: Math.abs(by - ay) }
}

/** Displayed rect corners -> unrotated bbox (inverse of toDisplay). */
export function fromDisplay(x0: number, y0: number, x1: number, y1: number, d: PageDims): BBox {
  const { w, h } = unrotatedSize(d)
  const inv = (x: number, y: number): [number, number] => {
    switch (((d.rotation % 360) + 360) % 360) {
      case 90:
        return [y, h - x]
      case 180:
        return [w - x, h - y]
      case 270:
        return [w - y, x]
      default:
        return [x, y]
    }
  }
  const [ax, ay] = inv(x0, y0)
  const [bx, by] = inv(x1, y1)
  const r = (v: number) => Math.round(v * 100) / 100
  return [r(Math.min(ax, bx)), r(Math.min(ay, by)), r(Math.max(ax, bx)), r(Math.max(ay, by))]
}

// ---- tree helpers -------------------------------------------------------------------------------

export function flattenTree(nodes: TagNode[], out: TagNode[] = []): TagNode[] {
  for (const n of nodes) {
    out.push(n)
    flattenTree(n.children, out)
  }
  return out
}

export function findNode(nodes: TagNode[], id: string): TagNode | null {
  for (const n of nodes) {
    if (n.id === id) return n
    if (id.startsWith(n.id + '.')) {
      const hit = findNode(n.children, id)
      if (hit) return hit
    }
  }
  return null
}

export const parentId = (id: string): string => (id.includes('.') ? id.slice(0, id.lastIndexOf('.')) : 'root')
export const indexOf = (id: string): number => Number(id.slice(id.lastIndexOf('.') + 1))

/**
 * A fingerprint of a tag that survives path-id shifts: its page, box and text. Null when the tag
 * has neither a box nor text (pure containers), which is too weak to find it again.
 */
export function nodeSig(n: TagNode): string | null {
  const text = (n.text ?? '').trim().slice(0, 120)
  if (!n.bbox && !text) return null
  const b = n.bbox ? n.bbox.map((v) => Math.round(v)).join(',') : '-'
  return `${n.page ?? '-'}|${b}|${text}`
}

const segs = (id: string): number[] => (id === 'root' || id === '' ? [] : id.split('.').map(Number))
const join = (s: number[]): string => s.join('.')
const hasPrefix = (pre: number[], s: number[]) => s.length > pre.length && pre.every((v, i) => s[i] === v)

/**
 * Predict how path ids change after a tags/edit "move" of `src` under `parent` ("root" or an id)
 * at `index` (in the parent's kids after detaching `src`; undefined appends). Returns a mapper
 * from old ids to new ids. Appending is estimated from the element children in `tree` (trailing
 * marked content is not in the tree), so callers verify the result against the re-read tree.
 */
export function remapAfterMove(src: string, parent: string, index: number | undefined, tree: TagNode[]): (id: string) => string {
  const S = segs(src)
  const P = S.slice(0, -1)
  const i = S[S.length - 1]
  const detach = (s: number[]): number[] => {
    if (hasPrefix(P, s) && s[P.length] > i) {
      const c = s.slice()
      c[P.length] -= 1
      return c
    }
    return s
  }
  const Q = detach(segs(parent))
  let j = index
  if (j === undefined) {
    const kids = parent === 'root' ? tree : (findNode(tree, parent)?.children ?? [])
    const after = kids.filter((k) => k.id !== src).map((k) => detach(segs(k.id))[Q.length])
    j = after.length ? Math.max(...after) + 1 : 0
  }
  const at = j
  const insert = (s: number[]): number[] => {
    if (hasPrefix(Q, s) && s[Q.length] >= at) {
      const c = s.slice()
      c[Q.length] += 1
      return c
    }
    return s
  }
  const newSrc = [...Q, at]
  return (id: string) => {
    const s = segs(id)
    if (id === src || hasPrefix(S, s)) return join([...newSrc, ...s.slice(S.length)])
    return join(insert(detach(s)))
  }
}

/** Predict path ids after unwrapping (tags/edit "delete") `id`: its children take its place. */
export function remapAfterUnwrap(id: string, tree: TagNode[]): (x: string) => string | null {
  const S = segs(id)
  const P = S.slice(0, -1)
  const i = S[S.length - 1]
  const node = findNode(tree, id)
  const n = node && node.children.length ? Math.max(...node.children.map((c) => indexOf(c.id))) + 1 : 0
  return (x: string) => {
    if (x === id) return null
    const s = segs(x)
    if (hasPrefix(S, s)) return join([...P, i + s[S.length], ...s.slice(S.length + 1)])
    if (hasPrefix(P, s) && s[P.length] > i) {
      const c = s.slice()
      c[P.length] += n - 1
      return join(c)
    }
    return x
  }
}

/** Grid layout of table rows honouring spans: column index of every cell and the table width. */
export function layoutGrid(rows: { id: string }[][], spanOf: (id: string) => { rs: number; cs: number }): { col: Map<string, number>; width: number } {
  const taken = new Set<string>()
  const col = new Map<string, number>()
  let width = 0
  rows.forEach((row, r) => {
    let c = 0
    for (const cell of row) {
      while (taken.has(`${r},${c}`)) c++
      const { rs, cs } = spanOf(cell.id)
      col.set(cell.id, c)
      for (let dr = 0; dr < rs; dr++) for (let dc = 0; dc < cs; dc++) taken.add(`${r + dr},${c + dc}`)
      c += cs
      width = Math.max(width, c)
    }
  })
  return { col, width }
}

// ---- region tool (draw a box on the page, then tag it or add it to a tag) ---------------------------

export interface RegionSelection {
  page: number
  rect: BBox
}

export interface RegionTool {
  /** 'select': dragging on the page draws the selection instead of an artifact region. */
  selecting: boolean
  setSelecting: (on: boolean) => void
  selection: RegionSelection | null
  setSelection: (s: RegionSelection | null) => void
}

const INERT: RegionTool = { selecting: false, setSelecting: () => {}, selection: null, setSelection: () => {} }

export const RegionContext = createContext<RegionTool>(INERT)

export function useRegionTool(): RegionTool {
  return useContext(RegionContext)
}

/** Region types offered by the Tag region tool: [tags/edit type, label]. 'Artifact' marks background. */
export const REGION_TYPES: [string, string][] = [
  ['P', 'Text'], ['H1', 'Heading 1'], ['H2', 'Heading 2'], ['H3', 'Heading 3'], ['H4', 'Heading 4'], ['H5', 'Heading 5'],
  ['H6', 'Heading 6'], ['Figure', 'Figure'], ['Table', 'Table'], ['L', 'List'], ['Formula', 'Formula'], ['Artifact', 'Background'],
] // prettier-ignore

/**
 * Estimate RowSpan/ColSpan of table cells from their boxes: the number of column (row) starts the
 * cell covers. The tags report does not include span attributes, so this is a layout estimate.
 */
export function estimateSpans(rows: TagNode[][]): Map<string, { rs: number; cs: number }> {
  const cells = rows.flat().filter((c) => c.bbox)
  const starts = (vals: number[]) => {
    const out: number[] = []
    for (const v of [...vals].sort((a, b) => a - b)) if (!out.length || v - out[out.length - 1] > 2) out.push(v)
    return out
  }
  const xs = starts(cells.map((c) => c.bbox![0]))
  const ys = starts(cells.map((c) => c.bbox![1]))
  const res = new Map<string, { rs: number; cs: number }>()
  for (const c of rows.flat()) {
    if (!c.bbox) {
      res.set(c.id, { rs: 1, cs: 1 })
      continue
    }
    const [x0, y0, x1, y1] = c.bbox
    const cs = Math.max(1, xs.filter((x) => x >= x0 - 2 && x < x1 - 2).length)
    const rs = Math.max(1, ys.filter((y) => y >= y0 - 2 && y < y1 - 2).length)
    res.set(c.id, { rs, cs })
  }
  return res
}

// ---- structure types ------------------------------------------------------------------------------

export const COMMON_TYPES = [
  'Document', 'Part', 'Art', 'Sect', 'Div', 'P', 'H1', 'H2', 'H3', 'H4', 'H5', 'H6', 'H', 'Title',
  'L', 'LI', 'Lbl', 'LBody', 'Table', 'THead', 'TBody', 'TFoot', 'TR', 'TH', 'TD', 'Figure', 'Formula',
  'Caption', 'Link', 'Annot', 'Form', 'Note', 'Reference', 'BibEntry', 'Quote', 'BlockQuote', 'Code',
  'Span', 'Em', 'Strong', 'TOC', 'TOCI', 'Index', 'Aside', 'NonStruct', 'Private',
] // prettier-ignore

export const TYPE_LABELS: Record<string, string> = {
  get P() { return translate('accessibility.a11yApi.paragraph') },
  get H() { return translate('accessibility.a11yApi.heading') },
  get H1() { return translate('accessibility.a11yApi.heading1') },
  get H2() { return translate('accessibility.a11yApi.heading2') },
  get H3() { return translate('accessibility.a11yApi.heading3') },
  get H4() { return translate('accessibility.a11yApi.heading4') },
  get H5() { return translate('accessibility.a11yApi.heading5') },
  get H6() { return translate('accessibility.a11yApi.heading6') },
  get L() { return translate('accessibility.a11yApi.list') },
  get LI() { return translate('accessibility.a11yApi.listItem') },
  get Lbl() { return translate('accessibility.a11yApi.label') },
  get LBody() { return translate('accessibility.a11yApi.listBody') },
  get TR() { return translate('accessibility.a11yApi.tableRow') },
  get TH() { return translate('accessibility.a11yApi.headerCell') },
  get TD() { return translate('accessibility.a11yApi.dataCell') },
  get THead() { return translate('accessibility.a11yApi.tableHead') },
  get TBody() { return translate('accessibility.a11yApi.tableBody') },
  get TFoot() { return translate('accessibility.a11yApi.tableFoot') },
  get Sect() { return translate('common.section') },
  get Art() { return translate('common.article') },
  get Div() { return translate('accessibility.a11yApi.division') },
  get TOCI() { return translate('accessibility.a11yApi.tocItem') },
}

/** Overlay colour family for a standard role. */
export function roleColor(role: string): string {
  if (/^H\d?$/.test(role) || role === 'Title') return '#7c3aed'
  if (role === 'Figure' || role === 'Formula') return '#059669'
  if (['Table', 'TR', 'TH', 'TD', 'THead', 'TBody', 'TFoot'].includes(role)) return '#ea580c'
  if (['L', 'LI', 'Lbl', 'LBody'].includes(role)) return '#0891b2'
  if (['Link', 'Annot', 'Form', 'Reference'].includes(role)) return '#db2777'
  if (role === 'Caption' || role === 'Note') return '#ca8a04'
  return '#2563eb'
}

export const inputCls =
  'w-full rounded-lg border border-border-strong bg-surface px-2.5 py-1.5 text-sm text-fg shadow-[0_1px_2px_rgb(15_23_42/0.04)] placeholder:text-muted focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-brand-500 disabled:opacity-60'

export const labelCls = 'mb-1 block text-xs font-medium text-muted'

export const LANG_RE = /^[A-Za-z]{1,8}(-[A-Za-z0-9]{1,8})*$/
