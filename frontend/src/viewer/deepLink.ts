/**
 * Deep links into the viewer:
 *
 *   /view/<fileId>?page=N&highlight=<text>&library=<docId>
 *   /view/<fileId>#page=N&zoom=150&search="word"&view=FitH&pagemode=thumbs   (Acrobat open parameters)
 *
 * Catalog hits, AI citations and share links use them. ViewerPage takes the parameters out of the
 * URL as soon as it sees them (so a reload or a copied link does not jump again) and the viewer
 * applies them once the document is open: clamp and go to the page, find the highlight text on that
 * page and flash it, set the zoom / fit, open a sidebar panel, run a search.
 */
import { translate } from '../lib/i18n'
import { getPage } from './pdfjs'
import { searchDocument } from './search'
import { activeDocId, type DocStore } from './store'
import type { RectT, SearchHit, SidebarTab } from './types'

export interface DeepLink {
  page?: number
  highlight?: string
  library?: string
  /** Percent (100 = actual size). */
  zoom?: number
  /** Acrobat `zoom=Z,left,top`: PDF user-space point (origin bottom-left) to put at the top-left of the view. */
  left?: number
  top?: number
  view?: 'page' | 'width'
  search?: string
  pagemode?: 'bookmarks' | 'thumbs' | 'none' | 'attachments' | 'layers'
}

const QUERY_KEYS = ['page', 'highlight', 'library'] as const

function intOf(v: string | null | undefined): number | undefined {
  if (!v) return undefined
  const n = Number.parseInt(v, 10)
  return Number.isFinite(n) ? n : undefined
}

/** Acrobat-style `#page=3&zoom=150,0,0&search="x"&view=FitH&pagemode=bookmarks`. */
function parseHash(hash: string): Partial<DeepLink> {
  const out: Partial<DeepLink> = {}
  const raw = hash.replace(/^#/, '')
  if (!raw) return out
  for (const part of raw.split(/[&;]/)) {
    const eq = part.indexOf('=')
    if (eq < 0) continue
    const key = part.slice(0, eq).trim().toLowerCase()
    let val = part.slice(eq + 1)
    try {
      val = decodeURIComponent(val.replace(/\+/g, ' '))
    } catch {
      // keep the raw value
    }
    val = val.trim()
    if (key === 'page' || key === 'nameddest_page') out.page = intOf(val)
    else if (key === 'zoom') {
      const [zs, ls, ts] = val.split(',')
      const z = Number.parseFloat(zs)
      if (Number.isFinite(z) && z > 0) out.zoom = z
      const l = Number.parseFloat(ls ?? '')
      const tp = Number.parseFloat(ts ?? '')
      if (Number.isFinite(l)) out.left = l
      if (Number.isFinite(tp)) out.top = tp
    } else if (key === 'search') out.search = val.replace(/^"(.*)"$/, '$1')
    else if (key === 'view') {
      const v = val.split(',')[0].toLowerCase()
      if (v === 'fit' || v === 'fitb' || v === 'fitv' || v === 'fitbv') out.view = 'page'
      else if (v === 'fith' || v === 'fitbh') out.view = 'width'
    } else if (key === 'pagemode') {
      const v = val.toLowerCase()
      if (v === 'bookmarks' || v === 'thumbs' || v === 'none' || v === 'attachments' || v === 'layers') out.pagemode = v
    } else if (key === 'highlight' && !out.highlight) out.highlight = val
  }
  return out
}

/** Read a deep link from the route's query and hash (null when there is none). */
export function parseDeepLink(params: URLSearchParams, hash: string): DeepLink | null {
  const link: DeepLink = { ...parseHash(hash) }
  const page = intOf(params.get('page'))
  if (page !== undefined) link.page = page
  const hl = params.get('highlight')?.trim()
  if (hl) link.highlight = hl.slice(0, 500)
  const lib = params.get('library')?.trim()
  if (lib) link.library = lib.slice(0, 200)
  return Object.keys(link).length ? link : null
}

/** The query without the deep-link keys (null when there were none). */
export function stripDeepLink(params: URLSearchParams): URLSearchParams | null {
  if (!QUERY_KEYS.some((k) => params.has(k))) return null
  const next = new URLSearchParams(params)
  for (const k of QUERY_KEYS) next.delete(k)
  return next
}

const pending = new Map<string, DeepLink>()
const listeners = new Set<() => void>()
let version = 0

/** Remember a deep link for a document; subscribers (the viewer) are told so an open tab applies it too. */
export function queueDeepLink(fileId: string, link: DeepLink): void {
  pending.set(fileId, link)
  version += 1
  for (const fn of listeners) fn()
}

/** useSyncExternalStore source: bumps every time a link is queued. */
export function subscribeDeepLinks(fn: () => void): () => void {
  listeners.add(fn)
  return () => listeners.delete(fn)
}
export function deepLinkVersion(): number {
  return version
}

export function takeDeepLink(fileId: string): DeepLink | null {
  const l = pending.get(fileId) ?? null
  pending.delete(fileId)
  return l
}

function escapeRe(s: string): string {
  return s.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')
}

/** A forgiving matcher for quoted text: case-insensitive, any run of whitespace (or none) between words. */
export function highlightMatcher(text: string): RegExp | null {
  const words = text.trim().split(/\s+/).filter(Boolean).map(escapeRe)
  if (!words.length) return null
  return new RegExp(words.join('\\s*'), 'gi')
}

/** Resolves once the document view has laid out its pages (or after 1.5 s). */
async function settled(isActive: () => boolean): Promise<void> {
  const start = Date.now()
  while (Date.now() - start < 1500) {
    // Only the active tab's view is in the DOM: a background tab just waits out the timer.
    const sc = isActive() ? document.querySelector<HTMLElement>('.v-scroll') : null
    if (sc && sc.clientWidth > 0 && sc.querySelector('.v-page')) break
    await new Promise((r) => setTimeout(r, 30))
  }
  // Two frames: the fit-to-width zoom is applied from the measured size.
  await new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r)))
  await new Promise((r) => setTimeout(r, 40))
}

/** Acrobat's left/top (user space, origin bottom-left) as a displayed-space point rect on `page`. */
export function offsetRect(link: DeepLink, size: { width: number; height: number; rotation: number } | undefined): RectT | null {
  if (!size || (link.left === undefined && link.top === undefined)) return null
  if (size.rotation % 360 !== 0) return null
  const x = Math.min(size.width, Math.max(0, link.left ?? 0))
  const y = Math.min(size.height, Math.max(0, size.height - (link.top ?? size.height)))
  return [x, y, x + 1, y + 1]
}

/**
 * Apply a deep link to an open document. Everything is written to `store` (the tab the link was
 * for), never to whichever tab happens to be active once the awaits resolve.
 */
export async function applyDeepLink(store: DocStore, link: DeepLink): Promise<void> {
  const s = store.getState()
  const doc = s.doc
  const count = s.info?.page_count ?? 0
  if (!doc || !count) return
  const isActive = () => activeDocId() === store.getState().fileId
  // The tab was closed or its document replaced while we waited.
  const stale = () => store.getState().doc !== doc
  if (link.library) s.setOrigin({ library: link.library })
  if (link.pagemode) {
    const tabs: Record<string, SidebarTab> = { bookmarks: 'outline', thumbs: 'thumbnails', attachments: 'attachments', layers: 'layers' }
    if (link.pagemode === 'none') s.setSidebar(false)
    else s.setSidebar(true, tabs[link.pagemode])
  }
  if (link.zoom) s.setZoom(link.zoom / 100, null)
  else if (link.view) s.setFitMode(link.view)
  const page = link.page !== undefined ? Math.min(count, Math.max(1, link.page)) : undefined
  // Let the page layout (container size, fit zoom) settle before scrolling.
  await settled(isActive)
  if (stale()) return
  // zoom=Z,left,top without page= applies to the page in view (as in Acrobat).
  const offPage = page ?? (link.left !== undefined || link.top !== undefined ? store.getState().currentPage : undefined)
  const off = offPage ? offsetRect(link, s.info?.pages[offPage - 1]) : null
  if (offPage && off) store.getState().scrollToPage(offPage, off, 'start')
  else if (page) store.getState().scrollToPage(page)

  if (link.highlight) {
    const target = page ?? store.getState().currentPage
    const re = highlightMatcher(link.highlight)
    if (re) {
      let hits: SearchHit[] = []
      try {
        await getPage(doc, target)
        hits = await searchDocument(doc, re, { cancelled: false }, undefined, [target])
        // Not on that page (an outdated citation): look in the rest of the document.
        if (!hits.length) hits = await searchDocument(doc, re, { cancelled: false })
      } catch {
        hits = []
      }
      if (stale()) return
      const v = store.getState()
      if (hits.length) {
        const first = hits[0]
        v.setSearch({ query: link.highlight, matchCase: false, wholeWord: false, regex: false, hits, index: 0, running: false })
        v.scrollToPage(first.page, first.rect)
        v.flashRects(
          first.page,
          hits.filter((h) => h.page === first.page).slice(0, 40).map((h) => h.rect),
        )
        if (first.page !== target) v.notify('info', translate('dl.foundElsewhere', { page: first.page }))
      } else v.notify('info', translate('dl.notFound', { text: link.highlight.length > 60 ? `${link.highlight.slice(0, 57)}…` : link.highlight }))
    }
  }

  if (link.search) {
    const re = highlightMatcher(link.search)
    if (re) {
      const v = store.getState()
      v.setSidebar(true, 'search')
      v.setSearch({ query: link.search, matchCase: false, wholeWord: false, regex: false, hits: [], index: -1, running: true })
      const hits = await searchDocument(doc, re, { cancelled: false }).catch(() => [] as SearchHit[])
      if (stale()) return
      store.getState().setSearch({ hits, index: hits.length ? 0 : -1, running: false })
      if (hits.length && !link.highlight) store.getState().scrollToPage(hits[0].page, hits[0].rect)
    }
  }
}
