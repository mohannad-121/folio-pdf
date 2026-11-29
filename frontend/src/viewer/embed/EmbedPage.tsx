/**
 * A minimal, read-only viewer for <iframe> embedding (see ./protocol.ts for the query options and
 * the postMessage API). Rendered outside the app Layout: no header, no footer, no account chrome.
 *
 * The default export is the /embed/:fileId route. <EmbedDocument source={...}> renders any other
 * source (share links and library documents, see pages/plugins/embed.tsx): the source loads the
 * bytes and says whether downloading and printing are allowed, which always wins over the query.
 */
import clsx from 'clsx'
import { ChevronDown, ChevronLeft, ChevronRight, ChevronUp, Download, ExternalLink, FileWarning, Lock, MessageSquarePlus, Minus, Plus, Printer, Search, Trash2, X } from 'lucide-react'
import { memo, useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState, type FormEvent } from 'react'
import { useParams, useSearchParams } from 'react-router-dom'
import { ApiError } from '../../lib/api'
import { fetchPdfBytes } from '../api'
import { IconButton, Spinner } from '../components/ui'
import { getPage, loadDocument, PasswordRequiredError, pdfjsLib, renderPage, AnnotationMode, type PDFDocumentProxy, type RenderTask } from '../pdfjs'
import { printPdfFile } from '../print'
import { parseEmbedOptions, parseHostMessage, sanitizeAnnotations, ZOOM_MAX, ZOOM_MIN, type EmbedAnnotation, type EmbedEvent, type EmbedSourceKind, type EmbedTheme, type EmbedZoom } from './protocol'
import { searchDocument, type Hit } from './textSearch'
import '../viewer.css'
import { translate, useT } from '../../lib/i18n'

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

export interface EmbedLoaded {
  bytes: ArrayBuffer
  name: string
  canDownload: boolean
  canPrint: boolean
}

/** Where an embedded document comes from and what the viewer may do with it. */
export interface EmbedSource {
  kind: EmbedSourceKind
  /** Stable identity (file id, share token, library id): a new key starts from a clean state. */
  key: string
  load: () => Promise<EmbedLoaded>
  /** Called before a download / print; throw to refuse (e.g. the server says it is not allowed). */
  beforeDownload?: () => Promise<void>
  beforePrint?: () => Promise<void>
  /** Print with the source's own mechanism (default: print the loaded bytes). */
  print?: (bytes: ArrayBuffer) => Promise<void>
  /** "Open in AM PDF Editor" target (null hides it). */
  openHref?: string | null
  /** Unlock a password-protected source; load() is retried afterwards. */
  unlock?: (password: string) => Promise<void>
}

/** Thrown by EmbedSource.load() when a password is needed first (shows the password form). */
class EmbedLockedError extends Error {
  constructor(message = 'This document is protected with a password.') {
    super(message)
    this.name = 'EmbedLockedError'
  }
}

function saveBytes(bytes: ArrayBuffer, name: string) {
  const url = URL.createObjectURL(new Blob([bytes], { type: 'application/pdf' }))
  const a = document.createElement('a')
  a.href = url
  a.download = /\.pdf$/i.test(name) ? name : `${name || 'document'}.pdf`
  document.body.appendChild(a)
  a.click()
  a.remove()
  window.setTimeout(() => URL.revokeObjectURL(url), 30_000)
}

/** Print PDF bytes through a hidden same-origin frame (the browser's own PDF printing). */
function printBytes(bytes: ArrayBuffer): Promise<void> {
  return new Promise((resolve, reject) => {
    const url = URL.createObjectURL(new Blob([bytes], { type: 'application/pdf' }))
    const f = document.createElement('iframe')
    f.title = 'print'
    f.setAttribute('aria-hidden', 'true')
    f.tabIndex = -1
    Object.assign(f.style, { position: 'fixed', width: '1px', height: '1px', left: '-10px', bottom: '0', border: '0', opacity: '0', pointerEvents: 'none' })
    f.onload = () => {
      try {
        f.contentWindow?.focus()
        f.contentWindow?.print()
        resolve()
      } catch {
        const w = window.open(url, '_blank')
        if (w) resolve()
        else reject(new Error('popup-blocked'))
      }
      window.setTimeout(() => {
        f.remove()
        URL.revokeObjectURL(url)
      }, 60_000)
    }
    f.src = url
    document.body.appendChild(f)
  })
}

/** /embed/:fileId (keyed by file id so switching documents starts from a clean state). */
export default function EmbedRoute() {
  const { fileId = '' } = useParams()
  const source = useMemo<EmbedSource>(
    () => ({
      kind: 'file',
      key: fileId,
      load: async () => {
        if (!/^[0-9a-f]{32}$/i.test(fileId)) throw new ApiError(404, 'Not found')
        return { bytes: await fetchPdfBytes(fileId), name: 'document.pdf', canDownload: true, canPrint: true }
      },
      print: () => printPdfFile(fileId),
      openHref: `/view/${encodeURIComponent(fileId)}`,
    }),
    [fileId],
  )
  return <EmbedDocument key={fileId} source={source} />
}

export function EmbedDocument({ source }: { source: EmbedSource }) {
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
  const [loaded, setLoaded] = useState<EmbedLoaded | null>(null)
  const [sizes, setSizes] = useState<Size[]>([])
  const [error, setError] = useState<{ title: string; message: string } | null>(null)
  const [locked, setLocked] = useState(false)
  const [attempt, setAttempt] = useState(0)

  useEffect(() => {
    let alive = true
    let pdf: PDFDocumentProxy | null = null
    ;(async () => {
      try {
        const got = await source.load()
        const d = await loadDocument(got.bytes.slice(0))
        pdf = d
        const pages = await Promise.all(Array.from({ length: d.numPages }, (_, i) => getPage(d, i + 1)))
        if (!alive) return
        setSizes(
          pages.map((p) => {
            const vp = p.getViewport({ scale: 1, rotation: p.rotate })
            return { w: vp.width, h: vp.height }
          }),
        )
        setLoaded(got)
        setLocked(false)
        setDoc(d)
        post({ type: 'open', kind: source.kind, name: got.name, pageCount: d.numPages })
      } catch (e) {
        if (!alive) return
        if (e instanceof EmbedLockedError && source.unlock) {
          setLocked(true)
          return
        }
        const err =
          e instanceof PasswordRequiredError
            ? { title: translate('viewer.embed.embedPage.protectedDocument'), message: translate('viewer.embed.embedPage.passwordProtectedPdfsCannotBe') }
            : e instanceof ApiError && (e.status === 404 || e.status === 400 || e.status === 410)
              ? { title: translate('viewer.embed.embedPage.documentNotAvailable'), message: source.kind === 'file' ? translate('viewer.embed.embedPage.thisDocumentNoLongerExists') : e.message || translate('viewer.embed.embedPage.thisLinkHasExpiredOr') }
              : e instanceof ApiError && (e.status === 401 || e.status === 403)
                ? { title: translate('viewer.embed.embedPage.notAllowed'), message: e.message || translate('viewer.embed.embedPage.youDoNotHaveAccess') }
                : { title: translate('viewer.embed.embedPage.couldNotOpenTheDocument'), message: e instanceof Error ? e.message : translate('viewer.embed.embedPage.unknownError') }
        setError(err)
        post({ type: 'error', message: err.message })
      }
    })()
    return () => {
      alive = false
      void pdf?.loadingTask.destroy().catch(() => undefined)
    }
  }, [source, post, attempt])

  if (locked && source.unlock) {
    return <EmbedUnlock unlock={source.unlock} onUnlocked={() => setAttempt((n) => n + 1)} />
  }
  if (error) {
    return (
      <div className="grid h-dvh place-items-center bg-neutral-100 p-6 text-center text-neutral-800 dark:bg-neutral-900 dark:text-neutral-100">
        <div className="max-w-sm" role="alert">
          <FileWarning size={32} className="mx-auto text-neutral-400" aria-hidden />
          <h1 className="mt-3 text-base font-semibold">{error.title}</h1>
          <p className="mt-1 text-sm text-neutral-500 dark:text-neutral-400">{error.message}</p>
        </div>
      </div>
    )
  }
  if (!doc || !loaded) {
    return (
      <div className="grid h-dvh place-items-center bg-neutral-100 dark:bg-neutral-900" aria-busy="true">
        <Spinner className="h-6 w-6" />
      </div>
    )
  }
  return <EmbedViewer key={source.key} source={source} loaded={loaded} doc={doc} sizes={sizes} opts={opts} post={post} />
}

function EmbedUnlock({ unlock, onUnlocked }: { unlock: (password: string) => Promise<void>; onUnlocked: () => void }) {
  const tr = useT()
  const [password, setPassword] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const submit = async (e: FormEvent) => {
    e.preventDefault()
    if (!password || busy) return
    setBusy(true)
    setError(null)
    try {
      await unlock(password)
      onUnlocked()
    } catch (err) {
      setError(err instanceof Error ? err.message : tr('viewer.embed.embedPage.wrongPassword'))
      setPassword('')
    } finally {
      setBusy(false)
    }
  }
  return (
    <div className="grid h-dvh place-items-center bg-neutral-100 p-6 text-neutral-800 dark:bg-neutral-900 dark:text-neutral-100">
      <form onSubmit={(e) => void submit(e)} className="w-full max-w-xs rounded-xl border border-neutral-200 bg-white p-5 text-center shadow-sm dark:border-neutral-800 dark:bg-neutral-950">
        <Lock size={28} className="mx-auto text-neutral-400" aria-hidden />
        <h1 className="mt-3 text-base font-semibold">{tr('viewer.embed.embedPage.passwordRequired')}</h1>
        <p className="mt-1 text-sm text-neutral-500 dark:text-neutral-400">{tr('viewer.embed.embedPage.theOwnerProtectedThisDocument')}</p>
        <label htmlFor="embed-password" className="sr-only">
          {tr('common.password')}
        </label>
        <input
          id="embed-password"
          type="password"
          autoComplete="current-password"
          autoFocus
          value={password}
          onChange={(e) => setPassword(e.target.value)}
          className="mt-4 h-9 w-full rounded-md border border-neutral-300 bg-white px-3 text-sm text-neutral-900 outline-none focus:border-brand-500 focus:ring-2 focus:ring-brand-500/30 dark:border-neutral-600 dark:bg-neutral-800 dark:text-neutral-100"
        />
        {error && (
          <p role="alert" className="mt-2 text-xs text-red-600 dark:text-red-400">
            {error}
          </p>
        )}
        <button type="submit" disabled={!password || busy} className="mt-3 inline-flex h-9 w-full items-center justify-center rounded-md bg-brand-600 text-sm font-medium text-white transition hover:bg-brand-700 disabled:opacity-50">
          {busy ? <Spinner className="h-4 w-4" /> : tr('common.open')}
        </button>
      </form>
    </div>
  )
}

function EmbedViewer({ source, loaded, doc, sizes, opts: rawOpts, post }: { source: EmbedSource; loaded: EmbedLoaded; doc: PDFDocumentProxy; sizes: Size[]; opts: ReturnType<typeof parseEmbedOptions>; post: (e: EmbedEvent) => void }) {
  const tr = useT()
  // The source's permissions win over the query string.
  const opts = useMemo(() => ({ ...rawOpts, download: rawOpts.download && loaded.canDownload, print: rawOpts.print && loaded.canPrint, open: rawOpts.open && !!source.openHref }), [rawOpts, loaded, source.openHref])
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

  // ---- page view timing (pageview {page, ms} when the reader leaves a page or the tab) ----
  const viewRef = useRef<{ page: number; since: number } | null>(null)
  useEffect(() => {
    if (!startedRef.current) return
    const now = performance.now()
    const prev = viewRef.current
    if (prev && prev.page !== page) {
      const ms = Math.round(now - prev.since)
      if (ms >= 250) post({ type: 'pageview', page: prev.page, ms })
    }
    if (!prev || prev.page !== page) viewRef.current = { page, since: now }
  }, [page, post, box.w])
  useEffect(() => {
    const flush = () => {
      const v = viewRef.current
      if (!v) return
      const ms = Math.round(performance.now() - v.since)
      if (ms >= 250) post({ type: 'pageview', page: v.page, ms })
      viewRef.current = { page: v.page, since: performance.now() }
    }
    const onVis = () => {
      if (document.visibilityState === 'hidden') flush()
      else if (viewRef.current) viewRef.current = { page: viewRef.current.page, since: performance.now() }
    }
    document.addEventListener('visibilitychange', onVis)
    window.addEventListener('pagehide', flush)
    return () => {
      document.removeEventListener('visibilitychange', onVis)
      window.removeEventListener('pagehide', flush)
    }
  }, [post])

  // ---- comment tool (annotations=1) ----
  const [notes, setNotes] = useState<EmbedAnnotation[]>([])
  const [commentMode, setCommentMode] = useState(false)
  const [activeNote, setActiveNote] = useState<string | null>(null)
  const publishNotes = useCallback(
    (next: EmbedAnnotation[]) => {
      setNotes(next)
      post({ type: 'annotationsChanged', annotations: next, json: JSON.stringify(next) })
    },
    [post],
  )
  const addNote = useCallback(
    (p: number, x: number, y: number) => {
      const n: EmbedAnnotation = { id: `a${Date.now().toString(36)}${Math.random().toString(36).slice(2, 6)}`, page: p, x, y, text: '', created: new Date().toISOString() }
      setNotes((cur) => [...cur, n])
      setActiveNote(n.id)
    },
    [],
  )
  const saveNote = useCallback(
    (id: string, text: string) => {
      const t = text.trim()
      setActiveNote(null)
      setNotes((cur) => {
        const next = t ? cur.map((n) => (n.id === id ? { ...n, text: t.slice(0, 5000), updated: new Date().toISOString() } : n)) : cur.filter((n) => n.id !== id)
        post({ type: 'annotationsChanged', annotations: next, json: JSON.stringify(next) })
        return next
      })
    },
    [post],
  )
  const deleteNote = useCallback(
    (id: string) => {
      setActiveNote(null)
      setNotes((cur) => {
        const next = cur.filter((n) => n.id !== id)
        post({ type: 'annotationsChanged', annotations: next, json: JSON.stringify(next) })
        return next
      })
    },
    [post],
  )
  const cancelNote = useCallback((id: string) => {
    setActiveNote(null)
    // A brand-new empty note is dropped when its editor is dismissed.
    setNotes((cur) => cur.filter((n) => n.id !== id || n.text))
  }, [])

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
        post({ type: 'search', q, count: 0 })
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
      setAnnounce(found.length ? tr('viewer.embed.embedPage.lengthMatchesForQ', { length: found.length, q }) : tr('viewer.embed.embedPage.noMatchesForQ', { q }))
      post({ type: 'searchresults', q, count: found.length })
      post({ type: 'search', q, count: found.length })
      if (idx >= 0) goto(found[idx].page, Math.max(0, found[idx].rects[0][1] - 60))
    },
    [doc, page, goto, post, tr],
  )
  const step = useCallback(
    (dir: 1 | -1) => {
      if (!hits.length) return
      const i = (active + dir + hits.length) % hits.length
      setActive(i)
      goto(hits[i].page, Math.max(0, hits[i].rects[0][1] - 60))
      setAnnounce(tr('viewer.embed.embedPage.matchCountOfLengthPage', { count: i + 1, length: hits.length, page: hits[i].page }))
    },
    [hits, active, goto, tr],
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
  const handlers = useRef({ goto, runSearch, changeZoom, publishNotes })
  useLayoutEffect(() => {
    handlers.current = { goto, runSearch, changeZoom, publishNotes }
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
      } else if (msg.type === 'loadAnnotations') {
        if (!opts.annotations) return
        setActiveNote(null)
        setNotes(sanitizeAnnotations(msg.annotations, pageCount))
      } else handlers.current.changeZoom(msg.zoom)
    }
    window.addEventListener('message', onMessage)
    return () => window.removeEventListener('message', onMessage)
  }, [opts.origin, opts.annotations, pageCount])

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
      const typing = e.target instanceof HTMLInputElement || e.target instanceof HTMLSelectElement || e.target instanceof HTMLTextAreaElement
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
  const [actionError, setActionError] = useState<string | null>(null)
  const print = async () => {
    if (!opts.print) return
    setPrinting(true)
    setActionError(null)
    try {
      await source.beforePrint?.()
      post({ type: 'print' })
      await (source.print ? source.print(loaded.bytes) : printBytes(loaded.bytes))
    } catch (e) {
      setActionError(e instanceof Error && e.message !== 'popup-blocked' ? e.message : tr('viewer.embed.embedPage.printingWasBlockedByThe'))
    } finally {
      setPrinting(false)
    }
  }
  const download = async () => {
    if (!opts.download) return
    setActionError(null)
    try {
      await source.beforeDownload?.()
      post({ type: 'download' })
      saveBytes(loaded.bytes, loaded.name)
    } catch (e) {
      setActionError(e instanceof Error ? e.message : tr('common.downloadFailed'))
    }
  }

  const zoomValue = typeof zoom === 'number' ? String(zoom) : zoom
  const zoomOptions = ZOOM_STEPS.includes(percent) || typeof zoom !== 'number' ? ZOOM_STEPS : [...ZOOM_STEPS, percent].sort((a, b) => a - b)

  return (
    <div className="relative flex h-dvh flex-col bg-neutral-100 text-neutral-900 dark:bg-neutral-900 dark:text-neutral-100">
      {opts.toolbar && (
        <div role="toolbar" aria-label={tr('viewer.embed.embedPage.documentViewer')} className="flex h-11 shrink-0 items-center gap-0.5 overflow-x-auto border-b border-neutral-200 bg-white px-2 [scrollbar-width:none] dark:border-neutral-800 dark:bg-neutral-950">
          <IconButton label={tr('common.previousPage')} disabled={page <= 1} onClick={() => goto(page - 1)}>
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
              {tr('common.pageNumber')}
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
          <IconButton label={tr('common.nextPage')} disabled={page >= pageCount} onClick={() => goto(page + 1)}>
            <ChevronRight size={17} />
          </IconButton>
          <span className="mx-1 h-6 w-px shrink-0 bg-neutral-200 dark:bg-neutral-700" aria-hidden />
          <IconButton label={tr('common.zoomOut')} shortcut="Ctrl+-" disabled={percent <= ZOOM_MIN} onClick={() => zoomBy(-1)}>
            <Minus size={17} />
          </IconButton>
          <label htmlFor="embed-zoom" className="sr-only">
            {tr('common.zoom')}
          </label>
          <select
            id="embed-zoom"
            value={zoomValue}
            onChange={(e) => changeZoom(e.target.value === 'width' || e.target.value === 'page' ? e.target.value : Number(e.target.value))}
            className="hidden h-7 rounded-md border border-neutral-300 bg-white px-1 text-xs text-neutral-900 outline-none focus:border-brand-500 sm:block dark:border-neutral-600 dark:bg-neutral-800 dark:text-neutral-100"
          >
            <option value="width">{tr('common.fitWidth')}{zoom === 'width' ? ` (${percent}%)` : ''}</option>
            <option value="page">{tr('common.fitPage')}{zoom === 'page' ? ` (${percent}%)` : ''}</option>
            {zoomOptions.map((z) => (
              <option key={z} value={String(z)}>
                {z}%
              </option>
            ))}
          </select>
          <IconButton label={tr('common.zoomIn')} shortcut="Ctrl++" disabled={percent >= ZOOM_MAX} onClick={() => zoomBy(1)}>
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
                  {tr('viewer.embed.embedPage.findInDocument')}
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
                    placeholder={tr('common.find')}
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
                <IconButton label={tr('viewer.embed.embedPage.previousMatch')} disabled={!hits.length} onClick={() => step(-1)}>
                  <ChevronUp size={16} />
                </IconButton>
                <IconButton label={tr('viewer.embed.embedPage.nextMatch')} disabled={!hits.length} onClick={() => step(1)}>
                  <ChevronDown size={16} />
                </IconButton>
                <IconButton
                  label={tr('viewer.embed.embedPage.closeSearch')}
                  onClick={() => {
                    void runSearch('')
                    setSearchOpen(false)
                  }}
                >
                  <X size={16} />
                </IconButton>
              </form>
            ) : (
              <IconButton label={tr('viewer.embed.embedPage.findInDocument')} shortcut="Ctrl+F" onClick={() => setSearchOpen(true)}>
                <Search size={17} />
              </IconButton>
            ))}
          {(opts.print || opts.download || opts.open || opts.annotations) && <span className="mx-1 h-6 w-px shrink-0 bg-neutral-200 dark:bg-neutral-700" aria-hidden />}
          {opts.print && (
            <IconButton label={tr('common.print')} disabled={printing} onClick={() => void print()}>
              <Printer size={17} />
            </IconButton>
          )}
          {opts.annotations && (
            <IconButton label={commentMode ? tr('viewer.embed.embedPage.stopAddingComments') : tr('viewer.embed.embedPage.addCommentClickThePage')} active={commentMode} onClick={() => setCommentMode((v) => !v)}>
              <MessageSquarePlus size={17} />
            </IconButton>
          )}
          {opts.download && (
            <IconButton label={tr('common.download')} onClick={() => void download()}>
              <Download size={17} />
            </IconButton>
          )}
          {opts.open && source.openHref && (
            <a href={source.openHref} target="_blank" rel="noopener" aria-label={tr('viewer.embed.embedPage.openInFolioNewTab')} data-tip={tr('viewer.embed.embedPage.openInFolio')} data-tip-side="left" className="v-tip relative grid h-8 w-8 shrink-0 place-items-center rounded-md text-neutral-600 transition hover:bg-neutral-200/70 hover:text-neutral-900 dark:text-neutral-300 dark:hover:bg-neutral-700 dark:hover:text-white">
              <ExternalLink size={16} />
            </a>
          )}
        </div>
      )}
      <div ref={scrollRef} onScroll={onScroll} tabIndex={0} role="document" aria-label={tr('viewer.embed.embedPage.pdfDocumentPagecountPages', { pageCount })} className="v-scroll relative min-h-0 flex-1 overflow-auto outline-none focus-visible:ring-2 focus-visible:ring-brand-500/40 focus-visible:ring-inset">
        <div className="relative" style={{ width: layout.width, height: layout.height }}>
          {visible.map((p) => {
            const s = sizes[p - 1]
            const w = s.w * scale
            const left = Math.max(PAD, (layout.width - w) / 2)
            return (
              <EmbedPageView
                key={p}
                doc={doc}
                page={p}
                scale={scale}
                left={left}
                top={layout.tops[p - 1]}
                w={w}
                h={s.h * scale}
                hits={hits}
                active={active}
                notes={opts.annotations ? notes : NO_NOTES}
                commentMode={opts.annotations && commentMode}
                activeNote={activeNote}
                onAddNote={addNote}
                onOpenNote={setActiveNote}
                onSaveNote={saveNote}
                onDeleteNote={deleteNote}
                onCancelNote={cancelNote}
              />
            )
          })}
        </div>
      </div>
      {actionError && (
        <div role="alert" className="absolute inset-x-0 bottom-3 mx-auto w-fit max-w-[90%] rounded-md bg-neutral-900/90 px-3 py-1.5 text-xs text-white shadow-lg dark:bg-neutral-100/90 dark:text-neutral-900">
          {actionError}
          <button type="button" className="ms-2 underline" onClick={() => setActionError(null)}>
            {tr('common.dismiss')}
          </button>
        </div>
      )}
      <div className="sr-only" aria-live="polite">
        {announce}
      </div>
    </div>
  )
}

const NO_NOTES: EmbedAnnotation[] = []

interface NoteProps {
  notes: EmbedAnnotation[]
  commentMode: boolean
  activeNote: string | null
  onAddNote: (page: number, x: number, y: number) => void
  onOpenNote: (id: string) => void
  onSaveNote: (id: string, text: string) => void
  onDeleteNote: (id: string) => void
  onCancelNote: (id: string) => void
}

const EmbedPageView = memo(function EmbedPageView({ doc, page, scale, left, top, w, h, hits, active, notes, commentMode, activeNote, onAddNote, onOpenNote, onSaveNote, onDeleteNote, onCancelNote }: { doc: PDFDocumentProxy; page: number; scale: number; left: number; top: number; w: number; h: number; hits: Hit[]; active: number } & NoteProps) {
  const tr = useT()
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
    <div
      className={clsx('v-page', commentMode ? 'cursor-crosshair' : 'mode-select')}
      style={{ left, top, width: w, height: h }}
      data-page={page}
      onClick={(e) => {
        if (!commentMode || e.target !== e.currentTarget.querySelector('.embed-note-hit')) return
        const r = e.currentTarget.getBoundingClientRect()
        onAddNote(page, (e.clientX - r.left) / r.width, (e.clientY - r.top) / r.height)
      }}
    >
      <canvas ref={canvasRef} aria-label={tr('viewer.embed.embedPage.pagePage', { page })} />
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
      {commentMode && <div className="embed-note-hit absolute inset-0 z-[3]" aria-hidden />}
      {notes.map((n) =>
        n.page !== page ? null : (
          <NoteMarker key={n.id} note={n} w={w} h={h} open={activeNote === n.id} onOpen={onOpenNote} onSave={onSaveNote} onDelete={onDeleteNote} onCancel={onCancelNote} />
        ),
      )}
    </div>
  )
})

function NoteMarker({ note, w, h, open, onOpen, onSave, onDelete, onCancel }: { note: EmbedAnnotation; w: number; h: number; open: boolean; onOpen: (id: string) => void; onSave: (id: string, text: string) => void; onDelete: (id: string) => void; onCancel: (id: string) => void }) {
  const tr = useT()
  const x = note.x * w
  const y = note.y * h
  const flip = x > w - 240
  return (
    <div className="absolute z-[4]" style={{ left: x, top: y }} onClick={(e) => e.stopPropagation()}>
      <button
        type="button"
        aria-label={note.text ? tr('viewer.embed.embedPage.commentSlice', { slice: note.text.slice(0, 80) }) : tr('viewer.embed.embedPage.newComment')}
        aria-expanded={open}
        onClick={() => onOpen(note.id)}
        className="-translate-x-1/2 -translate-y-full grid h-7 w-7 place-items-center rounded-full rounded-bl-none border-2 border-white text-white shadow-md outline-none focus-visible:ring-2 focus-visible:ring-brand-500 dark:border-neutral-900"
        style={{ background: note.color ?? '#f59e0b' }}
      >
        <MessageSquarePlus size={13} aria-hidden />
      </button>
      {open && <NoteEditor note={note} flip={flip} onSave={onSave} onDelete={onDelete} onCancel={onCancel} />}
    </div>
  )
}

/** Mounted each time a note opens, so the draft starts from the saved text. */
function NoteEditor({ note, flip, onSave, onDelete, onCancel }: { note: EmbedAnnotation; flip: boolean; onSave: (id: string, text: string) => void; onDelete: (id: string) => void; onCancel: (id: string) => void }) {
  const tr = useT()
  const [text, setText] = useState(note.text)
  return (
        <form
          className={clsx('absolute top-1 w-56 rounded-lg border border-neutral-200 bg-white p-2 text-neutral-900 shadow-xl dark:border-neutral-700 dark:bg-neutral-900 dark:text-neutral-100', flip ? 'right-3' : 'left-3')}
          onSubmit={(e) => {
            e.preventDefault()
            onSave(note.id, text)
          }}
        >
          <label htmlFor={`note-${note.id}`} className="sr-only">
            {tr('common.comment')}
          </label>
          <textarea
            id={`note-${note.id}`}
            autoFocus
            rows={3}
            maxLength={5000}
            value={text}
            onChange={(e) => setText(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === 'Escape') {
                e.preventDefault()
                onCancel(note.id)
              } else if (e.key === 'Enter' && (e.ctrlKey || e.metaKey)) {
                e.preventDefault()
                onSave(note.id, text)
              }
            }}
            placeholder={tr('viewer.embed.embedPage.addAComment')}
            className="w-full resize-none rounded-md border border-neutral-300 bg-white p-1.5 text-xs outline-none focus:border-brand-500 focus:ring-2 focus:ring-brand-500/30 dark:border-neutral-600 dark:bg-neutral-800"
          />
          <div className="mt-1.5 flex items-center gap-1">
            {note.text && (
              <button type="button" aria-label={tr('common.deleteComment')} onClick={() => onDelete(note.id)} className="grid h-7 w-7 place-items-center rounded-md text-red-600 hover:bg-red-50 dark:text-red-400 dark:hover:bg-red-950/40">
                <Trash2 size={14} />
              </button>
            )}
            <span className="flex-1" />
            <button type="button" onClick={() => onCancel(note.id)} className="h-7 rounded-md px-2 text-xs text-neutral-600 hover:bg-neutral-100 dark:text-neutral-300 dark:hover:bg-neutral-800">
              {tr('common.cancel')}
            </button>
            <button type="submit" className="h-7 rounded-md bg-brand-600 px-2.5 text-xs font-medium text-white hover:bg-brand-700">
              {tr('common.save')}
            </button>
          </div>
        </form>
  )
}

// ---- other sources (routes registered by pages/plugins/embed.tsx) ------------------------------

/** /embed/share/:token - a share link through the public share API (its permissions apply). */
export function EmbedShareRoute() {
  const tr = useT()
  const { token = '' } = useParams()
  const source = useMemo<EmbedSource>(
    () => ({
      kind: 'share',
      key: `share:${token}`,
      load: async () => {
        const share = await import('../../pages/plugins/share/shareClient')
        let meta
        try {
          meta = await share.publicMeta(token)
        } catch (e) {
          if (e instanceof ApiError && (e.code === 'password_required' || e.code === 'wrong_password')) throw new EmbedLockedError()
          throw e
        }
        const { blob, name } = await share.fileBlob(token, false)
        return { bytes: await blob.arrayBuffer(), name: meta.name || name, canDownload: !!meta.permissions?.download, canPrint: !!meta.permissions?.print }
      },
      // The server re-checks the permission and records the activity for the owner.
      beforeDownload: async () => {
        const share = await import('../../pages/plugins/share/shareClient')
        await share.recordEvent(token, 'downloaded')
      },
      beforePrint: async () => {
        const share = await import('../../pages/plugins/share/shareClient')
        await share.recordEvent(token, 'printed')
      },
      openHref: `/s/${encodeURIComponent(token)}`,
      unlock: async (password) => {
        const share = await import('../../pages/plugins/share/shareClient')
        try {
          await share.unlock(token, password)
        } catch (e) {
          throw new Error(e instanceof ApiError && e.code === 'wrong_password' ? tr('viewer.embed.embedPage.wrongPasswordTryAgain') : e instanceof Error ? e.message : tr('viewer.embed.embedPage.couldNotUnlock'))
        }
      },
    }),
    [token, tr],
  )
  if (!/^[A-Za-z0-9_-]{8,200}$/.test(token)) return <EmbedMissing />
  return <EmbedDocument key={source.key} source={source} />
}

/** /embed/library/:docId - a library document of the signed-in user. */
export function EmbedLibraryRoute() {
  const { docId = '' } = useParams()
  const source = useMemo<EmbedSource>(
    () => ({
      kind: 'library',
      key: `library:${docId}`,
      load: async () => {
        const lib = await import('../../lib/libraryClient')
        const meta = await lib.getDocument(docId)
        if (!meta.is_pdf) throw new ApiError(415, 'Only PDF documents can be embedded.')
        const out = await lib.openDocument(docId, { track: false })
        return { bytes: await fetchPdfBytes(out.file_id), name: meta.name, canDownload: true, canPrint: true }
      },
      openHref: '/library',
    }),
    [docId],
  )
  if (!/^[0-9a-f-]{36}$/i.test(docId)) return <EmbedMissing />
  return <EmbedDocument key={source.key} source={source} />
}

function EmbedMissing() {
  const tr = useT()
  return (
    <div className="grid h-dvh place-items-center bg-neutral-100 p-6 text-center text-neutral-800 dark:bg-neutral-900 dark:text-neutral-100">
      <div className="max-w-sm" role="alert">
        <FileWarning size={32} className="mx-auto text-neutral-400" aria-hidden />
        <h1 className="mt-3 text-base font-semibold">{tr('viewer.embed.embedPage.documentNotAvailable')}</h1>
        <p className="mt-1 text-sm text-neutral-500 dark:text-neutral-400">{tr('viewer.embed.embedPage.thisEmbedLinkIsNot')}</p>
      </div>
    </div>
  )
}
