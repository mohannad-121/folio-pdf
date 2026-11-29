/**
 * /embed/:fileId - a minimal, read-only viewer for <iframe> embedding (see ./protocol.ts for the
 * query options and the postMessage API). Rendered outside the app Layout: no header, no footer,
 * no account chrome.
 */
import clsx from 'clsx'
import { ChevronDown, ChevronLeft, ChevronRight, ChevronUp, Download, ExternalLink, FileWarning, Minus, Plus, Printer, Search, X } from 'lucide-react'
import { memo, useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react'
import { useParams, useSearchParams } from 'react-router-dom'
import { ApiError, downloadUrl } from '../../lib/api'
import { fetchPdfBytes } from '../api'
import { IconButton, Spinner } from '../components/ui'
import { getPage, loadDocument, PasswordRequiredError, pdfjsLib, renderPage, AnnotationMode, type PDFDocumentProxy, type RenderTask } from '../pdfjs'
import { printPdfFile } from '../print'
import { parseEmbedOptions, parseHostMessage, ZOOM_MAX, ZOOM_MIN, type EmbedEvent, type EmbedTheme, type EmbedZoom } from './protocol'
import { searchDocument, type Hit } from './textSearch'
import '../viewer.css'

const PAD = 16
const GAP = 12
/** CSS px per PDF point at 100 %. */
const PX_PER_PT = 96 / 72
const ZOOM_STEPS = [25, 50, 75, 100, 125, 150, 200, 300, 400]

interface Size {
  w: number
  h: number
}

function prefersReducedMotion(): boolean {
  return typeof window !== 'undefined' && !!window.matchMedia?.('(prefers-reduced-motion: reduce)').matches
}

/** Apply ?theme= to <html data-theme> without touching the user's saved preference. */
function useEmbedTheme(theme: EmbedTheme) {
  useEffect(() => {
    const root = document.documentElement
    const apply = (dark: boolean) => {
      root.setAttribute('data-theme', dark ? 'dark' : 'light')
      root.style.colorScheme = dark ? 'dark' : 'light'
    }
    if (theme !== 'auto') {
      apply(theme === 'dark')
      return
    }
    const mq = window.matchMedia?.('(prefers-color-scheme: dark)')
    apply(!!mq?.matches)
    const on = (e: MediaQueryListEvent) => apply(e.matches)
    mq?.addEventListener('change', on)
    return () => mq?.removeEventListener('change', on)
  }, [theme])
}

/** Keyed by file id so switching documents starts from a clean state. */
export default function EmbedRoute() {
  const { fileId = '' } = useParams()
  return <EmbedPage key={fileId} fileId={fileId} />
}

function EmbedPage({ fileId }: { fileId: string }) {
  const [sp] = useSearchParams()
  const opts = useMemo(() => parseEmbedOptions(sp), [sp])
  useEmbedTheme(opts.theme)

  const post = useCallback(
    (ev: EmbedEvent) => {
      if (window.parent === window) return
      try {
        window.parent.postMessage({ source: 'folio-embed', ...ev }, opts.origin ?? '*')
      } catch {
        /* host origin mismatch: nothing to tell */
      }
    },
    [opts.origin],
  )

  const [doc, setDoc] = useState<PDFDocumentProxy | null>(null)
  const [sizes, setSizes] = useState<Size[]>([])
  const [error, setError] = useState<{ title: string; message: string } | null>(null)

  useEffect(() => {
    let alive = true
    let loaded: PDFDocumentProxy | null = null
    ;(async () => {
      try {
        if (!/^[0-9a-f]{32}$/i.test(fileId)) throw new ApiError(404, 'Not found')
        const bytes = await fetchPdfBytes(fileId)
        const d = await loadDocument(bytes)
        loaded = d
        const pages = await Promise.all(Array.from({ length: d.numPages }, (_, i) => getPage(d, i + 1)))
        if (!alive) return
        setSizes(
          pages.map((p) => {
            const vp = p.getViewport({ scale: 1, rotation: p.rotate })
            return { w: vp.width, h: vp.height }
          }),
        )
        setDoc(d)
      } catch (e) {
        if (!alive) return
        const err =
          e instanceof PasswordRequiredError
            ? { title: 'Protected document', message: 'Password-protected PDFs cannot be shown in an embedded viewer.' }
            : e instanceof ApiError && (e.status === 404 || e.status === 400)
              ? { title: 'Document not available', message: 'This document no longer exists. Files on this Folio server are removed automatically after a while, so the embed link may have expired.' }
              : { title: 'Could not open the document', message: e instanceof Error ? e.message : 'Unknown error' }
        setError(err)
        post({ type: 'error', message: err.message })
      }
    })()
    return () => {
      alive = false
      void loaded?.loadingTask.destroy().catch(() => undefined)
    }
  }, [fileId, post])

  if (error) {
    return (
      <div className="grid h-dvh place-items-center bg-neutral-100 p-6 text-center text-neutral-800 dark:bg-neutral-900 dark:text-neutral-100">
        <div className="max-w-sm">
          <FileWarning size={32} className="mx-auto text-neutral-400" aria-hidden />
          <h1 className="mt-3 text-base font-semibold">{error.title}</h1>
          <p className="mt-1 text-sm text-neutral-500 dark:text-neutral-400">{error.message}</p>
        </div>
      </div>
    )
  }
  if (!doc) {
    return (
      <div className="grid h-dvh place-items-center bg-neutral-100 dark:bg-neutral-900" aria-busy="true">
        <Spinner className="h-6 w-6" />
      </div>
    )
  }
  return <EmbedViewer key={fileId} fileId={fileId} doc={doc} sizes={sizes} opts={opts} post={post} />
}

function EmbedViewer({ fileId, doc, sizes, opts, post }: { fileId: string; doc: PDFDocumentProxy; sizes: Size[]; opts: ReturnType<typeof parseEmbedOptions>; post: (e: EmbedEvent) => void }) {
  const pageCount = sizes.length
  const scrollRef = useRef<HTMLDivElement>(null)
  const searchRef = useRef<HTMLInputElement>(null)
  const [box, setBox] = useState({ w: 0, h: 0 })
  const [view, setView] = useState({ top: 0, height: 0 })
  const [zoom, setZoom] = useState<EmbedZoom>(opts.zoom)
  /** Page-number box while the user is typing (null = show the current page). */
  const [pageInput, setPageInput] = useState<string | null>(null)
  const [query, setQuery] = useState(opts.q)
  const [input, setInput] = useState(opts.q)
  const [hits, setHits] = useState<Hit[]>([])
  const [active, setActive] = useState(-1)
  const [searching, setSearching] = useState(false)
  const [searchOpen, setSearchOpen] = useState(!!opts.q)
  const [announce, setAnnounce] = useState('')

  // ---- geometry ----
  useLayoutEffect(() => {
    const el = scrollRef.current
    if (!el) return
    const measure = () => {
      setBox({ w: el.clientWidth, h: el.clientHeight })
      setView({ top: el.scrollTop, height: el.clientHeight })
    }
    measure()
    const ro = new ResizeObserver(measure)
    ro.observe(el)
    return () => ro.disconnect()
  }, [])

  const maxW = useMemo(() => Math.max(1, ...sizes.map((s) => s.w)), [sizes])
  const maxH = useMemo(() => Math.max(1, ...sizes.map((s) => s.h)), [sizes])
  const scale = useMemo(() => {
    const fitW = Math.max(0.05, (box.w - 2 * PAD) / maxW)
    if (zoom === 'width') return fitW
    if (zoom === 'page') return Math.min(fitW, Math.max(0.05, (box.h - 2 * PAD) / maxH))
    return (zoom / 100) * PX_PER_PT
  }, [zoom, box.w, box.h, maxW, maxH])
  const percent = Math.round((scale / PX_PER_PT) * 100)

  const layout = useMemo(() => {
    const tops: number[] = []
    let y = PAD
    for (const s of sizes) {
      tops.push(y)
      y += s.h * scale + GAP
    }
    return { tops, height: y - GAP + PAD, width: Math.max(box.w, maxW * scale + 2 * PAD) }
  }, [sizes, scale, box.w, maxW])

  // Keep the reading position when the scale changes.
  const ratioRef = useRef<number | null>(null)
  const changeZoom = useCallback((z: EmbedZoom) => {
    const el = scrollRef.current
    if (el && el.scrollHeight > 0) ratioRef.current = (el.scrollTop + el.clientHeight / 2) / el.scrollHeight
    setZoom(z)
  }, [])
  useLayoutEffect(() => {
    const el = scrollRef.current
    if (!el || ratioRef.current === null) return
    el.scrollTop = ratioRef.current * layout.height - el.clientHeight / 2
    ratioRef.current = null
  }, [layout.height])

  const zoomBy = useCallback(
    (dir: 1 | -1) => {
      const cur = percent
      const next = dir > 0 ? (ZOOM_STEPS.find((z) => z > cur + 1) ?? ZOOM_MAX) : ([...ZOOM_STEPS].reverse().find((z) => z < cur - 1) ?? ZOOM_MIN)
      changeZoom(Math.min(ZOOM_MAX, Math.max(ZOOM_MIN, next)))
    },
    [percent, changeZoom],
  )

  const goto = useCallback(
    (n: number, offsetPt = 0) => {
      const el = scrollRef.current
      if (!el || !pageCount) return
      const p = Math.min(pageCount, Math.max(1, Math.floor(n) || 1))
      const top = layout.tops[p - 1] - PAD / 2 + offsetPt * scale
      el.scrollTo({ top: Math.max(0, top), behavior: prefersReducedMotion() ? 'auto' : 'smooth' })
    },
    [layout.tops, pageCount, scale],
  )

  // Initial page (once the layout is known).
  const startedRef = useRef(false)
  useLayoutEffect(() => {
    if (startedRef.current || box.w === 0) return
    startedRef.current = true
    const el = scrollRef.current
    const p = Math.min(pageCount, Math.max(1, opts.page))
    if (el && p > 1) el.scrollTop = layout.tops[p - 1] - PAD / 2
  }, [box.w, layout.tops, opts.page, pageCount])

  // ---- scroll tracking ----
  const onScroll = useCallback(() => {
    const el = scrollRef.current
    if (!el) return
    setView({ top: el.scrollTop, height: el.clientHeight })
  }, [])
  const page = useMemo(() => {
    const probe = view.top + view.height / 3
    let p = 1
    for (let i = 0; i < layout.tops.length; i++) {
      if (layout.tops[i] <= probe) p = i + 1
      else break
    }
    return p
  }, [view, layout.tops])

  const readyRef = useRef(false)
  const lastPageRef = useRef(0)
  useEffect(() => {
    if (!startedRef.current) return
    if (!readyRef.current) {
      readyRef.current = true
      lastPageRef.current = Math.min(pageCount, Math.max(1, opts.page))
      post({ type: 'ready', pageCount, page: lastPageRef.current })
      return
    }
    if (page === lastPageRef.current) return
    lastPageRef.current = page
    post({ type: 'page', page, pageCount })
  }, [page, pageCount, post, box.w, opts.page])

  const visible = useMemo(() => {
    const lo = view.top - view.height
    const hi = view.top + view.height * 2
    const out: number[] = []
    for (let i = 0; i < sizes.length; i++) {
      const t = layout.tops[i]
      if (t + sizes[i].h * scale >= lo && t <= hi) out.push(i + 1)
    }
    return out
  }, [view, layout.tops, sizes, scale])

  // ---- search ----
  const searchToken = useRef(0)
  const runSearch = useCallback(
    async (q: string) => {
      const token = ++searchToken.current
      setQuery(q)
      setInput(q)
      if (!q.trim()) {
        setHits([])
        setActive(-1)
        setSearching(false)
        post({ type: 'searchresults', q, count: 0 })
        return
      }
      setSearching(true)
      const found = await searchDocument(doc, q, () => token !== searchToken.current, (partial) => token === searchToken.current && setHits(partial))
      if (token !== searchToken.current) return
      setSearching(false)
      setHits(found)
      const first = found.findIndex((h) => h.page >= page)
      const idx = found.length ? (first === -1 ? 0 : first) : -1
      setActive(idx)
      setAnnounce(found.length ? `${found.length} matches for ${q}` : `No matches for ${q}`)
      post({ type: 'searchresults', q, count: found.length })
      if (idx >= 0) goto(found[idx].page, Math.max(0, found[idx].rects[0][1] - 60))
    },
    [doc, page, goto, post],
  )
  const step = useCallback(
    (dir: 1 | -1) => {
      if (!hits.length) return
      const i = (active + dir + hits.length) % hits.length
      setActive(i)
      goto(hits[i].page, Math.max(0, hits[i].rects[0][1] - 60))
      setAnnounce(`Match ${i + 1} of ${hits.length}, page ${hits[i].page}`)
    },
    [hits, active, goto],
  )
  const initialSearch = useRef(opts.q)
  useEffect(() => {
    if (initialSearch.current && box.w > 0) {
      const q = initialSearch.current
      initialSearch.current = ''
      void runSearch(q)
    }
  }, [box.w, runSearch])

  // ---- host messages ----
  const handlers = useRef({ goto, runSearch, changeZoom })
  useLayoutEffect(() => {
    handlers.current = { goto, runSearch, changeZoom }
  })
  useEffect(() => {
    const onMessage = (e: MessageEvent) => {
      if (e.source !== window.parent || window.parent === window) return
      if (opts.origin && e.origin !== opts.origin) return
      const msg = parseHostMessage(e.data)
      if (!msg) return
      if (msg.type === 'goto') handlers.current.goto(msg.page)
      else if (msg.type === 'search') {
        setSearchOpen(true)
        void handlers.current.runSearch(msg.q)
      } else handlers.current.changeZoom(msg.zoom)
    }
    window.addEventListener('message', onMessage)
    return () => window.removeEventListener('message', onMessage)
  }, [opts.origin])

  // ---- selection events ----
  useEffect(() => {
    let timer = 0
    let last = ''
    const onSel = () => {
      window.clearTimeout(timer)
      timer = window.setTimeout(() => {
        const sel = window.getSelection()
        const node = sel?.anchorNode ?? null
        const inside = !!node && !!scrollRef.current?.contains(node)
        const text = inside ? (sel?.toString() ?? '').trim() : ''
        if (text === last) return
        last = text
        const el = node instanceof Element ? node : node?.parentElement
        const pageAttr = el?.closest('[data-page]')?.getAttribute('data-page')
        post({ type: 'selection', text: text.slice(0, 10_000), page: text && pageAttr ? Number(pageAttr) : null })
      }, 250)
    }
    document.addEventListener('selectionchange', onSel)
    return () => {
      window.clearTimeout(timer)
      document.removeEventListener('selectionchange', onSel)
    }
  }, [post])

  // ---- keyboard ----
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      const mod = e.ctrlKey || e.metaKey
      const typing = e.target instanceof HTMLInputElement || e.target instanceof HTMLSelectElement
      if (mod && e.key.toLowerCase() === 'f' && opts.toolbar && opts.search) {
        e.preventDefault()
        setSearchOpen(true)
        requestAnimationFrame(() => searchRef.current?.select())
      } else if (mod && (e.key === '+' || e.key === '=')) {
        e.preventDefault()
        zoomBy(1)
      } else if (mod && e.key === '-') {
        e.preventDefault()
        zoomBy(-1)
      } else if (mod && e.key === '0') {
        e.preventDefault()
        changeZoom('width')
      } else if (!typing && !mod && (e.key === 'ArrowRight' || e.key === 'n')) {
        goto(page + 1)
      } else if (!typing && !mod && (e.key === 'ArrowLeft' || e.key === 'p')) {
        goto(page - 1)
      }
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [opts.toolbar, opts.search, zoomBy, changeZoom, goto, page])

  const [printing, setPrinting] = useState(false)
  const print = async () => {
    setPrinting(true)
    try {
      await printPdfFile(fileId)
    } catch {
      window.open(downloadUrl(fileId, true), '_blank', 'noopener')
    } finally {
      setPrinting(false)
    }
  }

  const zoomValue = typeof zoom === 'number' ? String(zoom) : zoom
  const zoomOptions = ZOOM_STEPS.includes(percent) || typeof zoom !== 'number' ? ZOOM_STEPS : [...ZOOM_STEPS, percent].sort((a, b) => a - b)

  return (
    <div className="flex h-dvh flex-col bg-neutral-100 text-neutral-900 dark:bg-neutral-900 dark:text-neutral-100">
      {opts.toolbar && (
        <div role="toolbar" aria-label="Document viewer" className="flex h-11 shrink-0 items-center gap-0.5 overflow-x-auto border-b border-neutral-200 bg-white px-2 [scrollbar-width:none] dark:border-neutral-800 dark:bg-neutral-950">
          <IconButton label="Previous page" disabled={page <= 1} onClick={() => goto(page - 1)}>
            <ChevronLeft size={17} />
          </IconButton>
          <form
            className="flex items-center gap-1 text-xs text-neutral-500"
            onSubmit={(e) => {
              e.preventDefault()
              if (pageInput !== null) goto(Number(pageInput))
              setPageInput(null)
            }}
          >
            <label htmlFor="embed-page" className="sr-only">
              Page number
            </label>
            <input
              id="embed-page"
              inputMode="numeric"
              value={pageInput ?? String(page)}
              onChange={(e) => setPageInput(e.target.value.replace(/\D/g, '').slice(0, 6))}
              onFocus={(e) => e.currentTarget.select()}
              onBlur={() => setPageInput(null)}
              className="h-7 w-10 rounded-md border border-neutral-300 bg-white text-center text-xs text-neutral-900 outline-none focus:border-brand-500 focus:ring-2 focus:ring-brand-500/30 dark:border-neutral-600 dark:bg-neutral-800 dark:text-neutral-100"
            />
            <span aria-hidden>/ {pageCount}</span>
          </form>
          <IconButton label="Next page" disabled={page >= pageCount} onClick={() => goto(page + 1)}>
            <ChevronRight size={17} />
          </IconButton>
          <span className="mx-1 h-6 w-px shrink-0 bg-neutral-200 dark:bg-neutral-700" aria-hidden />
          <IconButton label="Zoom out" shortcut="Ctrl+-" disabled={percent <= ZOOM_MIN} onClick={() => zoomBy(-1)}>
            <Minus size={17} />
          </IconButton>
          <label htmlFor="embed-zoom" className="sr-only">
            Zoom
          </label>
          <select
            id="embed-zoom"
            value={zoomValue}
            onChange={(e) => changeZoom(e.target.value === 'width' || e.target.value === 'page' ? e.target.value : Number(e.target.value))}
            className="hidden h-7 rounded-md border border-neutral-300 bg-white px-1 text-xs text-neutral-900 outline-none focus:border-brand-500 sm:block dark:border-neutral-600 dark:bg-neutral-800 dark:text-neutral-100"
          >
            <option value="width">Fit width{zoom === 'width' ? ` (${percent}%)` : ''}</option>
            <option value="page">Fit page{zoom === 'page' ? ` (${percent}%)` : ''}</option>
            {zoomOptions.map((z) => (
              <option key={z} value={String(z)}>
                {z}%
              </option>
            ))}
          </select>
          <IconButton label="Zoom in" shortcut="Ctrl++" disabled={percent >= ZOOM_MAX} onClick={() => zoomBy(1)}>
            <Plus size={17} />
          </IconButton>
          <span className="min-w-2 flex-1" aria-hidden />
          {opts.search &&
            (searchOpen ? (
              <form
                role="search"
                className="flex items-center gap-0.5"
                onSubmit={(e) => {
                  e.preventDefault()
                  if (hits.length && query === input) step(1)
                  else void runSearch(input)
                }}
              >
                <label htmlFor="embed-search" className="sr-only">
                  Find in document
                </label>
                <div className="relative">
                  <Search size={14} className="pointer-events-none absolute top-1/2 left-2 -translate-y-1/2 text-neutral-400" aria-hidden />
                  <input
                    id="embed-search"
                    ref={searchRef}
                    type="search"
                    value={input}
                    onChange={(e) => setInput(e.target.value)}
                    autoFocus={!opts.q}
                    placeholder="Find"
                    onKeyDown={(e) => {
                      if (e.key === 'Enter' && e.shiftKey) {
                        e.preventDefault()
                        step(-1)
                      } else if (e.key === 'Escape') {
                        e.preventDefault()
                        void runSearch('')
                        setSearchOpen(false)
                      }
                    }}
                    className="h-7 w-28 rounded-md border border-neutral-300 bg-white ps-7 pe-2 text-xs text-neutral-900 outline-none focus:border-brand-500 focus:ring-2 focus:ring-brand-500/30 sm:w-44 dark:border-neutral-600 dark:bg-neutral-800 dark:text-neutral-100"
                  />
                </div>
                <span className="min-w-12 px-1 text-center text-[11px] text-neutral-500 tabular-nums" aria-hidden>
                  {searching ? <Spinner className="h-3 w-3" /> : query.trim() ? (hits.length ? `${active + 1}/${hits.length}` : '0/0') : ''}
                </span>
                <IconButton label="Previous match" disabled={!hits.length} onClick={() => step(-1)}>
                  <ChevronUp size={16} />
                </IconButton>
                <IconButton label="Next match" disabled={!hits.length} onClick={() => step(1)}>
                  <ChevronDown size={16} />
                </IconButton>
                <IconButton
                  label="Close search"
                  onClick={() => {
                    void runSearch('')
                    setSearchOpen(false)
                  }}
                >
                  <X size={16} />
                </IconButton>
              </form>
            ) : (
              <IconButton label="Find in document" shortcut="Ctrl+F" onClick={() => setSearchOpen(true)}>
                <Search size={17} />
              </IconButton>
            ))}
          {(opts.print || opts.download || opts.open) && <span className="mx-1 h-6 w-px shrink-0 bg-neutral-200 dark:bg-neutral-700" aria-hidden />}
          {opts.print && (
            <IconButton label="Print" disabled={printing} onClick={() => void print()}>
              <Printer size={17} />
            </IconButton>
          )}
          {opts.download && (
            <a href={downloadUrl(fileId)} download aria-label="Download" data-tip="Download" data-tip-side="bottom" className="v-tip relative grid h-8 w-8 shrink-0 place-items-center rounded-md text-neutral-600 transition hover:bg-neutral-200/70 hover:text-neutral-900 dark:text-neutral-300 dark:hover:bg-neutral-700 dark:hover:text-white">
              <Download size={17} />
            </a>
          )}
          {opts.open && (
            <a href={`/view/${encodeURIComponent(fileId)}`} target="_blank" rel="noopener" aria-label="Open in Folio (new tab)" data-tip="Open in Folio" data-tip-side="left" className="v-tip relative grid h-8 w-8 shrink-0 place-items-center rounded-md text-neutral-600 transition hover:bg-neutral-200/70 hover:text-neutral-900 dark:text-neutral-300 dark:hover:bg-neutral-700 dark:hover:text-white">
              <ExternalLink size={16} />
            </a>
          )}
        </div>
      )}
      <div ref={scrollRef} onScroll={onScroll} tabIndex={0} role="document" aria-label={`PDF document, ${pageCount} pages`} className="v-scroll relative min-h-0 flex-1 overflow-auto outline-none focus-visible:ring-2 focus-visible:ring-brand-500/40 focus-visible:ring-inset">
        <div className="relative" style={{ width: layout.width, height: layout.height }}>
          {visible.map((p) => {
            const s = sizes[p - 1]
            const w = s.w * scale
            const left = Math.max(PAD, (layout.width - w) / 2)
            return <EmbedPageView key={p} doc={doc} page={p} scale={scale} left={left} top={layout.tops[p - 1]} w={w} h={s.h * scale} hits={hits} active={active} />
          })}
        </div>
      </div>
      <div className="sr-only" aria-live="polite">
        {announce}
      </div>
    </div>
  )
}

const EmbedPageView = memo(function EmbedPageView({ doc, page, scale, left, top, w, h, hits, active }: { doc: PDFDocumentProxy; page: number; scale: number; left: number; top: number; w: number; h: number; hits: Hit[]; active: number }) {
  const canvasRef = useRef<HTMLCanvasElement>(null)
  const textRef = useRef<HTMLDivElement>(null)
  useEffect(() => {
    const canvas = canvasRef.current
    const textEl = textRef.current
    if (!canvas || !textEl) return
    let cancelled = false
    let task: RenderTask | null = null
    const timer = window.setTimeout(async () => {
      try {
        const pdfPage = await getPage(doc, page)
        if (cancelled) return
        const off = document.createElement('canvas')
        const r = renderPage(pdfPage, off, scale, pdfPage.rotate, AnnotationMode.ENABLE)
        task = r.task
        if (!(await r.done) || cancelled) return
        canvas.width = off.width
        canvas.height = off.height
        canvas.getContext('2d')?.drawImage(off, 0, 0)
        textEl.replaceChildren()
        textEl.style.setProperty('--total-scale-factor', String(scale))
        const vp = pdfPage.getViewport({ scale, rotation: pdfPage.rotate })
        const tl = new pdfjsLib.TextLayer({ textContentSource: pdfPage.streamTextContent(), container: textEl, viewport: vp })
        await tl.render()
        if (cancelled) return
        const end = document.createElement('div')
        end.className = 'endOfContent'
        textEl.appendChild(end)
      } catch (e) {
        if (!cancelled) console.warn('embed: page render failed', page, e)
      }
    }, 30)
    return () => {
      cancelled = true
      window.clearTimeout(timer)
      task?.cancel()
    }
  }, [doc, page, scale])

  return (
    <div className="v-page mode-select" style={{ left, top, width: w, height: h }} data-page={page}>
      <canvas ref={canvasRef} aria-label={`Page ${page}`} />
      <div ref={textRef} className="textLayer" />
      <div className="pointer-events-none absolute inset-0 z-[2]" aria-hidden>
        {hits.map((hit, i) =>
          hit.page !== page
            ? null
            : hit.rects.map(([x0, y0, x1, y1], j) => (
                <span
                  key={`${i}-${j}`}
                  className={clsx('absolute rounded-[2px] mix-blend-multiply', i === active ? 'bg-orange-400/70 ring-2 ring-orange-500' : 'bg-yellow-300/60')}
                  style={{ left: x0 * scale - 1, top: y0 * scale - 1, width: (x1 - x0) * scale + 2, height: (y1 - y0) * scale + 2 }}
                />
              )),
        )}
      </div>
    </div>
  )
})
