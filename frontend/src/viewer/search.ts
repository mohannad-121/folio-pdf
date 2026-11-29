/**
 * Client-side text search over pdf.js text content (Find panel, deep-link highlights), plus the
 * embedded AM PDF Editor index (`FolioIndex.json.gz`, written by POST /api/catalog/embed): on very large
 * documents its per-page word lists pick the candidate pages so only those are scanned.
 */
import { postJson } from './api'
import { getPage, getTextItems, type PDFDocumentProxy } from './pdfjs'
import { matchRanges, type MatchOptions } from './textedit'
import type { Bookmark, CommentItem, RectT, SearchHit } from './types'
import { translate } from '../lib/i18n'

/** Find `re` in the pdf.js text of every page (or only `pages`); one hit per matched text item. */
export async function searchDocument(doc: PDFDocumentProxy, re: RegExp, signal: { cancelled: boolean }, onPage?: (hits: SearchHit[]) => void, pages?: number[]): Promise<SearchHit[]> {
  const all: SearchHit[] = []
  for (const p of pages ?? Array.from({ length: doc.numPages }, (_, i) => i + 1)) {
    if (signal.cancelled) break
    const page = await getPage(doc, p)
    const items = await getTextItems(page)
    // Build a flat string with per-char item index.
    let text = ''
    const owner: number[] = []
    const offset: number[] = []
    items.forEach((it, idx) => {
      for (let c = 0; c < it.str.length; c++) {
        owner.push(idx)
        offset.push(c)
      }
      text += it.str
      if (it.hasEOL) {
        text += ' '
        owner.push(idx)
        offset.push(it.str.length)
      }
    })
    for (const [i, end] of matchRanges(text, re)) {
      // group matched chars by item → rects
      const rects: RectT[] = []
      let cur: { idx: number; a: number; b: number } | null = null
      for (let c = i; c < end; c++) {
        const idx = owner[c]
        const off = offset[c]
        if (cur && cur.idx === idx) cur.b = off + 1
        else {
          if (cur) rects.push(itemRect(items[cur.idx], cur.a, cur.b))
          cur = { idx, a: off, b: off + 1 }
        }
      }
      if (cur) rects.push(itemRect(items[cur.idx], cur.a, cur.b))
      const snippet = text.slice(Math.max(0, i - 30), Math.min(text.length, end + 30)).replace(/\s+/g, ' ')
      for (const r of rects) all.push({ page: p, rect: r, text: snippet })
    }
    onPage?.(all.slice())
  }
  return all
}

function itemRect(it: { str: string; rect: RectT }, a: number, b: number): RectT {
  const len = Math.max(1, it.str.length)
  const w = it.rect[2] - it.rect[0]
  return [it.rect[0] + (w * a) / len, it.rect[1], it.rect[0] + (w * b) / len, it.rect[3]]
}

// ---- embedded index ---------------------------------------------------------------------------

export const EMBED_NAME = 'FolioIndex.json.gz'
/** Documents with more pages than this search only the embedded index's candidate pages. */
export const EMBEDDED_INDEX_MIN_PAGES = 200

export interface EmbeddedIndex {
  pageCount: number
  minWordLength: number
  includeNumbers: boolean
  textDigest: string | null
  created: string | null
  /** Sorted word list and postings (lower-cased word -> 1-based pages). */
  words: string[]
  postings: Record<string, number[]>
}

export interface SearchPlan {
  /** Pages to scan; undefined = every page. */
  pages?: number[]
  index: EmbeddedIndex | null
  /** True when the PDF's text no longer matches the text the index was built from. */
  stale: boolean
  /** Why the index was not used (short, for the status line). */
  note: string | null
}

const indexCache = new WeakMap<PDFDocumentProxy, Promise<EmbeddedIndex | null>>()
const staleCache = new Map<string, Promise<boolean | null>>()

async function gunzip(bytes: Uint8Array): Promise<string> {
  const DS = (globalThis as { DecompressionStream?: typeof DecompressionStream }).DecompressionStream
  if (!DS) throw new Error(translate('viewer.search.thisBrowserCannotDecompressThe'))
  const stream = new Blob([bytes as BlobPart]).stream().pipeThrough(new DS('gzip'))
  return await new Response(stream).text()
}

function parseIndex(raw: unknown): EmbeddedIndex | null {
  if (!raw || typeof raw !== 'object') return null
  const r = raw as Record<string, unknown>
  if (r.format !== 'folio-index' || !r.words || typeof r.words !== 'object') return null
  const postings = r.words as Record<string, number[]>
  return {
    pageCount: Number(r.page_count) || 0,
    minWordLength: Math.max(1, Number(r.min_word_length) || 1),
    includeNumbers: r.include_numbers !== false,
    textDigest: typeof r.text_digest === 'string' ? r.text_digest : typeof r.fingerprint === 'string' ? r.fingerprint : null,
    created: typeof r.created === 'string' ? r.created : null,
    words: Object.keys(postings).sort(),
    postings,
  }
}

/** The embedded AM PDF Editor index of a document, read from its attachments list (cached per document). */
export function loadEmbeddedIndex(doc: PDFDocumentProxy): Promise<EmbeddedIndex | null> {
  let p = indexCache.get(doc)
  if (!p) {
    p = (async () => {
      try {
        type Att = { filename?: string; rawFilename?: string; content?: Uint8Array }
        const atts = (await doc.getAttachments()) as unknown as Map<string, Att> | Record<string, Att> | null
        if (!atts) return null
        const list: [string, Att][] = atts instanceof Map ? [...atts.entries()] : Object.entries(atts)
        const entry = list.find(([k, v]) => k === EMBED_NAME || v?.filename === EMBED_NAME || v?.rawFilename === EMBED_NAME)?.[1]
        if (!entry?.content) return null
        return parseIndex(JSON.parse(await gunzip(entry.content)))
      } catch {
        return null
      }
    })()
    indexCache.set(doc, p)
  }
  return p
}

/**
 * Ask the server whether the embedded index is stale: it compares the stored text digest with the
 * PDF's current text (POST /api/catalog/search-embedded, candidates only). `null` = unknown.
 */
export function checkIndexStale(fileId: string, password?: string): Promise<boolean | null> {
  let p = staleCache.get(fileId)
  if (!p) {
    p = postJson<{ data?: { stale?: boolean } }>('/api/catalog/search-embedded', { file_id: fileId, q: 'folio', candidates_only: true, password })
      .then((r) => (typeof r.data?.stale === 'boolean' ? r.data.stale : null))
      .catch(() => null)
    staleCache.set(fileId, p)
  }
  return p
}

const WORD_RE = /[\p{L}\p{N}_]+/gu

function lowerBound(words: string[], key: string): number {
  let lo = 0
  let hi = words.length
  while (lo < hi) {
    const mid = (lo + hi) >> 1
    if (words[mid] < key) lo = mid + 1
    else hi = mid
  }
  return lo
}

/**
 * Candidate pages for a plain (non-regex) query, or null when the index cannot narrow it down
 * (regular expressions, words shorter than the indexed minimum, numbers left out of the index).
 * Every word must occur on a page (AND). Without "whole words" a single query word may be part of
 * an indexed word; in a phrase the first word may end one and the last word may start one.
 */
export function candidatePages(index: EmbeddedIndex, query: string, opts: MatchOptions): number[] | null {
  if (opts.regex) return null
  const words = query.toLowerCase().match(WORD_RE) ?? []
  if (!words.length) return null
  let result = null as Set<number> | null
  for (let i = 0; i < words.length; i++) {
    const w = words[i]
    if (w.length < index.minWordLength || (!index.includeNumbers && /^\d+$/.test(w))) return null
    const keys: string[] = []
    const last = i === words.length - 1
    if (opts.wholeWord || (i > 0 && !last)) {
      if (index.postings[w]) keys.push(w)
    } else if (words.length === 1) {
      for (const k of index.words) if (k.includes(w)) keys.push(k)
    } else if (last) {
      for (let k = lowerBound(index.words, w); k < index.words.length && index.words[k].startsWith(w); k++) keys.push(index.words[k])
    } else {
      for (const k of index.words) if (k.endsWith(w)) keys.push(k)
    }
    const found = new Set<number>()
    for (const k of keys) for (const p of index.postings[k] ?? []) found.add(p)
    const prev = result
    result = prev ? new Set([...found].filter((p) => prev.has(p))) : found
    if (!result.size) return []
  }
  return [...(result ?? [])].sort((x, y) => x - y)
}

/**
 * Decide which pages a Find run scans. Small documents scan everything; documents over
 * EMBEDDED_INDEX_MIN_PAGES with a current embedded index scan only its candidate pages.
 */
export async function planSearch(doc: PDFDocumentProxy, query: string, opts: MatchOptions, ctx: { fileId: string | null; password?: string }): Promise<SearchPlan> {
  const index = await loadEmbeddedIndex(doc)
  if (!index) return { index: null, stale: false, note: null }
  let stale = index.pageCount > 0 && index.pageCount !== doc.numPages
  if (!stale && ctx.fileId) stale = (await checkIndexStale(ctx.fileId, ctx.password)) === true
  if (doc.numPages <= EMBEDDED_INDEX_MIN_PAGES) return { index, stale, note: null }
  if (stale) return { index, stale, note: translate('viewer.search.embeddedIndexIsOutOf') }
  const pages = candidatePages(index, query, opts)
  if (!pages) return { index, stale, note: opts.regex ? translate('viewer.search.regularExpressionsSearchEveryPage') : translate('viewer.search.someWordsAreNotIn') }
  return { index, stale, pages: pages.filter((p) => p >= 1 && p <= doc.numPages), note: null }
}

// ---- bookmarks and comments ---------------------------------------------------------------------

export interface ExtraHit {
  kind: 'bookmark' | 'comment'
  id: string
  page: number
  rect?: RectT | null
  title: string
  text: string
  /** Comment xref (to select it in the Comments panel). */
  xref?: number
}

/** Personal bookmarks whose title or note matches `re`. */
export function searchBookmarks(bookmarks: Bookmark[], re: RegExp): ExtraHit[] {
  const out: ExtraHit[] = []
  for (const b of bookmarks) {
    const hay = b.note ? `${b.title} — ${b.note}` : b.title
    if (matchRanges(hay, re).length) out.push({ kind: 'bookmark', id: b.id, page: b.page, title: b.title, text: hay })
  }
  return out
}

/** Comments (and their replies) whose text, subject, author or quoted text matches `re`. */
export function searchComments(items: CommentItem[], re: RegExp): ExtraHit[] {
  const out: ExtraHit[] = []
  const visit = (c: CommentItem, root: CommentItem) => {
    const fields = [c.contents, c.subject, c.author, c.quoted_text ?? ''].filter(Boolean)
    const hit = fields.find((f) => matchRanges(f, re).length)
    if (hit) out.push({ kind: 'comment', id: `c${c.xref}`, page: c.page || root.page, rect: c.rect ?? root.rect, title: c.author || c.subtype || translate('common.comment'), text: hit, xref: root.xref })
    for (const r of c.replies ?? []) visit(r, root)
  }
  for (const c of items) visit(c, c)
  return out.sort((a, b) => a.page - b.page)
}
