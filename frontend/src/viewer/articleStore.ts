/**
 * Article threads (PDF /Threads with their /Bead boxes): the list read from
 * GET /api/navigation/articles/{file_id}, the drawing state used by ArticleLayer while the user
 * draws boxes in reading order across pages, and the reading state ("follow the article": the
 * current bead, moved with Enter / the arrow keys, each bead zoomed to fit).
 *
 * Rects are displayed page points with a top-left origin (the viewer's RectT and the backend's
 * editor contract), so they go to and from the API unchanged.
 */
import { create } from 'zustand'
import { postJson, runTool, sendJson, type ToolResult } from '../lib/api'
import { errorText, runServerChange } from './docSwap'
import { useViewer } from './store'
import type { RectT } from './types'
import { translate } from '../lib/i18n'

export interface Bead {
  page: number
  rect: RectT
}

export interface Article {
  index: number
  title: string
  author?: string
  subject?: string
  beads: Bead[]
}

export interface ArticleDraft {
  /** Index of the article being redrawn, or null for a new one. */
  index: number | null
  title: string
  beads: Bead[]
}

type Mode = 'idle' | 'draw' | 'read'

interface ArticleState {
  /** File the list belongs to (a new version of the document reloads it). */
  fileId: string | null
  articles: Article[] | null
  loading: boolean
  error: string | null
  mode: Mode
  draft: ArticleDraft | null
  reading: { article: number; bead: number } | null
  /** Show every article's boxes on the pages (the panel is open). */
  showBeads: boolean

  load: (fileId: string, password?: string, force?: boolean) => Promise<void>
  setShowBeads: (on: boolean) => void
  startDraw: (index: number | null, title: string) => void
  addBead: (bead: Bead) => void
  undoBead: () => void
  cancelDraw: () => void
  finishDraw: () => Promise<boolean>
  rename: (index: number, title: string) => Promise<boolean>
  remove: (index: number) => Promise<boolean>
  startRead: (article: number, bead?: number) => void
  step: (delta: number) => void
  stopRead: () => void
}


const MAX_BEADS = 2000

function applyResult(r: ToolResult | null): boolean {
  if (!r) return false
  const list = (r.data as { articles?: Article[] } | undefined)?.articles
  const id = r.outputs?.[0]?.file_id ?? null
  if (list) useArticles.setState({ articles: list, fileId: id, error: null })
  return true
}

export const useArticles = create<ArticleState>()((set, get) => ({
  fileId: null,
  articles: null,
  loading: false,
  error: null,
  mode: 'idle',
  draft: null,
  reading: null,
  showBeads: false,

  load: async (fileId, password, force = false) => {
    const s = get()
    if (!force && s.fileId === fileId && (s.articles || s.loading)) return
    set({ fileId, loading: true, error: null, ...(s.fileId !== fileId ? { articles: null, reading: null } : {}) })
    try {
      // POST keeps the PDF password out of URLs and logs.
      const r = await postJson<{ articles: Article[] }>('/api/navigation/articles/list', { file_id: fileId, password: password ?? null })
      if (get().fileId !== fileId) return
      set({ articles: r.articles, loading: false })
    } catch (e) {
      if (get().fileId !== fileId) return
      set({ loading: false, error: errorText(e) })
    }
  },

  setShowBeads: (showBeads) => set({ showBeads }),

  startDraw: (index, title) => {
    stopKeys()
    set({ mode: 'draw', reading: null, draft: { index, title, beads: [] } })
  },
  addBead: (bead) => {
    const d = get().draft
    if (!d || d.beads.length >= MAX_BEADS) return
    set({ draft: { ...d, beads: [...d.beads, bead] } })
  },
  undoBead: () => {
    const d = get().draft
    if (d && d.beads.length) set({ draft: { ...d, beads: d.beads.slice(0, -1) } })
  },
  cancelDraw: () => set({ mode: 'idle', draft: null }),

  finishDraw: async () => {
    const d = get().draft
    if (!d || !d.beads.length) return false
    const beads = d.beads.map((b) => ({ page: b.page, rect: b.rect.map((v) => Math.round(v * 100) / 100) }))
    const call =
      d.index == null
        ? (fileId: string, password: string | undefined) => runTool('/api/navigation/articles', { file_id: fileId, password: password ?? null, title: d.title, beads })
        : (fileId: string, password: string | undefined) => sendArticle('PUT', d.index!, { file_id: fileId, password: password ?? null, title: d.title, beads })
    const r = await runServerChange(call, { label: 'viewer.articleStore.savingArticle', success: d.index == null ? translate('viewer.articleStore.articleTitleAdded', { title: d.title || translate('common.untitled') }) : translate('viewer.articleStore.articleUpdated') })
    if (!applyResult(r)) return false
    set({ mode: 'idle', draft: null })
    return true
  },

  rename: async (index, title) => {
    const r = await runServerChange((fileId, password) => sendArticle('PUT', index, { file_id: fileId, password: password ?? null, title }), { label: 'viewer.articleStore.renamingArticle' })
    return applyResult(r)
  },

  remove: async (index) => {
    const r = await runServerChange((fileId, password) => sendArticle('DELETE', index, { file_id: fileId, password: password ?? null }), { label: 'viewer.articleStore.deletingArticle', success: translate('viewer.articleStore.articleDeleted') })
    if (!applyResult(r)) return false
    const rd = get().reading
    if (rd && rd.article === index) get().stopRead()
    return true
  },

  startRead: (article, bead = 0) => {
    const a = get().articles?.[article]
    if (!a || !a.beads.length) return
    const b = Math.max(0, Math.min(a.beads.length - 1, bead))
    set({ mode: 'read', reading: { article, bead: b }, draft: null })
    startKeys()
    zoomToBead(a.beads[b])
  },
  step: (delta) => {
    const rd = get().reading
    const a = rd ? get().articles?.[rd.article] : undefined
    if (!rd || !a || !a.beads.length) return
    // Beads form a circle in the PDF; the reader stops at either end instead of wrapping.
    const next = rd.bead + delta
    if (next < 0 || next >= a.beads.length) {
      useViewer.getState().notify('info', next < 0 ? 'This is the start of the article' : 'End of the article')
      return
    }
    set({ reading: { article: rd.article, bead: next } })
    zoomToBead(a.beads[next])
  },
  stopRead: () => {
    stopKeys()
    set({ mode: 'idle', reading: null })
  },
}))

/** PUT / DELETE /api/navigation/articles/{index} as a ToolResult (what runServerChange expects). */
function sendArticle(method: 'PUT' | 'DELETE', index: number, body: Record<string, unknown>): Promise<ToolResult> {
  return sendJson<ToolResult>(method, `/api/navigation/articles/${index}`, body)
}

/** Zoom so the bead's box fills the width of the view, then bring its top-left corner into view. */
export function zoomToBead(b: Bead): void {
  const s = useViewer.getState()
  const el = document.querySelector<HTMLElement>('.v-scroll')
  const w = Math.max(1, b.rect[2] - b.rect[0])
  const h = Math.max(1, b.rect[3] - b.rect[1])
  const swapped = s.viewRotation === 90 || s.viewRotation === 270
  const [bw, bh] = swapped ? [h, w] : [w, h]
  if (el) {
    const availW = el.clientWidth - 48
    const availH = el.clientHeight - 48
    // Fit the width; very tall boxes may scroll, but never zoom past what keeps a line readable.
    const z = Math.max(0.25, Math.min(6, availW / bw, Math.max(availH / bh, availW / bw / 2)))
    if (Math.abs(z - s.zoom) > 0.01) s.setZoom(z, null)
  }
  // The scroll request is handled against the new layout, so it waits for the zoom to apply.
  const margin: RectT = [b.rect[0] - 8, b.rect[1] - 8, b.rect[2], b.rect[3]]
  setTimeout(() => useViewer.getState().scrollToPage(b.page, margin, 'start'), 60)
}

// ---- reading keys (Enter / arrows move through the beads, Esc stops) ---------------------------------

let keysOn = false

function onKey(e: KeyboardEvent) {
  const t = e.target as HTMLElement | null
  if (t && (t.isContentEditable || /^(INPUT|TEXTAREA|SELECT)$/.test(t.tagName))) return
  if (e.altKey || e.ctrlKey || e.metaKey) return
  const st = useArticles.getState()
  if (st.mode !== 'read') return
  let delta = 0
  if (e.key === 'Enter' || e.key === 'ArrowRight' || e.key === 'ArrowDown' || e.key === 'PageDown') delta = e.shiftKey && e.key === 'Enter' ? -1 : 1
  else if (e.key === 'ArrowLeft' || e.key === 'ArrowUp' || e.key === 'PageUp' || e.key === 'Backspace') delta = -1
  else if (e.key === 'Escape') {
    e.preventDefault()
    e.stopPropagation()
    st.stopRead()
    return
  } else return
  e.preventDefault()
  e.stopPropagation()
  st.step(delta)
}

function startKeys() {
  if (keysOn || typeof window === 'undefined') return
  keysOn = true
  window.addEventListener('keydown', onKey, true)
}

function stopKeys() {
  if (!keysOn) return
  keysOn = false
  window.removeEventListener('keydown', onKey, true)
}
