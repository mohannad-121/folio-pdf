/**
 * The current page with overlays: every reading-order unit's box, coloured by role and numbered in
 * reading order, the selected tag, an optional extra highlight, artifact regions (drawable) and the
 * region selection the Tag region tool (Order panel) and "Add selection to tag" (Tags panel) act on.
 */
import { useEffect, useRef, useState, type PointerEvent as ReactPointerEvent } from 'react'
import { ChevronLeft, ChevronRight, Eye, EyeOff, SquareDashedMousePointer, X, ZoomIn, ZoomOut } from 'lucide-react'
import clsx from 'clsx'
import { renderUrl } from '../../../lib/api'
import { Button, Skeleton } from '../../../components/ui'
import { findNode, fromDisplay, roleColor, toDisplay, useRegionTool, type BBox } from './a11yApi'
import { useWorkspace, type Highlight } from './context'
import { useT } from '../../../lib/i18n'

const ZOOMS = [0.5, 0.75, 1, 1.25, 1.5, 2, 3]

export default function PageCanvas({ highlight }: { highlight: Highlight | null }) {
  const t = useT()
  const ws = useWorkspace()
  const rt = useRegionTool()
  const { dims, page, order, selectedId, tags } = ws
  const d = dims[page - 1]
  const hasPage = !!d
  const wrapRef = useRef<HTMLDivElement>(null)
  const svgRef = useRef<SVGSVGElement>(null)
  const [avail, setAvail] = useState(800)
  const [zoom, setZoom] = useState<number | 'fit'>('fit')
  const [overlays, setOverlays] = useState(true)
  const [loaded, setLoaded] = useState<string | null>(null)
  const [drag, setDrag] = useState<{ x0: number; y0: number; x1: number; y1: number } | null>(null)
  const [focused, setFocused] = useState<string | null>(null)

  useEffect(() => {
    const el = wrapRef.current
    if (!el) return
    const ro = new ResizeObserver(([e]) => setAvail(Math.max(200, e.contentRect.width - 32)))
    ro.observe(el)
    return () => ro.disconnect()
  }, [hasPage])

  // Escape leaves selection mode (and clears the selection when already out of it).
  const { selecting, setSelecting, selection, setSelection } = rt
  useEffect(() => {
    if (!selecting && !selection) return
    const onKey = (e: KeyboardEvent) => {
      if (e.key !== 'Escape') return
      if (selecting) setSelecting(false)
      else setSelection(null)
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [selecting, selection, setSelecting, setSelection])

  if (!d) {
    return (
      <div className="p-4">
        <Skeleton className="mx-auto h-[520px] w-full max-w-xl" />
      </div>
    )
  }

  const width = zoom === 'fit' ? avail : d.width * zoom * (96 / 72)
  const dpr = typeof window !== 'undefined' ? window.devicePixelRatio || 1 : 1
  const scale = Math.min(4, Math.max(0.5, Math.round(((width * dpr) / d.width) * 4) / 4))
  const src = renderUrl(ws.fileId, page, scale)
  const selected = selectedId && tags ? findNode(tags.tree, selectedId) : null
  // Number by the Order panel's unsaved order when there is one, so the page previews it.
  const draftRank = new Map((ws.draftOrder ?? []).map((id, i) => [id, i + 1]))
  const elements = (order?.elements ?? []).map((el) => ({ ...el, order: draftRank.get(el.id) ?? el.order }))
  const boxed = elements.filter((el) => el.bbox).sort((a, b) => a.order - b.order)
  const drawing = ws.drawMode || rt.selecting
  const interactive = overlays && !drawing
  const pageRegions = ws.regions.filter((r) => r.page === page)

  const toSvg = (e: ReactPointerEvent): { x: number; y: number } | null => {
    const svg = svgRef.current
    const m = svg?.getScreenCTM()
    if (!svg || !m) return null
    const pt = new DOMPoint(e.clientX, e.clientY).matrixTransform(m.inverse())
    return { x: Math.min(Math.max(pt.x, 0), d.width), y: Math.min(Math.max(pt.y, 0), d.height) }
  }

  const onDown = (e: ReactPointerEvent<SVGSVGElement>) => {
    if (!drawing || e.button !== 0) return
    const p = toSvg(e)
    if (!p) return
    e.currentTarget.setPointerCapture(e.pointerId)
    setDrag({ x0: p.x, y0: p.y, x1: p.x, y1: p.y })
  }
  const onMove = (e: ReactPointerEvent<SVGSVGElement>) => {
    if (!drag) return
    const p = toSvg(e)
    if (p) setDrag({ ...drag, x1: p.x, y1: p.y })
  }
  const onUp = () => {
    if (!drag) return
    const { x0, y0, x1, y1 } = drag
    setDrag(null)
    if (Math.abs(x1 - x0) < 3 || Math.abs(y1 - y0) < 3) return
    const rect: BBox = fromDisplay(x0, y0, x1, y1, d)
    if (rt.selecting) rt.setSelection({ page, rect })
    else ws.setRegions([...ws.regions, { page, rect }])
  }

  const stepZoom = (dir: 1 | -1) => {
    const cur = zoom === 'fit' ? avail / (d.width * (96 / 72)) : zoom
    const next = dir > 0 ? ZOOMS.find((z) => z > cur + 0.01) : [...ZOOMS].reverse().find((z) => z < cur - 0.01)
    if (next) setZoom(next)
  }

  const box = (b: BBox) => toDisplay(b, d)
  const stroke = Math.max(0.75, d.width / 600)

  return (
    <div className="flex h-full min-h-0 flex-col">
      <div className="flex shrink-0 flex-wrap items-center gap-1 border-b border-border bg-surface px-2 py-1.5 text-xs">
        <Button variant="ghost" size="xs" onClick={() => ws.setPage(page - 1)} disabled={page <= 1} aria-label={t('common.previousPage')}>
          <ChevronLeft />
        </Button>
        <span className="tabular px-1 text-muted" aria-live="polite">
          {t('accessibility.pageCanvas.pagePageOfPagecount', { page, pageCount: ws.pageCount })}
        </span>
        <Button variant="ghost" size="xs" onClick={() => ws.setPage(page + 1)} disabled={page >= ws.pageCount} aria-label={t('common.nextPage')}>
          <ChevronRight />
        </Button>
        <span className="mx-1 h-4 w-px bg-border" aria-hidden="true" />
        <Button variant="ghost" size="xs" onClick={() => stepZoom(-1)} aria-label={t('common.zoomOut')}>
          <ZoomOut />
        </Button>
        <select
          aria-label={t('common.zoom')}
          value={zoom === 'fit' ? 'fit' : String(zoom)}
          onChange={(e) => setZoom(e.target.value === 'fit' ? 'fit' : Number(e.target.value))}
          className="h-7 rounded-md border border-border bg-surface px-1.5 text-xs text-fg"
        >
          <option value="fit">{t('common.fitWidth')}</option>
          {ZOOMS.map((z) => (
            <option key={z} value={z}>
              {Math.round(z * 100)}%
            </option>
          ))}
        </select>
        <Button variant="ghost" size="xs" onClick={() => stepZoom(1)} aria-label={t('common.zoomIn')}>
          <ZoomIn />
        </Button>
        <span className="mx-1 h-4 w-px bg-border" aria-hidden="true" />
        <Button variant="ghost" size="xs" onClick={() => setOverlays((v) => !v)} aria-pressed={overlays} leftIcon={overlays ? <Eye /> : <EyeOff />}>
          {t('accessibility.pageCanvas.tagBoxes')}
        </Button>
        <Button
          variant={rt.selecting ? 'secondary' : 'ghost'}
          size="xs"
          aria-pressed={rt.selecting}
          leftIcon={<SquareDashedMousePointer />}
          title={t('accessibility.pageCanvas.dragABoxAroundContent')}
          onClick={() => {
            if (!rt.selecting) ws.setDrawMode(false)
            rt.setSelecting(!rt.selecting)
          }}
        >
          {t('common.selectRegion')}
        </Button>
        {rt.selection && (
          <Button variant="ghost" size="xs" leftIcon={<X />} onClick={() => rt.setSelection(null)} aria-label={t('accessibility.pageCanvas.clearTheRegionSelection')}>
            {t('common.clearSelection')}
          </Button>
        )}
        {rt.selecting && (
          <span className="ml-auto rounded-md bg-blue-50 px-2 py-0.5 font-medium text-blue-700 dark:bg-blue-500/15 dark:text-blue-300" role="status">
            {rt.selection ? t('accessibility.pageCanvas.regionSelectedOnPagePage', { page: rt.selection.page }) : t('accessibility.pageCanvas.dragOnThePageTo')}
          </span>
        )}
        {ws.drawMode && <span className="ml-auto rounded-md bg-red-50 px-2 py-0.5 font-medium text-red-700 dark:bg-red-500/15 dark:text-red-300">{t('accessibility.pageCanvas.dragOnThePageTo2')}</span>}
        {!ws.drawMode && order && !order.tagged && <span className="ml-auto text-muted">{t('accessibility.pageCanvas.untaggedNoTagBoxesTo')}</span>}
      </div>
      <div ref={wrapRef} className="min-h-0 flex-1 overflow-auto p-4">
        <div className="relative mx-auto bg-white shadow-lg ring-1 ring-black/10" style={{ width, aspectRatio: `${d.width} / ${d.height}` }}>
          {loaded !== src && <Skeleton className="absolute inset-0 rounded-none" />}
          <img src={src} alt={t('accessibility.pageCanvas.pagePage', { page })} onLoad={() => setLoaded(src)} className="absolute inset-0 size-full select-none" draggable={false} />
          <svg
            ref={svgRef}
            viewBox={`0 0 ${d.width} ${d.height}`}
            className={clsx('absolute inset-0 size-full', drawing && 'cursor-crosshair touch-none')}
            onPointerDown={onDown}
            onPointerMove={onMove}
            onPointerUp={onUp}
            onPointerCancel={() => setDrag(null)}
            role={interactive ? 'group' : 'img'}
            aria-label={t('accessibility.pageCanvas.lengthTaggedElementValueOn', { length: elements.length, value: elements.length === 1 ? '' : 's', value2: ws.draftOrder ? t('accessibility.pageCanvas.showingTheUnsavedReadingOrder') : '' })}
          >
            {overlays &&
              boxed.map((el) => {
                const r = box(el.bbox!)
                const c = roleColor(el.role)
                const isSel = selectedId === el.id
                const isFocus = focused === el.id
                const label = `${el.order}. ${el.type}${el.text ? `: ${el.text.slice(0, 80)}` : ''}`
                const toggleSel = () => ws.select(isSel ? null : el.id)
                return (
                  <g
                    key={el.id}
                    className={clsx(interactive && 'cursor-pointer', 'outline-none')}
                    role={interactive ? 'button' : undefined}
                    tabIndex={interactive ? 0 : undefined}
                    aria-label={interactive ? label : undefined}
                    aria-pressed={interactive ? isSel : undefined}
                    onClick={() => interactive && toggleSel()}
                    onKeyDown={(e) => {
                      if (!interactive || (e.key !== 'Enter' && e.key !== ' ')) return
                      e.preventDefault()
                      toggleSel()
                    }}
                    onFocus={() => setFocused(el.id)}
                    onBlur={() => setFocused((f) => (f === el.id ? null : f))}
                  >
                    <title>{label}</title>
                    <rect x={r.x} y={r.y} width={r.w} height={r.h} fill={c} fillOpacity={isSel ? 0.18 : 0.07} stroke={c} strokeWidth={isSel ? stroke * 2.5 : stroke} />
                    {isFocus && (
                      <rect
                        x={r.x - stroke * 2}
                        y={r.y - stroke * 2}
                        width={r.w + stroke * 4}
                        height={r.h + stroke * 4}
                        fill="none"
                        stroke="#2563eb"
                        strokeWidth={stroke * 2}
                        strokeDasharray={`${stroke * 3} ${stroke * 2}`}
                      />
                    )}
                    <g transform={`translate(${Math.max(0, r.x - 2)} ${Math.max(0, r.y - 2)})`}>
                      <rect width={String(el.order).length * 5.5 + 10} height={11} rx={2} fill={c} />
                      <text x={4} y={8.3} fontSize={8} fontWeight={600} fill="#fff" fontFamily="system-ui, sans-serif">
                        {el.order} {el.type.length <= 6 ? el.type : ''}
                      </text>
                    </g>
                  </g>
                )
              })}
            {selected?.bbox && selected.page === page && !elements.some((e) => e.id === selected.id) && (
              <rect {...rectProps(box(selected.bbox))} fill={roleColor(selected.role)} fillOpacity={0.15} stroke={roleColor(selected.role)} strokeWidth={stroke * 2.5} />
            )}
            {highlight && highlight.page === page && (
              <rect {...rectProps(box(highlight.bbox))} fill="#f59e0b" fillOpacity={0.18} stroke="#f59e0b" strokeWidth={stroke * 2.5} strokeDasharray={`${stroke * 4} ${stroke * 2}`} />
            )}
            {pageRegions.map((rg, i) => (
              <rect key={i} {...rectProps(box(rg.rect))} fill="#dc2626" fillOpacity={0.12} stroke="#dc2626" strokeWidth={stroke * 1.5} strokeDasharray={`${stroke * 4} ${stroke * 3}`} />
            ))}
            {rt.selection && rt.selection.page === page && (
              <rect {...rectProps(box(rt.selection.rect))} fill="#2563eb" fillOpacity={0.1} stroke="#2563eb" strokeWidth={stroke * 2} strokeDasharray={`${stroke * 5} ${stroke * 3}`}>
                <title>{t('accessibility.pageCanvas.selectedRegion')}</title>
              </rect>
            )}
            {drag && (
              <rect
                x={Math.min(drag.x0, drag.x1)}
                y={Math.min(drag.y0, drag.y1)}
                width={Math.abs(drag.x1 - drag.x0)}
                height={Math.abs(drag.y1 - drag.y0)}
                fill={rt.selecting ? '#2563eb' : '#dc2626'}
                fillOpacity={0.15}
                stroke={rt.selecting ? '#2563eb' : '#dc2626'}
                strokeWidth={stroke * 1.5}
              />
            )}
          </svg>
        </div>
        {ws.orderError && <p className="mt-3 text-center text-xs text-muted">{t('accessibility.pageCanvas.tagBoxesUnavailableOrdererror', { orderError: ws.orderError })}</p>}
      </div>
    </div>
  )
}

function rectProps(r: { x: number; y: number; w: number; h: number }) {
  return { x: r.x, y: r.y, width: r.w, height: r.h }
}
