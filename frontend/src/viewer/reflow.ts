/**
 * Reflow ("text only") reading mode: turn per-page text spans into a single-column document with
 * headings inferred from font size. Pure functions; `ReflowView` renders the result.
 */
import type { PageTextSpans, TextBlock, TextLine, TextSpan } from './types'

export type ReflowKind = 'h1' | 'h2' | 'h3' | 'p' | 'li'

export interface ReflowBlock {
  kind: ReflowKind
  text: string
  /** Dominant style of the block. */
  bold: boolean
  italic: boolean
  mono: boolean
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
  return { kind, text: kind === 'li' ? text.replace(BULLET_RE, '') : text, bold: st.bold && kind === 'p', italic: st.italic, mono: st.mono }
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
