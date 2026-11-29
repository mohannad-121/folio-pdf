/**
 * Reflow ("Liquid Mode") reading view: the document in one comfortable column with adjustable type.
 *
 * * Tagged PDFs are reflowed from their structure tree (GET /api/extract/structure-blocks):
 *   real headings, paragraphs, lists, tables (as HTML tables) and figures (cropped page renders).
 * * Untagged PDFs fall back to font-size heuristics over the page text spans, loaded lazily as
 *   pages scroll into view.
 *
 * A headings outline drawer collapses and expands sections, find-in-reflow highlights matches, and
 * the block at the top of the view is remembered so going back to the page view lands on the same
 * page and height.
 */
import clsx from 'clsx'
import { ChevronDown, ChevronRight, ChevronUp, ListTree, Minus, Plus, Search, X } from 'lucide-react'
import { memo, useCallback, useEffect, useMemo, useRef, useState, type CSSProperties, type ReactNode } from 'react'
import { renderUrl } from '../../lib/api'
import { useTheme } from '../../lib/theme'
import { getPageText, getTextSpans } from '../api'
import { pageLabelText } from '../pageLabels'
import { bodyFontSize, fetchStructureBlocks, heuristicItems, hiddenByCollapse, itemText, reflowMatcher, REFLOW_FONTS, taggedItems, type ReflowItem, type ReflowPrefs, type StructureBlocks } from '../reflow'
import { useShell } from '../shell'
import { docStore, usePageOrder, useViewer } from '../store'
import type { RectT } from '../types'
import { Segmented } from './Popover'
import { inputCls } from './ui'
import { useT } from '../../lib/i18n'

type Palette = 'light' | 'dark' | 'sepia'

const PALETTES: Record<Palette, { bg: string; fg: string; muted: string; rule: string; panel: string; mark: string; markOn: string }> = {
  light: { bg: '#fbfaf8', fg: '#1c1917', muted: '#78716c', rule: '#e7e5e4', panel: '#f5f5f4', mark: '#fde68a', markOn: '#f59e0b' },
  dark: { bg: '#141414', fg: '#e7e5e4', muted: '#a8a29e', rule: '#2e2e2e', panel: '#1c1c1c', mark: '#854d0e', markOn: '#d97706' },
  sepia: { bg: '#f4ecd8', fg: '#3b2f1e', muted: '#7a6a52', rule: '#e2d6b8', panel: '#ece1c7', mark: '#f1c86b', markOn: '#d9922e' },
}

type Colors = (typeof PALETTES)[Palette]

interface Pos {
  page: number
  y: number
}

export default function ReflowView() {
  const tr = useT()
  const fileId = useViewer((s) => s.fileId)
  const password = useViewer((s) => s.password)
  const spans = useViewer((s) => s.textSpans)
  const labels = useViewer((s) => s.pageLabels)
  const order = usePageOrder()
  const prefs = useShell((s) => s.reflowPrefs)
  const tint = useShell((s) => s.comfort.tint)
  const appTheme = useTheme((s) => s.resolved)
  const [fallback, setFallback] = useState<Record<number, string>>({})
  const [structure, setStructure] = useState<{ fileId: string; data: StructureBlocks | null } | null>(null)
  const [outlineOpen, setOutlineOpen] = useState(false)
  const [collapsed, setCollapsed] = useState<Set<string>>(() => new Set())
  const [find, setFind] = useState('')
  const [hit, setHit] = useState(0)
  const scrollRef = useRef<HTMLDivElement>(null)
  const loading = useRef(new Set<number>())
  const position = useRef<Pos | null>(null)

  const palette: Palette = prefs.theme === 'auto' ? (tint === 'sepia' ? 'sepia' : tint === 'night' || appTheme === 'dark' ? 'dark' : 'light') : prefs.theme
  const colors = PALETTES[palette]
  const body = useMemo(() => bodyFontSize(Object.values(spans)), [spans])

  // Tagged structure: asked once per document version; null = untagged or unavailable.
  useEffect(() => {
    if (!fileId) return
    let alive = true
    void fetchStructureBlocks(fileId, password).then((data) => alive && setStructure({ fileId, data }))
    return () => {
      alive = false
    }
  }, [fileId, password])
  const structureReady = structure?.fileId === fileId
  const tagged = structureReady && !!structure?.data?.tagged && structure.data.mode === 'tagged' && structure.data.blocks.length > 0 ? structure.data : null
  const taggedByPage = useMemo(() => (tagged ? taggedItems(tagged) : null), [tagged])

  // Untagged: fetch a page's text when its section comes near the viewport.
  useEffect(() => {
    const root = scrollRef.current
    const store = fileId ? docStore(fileId) : undefined
    if (!root || !fileId || !store || !structureReady || tagged) return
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
  }, [fileId, password, order, structureReady, tagged])

  const itemsByPage = useMemo(() => {
    const m = new Map<number, ReflowItem[]>()
    for (const page of order) {
      if (taggedByPage) m.set(page, taggedByPage.get(page) ?? [])
      else if (spans[page]) m.set(page, heuristicItems(page, spans[page]!, body))
    }
    return m
  }, [order, taggedByPage, spans, body])
  const flat = useMemo(() => order.flatMap((p) => itemsByPage.get(p) ?? []), [order, itemsByPage])
  const headings = useMemo(() => flat.filter((it): it is Extract<ReflowItem, { type: 'heading' }> => it.type === 'heading'), [flat])
  const matcher = useMemo(() => reflowMatcher(find), [find])
  // While searching every section is open, so no match is hidden.
  const hidden = useMemo(() => (matcher ? new Set<string>() : hiddenByCollapse(flat, collapsed)), [flat, collapsed, matcher])
  const total = useMemo(() => {
    if (!matcher) return 0
    let n = 0
    for (const it of flat) n += itemText(it).match(matcher)?.length ?? 0
    return n
  }, [flat, matcher])

  // Current match: outline it and scroll it into view.
  useEffect(() => {
    const root = scrollRef.current
    if (!root) return
    const marks = root.querySelectorAll<HTMLElement>('mark[data-hit]')
    marks.forEach((m, i) => {
      m.style.background = i === hit ? colors.markOn : colors.mark
      if (i === hit) m.setAttribute('aria-current', 'true')
      else m.removeAttribute('aria-current')
    })
    if (marks[hit]) marks[hit].scrollIntoView({ block: 'center' })
  }, [hit, total, matcher, colors.mark, colors.markOn])

  // Track the block at the top of the view (page + height), so leaving reflow returns to it.
  useEffect(() => {
    const root = scrollRef.current
    if (!root) return
    let raf = 0
    const onScroll = () => {
      cancelAnimationFrame(raf)
      raf = requestAnimationFrame(() => {
        const top = root.getBoundingClientRect().top + 72
        let best: HTMLElement | null = null
        for (const el of root.querySelectorAll<HTMLElement>('[data-item-page]')) {
          const r = el.getBoundingClientRect()
          if (r.bottom >= top) {
            best = el
            break
          }
        }
        if (best) {
          const page = Number(best.dataset.itemPage)
          position.current = { page, y: Number(best.dataset.itemY ?? 0) }
          if (useViewer.getState().currentPage !== page) useViewer.getState().setCurrentPage(page)
          return
        }
        let page: number | null = null
        for (const el of root.querySelectorAll<HTMLElement>('[data-reflow-page]')) {
          if (el.getBoundingClientRect().top <= top) page = Number(el.dataset.reflowPage)
          else break
        }
        if (page) {
          position.current = { page, y: 0 }
          useViewer.getState().setCurrentPage(page)
        }
      })
    }
    root.addEventListener('scroll', onScroll, { passive: true })
    return () => {
      cancelAnimationFrame(raf)
      root.removeEventListener('scroll', onScroll)
    }
  }, [])

  // Leaving reflow (any way: button, toolbar, Escape) lands the page view on the same place.
  useEffect(() => {
    const id = fileId
    return () => {
      const pos = position.current
      const st = useViewer.getState()
      if (pos && st.fileId === id) st.scrollToPage(pos.page, pos.y > 0 ? ([0, pos.y, 1, pos.y + 1] as RectT) : undefined, 'start')
    }
  }, [fileId])

  // Open at the page that was being read.
  useEffect(() => {
    const page = useViewer.getState().currentPage
    if (page > 1) scrollRef.current?.querySelector(`[data-reflow-page="${page}"]`)?.scrollIntoView({ block: 'start' })
  }, [])

  const backTo = (page: number) => {
    position.current = { page, y: 0 }
    useShell.getState().setReflow(false)
  }

  const toggleSection = useCallback(
    (key: string) =>
      setCollapsed((cur) => {
        const next = new Set(cur)
        if (next.has(key)) next.delete(key)
        else next.add(key)
        return next
      }),
    [],
  )

  const jumpTo = (key: string) => {
    const el = scrollRef.current?.querySelector<HTMLElement>(`[data-item-key="${CSS.escape(key)}"]`)
    el?.scrollIntoView({ block: 'start', behavior: 'smooth' })
    el?.focus({ preventScroll: true })
    if (window.matchMedia('(max-width: 767px)').matches) setOutlineOpen(false)
  }

  const step = (d: number) => total && setHit((h) => (h + d + total) % total)

  const articleStyle: CSSProperties = {
    maxWidth: prefs.width,
    fontSize: prefs.fontSize,
    lineHeight: prefs.lineHeight,
    fontFamily: REFLOW_FONTS[prefs.font],
    color: colors.fg,
  }

  return (
    <div className="flex h-full flex-col" style={{ background: colors.bg }}>
      <ReflowBar
        tagged={!!tagged}
        outlineOpen={outlineOpen}
        onOutline={() => setOutlineOpen((v) => !v)}
        hasHeadings={headings.length > 0}
        find={find}
        onFind={(q) => {
          setFind(q)
          setHit(0)
        }}
        total={total}
        hit={hit}
        onStep={step}
        onPageView={() => useShell.getState().setReflow(false)}
      />
      <div className="relative flex min-h-0 flex-1">
        {outlineOpen && (
          <Outline headings={headings} collapsed={collapsed} hidden={hidden} onToggle={toggleSection} onJump={jumpTo} onClose={() => setOutlineOpen(false)} colors={colors} labels={labels} />
        )}
        <div ref={scrollRef} className="v-reflow min-h-0 flex-1 overflow-y-auto px-4 pb-24 sm:px-8" tabIndex={0} aria-label={tr('viewer.reflowView.reflowedText')} dir={tagged?.rtl ? 'rtl' : undefined}>
          <article className="mx-auto" style={articleStyle} lang={tagged?.language ?? undefined}>
            {!structureReady && <p style={{ color: colors.muted }} className="mt-8 animate-pulse text-[0.8em]">{tr('viewer.reflowView.preparingTheReadingView')}</p>}
            {structureReady &&
              order.map((page) => (
                <section key={page} data-reflow-page={page} aria-label={tr('viewer.reflowView.pagePagelabeltext', { pageLabelText: pageLabelText(page, labels) })} className="min-h-[4rem]">
                  <div className="my-6 flex items-center gap-3 text-xs" style={{ color: colors.muted, fontFamily: REFLOW_FONTS.sans, lineHeight: 1.2 }}>
                    <span className="h-px flex-1" style={{ background: colors.rule }} />
                    <button type="button" onClick={() => backTo(page)} className="rounded-full border px-2.5 py-0.5 hover:opacity-80 focus-visible:outline-2 focus-visible:outline-offset-2" style={{ borderColor: colors.rule }} title={tr('viewer.reflowView.showThisPageInThe')}>
                      {tr('viewer.reflowView.pagePagelabeltext', { pageLabelText: pageLabelText(page, labels) })}
                    </button>
                    <span className="h-px flex-1" style={{ background: colors.rule }} />
                  </div>
                  <PageItems
                    page={page}
                    items={itemsByPage.get(page)}
                    tagged={!!tagged}
                    fallback={fallback[page]}
                    hidden={hidden}
                    collapsed={collapsed}
                    onToggle={toggleSection}
                    matcher={matcher}
                    colors={colors}
                    fileId={fileId}
                    password={password}
                  />
                </section>
              ))}
          </article>
        </div>
      </div>
    </div>
  )
}

// ---- outline drawer ---------------------------------------------------------------------------

function Outline({
  headings,
  collapsed,
  hidden,
  onToggle,
  onJump,
  onClose,
  colors,
  labels,
}: {
  headings: Extract<ReflowItem, { type: 'heading' }>[]
  collapsed: ReadonlySet<string>
  hidden: ReadonlySet<string>
  onToggle: (key: string) => void
  onJump: (key: string) => void
  onClose: () => void
  colors: Colors
  labels: string[] | null
}) {
  const tr = useT()
  const minLevel = headings.reduce((m, h) => Math.min(m, h.level), 6)
  return (
    <nav
      aria-label={tr('viewer.reflowView.headings')}
      className="absolute inset-y-0 left-0 z-10 flex w-72 max-w-[85%] flex-col border-r shadow-lg md:static md:shadow-none"
      style={{ background: colors.panel, borderColor: colors.rule, color: colors.fg }}
      onKeyDown={(e) => {
        if (e.key === 'Escape') {
          e.stopPropagation()
          onClose()
        }
      }}
    >
      <div className="flex items-center justify-between border-b px-3 py-2 text-xs font-semibold" style={{ borderColor: colors.rule }}>
        <span className="flex items-center gap-1.5">
          <ListTree size={14} aria-hidden="true" /> {tr('viewer.reflowView.outline')}
        </span>
        <button type="button" aria-label={tr('viewer.reflowView.closeOutline')} onClick={onClose} className="grid size-6 place-items-center rounded hover:opacity-70">
          <X size={13} />
        </button>
      </div>
      {headings.length === 0 ? (
        <p className="p-4 text-xs" style={{ color: colors.muted }}>
          {tr('viewer.reflowView.noHeadingsFoundYetHeadings')}
        </p>
      ) : (
        <ul className="min-h-0 flex-1 overflow-y-auto py-1 text-[13px]" role="tree">
          {headings.map((h) => {
            if (hidden.has(h.key)) return null
            const isCollapsed = collapsed.has(h.key)
            return (
              <li key={h.key} role="treeitem" aria-level={h.level - minLevel + 1} aria-expanded={!isCollapsed} aria-selected={false} className="flex items-start" style={{ paddingLeft: 6 + (h.level - minLevel) * 12 }}>
                <button type="button" aria-label={isCollapsed ? tr('viewer.reflowView.expandSectionText', { text: h.text }) : tr('viewer.reflowView.collapseSectionText', { text: h.text })} onClick={() => onToggle(h.key)} className="mt-0.5 grid size-5 shrink-0 place-items-center rounded hover:opacity-70" style={{ color: colors.muted }}>
                  {isCollapsed ? <ChevronRight size={12} /> : <ChevronDown size={12} />}
                </button>
                <button type="button" onClick={() => onJump(h.key)} className="min-w-0 flex-1 rounded px-1 py-0.5 text-left hover:underline focus-visible:outline-2" title={tr('viewer.reflowView.pagePagelabeltext', { pageLabelText: pageLabelText(h.page, labels) })}>
                  <span className={clsx('line-clamp-2', h.level <= minLevel && 'font-semibold')}>{h.text}</span>
                </button>
              </li>
            )
          })}
        </ul>
      )}
    </nav>
  )
}

// ---- page content ---------------------------------------------------------------------------------

const PageItems = memo(function PageItems({
  page,
  items,
  tagged,
  fallback,
  hidden,
  collapsed,
  onToggle,
  matcher,
  colors,
  fileId,
  password,
}: {
  page: number
  items: ReflowItem[] | undefined
  tagged: boolean
  fallback: string | undefined
  hidden: ReadonlySet<string>
  collapsed: ReadonlySet<string>
  onToggle: (key: string) => void
  matcher: RegExp | null
  colors: Colors
  fileId: string | null
  password: string | undefined
}) {
  const tr = useT()
  const muted = colors.muted
  if (!items) return <p style={{ color: muted }} className="animate-pulse text-[0.8em]">{tr('common.loading2')}</p>
  if (!items.length) {
    if (tagged) return <p style={{ color: muted }} className="text-[0.8em] italic">{tr('viewer.reflowView.noTaggedContentOnThis')}</p>
    if (fallback === undefined) return <p style={{ color: muted }} className="animate-pulse text-[0.8em]">{tr('common.loading2')}</p>
    if (!fallback.trim()) return <p style={{ color: muted }} className="text-[0.8em] italic">{tr('viewer.reflowView.noTextOnThisPage')}</p>
    return (
      <>
        {fallback
          .split(/\n\s*\n/)
          .map((p) => p.replace(/\s*\n\s*/g, ' ').trim())
          .filter(Boolean)
          .map((p, i) => (
            <p key={i} className="mb-[0.9em]" data-item-page={page} data-item-y={0}>
              <Hl text={p} re={matcher} />
            </p>
          ))}
      </>
    )
  }
  return <>{items.map((it) => (hidden.has(it.key) ? null : <Item key={it.key} it={it} collapsed={collapsed.has(it.key)} onToggle={onToggle} matcher={matcher} colors={colors} fileId={fileId} password={password} />))}</>
})

/** Text with every match of `re` wrapped in a <mark data-hit>. */
function Hl({ text, re }: { text: string; re: RegExp | null }): ReactNode {
  if (!re || !text) return text
  const parts: ReactNode[] = []
  let last = 0
  for (const m of text.matchAll(re)) {
    const i = m.index ?? 0
    if (!m[0]) break
    if (i > last) parts.push(text.slice(last, i))
    parts.push(
      <mark key={i} data-hit="" className="rounded-sm px-0.5 text-inherit">
        {m[0]}
      </mark>,
    )
    last = i + m[0].length
  }
  if (!parts.length) return text
  parts.push(text.slice(last))
  return <>{parts}</>
}

function Item({ it, collapsed, onToggle, matcher, colors, fileId, password }: { it: ReflowItem; collapsed: boolean; onToggle: (key: string) => void; matcher: RegExp | null; colors: Colors; fileId: string | null; password: string | undefined }) {
  const tr = useT()
  const anchor = { 'data-item-key': it.key, 'data-item-page': it.page, 'data-item-y': Math.max(0, Math.round(it.bbox?.[1] ?? 0)), tabIndex: -1 }
  switch (it.type) {
    case 'heading': {
      const size = ['text-[1.75em]', 'text-[1.4em]', 'text-[1.15em]', 'text-[1.05em]', 'text-[1em]', 'text-[1em]'][it.level - 1]
      const Tag = (['h1', 'h2', 'h3', 'h4', 'h5', 'h6'] as const)[it.level - 1]
      return (
        <Tag {...anchor} className={clsx('group mb-[0.5em] mt-[1em] flex items-start gap-1 font-bold leading-snug outline-none', size)} style={{ fontStyle: it.italic ? 'italic' : undefined, fontFamily: it.mono ? REFLOW_FONTS.mono : undefined }}>
          <button type="button" aria-expanded={!collapsed} aria-label={collapsed ? tr('viewer.reflowView.expandSection') : tr('viewer.reflowView.collapseSection')} onClick={() => onToggle(it.key)} className="-ml-[1.1em] mt-[0.15em] grid size-[0.9em] shrink-0 place-items-center rounded opacity-0 transition-opacity focus-visible:opacity-100 group-hover:opacity-60" style={{ color: colors.muted, opacity: collapsed ? 0.8 : undefined }}>
            {collapsed ? <ChevronRight size="0.8em" /> : <ChevronDown size="0.8em" />}
          </button>
          <span className="min-w-0">
            <Hl text={it.text} re={matcher} />
          </span>
        </Tag>
      )
    }
    case 'list': {
      const L = it.ordered ? 'ol' : 'ul'
      return (
        <L {...anchor} className={clsx('mb-[0.9em] ps-[1.4em] outline-none', it.ordered ? 'list-decimal' : 'list-disc')}>
          {it.items.map((t, i) => (
            <li key={i}>
              <Hl text={t} re={matcher} />
            </li>
          ))}
        </L>
      )
    }
    case 'table':
      return (
        <div {...anchor} className="mb-[1em] overflow-x-auto outline-none" role="region" aria-label={tr('viewer.reflowView.table')}>
          <table className="w-full border-collapse text-[0.85em]" style={{ borderColor: colors.rule }}>
            <tbody>
              {it.rows.map((row, r) => (
                <tr key={r}>
                  {row.map((c, i) => {
                    const Cell = c.header ? 'th' : 'td'
                    return (
                      <Cell key={i} rowSpan={c.rowspan > 1 ? c.rowspan : undefined} colSpan={c.colspan > 1 ? c.colspan : undefined} className={clsx('border px-2 py-1 text-start align-top', c.header && 'font-semibold')} style={{ borderColor: colors.rule, background: c.header ? colors.panel : undefined }}>
                        <Hl text={c.text} re={matcher} />
                      </Cell>
                    )
                  })}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )
    case 'figure':
      return (
        <figure {...anchor} className="mb-[1em] outline-none">
          {fileId && <FigureCrop fileId={fileId} password={password} page={it.page} box={it.bbox} pageW={it.crop.w} pageH={it.crop.h} alt={it.alt} />}
          {it.alt && (
            <figcaption className="mt-1 text-[0.8em]" style={{ color: colors.muted }}>
              <Hl text={it.alt} re={matcher} />
            </figcaption>
          )}
        </figure>
      )
    default: {
      const style: CSSProperties = { fontStyle: it.italic || it.role === 'quote' ? 'italic' : undefined, fontFamily: it.mono || it.role === 'code' ? REFLOW_FONTS.mono : undefined, color: it.role === 'caption' || it.role === 'note' ? colors.muted : undefined }
      return (
        <p {...anchor} className={clsx('mb-[0.9em] outline-none', it.bold && 'font-semibold', (it.mono || it.role === 'code') && 'whitespace-pre-wrap text-[0.9em]', (it.role === 'caption' || it.role === 'note') && 'text-[0.85em]', it.role === 'quote' && 'border-s-2 ps-[0.8em]')} style={{ ...style, borderColor: it.role === 'quote' ? colors.rule : undefined }}>
          <Hl text={it.text} re={matcher} />
        </p>
      )
    }
  }
}

/** A figure as a crop of the rendered page (the page image is positioned so only `box` shows). */
function FigureCrop({ fileId, password, page, box, pageW, pageH, alt }: { fileId: string; password: string | undefined; page: number; box: RectT; pageW: number; pageH: number; alt: string }) {
  const tr = useT()
  const [failed, setFailed] = useState(false)
  const bw = box[2] - box[0]
  const bh = box[3] - box[1]
  if (bw < 2 || bh < 2 || failed) return null
  // Enough pixels for a sharp figure at up to ~2x its size on the page, capped for huge pages.
  const scale = Math.min(3, Math.max(1, 900 / Math.max(pageW, pageH)) * 1.5)
  return (
    <div className="relative mx-auto w-full overflow-hidden rounded" style={{ maxWidth: Math.max(160, bw * 1.6), aspectRatio: `${bw} / ${bh}` }}>
      <img
        src={renderUrl(fileId, page, scale, password)}
        alt={alt || tr('viewer.reflowView.figure')}
        loading="lazy"
        draggable={false}
        onError={() => setFailed(true)}
        className="absolute max-w-none select-none"
        style={{ width: `${(pageW / bw) * 100}%`, left: `${(-box[0] / bw) * 100}%`, top: `${(-box[1] / bh) * 100}%` }}
      />
    </div>
  )
}

// ---- toolbar ----------------------------------------------------------------------------------------

function ReflowBar({
  tagged,
  outlineOpen,
  onOutline,
  hasHeadings,
  find,
  onFind,
  total,
  hit,
  onStep,
  onPageView,
}: {
  tagged: boolean
  outlineOpen: boolean
  onOutline: () => void
  hasHeadings: boolean
  find: string
  onFind: (q: string) => void
  total: number
  hit: number
  onStep: (d: number) => void
  onPageView: () => void
}) {
  const tr = useT()
  const p = useShell((s) => s.reflowPrefs)
  const set = useShell.getState().setReflowPrefs
  const btn = 'grid size-7 place-items-center rounded-md hover:bg-neutral-200/70 disabled:opacity-40 dark:hover:bg-neutral-700'
  return (
    <div className="flex shrink-0 flex-wrap items-center gap-x-3 gap-y-1.5 border-b border-neutral-200 bg-white px-3 py-1.5 text-xs text-neutral-700 dark:border-neutral-800 dark:bg-neutral-950 dark:text-neutral-300">
      <button type="button" aria-pressed={outlineOpen} onClick={onOutline} className={clsx(btn, outlineOpen && 'bg-neutral-200 dark:bg-neutral-700')} title={hasHeadings ? tr('viewer.reflowView.headingsOutline') : tr('viewer.reflowView.headingsOutlineNoneFoundYet')} aria-label={tr('viewer.reflowView.headingsOutline')}>
        <ListTree size={15} />
      </button>
      <span className="font-semibold" title={tagged ? tr('viewer.reflowView.reflowedFromTheDocumentsAccessibility') : tr('viewer.reflowView.reflowedFromThePageLayout')}>
        {tr('viewer.reflowView.liquidMode')}{tagged && <span className="ml-1 rounded bg-emerald-100 px-1 py-px text-[10px] font-medium text-emerald-800 dark:bg-emerald-900/40 dark:text-emerald-300">{tr('viewer.reflowView.tagged')}</span>}
      </span>
      <div className="relative">
        <Search size={13} className="pointer-events-none absolute left-2 top-1/2 -translate-y-1/2 text-neutral-400" aria-hidden="true" />
        <input
          type="search"
          aria-label={tr('viewer.reflowView.findInReflowedText')}
          value={find}
          placeholder={tr('viewer.reflowView.find')}
          onChange={(e) => onFind(e.target.value)}
          onKeyDown={(e) => {
            e.stopPropagation()
            if (e.key === 'Enter') {
              e.preventDefault()
              onStep(e.shiftKey ? -1 : 1)
            } else if (e.key === 'Escape') onFind('')
          }}
          className={clsx(inputCls, 'h-7 w-40 py-0 pl-7 text-xs')}
        />
      </div>
      {find.trim() && (
        <div className="flex items-center gap-0.5" aria-live="polite">
          <span className="tabular-nums text-neutral-500">{total ? tr('viewer.reflowView.countOfTotal', { count: hit + 1, total }) : tr('common.noMatches')}</span>
          <button type="button" aria-label={tr('viewer.reflowView.previousMatch')} className={btn} disabled={!total} onClick={() => onStep(-1)}>
            <ChevronUp size={14} />
          </button>
          <button type="button" aria-label={tr('viewer.reflowView.nextMatch')} className={btn} disabled={!total} onClick={() => onStep(1)}>
            <ChevronDown size={14} />
          </button>
        </div>
      )}
      <div className="flex items-center gap-0.5" role="group" aria-label={tr('viewer.reflowView.textSize')}>
        <button type="button" aria-label={tr('viewer.reflowView.smallerText')} className={btn} disabled={p.fontSize <= 12} onClick={() => set({ fontSize: Math.max(12, p.fontSize - 1) })}>
          <Minus size={14} />
        </button>
        <span className="w-9 text-center tabular-nums" aria-live="polite">
          {tr('viewer.reflowView.fontsizePx', { fontSize: p.fontSize })}
        </span>
        <button type="button" aria-label={tr('viewer.reflowView.largerText')} className={btn} disabled={p.fontSize >= 36} onClick={() => set({ fontSize: Math.min(36, p.fontSize + 1) })}>
          <Plus size={14} />
        </button>
      </div>
      <label className="flex items-center gap-1">
        {tr('common.line')}
        <select value={p.lineHeight} onChange={(e) => set({ lineHeight: Number(e.target.value) })} className={clsx(inputCls, 'h-7 w-16 py-0 text-xs')}>
          {[1.3, 1.45, 1.6, 1.8, 2].map((v) => (
            <option key={v} value={v}>
              {v}
            </option>
          ))}
        </select>
      </label>
      <label className="hidden items-center gap-1 sm:flex">
        {tr('common.width')}
        <input type="range" min={420} max={1100} step={20} value={p.width} onChange={(e) => set({ width: Number(e.target.value) })} className="w-24 accent-brand-600" aria-valuetext={tr('viewer.reflowView.widthPixels', { width: p.width })} />
      </label>
      <label className="flex items-center gap-1">
        {tr('common.font')}
        <select value={p.font} onChange={(e) => set({ font: e.target.value as ReflowPrefs['font'] })} className={clsx(inputCls, 'h-7 w-28 py-0 text-xs')}>
          <option value="sans">{tr('viewer.reflowView.sansSerif')}</option>
          <option value="serif">{tr('common.serif')}</option>
          <option value="mono">{tr('viewer.reflowView.monospace')}</option>
          <option value="dyslexic">{tr('viewer.reflowView.easyReading')}</option>
        </select>
      </label>
      <div className="w-44">
        <Segmented
          label={tr('viewer.reflowView.reflowTheme')}
          value={p.theme}
          onChange={(theme) => set({ theme })}
          options={[
            { v: 'auto', label: tr('viewer.reflowView.auto') },
            { v: 'light', label: tr('common.light') },
            { v: 'dark', label: tr('common.dark') },
          ]}
        />
      </div>
      <span className="flex-1" />
      <button type="button" onClick={onPageView} className="inline-flex items-center gap-1 rounded-md border border-neutral-300 px-2 py-1 hover:bg-neutral-50 dark:border-neutral-600 dark:hover:bg-neutral-800">
        <X size={13} /> {tr('viewer.reflowView.pageView')}
      </button>
    </div>
  )
}
