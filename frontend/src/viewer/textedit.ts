/**
 * Helpers for retyping existing text: building `replace_text` ops from extracted lines / blocks,
 * list-aware editing, find & replace matching and spell-check geometry. Pure functions.
 */
import { guessFont, measureText } from './fonts'
import { opPage } from './ops'
import type { Align, EditOp, PageTextSpans, PendingOp, RectT, TextBlock, TextLine, TextSpan } from './types'
import { translate } from '../lib/i18n'

export type ReplaceTextOp = Extract<EditOp, { type: 'replace_text' }>

export function lineText(line: TextLine): string {
  return line.spans.map((s) => s.text).join('')
}

/** Text of a block, one line per row. */
export function blockText(block: TextBlock): string {
  return textLines(block)
    .map((l) => lineText(l).replace(/\s+$/, ''))
    .join('\n')
}

/** Lines with visible text. */
export function textLines(block: TextBlock): TextLine[] {
  return block.lines.filter((l) => l.spans.some((s) => s.text.trim()))
}

export function firstSpan(line: TextLine | undefined): TextSpan | undefined {
  return line?.spans.find((s) => s.text.trim()) ?? line?.spans[0]
}

/** Alignment of a block's lines judged from their left / right / centre positions. */
export function guessAlign(block: TextBlock): Align {
  const lines = textLines(block)
  if (lines.length < 2) return 'left'
  const spread = (vals: number[]) => Math.max(...vals) - Math.min(...vals)
  const lefts = spread(lines.map((l) => l.bbox[0]))
  const rights = spread(lines.map((l) => l.bbox[2]))
  const centres = spread(lines.map((l) => (l.bbox[0] + l.bbox[2]) / 2))
  const tol = 2
  if (lefts <= tol) return 'left'
  if (centres <= tol && rights > tol) return 'center'
  if (rights <= tol) return 'right'
  return 'left'
}

/** Line distance of a block as a factor of its font size (undefined for a single line). */
export function lineHeightFactor(block: TextBlock): number | undefined {
  const lines = textLines(block)
  const size = firstSpan(lines[0])?.size ?? 0
  if (lines.length < 2 || size <= 0) return undefined
  const step = (lines[lines.length - 1].bbox[1] - lines[0].bbox[1]) / (lines.length - 1)
  const f = step / size
  return f >= 0.8 && f <= 3 ? Math.round(f * 100) / 100 : undefined
}

/** Names of the standard (base-14) PDF fonts. */
const STANDARD_FONT = /^(helvetica|times|courier|symbol|zapfdingbats)/i

/** Style fields of a replace_text op taken from the span being replaced. */
function styleOf(span: TextSpan | undefined): Pick<ReplaceTextOp, 'font_size' | 'color' | 'font' | 'font_xref'> {
  const out: Pick<ReplaceTextOp, 'font_size' | 'color' | 'font' | 'font_xref'> = {
    font_size: span ? Math.round(span.size * 100) / 100 : undefined,
    color: span?.color,
    font: guessFont(span),
  }
  // Keep the document's own typeface: its embedded program when it has every glyph, else (subset
  // fonts, fonts that are not embedded) an installed copy of the same family - the backend decides
  // (app/fontmatch.py). Standard base-14 fonts that are not embedded map to base-14 directly.
  if (span?.font_xref && (span.embedded || !STANDARD_FONT.test(span.font.replace(/^[A-Z]{6}\+/, '')))) out.font_xref = span.font_xref
  return out
}

export interface PageSize {
  width: number
  height: number
}

export function replaceOpForLine(page: number, line: TextLine, text: string, size?: PageSize): ReplaceTextOp {
  return fitReplaceBox({ type: 'replace_text', page, rect: line.bbox, text, ...styleOf(firstSpan(line)) }, size)
}

export function replaceOpForBlock(page: number, block: TextBlock, text: string, align: Align, size?: PageSize): ReplaceTextOp {
  const op: ReplaceTextOp = { type: 'replace_text', page, rect: block.bbox, text, align, ...styleOf(firstSpan(textLines(block)[0])) }
  const lh = lineHeightFactor(block)
  if (lh) op.line_height = lh
  return fitReplaceBox(op, size)
}

/** Distance kept from the page edges when a replacement grows. */
const PAGE_MARGIN = 18

/**
 * `op` with a layout `box` when its text needs more room than the erased `rect` (longer lines, added
 * rows): the box grows right / left / both ways by alignment and downwards, up to the page margins,
 * so the server does not shrink or re-wrap the text. Only `rect` is erased; the box is layout room.
 */
export function fitReplaceBox(op: ReplaceTextOp, page?: PageSize): ReplaceTextOp {
  const { box: _old, ...base } = op
  void _old
  const [x0, y0, x1, y1] = op.rect
  const w = x1 - x0
  const h = y1 - y0
  const rows = op.text.split('\n')
  // vertical text on a rotated page: the server writes along the rect's long side, leave it alone
  if (rows.length === 1 && h > w * 1.5) return base
  const size = op.font_size ?? Math.min(12, Math.max(6, h * 0.8))
  const lh = op.line_height ?? 1.2
  const widest = Math.max(0, ...rows.map((r) => measureText(r, op.font, size)))
  const needW = widest * 1.04 + 3
  const needH = rows.length > 1 ? rows.length * lh * size + size * 0.3 : h
  const pw = page?.width ?? Infinity
  const ph = page?.height ?? Infinity
  let bx0 = x0
  let bx1 = x1
  let by1 = y1
  if (needW > w + 0.5) {
    const extra = needW - w
    const right = Math.max(x1, pw - PAGE_MARGIN)
    const left = Math.min(x0, PAGE_MARGIN)
    const align = op.align ?? 'left'
    if (align === 'right') bx0 = Math.max(left, x0 - extra)
    else if (align === 'center') {
      bx0 = Math.max(left, x0 - extra / 2)
      bx1 = Math.min(right, x1 + extra / 2)
    } else bx1 = Math.min(right, x1 + extra)
  }
  if (needH > h + 0.5) by1 = Math.min(Math.max(y1, ph - PAGE_MARGIN), y0 + needH)
  if (bx0 === x0 && bx1 === x1 && by1 === y1) return base
  const r = (n: number) => Math.round(n * 100) / 100
  return { ...base, box: [r(bx0), r(y0), r(bx1), r(by1)] }
}

export function rectKey(r: RectT): string {
  return r.map((n) => n.toFixed(1)).join(',')
}

export function rectInside(inner: RectT, outer: RectT, slack = 1): boolean {
  return inner[0] >= outer[0] - slack && inner[1] >= outer[1] - slack && inner[2] <= outer[2] + slack && inner[3] <= outer[3] + slack
}

/** Pending replace_text ops on a page. */
export function pageReplacements(ops: PendingOp[], page: number): (PendingOp & { op: ReplaceTextOp })[] {
  return ops.filter((p): p is PendingOp & { op: ReplaceTextOp } => p.op.type === 'replace_text' && opPage(p.op) === page)
}

/** The pending replacement covering `line` (same rect, or a block op containing it). */
export function replacementFor(ops: PendingOp[], page: number, line: TextLine): (PendingOp & { op: ReplaceTextOp }) | undefined {
  const key = rectKey(line.bbox)
  return pageReplacements(ops, page).find((p) => rectKey(p.op.rect) === key || rectInside(line.bbox, p.op.rect))
}

// ---- list-aware editing -----------------------------------------------------------------------

const LIST_PREFIX = /^(\s*)(?:([•◦▪▫‣⁃●○■□–—*\-+·])|(\d{1,3})([.)])|([a-zA-Z])([.)])|\(([a-zA-Z\d]{1,3})\))(\s+)/

/** The list marker at the start of `line` ("1. ", "• ", "a) "…), or null. */
export function listPrefix(line: string): { prefix: string; next: string } | null {
  const m = LIST_PREFIX.exec(line)
  if (!m) return null
  const [whole, indent, bullet, num, numSep, letter, letterSep, paren, gap] = m
  let marker: string
  if (bullet) marker = bullet
  else if (num) marker = `${Number(num) + 1}${numSep}`
  else if (letter) marker = `${String.fromCharCode(letter.charCodeAt(0) + (letter === 'z' || letter === 'Z' ? 0 : 1))}${letterSep}`
  else marker = /^\d+$/.test(paren) ? `(${Number(paren) + 1})` : `(${paren})`
  return { prefix: whole, next: `${indent}${marker}${gap}` }
}

/**
 * Enter inside a list item: continue the list with the next marker, or end it when the item is
 * empty (like a word processor). Returns the new value and caret, or null to let Enter be plain.
 */
export function continueList(value: string, caret: number): { value: string; caret: number } | null {
  const start = value.lastIndexOf('\n', caret - 1) + 1
  const end = value.indexOf('\n', caret)
  const line = value.slice(start, end < 0 ? value.length : end)
  const lp = listPrefix(line)
  if (!lp) return null
  if (line.trim() === lp.prefix.trim()) {
    // empty item: drop the marker and leave the list
    const v = value.slice(0, start) + value.slice(start + lp.prefix.length)
    return { value: v, caret: start }
  }
  const insert = `\n${lp.next}`
  return { value: value.slice(0, caret) + insert + value.slice(caret), caret: caret + insert.length }
}

// ---- find & replace ---------------------------------------------------------------------------

export interface MatchOptions {
  matchCase: boolean
  wholeWord: boolean
  regex: boolean
}

function escapeRe(s: string): string {
  return s.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')
}

/** Global RegExp for a query, or an Error describing an invalid regular expression. */
export function buildMatcher(query: string, o: MatchOptions): RegExp | Error {
  if (!query) return new Error(translate('viewer.textedit.typeSomethingToFind'))
  const core = o.regex ? query : escapeRe(query)
  const src = o.wholeWord ? `(?<![\\p{L}\\p{N}_])(?:${core})(?![\\p{L}\\p{N}_])` : core
  try {
    const re = new RegExp(src, `gu${o.matchCase ? '' : 'i'}`)
    if (re.test('')) return new Error(translate('viewer.textedit.thePatternMatchesEmptyText'))
    re.lastIndex = 0
    return re
  } catch (e) {
    return new Error(translate('viewer.textedit.invalidRegularExpressionMessage', { message: (e as Error).message }))
  }
}

/** Every match of `re` in `text` as [start, end) ranges. */
export function matchRanges(text: string, re: RegExp): [number, number][] {
  const out: [number, number][] = []
  re.lastIndex = 0
  for (let m = re.exec(text); m; m = re.exec(text)) {
    if (m[0].length === 0) {
      re.lastIndex++
      continue
    }
    out.push([m.index, m.index + m[0].length])
  }
  return out
}

/** Expand `$&`, `$1`…`$99`, `$<name>`, `` $` ``, `$'` and `$$` in a regex replacement template. */
function expandTemplate(template: string, match: string, groups: (string | undefined)[], named: Record<string, string | undefined> | undefined, offset: number, text: string): string {
  return template.replace(/\$(\$|&|`|'|\d{1,2}|<([^>]*)>)/g, (tok, what: string, name: string | undefined) => {
    if (what === '$') return '$'
    if (what === '&') return match
    if (what === '`') return text.slice(0, offset)
    if (what === "'") return text.slice(offset + match.length)
    if (name !== undefined) return named ? (named[name] ?? '') : tok
    let n = Number(what)
    if (n >= 1 && n <= groups.length) return groups[n - 1] ?? ''
    // "$12" with fewer than 12 groups means "$1" followed by "2"
    n = Number(what[0])
    if (what.length === 2 && n >= 1 && n <= groups.length) return (groups[n - 1] ?? '') + what[1]
    return tok
  })
}

/**
 * Replace the matches in `ranges`. Regex replacements may use `$1`… groups; the pattern runs on the
 * whole text so lookarounds and anchors keep their context. A function replacement gets each match.
 */
export function replaceRanges(text: string, ranges: [number, number][], re: RegExp, replacement: string | ((match: string) => string), regexMode: boolean): string {
  if (regexMode && typeof replacement === 'string') {
    const wanted = new Set(ranges.map(([a, b]) => `${a}:${b}`))
    const global = new RegExp(re.source, re.flags.includes('g') ? re.flags : `${re.flags}g`)
    let out = ''
    let pos = 0
    for (let m = global.exec(text); m; m = global.exec(text)) {
      if (m[0].length === 0) {
        global.lastIndex++
        continue
      }
      if (!wanted.has(`${m.index}:${m.index + m[0].length}`)) continue
      out += text.slice(pos, m.index) + expandTemplate(replacement, m[0], m.slice(1), m.groups, m.index, text)
      pos = m.index + m[0].length
    }
    return out + text.slice(pos)
  }
  let out = ''
  let pos = 0
  for (const [a, b] of [...ranges].sort((p, q) => p[0] - q[0])) {
    out += text.slice(pos, a) + (typeof replacement === 'string' ? replacement : replacement(text.slice(a, b)))
    pos = b
  }
  return out + text.slice(pos)
}

/** `word` in the letter case of `like` (ALL CAPS, Capitalised or as typed). */
export function matchCasing(word: string, like: string): string {
  const letters = like.replace(/[^\p{L}]/gu, '')
  if (!letters) return word
  if (letters.length > 1 && letters === letters.toUpperCase() && letters !== letters.toLowerCase()) return word.toUpperCase()
  const first = letters[0]
  if (first === first.toUpperCase() && first !== first.toLowerCase()) return word.charAt(0).toUpperCase() + word.slice(1)
  return word
}

/** Approximate x-centre (PDF points) of the characters [a, b) of a line, from its span boxes. */
export function rangeCenterX(line: TextLine, a: number, b: number): number {
  let pos = 0
  let lo: number | null = null
  let hi: number | null = null
  for (const s of line.spans) {
    const len = Math.max(1, s.text.length)
    const w = s.bbox[2] - s.bbox[0]
    const sa = Math.max(a, pos)
    const sb = Math.min(b, pos + s.text.length)
    if (sa < sb) {
      const x0 = s.bbox[0] + (w * (sa - pos)) / len
      const x1 = s.bbox[0] + (w * (sb - pos)) / len
      lo = lo == null ? x0 : Math.min(lo, x0)
      hi = hi == null ? x1 : Math.max(hi, x1)
    }
    pos += s.text.length
  }
  return lo == null || hi == null ? (line.bbox[0] + line.bbox[2]) / 2 : (lo + hi) / 2
}

/** All text lines of a page in reading order of the extraction. */
export function allLines(spans: PageTextSpans): TextLine[] {
  const out: TextLine[] = []
  for (const b of spans.blocks) for (const l of b.lines) if (l.spans.some((s) => s.text.trim())) out.push(l)
  return out
}

/** The line containing the centre of `rect` (displayed space), if any. */
export function lineAt(spans: PageTextSpans, rect: RectT): TextLine | undefined {
  const cx = (rect[0] + rect[2]) / 2
  const cy = (rect[1] + rect[3]) / 2
  let best: TextLine | undefined
  let bestD = Infinity
  for (const l of allLines(spans)) {
    const [x0, y0, x1, y1] = l.bbox
    if (cx < x0 - 1 || cx > x1 + 1 || cy < y0 - 2 || cy > y1 + 2) continue
    const d = Math.abs(cy - (y0 + y1) / 2)
    if (d < bestD) {
      best = l
      bestD = d
    }
  }
  return best
}

/** Map a rect from the unrotated page space (PyMuPDF words) to the displayed space of text-spans. */
export function unrotatedToDisplayed(rect: RectT, spans: Pick<PageTextSpans, 'width' | 'height' | 'rotation'>): RectT {
  const rot = (((spans.rotation ?? 0) % 360) + 360) % 360
  if (!rot) return rect
  // unrotated page size
  const uw = rot === 90 || rot === 270 ? spans.height : spans.width
  const uh = rot === 90 || rot === 270 ? spans.width : spans.height
  const pt = (x: number, y: number): [number, number] => {
    if (rot === 90) return [uh - y, x]
    if (rot === 180) return [uw - x, uh - y]
    return [y, uw - x] // 270
  }
  const a = pt(rect[0], rect[1])
  const b = pt(rect[2], rect[3])
  return [Math.min(a[0], b[0]), Math.min(a[1], b[1]), Math.max(a[0], b[0]), Math.max(a[1], b[1])]
}
