/**
 * Article boxes on one page. Mounted by PageView; it renders only while the articles panel is open
 * or an article is being drawn or read.
 *
 * - Drawing: drag a box; each box becomes the next bead of the draft, across pages, in order.
 * - Reading: click a box to follow that article from there (zoomed to fit); Enter / arrow keys move
 *   to the next or previous box (see articleStore.ts).
 */
import clsx from 'clsx'
import { useRef, useState, type PointerEvent as ReactPointerEvent } from 'react'
import { cssRectToPdf, normRect, pdfRectToCss, roundRect, type PageGeom } from '../coords'
import { useArticles } from '../articleStore'
import { useT } from '../../lib/i18n'

const COLORS = ['#2563eb', '#db2777', '#059669', '#d97706', '#7c3aed', '#0891b2']

export default function ArticleLayer({ page, geom, cssW, cssH }: { page: number; geom: PageGeom; cssW: number; cssH: number }) {
  const t = useT()
  const mode = useArticles((s) => s.mode)
  const showBeads = useArticles((s) => s.showBeads)
  const articles = useArticles((s) => s.articles)
  const draft = useArticles((s) => s.draft)
  const reading = useArticles((s) => s.reading)
  const [drag, setDrag] = useState<{ x0: number; y0: number; x1: number; y1: number } | null>(null)
  const ref = useRef<HTMLDivElement>(null)

  if (mode === 'idle' && !showBeads) return null

  const local = (e: ReactPointerEvent) => {
    const r = ref.current!.getBoundingClientRect()
    return { x: Math.max(0, Math.min(cssW, e.clientX - r.left)), y: Math.max(0, Math.min(cssH, e.clientY - r.top)) }
  }
  const onDown = (e: ReactPointerEvent<HTMLDivElement>) => {
    if (mode !== 'draw' || e.button !== 0) return
    e.preventDefault()
    e.stopPropagation()
    const p = local(e)
    ref.current?.setPointerCapture(e.pointerId)
    setDrag({ x0: p.x, y0: p.y, x1: p.x, y1: p.y })
  }
  const onMove = (e: ReactPointerEvent<HTMLDivElement>) => {
    if (!drag) return
    const p = local(e)
    setDrag({ ...drag, x1: p.x, y1: p.y })
  }
  const onUp = () => {
    if (!drag) return
    const n = normRect(drag.x0, drag.y0, drag.x1, drag.y1)
    setDrag(null)
    if (n[2] - n[0] < 8 || n[3] - n[1] < 8) return
    const rect = roundRect(cssRectToPdf(geom, { left: n[0], top: n[1], width: n[2] - n[0], height: n[3] - n[1] }))
    useArticles.getState().addBead({ page, rect })
  }

  const boxes: { key: string; css: ReturnType<typeof pdfRectToCss>; label: string; color: string; active: boolean; article: number; bead: number; draft?: boolean }[] = []
  if (mode !== 'draw') {
    for (const a of articles ?? []) {
      a.beads.forEach((b, i) => {
        if (b.page !== page) return
        boxes.push({
          key: `a${a.index}-${i}`,
          css: pdfRectToCss(geom, b.rect),
          label: `${a.index + 1}-${i + 1}`,
          color: COLORS[a.index % COLORS.length],
          active: !!reading && reading.article === a.index && reading.bead === i,
          article: a.index,
          bead: i,
        })
      })
    }
  } else if (draft) {
    draft.beads.forEach((b, i) => {
      if (b.page !== page) return
      boxes.push({ key: `d${i}`, css: pdfRectToCss(geom, b.rect), label: String(i + 1), color: '#2563eb', active: false, article: -1, bead: i, draft: true })
    })
  }

  return (
    <div
      ref={ref}
      className={clsx('v-article-layer absolute inset-0', mode === 'draw' ? 'z-[25] cursor-crosshair' : 'pointer-events-none z-[6]')}
      onPointerDown={onDown}
      onPointerMove={onMove}
      onPointerUp={onUp}
      onPointerCancel={() => setDrag(null)}
      aria-hidden={mode === 'draw' ? undefined : true}
    >
      {boxes.map((b) => {
        const title = b.draft ? t('viewer.articleLayer.boxLabel', { label: b.label }) : t('viewer.articleLayer.titleBoxCount', { title: articles?.[b.article]?.title || t('common.article'), count: b.bead + 1 })
        const common = { left: b.css.left, top: b.css.top, width: b.css.width, height: b.css.height, borderColor: b.color, color: b.color }
        return b.draft || mode === 'draw' ? (
          <div key={b.key} className="v-bead v-bead-draft" style={common} title={title}>
            <span className="v-bead-num" style={{ background: b.color }}>
              {b.label}
            </span>
          </div>
        ) : (
          <button
            key={b.key}
            type="button"
            className={clsx('v-bead pointer-events-auto', b.active && 'v-bead-active')}
            style={common}
            title={title}
            aria-label={t('viewer.articleLayer.readTitle', { title })}
            aria-current={b.active ? 'true' : undefined}
            onClick={(e) => {
              e.stopPropagation()
              useArticles.getState().startRead(b.article, b.bead)
            }}
          >
            <span className="v-bead-num" style={{ background: b.color }}>
              {b.label}
            </span>
          </button>
        )
      })}
      {drag && (
        <div
          className="v-bead v-bead-draft"
          style={{ left: Math.min(drag.x0, drag.x1), top: Math.min(drag.y0, drag.y1), width: Math.abs(drag.x1 - drag.x0), height: Math.abs(drag.y1 - drag.y0), borderColor: '#2563eb' }}
        >
          <span className="v-bead-num" style={{ background: '#2563eb' }}>
            {(draft?.beads.length ?? 0) + 1}
          </span>
        </div>
      )}
    </div>
  )
}
