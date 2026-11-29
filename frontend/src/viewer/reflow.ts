/**
 * Reflow ("Liquid Mode") reading view helpers. Tagged PDFs are reflowed from their structure tree
 * (GET /api/extract/structure-blocks: headings, paragraphs, lists, tables with cells, figures with
 * their boxes); untagged PDFs from per-page text spans with headings inferred from font size.
 * Pure functions apart from `fetchStructureBlocks`; `ReflowView` renders the result.
 */
import { apiFetch } from '../lib/api'
import type { PageTextSpans, RectT, TextBlock, TextLine, TextSpan } from './types'

export type ReflowKind = 'h1' | 'h2' | 'h3' | 'p' | 'li'

export interface ReflowBlock {
  kind: ReflowKind
  text: string
  /** Dominant style of the block. */
  bold: boolean
  italic: boolean
  mono: boolean
  /** Box on the displayed page (points, top-left origin), for keeping the reading position. */
  bbox?: RectT
}

export interface ReflowPage {
  page: number
  blocks: ReflowBlock[]
}

/** Most common font size weighted by character count across the loaded pages (the "body" size). */
export function bodyFontSize(pages: (PageTextSpans | undefined)[]): number {
  const weight = new Map<number, number>()
  for (const p of pages) {
    if (!p) continue
    for (const b of p.blocks) for (const l of b.lines) for (const s of l.spans) {
      const key = Math.round(s.size * 2) / 2
      const n = s.text.trim().length
      if (!n) continue
      weight.set(key, (weight.get(key) ?? 0) + n)
    }
  }
  let best = 11
  let bestW = -1
  for (const [size, w] of weight) {
    if (w > bestW) {
      best = size
      bestW = w
    }
  }
  return best
}

function lineText(line: TextLine): string {
  let out = ''
  for (const s of line.spans) {
    const t = s.text
    if (!t) continue
    if (out && !out.endsWith(' ') && !t.startsWith(' ') && !/[(["'“‘]$/.test(out) && !/^[)\],.;:!?'”’]/.test(t)) out += ' '
    out += t
  }
  return out.replace(/\s+/g, ' ').trim()
}

/** Join lines of a block into one paragraph, re-joining hyphenated words across lines. */
export function joinLines(lines: string[]): string {
  let out = ''
  for (const raw of lines) {
    const l = raw.trim()
    if (!l) continue
    if (!out) {
      out = l
      continue
    }
    if (/[A-Za-z]-$/.test(out) && /^[a-z]/.test(l)) out = out.slice(0, -1) + l
    else out += ' ' + l
  }
  return out
}

function dominantStyle(block: TextBlock): { size: number; bold: boolean; italic: boolean; mono: boolean } {
  let total = 0
  let bold = 0
  let italic = 0
  let mono = 0
  let sizeW = new Map<number, number>()
  const spans: TextSpan[] = block.lines.flatMap((l) => l.spans)
  for (const s of spans) {
    const n = s.text.trim().length
    if (!n) continue
    total += n
    if (s.bold) bold += n
    if (s.italic) italic += n
    if (/cour|mono|consol/i.test(s.font)) mono += n
    const key = Math.round(s.size * 2) / 2
    sizeW.set(key, (sizeW.get(key) ?? 0) + n)
  }
  let size = 0
  let w = -1
  for (const [k, v] of sizeW) {
    if (v > w) {
      size = k
      w = v
    }
  }
  if (!total) sizeW = new Map()
  return { size, bold: total > 0 && bold / total > 0.6, italic: total > 0 && italic / total > 0.6, mono: total > 0 && mono / total > 0.6 }
}

const BULLET_RE = /^([•·▪‣◦\-–—*]|\d{1,3}[.)]|[a-z][.)])\s+/i

export function classifyBlock(block: TextBlock, body: number): ReflowBlock | null {
  const lines = block.lines.map(lineText).filter(Boolean)
  if (!lines.length) return null
  const text = joinLines(lines)
  if (!text) return null
  const st = dominantStyle(block)
  const ratio = body > 0 ? st.size / body : 1
  const short = text.length < 120 && lines.length <= 3
  let kind: ReflowKind = 'p'
  if (short && ratio >= 1.5) kind = 'h1'
  else if (short && ratio >= 1.22) kind = 'h2'
  else if (short && ((ratio >= 1.08 && st.bold) || ratio >= 1.15)) kind = 'h3'
  else if (BULLET_RE.test(text)) kind = 'li'
  // A single number is usually a running page number; drop it.
  if (/^\d{1,4}$/.test(text)) return null
  return { kind, text: kind === 'li' ? text.replace(BULLET_RE, '') : text, bold: st.bold && kind === 'p', italic: st.italic, mono: st.mono, bbox: block.bbox }
}

export function reflowPage(page: number, spans: PageTextSpans, body: number): ReflowPage {
  const blocks: ReflowBlock[] = []
  // Reading order: top-to-bottom, then left-to-right (two columns are read column by column only
  // when blocks are clearly side by side, which PyMuPDF already orders reasonably).
  const sorted = spans.blocks.slice().sort((a, b) => a.bbox[1] - b.bbox[1] || a.bbox[0] - b.bbox[0])
  for (const b of sorted) {
    const rb = classifyBlock(b, body)
    if (!rb) continue
    const last = blocks[blocks.length - 1]
    // Merge a paragraph fragment that continues the previous paragraph (no terminal punctuation).
    if (last && rb.kind === 'p' && last.kind === 'p' && !/[.!?:"”’)]$/.test(last.text) && /^[a-z]/.test(rb.text)) {
      last.text = joinLines([last.text, rb.text])
      last.bbox = union(last.bbox, rb.bbox)
      continue
    }
    blocks.push(rb)
  }
  return { page, blocks }
}

export interface ReflowPrefs {
  fontSize: number
  lineHeight: number
  width: number
  font: 'sans' | 'serif' | 'mono' | 'dyslexic'
  theme: 'auto' | 'light' | 'dark'
}

export const DEFAULT_REFLOW_PREFS: ReflowPrefs = { fontSize: 18, lineHeight: 1.6, width: 680, font: 'sans', theme: 'auto' }

export const REFLOW_FONTS: Record<ReflowPrefs['font'], string> = {
  sans: 'Inter, ui-sans-serif, system-ui, -apple-system, "Segoe UI", Roboto, sans-serif',
  serif: 'Georgia, "Iowan Old Style", "Times New Roman", Times, serif',
  mono: '"JetBrains Mono", ui-monospace, Menlo, Consolas, monospace',
  dyslexic: '"OpenDyslexic", "Comic Sans MS", "Atkinson Hyperlegible", Verdana, sans-serif',
}

// ---- tagged structure (Liquid Mode from the structure tree) -----------------------------------

export interface StructureCell {
  text: string
  header: boolean
  rowspan: number
  colspan: number
}

export type StructureBlock =
  | { id: string; kind: 'heading'; type: string; page: number; bbox: RectT; level: number; text: string }
  | { id: string; kind: 'paragraph' | 'caption' | 'note' | 'quote' | 'code'; type: string; page: number; bbox: RectT; text: string }
  | { id: string; kind: 'figure'; type: string; page: number; bbox: RectT; alt: string; text: string }
  | { id: string; kind: 'table'; type: string; page: number; bbox: RectT; rows: StructureCell[][]; header_rows: number }
  | { id: string; kind: 'list'; type: string; page: number; bbox: RectT; ordered: boolean; items: string[]; labels: (string | null)[] }

export interface StructurePage {
  page: number
  /** Unrotated size (the space `bbox` uses). */
  width: number
  height: number
  rotation: number
}

export interface StructureBlocks {
  tagged: boolean
  mode: 'tagged' | 'untagged'
  language: string | null
  rtl: boolean
  page_count: number
  pages: StructurePage[]
  blocks: StructureBlock[]
  warnings: string[]
  truncated?: boolean
}

/** Structure blocks of a tagged PDF; resolves to null when the server cannot provide them. */
export async function fetchStructureBlocks(fileId: string, password?: string): Promise<StructureBlocks | null> {
  try {
    const headers: Record<string, string> = { Accept: 'application/json' }
    if (password) headers['X-PDF-Password'] = password
    const res = await apiFetch(`/api/extract/structure-blocks/${encodeURIComponent(fileId)}`, { headers })
    if (!res.ok) return null
    return (await res.json()) as StructureBlocks
  } catch {
    return null
  }
}

/** Map an unrotated-page box to the displayed (rotated) page, both top-left origin, in points. */
export function toDisplayed(b: RectT, rotation: number, w: number, h: number): RectT {
  const r = ((rotation % 360) + 360) % 360
  const pt = (x: number, y: number): [number, number] => (r === 90 ? [h - y, x] : r === 180 ? [w - x, h - y] : r === 270 ? [y, w - x] : [x, y])
  const [ax, ay] = pt(b[0], b[1])
  const [bx, by] = pt(b[2], b[3])
  return [Math.min(ax, bx), Math.min(ay, by), Math.max(ax, bx), Math.max(ay, by)]
}

/** One renderable item of the reflowed document (tagged or heuristic), in reading order. */
export type ReflowItem =
  | { key: string; page: number; type: 'heading'; level: number; text: string; bbox?: RectT; italic?: boolean; mono?: boolean }
  | { key: string; page: number; type: 'text'; role: 'p' | 'caption' | 'note' | 'quote' | 'code'; text: string; bold?: boolean; italic?: boolean; mono?: boolean; bbox?: RectT }
  | { key: string; page: number; type: 'list'; ordered: boolean; items: string[]; bbox?: RectT }
  | { key: string; page: number; type: 'table'; rows: StructureCell[][]; bbox?: RectT }
  | { key: string; page: number; type: 'figure'; alt: string; bbox: RectT; crop: { w: number; h: number } }

function union(a: RectT | undefined, b: RectT | undefined): RectT | undefined {
  if (!a) return b
  if (!b) return a
  return [Math.min(a[0], b[0]), Math.min(a[1], b[1]), Math.max(a[2], b[2]), Math.max(a[3], b[3])]
}

/** Items per page of a tagged document (bboxes converted to the displayed page). */
export function taggedItems(data: StructureBlocks): Map<number, ReflowItem[]> {
  const pages = new Map(data.pages.map((p) => [p.page, p]))
  const out = new Map<number, ReflowItem[]>()
  for (const b of data.blocks) {
    const pg = pages.get(b.page)
    const rot = pg?.rotation ?? 0
    const w = pg?.width ?? 612
    const h = pg?.height ?? 792
    const bbox = toDisplayed(b.bbox, rot, w, h)
    let item: ReflowItem
    switch (b.kind) {
      case 'heading':
        item = { key: b.id, page: b.page, type: 'heading', level: Math.min(6, Math.max(1, b.level)), text: b.text, bbox }
        break
      case 'figure':
        item = { key: b.id, page: b.page, type: 'figure', alt: b.alt || b.text, bbox, crop: { w: rot % 180 ? h : w, h: rot % 180 ? w : h } }
        break
      case 'table':
        item = { key: b.id, page: b.page, type: 'table', rows: b.rows, bbox }
        break
      case 'list':
        item = { key: b.id, page: b.page, type: 'list', ordered: b.ordered, items: b.items, bbox }
        break
      default:
        item = { key: b.id, page: b.page, type: 'text', role: b.kind === 'paragraph' ? 'p' : b.kind, text: b.text, bbox }
    }
    const list = out.get(b.page) ?? []
    list.push(item)
    out.set(b.page, list)
  }
  return out
}

/** Items for one page from the font-size heuristics (untagged documents). */
export function heuristicItems(page: number, spans: PageTextSpans, body: number): ReflowItem[] {
  const out: ReflowItem[] = []
  reflowPage(page, spans, body).blocks.forEach((b, i) => {
    const key = `${page}-${i}`
    const last = out[out.length - 1]
    if (b.kind === 'li') {
      if (last?.type === 'list') {
        last.items.push(b.text)
        last.bbox = union(last.bbox, b.bbox)
      } else out.push({ key, page, type: 'list', ordered: false, items: [b.text], bbox: b.bbox })
    } else if (b.kind === 'p') out.push({ key, page, type: 'text', role: 'p', text: b.text, bold: b.bold, italic: b.italic, mono: b.mono, bbox: b.bbox })
    else out.push({ key, page, type: 'heading', level: b.kind === 'h1' ? 1 : b.kind === 'h2' ? 2 : 3, text: b.text, italic: b.italic, mono: b.mono, bbox: b.bbox })
  })
  return out
}

/** Keys of items hidden by a collapsed heading (up to the next heading of the same or a higher level). */
export function hiddenByCollapse(items: ReflowItem[], collapsed: ReadonlySet<string>): Set<string> {
  const hidden = new Set<string>()
  let level = 0 // level of the collapsed heading that is hiding content; 0 = none
  for (const it of items) {
    if (it.type === 'heading') {
      if (level && it.level <= level) level = 0
      if (level) {
        hidden.add(it.key)
        continue
      }
      if (collapsed.has(it.key)) level = it.level
      continue
    }
    if (level) hidden.add(it.key)
  }
  return hidden
}

/** All text of an item (for find-in-reflow). */
export function itemText(it: ReflowItem): string {
  switch (it.type) {
    case 'heading':
    case 'text':
      return it.text
    case 'list':
      return it.items.join('\n')
    case 'table':
      return it.rows.map((r) => r.map((c) => c.text).join('\t')).join('\n')
    case 'figure':
      return it.alt
  }
}

/** Case-insensitive literal matcher for find-in-reflow (null for an empty query). */
export function reflowMatcher(q: string): RegExp | null {
  const t = q.trim()
  if (!t) return null
  return new RegExp(t.replace(/[.*+?^${}()|[\]\\]/g, '\\$&'), 'giu')
}
