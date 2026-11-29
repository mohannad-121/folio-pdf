/**
 * Document-wide text editing commands: Find & Replace (queues `replace_text` ops from the span
 * geometry of /api/edit/text-spans, no server-side text engine needed) and spell check (uses
 * POST /api/textops/spellcheck when the server has it). Everything stays pending and undoable.
 */
import { ApiError, postJson, type ToolResult } from '../lib/api'
import { getTextSpans } from './api'
import { newId } from './ops'
import { useViewer, type Misspelling, type ViewerState } from './store'
import { allLines, buildMatcher, lineAt, lineText, matchCasing, matchRanges, rangeCenterX, rectKey, replaceOpForBlock, replaceOpForLine, replaceRanges, replacementFor, unrotatedToDisplayed, type MatchOptions } from './textedit'
import type { Align, PageTextSpans, PendingOp, RectT, TextBlock, TextLine } from './types'
import { translate } from '../lib/i18n'

// ---- panels ------------------------------------------------------------------------------------

export function openFindReplace(): void {
  const s = useViewer.getState()
  s.setReplaceOpen(true)
  s.setSidebar(true, 'search')
  requestAnimationFrame(() => document.querySelector<HTMLInputElement>('[data-search-input]')?.focus())
}

export function openSpelling(run = false): void {
  const s = useViewer.getState()
  s.setSidebar(true, 'spelling')
  if (run && s.spelling.status !== 'running') void runSpellcheck()
}

// ---- text spans --------------------------------------------------------------------------------

/** Text spans of a page (cached in the document's store). Null when the document changed meanwhile. */
export async function ensureSpans(page: number): Promise<PageTextSpans | null> {
  const s = useViewer.getState()
  const cached = s.textSpans[page]
  if (cached) return cached
  const fileId = s.fileId
  if (!fileId) return null
  const data = await getTextSpans(fileId, page)
  const now = useViewer.getState()
  if (now.fileId !== fileId) return null
  now.setTextSpans(page, data)
  return data
}

// ---- replacing inside lines --------------------------------------------------------------------

interface LineEdit {
  ops: PendingOp[]
  replaced: number
}

/**
 * Replace matches of `re` in one line. When a pending replacement already covers the line, its
 * text is edited instead (so repeated replacements compose). `nearX` picks only the match closest
 * to that x position (one "Replace"); otherwise every match in the line is replaced.
 */
function replaceInLine(ops: PendingOp[], page: number, line: TextLine, re: RegExp, replacement: string | ((match: string) => string), regexMode: boolean, nearX?: number): LineEdit {
  const existing = replacementFor(ops, page, line)
  const text = existing ? existing.op.text : lineText(line)
  let ranges = matchRanges(text, re)
  if (!ranges.length) return { ops, replaced: 0 }
  if (nearX != null) {
    if (existing) ranges = ranges.slice(0, 1)
    else {
      let best = ranges[0]
      let bestD = Infinity
      for (const r of ranges) {
        const d = Math.abs(rangeCenterX(line, r[0], r[1]) - nearX)
        if (d < bestD) {
          best = r
          bestD = d
        }
      }
      ranges = [best]
    }
  }
  const newText = replaceRanges(text, ranges, re, replacement, regexMode)
  if (newText === text) return { ops, replaced: 0 }
  if (existing) return { ops: ops.map((p) => (p === existing ? { id: p.id, op: { ...existing.op, text: newText } } : p)), replaced: ranges.length }
  return { ops: [...ops, { id: newId(), op: replaceOpForLine(page, line, newText) }], replaced: ranges.length }
}

function covered(ops: PendingOp[], page: number, rect: RectT): boolean {
  const cx = (rect[0] + rect[2]) / 2
  const cy = (rect[1] + rect[3]) / 2
  return ops.some((p) => p.op.type === 'replace_text' && p.op.page === page && cx >= p.op.rect[0] && cx <= p.op.rect[2] && cy >= p.op.rect[1] && cy <= p.op.rect[3])
}

/** Hide search hits that now sit under a pending replacement. */
function pruneHits(s: ViewerState): void {
  const hits = s.search.hits.filter((h) => !covered(s.ops, h.page, h.rect))
  if (hits.length === s.search.hits.length) return
  s.setSearch({ hits, index: hits.length ? Math.min(Math.max(0, s.search.index), hits.length - 1) : -1 })
}

export function matchOptions(s: ViewerState): MatchOptions {
  return { matchCase: s.search.matchCase, wholeWord: s.search.wholeWord, regex: s.search.regex }
}

/** Replace the current search hit. Returns false when nothing could be replaced there. */
export async function replaceCurrent(replacement: string): Promise<boolean> {
  const s = useViewer.getState()
  const hit = s.search.hits[s.search.index]
  if (!hit) return false
  const re = buildMatcher(s.search.query, matchOptions(s))
  if (re instanceof Error) {
    s.notify('error', re.message)
    return false
  }
  const spans = await ensureSpans(hit.page)
  if (!spans) return false
  const line = lineAt(spans, hit.rect)
  const st = useViewer.getState()
  if (!line) {
    st.notify('warning', 'This match is not editable text (it may be part of an image or a form).')
    return false
  }
  const res = replaceInLine(st.ops, hit.page, line, re, replacement, st.search.regex, (hit.rect[0] + hit.rect[2]) / 2)
  if (!res.replaced) {
    st.notify('info', 'Nothing to replace here')
    return false
  }
  st.commitOps(res.ops)
  pruneHits(useViewer.getState())
  const after = useViewer.getState()
  const next = after.search.hits[after.search.index]
  if (next) after.scrollToPage(next.page, next.rect)
  return true
}

/** Replace every match on the current page or in the whole document, as one undo step. */
export async function replaceAll(replacement: string, scope: 'page' | 'all', onProgress?: (done: number, total: number) => void): Promise<number> {
  const s = useViewer.getState()
  const re = buildMatcher(s.search.query, matchOptions(s))
  if (re instanceof Error) {
    s.notify('error', re.message)
    return 0
  }
  const total = s.info?.page_count ?? 0
  const pages = scope === 'page' ? [s.currentPage] : Array.from({ length: total }, (_, i) => i + 1)
  const fileId = s.fileId
  let ops = s.ops
  let count = 0
  let lines = 0
  for (let i = 0; i < pages.length; i++) {
    const page = pages[i]
    const spans = await ensureSpans(page)
    if (!spans || useViewer.getState().fileId !== fileId) return 0
    for (const line of allLines(spans)) {
      const res = replaceInLine(ops, page, line, re, replacement, s.search.regex)
      if (res.replaced) {
        ops = res.ops
        count += res.replaced
        lines++
      }
    }
    onProgress?.(i + 1, pages.length)
  }
  const st = useViewer.getState()
  if (!count) {
    st.notify('info', 'No matches to replace')
    return 0
  }
  st.commitOps(ops)
  pruneHits(useViewer.getState())
  st.notify('success', `Replaced ${count} match${count === 1 ? '' : 'es'} in ${lines} line${lines === 1 ? '' : 's'} — save to apply`, { label: translate('common.undo'), onClick: () => useViewer.getState().undo() })
  return count
}

// ---- spell check -------------------------------------------------------------------------------

interface SpellData {
  language: string
  words_checked: number
  misspelled: number
  misspellings: { word: string; count: number; suggestions: string[]; occurrences: { page: number; rect: number[] }[] }[]
}

export async function runSpellcheck(): Promise<void> {
  const s = useViewer.getState()
  if (!s.fileId) return
  const fileId = s.fileId
  s.setSpelling({ status: 'running', message: null })
  try {
    const res = await postJson<ToolResult>('/api/textops/spellcheck', { file_id: fileId, password: s.password, language: s.spelling.language })
    const st = useViewer.getState()
    if (st.fileId !== fileId) return
    const data = (res.data ?? {}) as Partial<SpellData>
    const items: Misspelling[] = (data.misspellings ?? []).map((m) => ({
      word: m.word,
      count: m.count,
      suggestions: m.suggestions ?? [],
      occurrences: (m.occurrences ?? []).filter((o) => Array.isArray(o.rect) && o.rect.length === 4).map((o) => ({ page: o.page, rect: o.rect as RectT })),
    }))
    st.setSpelling({ status: 'done', items, wordsChecked: data.words_checked ?? 0, message: res.warnings?.[0] ?? null })
  } catch (e) {
    const st = useViewer.getState()
    if (st.fileId !== fileId) return
    if (e instanceof ApiError && (e.status === 404 || e.status === 405)) st.setSpelling({ status: 'unavailable', items: [], message: translate('viewer.editing.spellCheckIsNotAvailable') })
    else if (e instanceof ApiError && (e.status === 402 || e.status === 403 || e.code === 'upgrade_required')) st.setSpelling({ status: 'error', items: [], message: translate('viewer.editing.spellCheckNeedsAHigher') })
    else st.setSpelling({ status: 'error', items: [], message: (e as Error).message })
  }
}

/** Displayed rect of a spelling occurrence (the API reports unrotated page coordinates). */
export async function occurrenceRect(o: { page: number; rect: RectT }): Promise<RectT> {
  const spans = await ensureSpans(o.page)
  return spans ? unrotatedToDisplayed(o.rect, spans) : o.rect
}

/**
 * Queue replacements of `word` with `replacement` at the given occurrences (one undo step) and
 * drop them from the list. Returns how many were queued.
 */
export async function fixSpelling(item: Misspelling, replacement: string, occurrences = item.occurrences): Promise<number> {
  // the checker groups a word's occurrences case-insensitively ("Teh", "teh"): match them all and
  // keep each occurrence's capitalisation in the fix
  const re = buildMatcher(item.word, { matchCase: false, wholeWord: true, regex: false })
  const fix = (found: string) => matchCasing(replacement, found)
  if (re instanceof Error) return 0
  const fileId = useViewer.getState().fileId
  let ops = useViewer.getState().ops
  let fixed = 0
  const done = new Set<number>()
  for (const [i, o] of occurrences.entries()) {
    const spans = await ensureSpans(o.page)
    if (!spans || useViewer.getState().fileId !== fileId) return 0
    const rect = unrotatedToDisplayed(o.rect, spans)
    const line = lineAt(spans, rect)
    if (!line) continue
    const res = replaceInLine(ops, o.page, line, re, fix, false, (rect[0] + rect[2]) / 2)
    if (res.replaced) {
      ops = res.ops
      fixed += res.replaced
      done.add(i)
    }
  }
  const st = useViewer.getState()
  if (!fixed) {
    st.notify('warning', `Could not find “${item.word}” as editable text`)
    return 0
  }
  st.commitOps(ops)
  const left = item.occurrences.filter((o) => !occurrences.some((x, i) => done.has(i) && x === o))
  const items = left.length ? st.spelling.items.map((m) => (m === item ? { ...m, occurrences: left, count: Math.max(left.length, m.count - fixed) } : m)) : st.spelling.items.filter((m) => m !== item)
  st.setSpelling({ items })
  return fixed
}

export function ignoreSpelling(item: Misspelling): void {
  const st = useViewer.getState()
  st.setSpelling({ items: st.spelling.items.filter((m) => m !== item) })
}

// ---- rewrite in place (AI) -----------------------------------------------------------------------

export type RewriteTarget = { kind: 'line'; page: number; line: TextLine } | { kind: 'block'; page: number; block: TextBlock; align: Align }

/**
 * Replace a line or paragraph with `text` (e.g. an AI rewrite) as one undoable `replace_text` op in
 * the original font (`font_xref` of the span when it is embedded). A pending replacement of the same
 * text is updated instead of stacking a second one. Returns the op id.
 */
export function applyRewrite(target: RewriteTarget, text: string): string | null {
  const s = useViewer.getState()
  const clean = text.replace(/\r\n?/g, '\n').replace(/\s+$/, '')
  if (!clean) return null
  const size = s.info?.pages[target.page - 1]
  const page = size ? { width: size.width, height: size.height } : undefined
  const op = target.kind === 'line' ? replaceOpForLine(target.page, target.line, clean.replace(/\n+/g, ' '), page) : replaceOpForBlock(target.page, target.block, clean, target.align, page)
  const rect = op.rect
  const existing = s.ops.find((p) => p.op.type === 'replace_text' && p.op.page === target.page && rectKey(p.op.rect) === rectKey(rect))
  if (existing && existing.op.type === 'replace_text') {
    s.updateOp(existing.id, { ...existing.op, text: op.text, box: op.box })
    s.select({ kind: 'op', id: existing.id })
    return existing.id
  }
  const id = s.addOp(op, false)
  s.select({ kind: 'op', id })
  s.notify('success', 'Rewritten text added — save to apply', { label: translate('common.undo'), onClick: () => useViewer.getState().undo() })
  return id
}
