/**
 * Personal bookmarks: stored in the browser (not in the PDF), keyed by a document fingerprint so
 * they survive re-uploading the same file (which gets a new file id every time).
 *
 * Fingerprint = SHA-1 of the first 64 KB of the file + the page count.
 */
import type { Bookmark, EditOp, Guide } from './types'
import { translate } from '../lib/i18n'

const PREFIX = 'folio.viewer.bookmarks.'
const HEAD_BYTES = 64 * 1024

function hex(buf: ArrayBuffer): string {
  return Array.from(new Uint8Array(buf), (b) => b.toString(16).padStart(2, '0')).join('')
}

/** Tiny non-cryptographic fallback (FNV-1a) for contexts without WebCrypto (plain http). */
function fnv1a(bytes: Uint8Array): string {
  let h = 0x811c9dc5
  for (let i = 0; i < bytes.length; i++) {
    h ^= bytes[i]
    h = Math.imul(h, 0x01000193) >>> 0
  }
  return h.toString(16).padStart(8, '0')
}

export async function documentFingerprint(bytes: ArrayBuffer, pageCount: number): Promise<string> {
  const head = bytes.slice(0, HEAD_BYTES)
  let digest: string
  try {
    digest = hex(await crypto.subtle.digest('SHA-1', head))
  } catch {
    digest = 'fnv-' + fnv1a(new Uint8Array(head))
  }
  return `${digest}-${pageCount}`
}

function isBookmark(x: unknown): x is Bookmark {
  if (!x || typeof x !== 'object') return false
  const b = x as Record<string, unknown>
  return typeof b.id === 'string' && typeof b.page === 'number' && typeof b.title === 'string'
}

export function normaliseBookmarks(raw: unknown, pageCount: number): Bookmark[] {
  if (!Array.isArray(raw)) return []
  const out: Bookmark[] = []
  const seen = new Set<string>()
  for (const x of raw) {
    if (!isBookmark(x) || seen.has(x.id)) continue
    const page = Math.round(x.page)
    if (page < 1 || (pageCount > 0 && page > pageCount)) continue
    seen.add(x.id)
    out.push({ id: x.id, page, title: x.title.slice(0, 200), note: typeof x.note === 'string' ? x.note.slice(0, 2000) : '', created: typeof x.created === 'number' ? x.created : Date.now() })
  }
  return out
}

export function loadBookmarks(fingerprint: string, pageCount: number): Bookmark[] {
  try {
    const raw = localStorage.getItem(PREFIX + fingerprint)
    return raw ? normaliseBookmarks(JSON.parse(raw), pageCount) : []
  } catch {
    return []
  }
}

export function saveBookmarks(fingerprint: string, bookmarks: Bookmark[]): void {
  try {
    if (bookmarks.length) localStorage.setItem(PREFIX + fingerprint, JSON.stringify(bookmarks))
    else localStorage.removeItem(PREFIX + fingerprint)
  } catch {
    // storage unavailable
  }
}

export interface BookmarksExport {
  format: 'folio-bookmarks'
  version: 1
  fingerprint: string
  document: string
  exported: string
  bookmarks: Bookmark[]
}

export function exportBookmarks(fingerprint: string, documentName: string, bookmarks: Bookmark[]): string {
  const data: BookmarksExport = { format: 'folio-bookmarks', version: 1, fingerprint, document: documentName, exported: new Date().toISOString(), bookmarks }
  return JSON.stringify(data, null, 2)
}

/** Parse an export (or a bare array). Returns the bookmarks or throws with a readable message. */
export function parseBookmarksImport(text: string, pageCount: number): Bookmark[] {
  let parsed: unknown
  try {
    parsed = JSON.parse(text)
  } catch {
    throw new Error(translate('viewer.bookmarks.notAJsonFile'))
  }
  const list = Array.isArray(parsed) ? parsed : parsed && typeof parsed === 'object' ? (parsed as { bookmarks?: unknown }).bookmarks : undefined
  if (!Array.isArray(list)) throw new Error(translate('viewer.bookmarks.noBookmarksFoundInThis'))
  const out = normaliseBookmarks(list, pageCount)
  if (!out.length) throw new Error(translate('viewer.bookmarks.noBookmarksMatchThisDocument'))
  return out
}

/** Merge imported bookmarks into existing ones (same id or same page+title = keep existing). */
export function mergeBookmarks(existing: Bookmark[], imported: Bookmark[]): Bookmark[] {
  const out = existing.slice()
  for (const b of imported) {
    if (out.some((e) => e.id === b.id || (e.page === b.page && e.title === b.title))) continue
    out.push(b)
  }
  return out
}

export function moveItem<T>(list: T[], from: number, to: number): T[] {
  if (from === to || from < 0 || to < 0 || from >= list.length || to >= list.length) return list
  const next = list.slice()
  const [item] = next.splice(from, 1)
  next.splice(to, 0, item)
  return next
}

/**
 * Where each original page ends up after saving `ops` (mirrors the backend's /api/edit/apply:
 * inserts and moves run in op order, deletions happen at the end, then the pending
 * `reorder_pages` order unless pages were inserted or moved). Returns a function mapping an
 * original 1-based page number to its new number, or null when the page was deleted.
 */
export function pageMapAfterSave(ops: EditOp[], count: number): (page: number) => number | null {
  const pages: (number | null)[] = Array.from({ length: count }, (_, i) => i + 1)
  const deleted = new Set<number>()
  let order: number[] | null = null
  let structureChanged = false
  for (const op of ops) {
    if (op.type === 'insert_blank_page') {
      if (op.after_page >= 0 && op.after_page <= pages.length) {
        pages.splice(op.after_page, 0, null)
        structureChanged = true
      }
    } else if (op.type === 'move_page') {
      const src = op.page - 1
      const dst = op.to - 1
      if (src >= 0 && src < pages.length && dst >= 0 && dst < pages.length && src !== dst) {
        const [p] = pages.splice(src, 1)
        pages.splice(dst, 0, p)
        structureChanged = true
      }
    } else if (op.type === 'delete_page') {
      if (op.page >= 1 && op.page <= pages.length) deleted.add(op.page)
    } else if (op.type === 'reorder_pages') {
      order = op.order
    }
  }
  let final = pages
  if (deleted.size && deleted.size < pages.length) final = pages.filter((_, i) => !deleted.has(i + 1))
  const deletedOriginals = new Set(pages.filter((p, i): p is number => p != null && deleted.has(i + 1) && deleted.size < pages.length))
  if (order && !structureChanged && order.length === count) final = order.filter((p) => !deletedOriginals.has(p))
  const index = new Map<number, number>()
  final.forEach((p, i) => {
    if (p != null && !index.has(p)) index.set(p, i + 1)
  })
  return (page) => index.get(page) ?? null
}

/** Move bookmarks to their pages in a new version of the document (dropping deleted pages). */
export function remapBookmarks(bookmarks: Bookmark[], map: (page: number) => number | null): Bookmark[] {
  const out: Bookmark[] = []
  for (const b of bookmarks) {
    const page = map(b.page)
    if (page != null) out.push({ ...b, page })
  }
  return out
}

// ---- alignment guides (per document, like bookmarks) ------------------------------------------

const GUIDES_PREFIX = 'folio.viewer.guides.'

export function normaliseGuides(raw: unknown): Guide[] {
  if (!Array.isArray(raw)) return []
  const out: Guide[] = []
  for (const x of raw) {
    if (!x || typeof x !== 'object') continue
    const g = x as Record<string, unknown>
    if (typeof g.id !== 'string' || (g.axis !== 'x' && g.axis !== 'y') || typeof g.pos !== 'number' || !Number.isFinite(g.pos)) continue
    if (out.some((o) => o.id === g.id)) continue
    out.push({ id: g.id, axis: g.axis, pos: g.pos })
  }
  return out.slice(0, 200)
}

export function loadGuides(fingerprint: string): Guide[] {
  try {
    const raw = localStorage.getItem(GUIDES_PREFIX + fingerprint)
    return raw ? normaliseGuides(JSON.parse(raw)) : []
  } catch {
    return []
  }
}

export function saveGuides(fingerprint: string, guides: Guide[]): void {
  try {
    if (guides.length) localStorage.setItem(GUIDES_PREFIX + fingerprint, JSON.stringify(guides))
    else localStorage.removeItem(GUIDES_PREFIX + fingerprint)
  } catch {
    // storage unavailable
  }
}

// ---- "This document wants to open full screen" asked once per document -----------------------

const FULLSCREEN_ASKED_KEY = 'folio.viewer.fullscreenAsked'

export function fullScreenAsked(fingerprint: string): boolean {
  try {
    const list = JSON.parse(localStorage.getItem(FULLSCREEN_ASKED_KEY) ?? '[]') as unknown
    return Array.isArray(list) && list.includes(fingerprint)
  } catch {
    return false
  }
}

export function rememberFullScreenAsked(fingerprint: string): void {
  try {
    const raw = JSON.parse(localStorage.getItem(FULLSCREEN_ASKED_KEY) ?? '[]') as unknown
    const list = Array.isArray(raw) ? raw.filter((x): x is string => typeof x === 'string' && x !== fingerprint) : []
    list.push(fingerprint)
    localStorage.setItem(FULLSCREEN_ASKED_KEY, JSON.stringify(list.slice(-200)))
  } catch {
    // storage unavailable: the question may be asked again next time
  }
}

// ---- filtering (Bookmarks panel search box) ---------------------------------------------------

/** Case-insensitive match of a bookmark's title (and note) against a filter string. */
export function bookmarkMatches(b: Pick<Bookmark, 'title' | 'note'>, q: string): boolean {
  const needle = q.trim().toLocaleLowerCase()
  if (!needle) return true
  return b.title.toLocaleLowerCase().includes(needle) || (b.note ?? '').toLocaleLowerCase().includes(needle)
}

export interface OutlineNode {
  /** Position in the flat outline list (stable key). */
  index: number
  level: number
  title: string
  page: number
  /** Depth in the filtered tree (0 = top level). */
  depth: number
  /** Whether the title itself matches (false = shown as the ancestor of a match). */
  match: boolean
  hasChildren: boolean
}

/**
 * The flat outline (`{level, title, page}` in document order) filtered to titles containing `q`
 * (case-insensitive), with every ancestor of a match kept so the tree opens down to it.
 */
export function filterOutline(outline: { level: number; title: string; page: number }[], q: string): OutlineNode[] {
  const needle = q.trim().toLocaleLowerCase()
  if (!needle) return []
  const keep = new Set<number>()
  const stack: number[] = [] // indexes of the current ancestors
  outline.forEach((o, i) => {
    while (stack.length && outline[stack[stack.length - 1]].level >= o.level) stack.pop()
    if (o.title.toLocaleLowerCase().includes(needle)) {
      keep.add(i)
      for (const a of stack) keep.add(a)
    }
    stack.push(i)
  })
  const out: OutlineNode[] = []
  const depthStack: number[] = []
  outline.forEach((o, i) => {
    if (!keep.has(i)) return
    while (depthStack.length && outline[depthStack[depthStack.length - 1]].level >= o.level) depthStack.pop()
    out.push({ index: i, level: o.level, title: o.title, page: o.page, depth: depthStack.length, match: o.title.toLocaleLowerCase().includes(needle), hasChildren: false })
    if (out.length > 1) {
      const parent = depthStack.length ? depthStack[depthStack.length - 1] : -1
      const p = out.find((n) => n.index === parent)
      if (p) p.hasChildren = true
    }
    depthStack.push(i)
  })
  return out
}
