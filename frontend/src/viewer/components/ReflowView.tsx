/**
 * Reflow ("Liquid mode") reading view: the document's text in one comfortable column, headings
 * inferred from font size, with adjustable type. Pages load lazily as they scroll into view; page
 * markers jump back to the fixed layout.
 */
import clsx from 'clsx'
import { Minus, Plus, X } from 'lucide-react'
import { memo, useEffect, useMemo, useRef, useState, type CSSProperties } from 'react'
import { useTheme } from '../../lib/theme'
import { getPageText, getTextSpans } from '../api'
import { pageLabelText } from '../pageLabels'
import { bodyFontSize, reflowPage, REFLOW_FONTS, type ReflowBlock, type ReflowPrefs } from '../reflow'
import { useShell } from '../shell'
import { docStore, usePageOrder, useViewer } from '../store'
import { Segmented } from './Popover'
import { inputCls } from './ui'

type Palette = 'light' | 'dark' | 'sepia'

const PALETTES: Record<Palette, { bg: string; fg: string; muted: string; rule: string }> = {
  light: { bg: '#fbfaf8', fg: '#1c1917', muted: '#78716c', rule: '#e7e5e4' },
  dark: { bg: '#141414', fg: '#e7e5e4', muted: '#a8a29e', rule: '#2e2e2e' },
  sepia: { bg: '#f4ecd8', fg: '#3b2f1e', muted: '#7a6a52', rule: '#e2d6b8' },
}

export default function ReflowView() {
  const fileId = useViewer((s) => s.fileId)
  const password = useViewer((s) => s.password)
  const spans = useViewer((s) => s.textSpans)
  const labels = useViewer((s) => s.pageLabels)
  const order = usePageOrder()
  const prefs = useShell((s) => s.reflowPrefs)
  const tint = useShell((s) => s.comfort.tint)
  const appTheme = useTheme((s) => s.resolved)
  const [fallback, setFallback] = useState<Record<number, string>>({})
  const scrollRef = useRef<HTMLDivElement>(null)
  const loading = useRef(new Set<number>())

  const palette: Palette = prefs.theme === 'auto' ? (tint === 'sepia' ? 'sepia' : tint === 'night' || appTheme === 'dark' ? 'dark' : 'light') : prefs.theme
  const colors = PALETTES[palette]
  const body = useMemo(() => bodyFontSize(Object.values(spans)), [spans])

  // Lazy loading: fetch a page's text when its section comes near the viewport.
  useEffect(() => {
    const root = scrollRef.current
    const store = fileId ? docStore(fileId) : undefined
    if (!root || !fileId || !store) return
    // Results belong to this document: they go to its own store (captured here), never to the
    // tab that happens to be active when they arrive, so switching tabs mid-load can't mix them.
    let alive = true
    const pending = loading.current
    const load = (page: number) => {
      if (pending.has(page) || store.getState().textSpans[page]) return
      pending.add(page)
      getTextSpans(fileId, page)
        .then((d) => {
          store.getState().setTextSpans(page, d)
          // Scanned pages have no text layer: try the plain text endpoint (OCR'd text, if any).
          if (!d.blocks.some((b) => b.lines.some((l) => l.spans.some((sp) => sp.text.trim())))) {
            return getPageText(fileId, String(page), password).then((r) => alive && setFallback((f) => ({ ...f, [page]: r[0]?.text ?? '' })))
          }
        })
        .catch(() => alive && setFallback((f) => ({ ...f, [page]: '' })))
        .finally(() => pending.delete(page))
    }
    const io = new IntersectionObserver(
      (entries) => {
        for (const e of entries) if (e.isIntersecting) load(Number((e.target as HTMLElement).dataset.reflowPage))
      },
      { root, rootMargin: '1200px 0px' },
    )
    root.querySelectorAll<HTMLElement>('[data-reflow-page]').forEach((el) => io.observe(el))
    return () => {
      alive = false
      io.disconnect()
    }
  }, [fileId, password, order])

  // Track the page being read, so leaving reflow returns to it.
  useEffect(() => {
    const root = scrollRef.current
    if (!root) return
    let raf = 0
    const onScroll = () => {
      cancelAnimationFrame(raf)
      raf = requestAnimationFrame(() => {
        const top = root.getBoundingClientRect().top + 80
        let page: number | null = null
        for (const el of root.querySelectorAll<HTMLElement>('[data-reflow-page]')) {
          if (el.getBoundingClientRect().top <= top) page = Number(el.dataset.reflowPage)
          else break
        }
        if (page) useViewer.getState().setCurrentPage(page)
      })
    }
    root.addEventListener('scroll', onScroll, { passive: true })
    return () => {
      cancelAnimationFrame(raf)
      root.removeEventListener('scroll', onScroll)
    }
  }, [])

  // Open at the page that was being read.
  useEffect(() => {
    const page = useViewer.getState().currentPage
    if (page > 1) scrollRef.current?.querySelector(`[data-reflow-page="${page}"]`)?.scrollIntoView({ block: 'start' })
  }, [])

  const backTo = (page: number) => {
    useShell.getState().setReflow(false)
    useViewer.getState().scrollToPage(page)
  }

  const articleStyle: CSSProperties = {
    maxWidth: prefs.width,
    fontSize: prefs.fontSize,
    lineHeight: prefs.lineHeight,
    fontFamily: REFLOW_FONTS[prefs.font],
    color: colors.fg,
  }

  return (
    <div className="flex h-full flex-col" style={{ background: colors.bg }}>
      <ReflowBar />
      <div ref={scrollRef} className="v-reflow min-h-0 flex-1 overflow-y-auto px-4 pb-24 sm:px-8" tabIndex={0} aria-label="Reflowed text">
        <article className="mx-auto" style={articleStyle}>
          {order.map((page) => (
            <section key={page} data-reflow-page={page} aria-label={`Page ${pageLabelText(page, labels)}`} className="min-h-[4rem]">
              <div className="my-6 flex items-center gap-3 text-xs" style={{ color: colors.muted, fontFamily: REFLOW_FONTS.sans, lineHeight: 1.2 }}>
                <span className="h-px flex-1" style={{ background: colors.rule }} />
                <button type="button" onClick={() => backTo(page)} className="rounded-full border px-2.5 py-0.5 hover:opacity-80 focus-visible:outline-2 focus-visible:outline-offset-2" style={{ borderColor: colors.rule }} title="Show this page in the page view">
                  Page {pageLabelText(page, labels)}
                </button>
                <span className="h-px flex-1" style={{ background: colors.rule }} />
              </div>
              <PageText page={page} body={body} fallback={fallback[page]} muted={colors.muted} />
            </section>
          ))}
        </article>
      </div>
    </div>
  )
}

const PageText = memo(function PageText({ page, body, fallback, muted }: { page: number; body: number; fallback: string | undefined; muted: string }) {
  const spans = useViewer((s) => s.textSpans[page])
  const blocks = useMemo(() => (spans ? reflowPage(page, spans, body).blocks : null), [spans, page, body])
  if (!blocks) return <p style={{ color: muted }} className="animate-pulse text-[0.8em]">Loading…</p>
  if (!blocks.length) {
    if (fallback === undefined) return <p style={{ color: muted }} className="animate-pulse text-[0.8em]">Loading…</p>
    if (!fallback.trim()) return <p style={{ color: muted }} className="text-[0.8em] italic">No text on this page (it may be a scan; run OCR to make it readable here).</p>
    return (
      <>
        {fallback
          .split(/\n\s*\n/)
          .map((p) => p.replace(/\s*\n\s*/g, ' ').trim())
          .filter(Boolean)
          .map((p, i) => (
            <p key={i} className="mb-[0.9em]">
              {p}
            </p>
          ))}
      </>
    )
  }
  return <>{groupLists(blocks).map((b, i) => (Array.isArray(b) ? <ul key={i} className="mb-[0.9em] list-disc pl-[1.4em]">{b.map((li, j) => <li key={j}>{li.text}</li>)}</ul> : <Block key={i} b={b} />))}</>
})

function groupLists(blocks: ReflowBlock[]): (ReflowBlock | ReflowBlock[])[] {
  const out: (ReflowBlock | ReflowBlock[])[] = []
  for (const b of blocks) {
    const last = out[out.length - 1]
    if (b.kind === 'li') {
      if (Array.isArray(last)) last.push(b)
      else out.push([b])
    } else out.push(b)
  }
  return out
}

function Block({ b }: { b: ReflowBlock }) {
  const style: CSSProperties = { fontStyle: b.italic ? 'italic' : undefined, fontFamily: b.mono ? REFLOW_FONTS.mono : undefined }
  switch (b.kind) {
    case 'h1':
      return (
        <h1 className="mb-[0.5em] mt-[1em] text-[1.75em] font-bold leading-tight" style={style}>
          {b.text}
        </h1>
      )
    case 'h2':
      return (
        <h2 className="mb-[0.5em] mt-[0.9em] text-[1.4em] font-bold leading-snug" style={style}>
          {b.text}
        </h2>
      )
    case 'h3':
      return (
        <h3 className="mb-[0.4em] mt-[0.8em] text-[1.15em] font-semibold leading-snug" style={style}>
          {b.text}
        </h3>
      )
    default:
      return (
        <p className={clsx('mb-[0.9em]', b.bold && 'font-semibold', b.mono && 'whitespace-pre-wrap text-[0.9em]')} style={style}>
          {b.text}
        </p>
      )
  }
}

function ReflowBar() {
  const p = useShell((s) => s.reflowPrefs)
  const set = useShell.getState().setReflowPrefs
  const btn = 'grid size-7 place-items-center rounded-md hover:bg-neutral-200/70 disabled:opacity-40 dark:hover:bg-neutral-700'
  return (
    <div className="flex shrink-0 flex-wrap items-center gap-x-3 gap-y-1.5 border-b border-neutral-200 bg-white px-3 py-1.5 text-xs text-neutral-700 dark:border-neutral-800 dark:bg-neutral-950 dark:text-neutral-300">
      <span className="font-semibold">Reflow</span>
      <div className="flex items-center gap-0.5" role="group" aria-label="Text size">
        <button type="button" aria-label="Smaller text" className={btn} disabled={p.fontSize <= 12} onClick={() => set({ fontSize: Math.max(12, p.fontSize - 1) })}>
          <Minus size={14} />
        </button>
        <span className="w-9 text-center tabular-nums" aria-live="polite">
          {p.fontSize}px
        </span>
        <button type="button" aria-label="Larger text" className={btn} disabled={p.fontSize >= 36} onClick={() => set({ fontSize: Math.min(36, p.fontSize + 1) })}>
          <Plus size={14} />
        </button>
      </div>
      <label className="flex items-center gap-1">
        Line
        <select value={p.lineHeight} onChange={(e) => set({ lineHeight: Number(e.target.value) })} className={clsx(inputCls, 'h-7 w-16 py-0 text-xs')}>
          {[1.3, 1.45, 1.6, 1.8, 2].map((v) => (
            <option key={v} value={v}>
              {v}
            </option>
          ))}
        </select>
      </label>
      <label className="flex items-center gap-1">
        Width
        <input type="range" min={420} max={1100} step={20} value={p.width} onChange={(e) => set({ width: Number(e.target.value) })} className="w-24 accent-brand-600" aria-valuetext={`${p.width} pixels`} />
      </label>
      <label className="flex items-center gap-1">
        Font
        <select value={p.font} onChange={(e) => set({ font: e.target.value as ReflowPrefs['font'] })} className={clsx(inputCls, 'h-7 w-28 py-0 text-xs')}>
          <option value="sans">Sans serif</option>
          <option value="serif">Serif</option>
          <option value="mono">Monospace</option>
          <option value="dyslexic">Easy reading</option>
        </select>
      </label>
      <div className="w-44">
        <Segmented
          label="Reflow theme"
          value={p.theme}
          onChange={(theme) => set({ theme })}
          options={[
            { v: 'auto', label: 'Auto' },
            { v: 'light', label: 'Light' },
            { v: 'dark', label: 'Dark' },
          ]}
        />
      </div>
      <span className="flex-1" />
      <button type="button" onClick={() => useShell.getState().setReflow(false)} className="inline-flex items-center gap-1 rounded-md border border-neutral-300 px-2 py-1 hover:bg-neutral-50 dark:border-neutral-600 dark:hover:bg-neutral-800">
        <X size={13} /> Page view
      </button>
    </div>
  )
}
