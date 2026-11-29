/**
 * Prepare Form: the form designer layer of one page.
 *
 * Shows every field (saved and pending) as an editable box. Click / Shift+click / drag a box
 * around fields to select; drag to move (snapping to the grid, guides and the edges and centres
 * of the other fields, Alt places freely); drag a handle to resize. With a palette item chosen
 * (or dropped here from the palette) a click or drag creates a field. In tab order view, numbered
 * badges show the order and clicking fields in turn sets a new one. Auto-detected fields show as
 * ghosts to accept or reject.
 */
import clsx from 'clsx'
import { Check, X } from 'lucide-react'
import { useMemo, useRef, useState } from 'react'
import { FIELD_DND_TYPE, KIND_ICONS } from './fieldKinds'
import { useT } from '../../lib/i18n'
import { clampRect, cssRectToPdf, cssToPdf, pdfRectToCss, rectsIntersect, roundRect, type CssRect, type PageGeom } from '../coords'
import { acceptProposals, addDesignField, defaultFieldSize, patchFields, useDesignFields, type DesignField } from '../formDesign'
import { usePageSnapper } from '../hooks/usePageSnapper'
import { useViewer } from '../store'
import type { DesignKind, PointT, RectT } from '../types'


type Drag =
  | { kind: 'create'; start: PointT; cur: PointT }
  | { kind: 'marquee'; start: PointT; cur: PointT; additive: boolean }
  | { kind: 'move'; start: PointT; dx: number; dy: number; moved: boolean; guides: { x?: number; y?: number } }
  | { kind: 'resize'; key: string; dir: string; start: PointT; box: CssRect; cur: CssRect }

const SMART_SNAP = 5 // CSS px

export default function PrepareFormLayer({ page, geom, cssW, cssH }: { page: number; geom: PageGeom; cssW: number; cssH: number }) {
  const t = useT()
  const all = useDesignFields()
  const sel = useViewer((s) => s.fieldSel)
  const tool = useViewer((s) => s.prepareTool)
  const view = useViewer((s) => s.prepareView)
  const tabDraft = useViewer((s) => s.tabDraft[page])
  const proposals = useViewer((s) => s.proposals)
  const snap = usePageSnapper(geom.scale)
  const ref = useRef<HTMLDivElement>(null)
  const [drag, setDrag] = useState<Drag | null>(null)

  const fields = useMemo(() => all.filter((f) => f.page === page && !f.deleted), [all, page])
  const pageProposals = useMemo(() => proposals.filter((p) => p.page === page), [proposals, page])
  const selected = useMemo(() => new Set(sel), [sel])
  const tabNumbers = useMemo(() => {
    const m = new Map<string, number>()
    if (tabDraft?.length) tabDraft.forEach((k, i) => m.set(k, i + 1))
    else {
      const ordered = fields
        .filter((f) => f.source === 'existing')
        .slice()
        .sort((a, b) => (a.detail?.tab_index ?? 1e6) - (b.detail?.tab_index ?? 1e6) || a.rect[1] - b.rect[1] || a.rect[0] - b.rect[0])
      ordered.forEach((f, i) => m.set(f.key, i + 1))
      let n = ordered.length
      for (const f of fields) if (f.source === 'new') m.set(f.key, ++n)
    }
    return m
  }, [fields, tabDraft])

  const local = (e: React.PointerEvent | React.DragEvent): PointT => {
    const r = ref.current!.getBoundingClientRect()
    return [Math.max(0, Math.min(cssW, e.clientX - r.left)), Math.max(0, Math.min(cssH, e.clientY - r.top))]
  }
  const snapped = (p: PointT, e: { altKey: boolean }): PointT => (snap.active && !e.altKey ? snap.point(p) : p)
  const cssDeltaToPdf = (dx: number, dy: number): [number, number] => {
    const a = cssToPdf(geom, [0, 0])
    const b = cssToPdf(geom, [dx, dy])
    return [b[0] - a[0], b[1] - a[1]]
  }

  const place = (kind: DesignKind, at: PointT, rectCss?: CssRect) => {
    let rect: RectT
    if (rectCss && rectCss.width > 4 && rectCss.height > 4) rect = cssRectToPdf(geom, rectCss)
    else {
      const [w, h] = defaultFieldSize(kind)
      const p = cssToPdf(geom, at)
      rect = [p[0], p[1], p[0] + w, p[1] + h]
    }
    addDesignField(kind, page, roundRect(clampRect(geom, rect)))
  }

  // ---- background: create / marquee ----------------------------------------------------------
  const onPointerDown = (e: React.PointerEvent<HTMLDivElement>) => {
    if (e.button !== 0 || e.target !== e.currentTarget) return
    const p = local(e)
    e.currentTarget.setPointerCapture(e.pointerId)
    if (tool && view === 'design') setDrag({ kind: 'create', start: snapped(p, e), cur: snapped(p, e) })
    else setDrag({ kind: 'marquee', start: p, cur: p, additive: e.shiftKey || e.ctrlKey || e.metaKey })
  }

  const fieldCss = (f: DesignField) => pdfRectToCss(geom, f.rect)

  const onPointerMove = (e: React.PointerEvent<HTMLDivElement>) => {
    if (!drag) return
    const p = local(e)
    if (drag.kind === 'create') setDrag({ ...drag, cur: snapped(p, e) })
    else if (drag.kind === 'marquee') setDrag({ ...drag, cur: p })
    else if (drag.kind === 'move') {
      let dx = p[0] - drag.start[0]
      let dy = p[1] - drag.start[1]
      if (!drag.moved && Math.hypot(dx, dy) < 3) return
      const guides: { x?: number; y?: number } = {}
      const lead = fields.find((f) => selected.has(f.key))
      if (lead && !e.altKey) {
        const c = fieldCss(lead)
        const l = c.left + dx
        const tp = c.top + dy
        // Smart guides: edges and centres of the other fields on the page.
        const others = fields.filter((f) => !selected.has(f.key)).map(fieldCss)
        const xs = others.flatMap((o) => [o.left, o.left + o.width / 2, o.left + o.width])
        const ys = others.flatMap((o) => [o.top, o.top + o.height / 2, o.top + o.height])
        const best = (edges: number[], lines: number[]) => {
          let d: number | null = null
          let line = 0
          for (const v of edges) for (const g of lines) if (Math.abs(g - v) <= SMART_SNAP && (d == null || Math.abs(g - v) < Math.abs(d))) [d, line] = [g - v, g]
          return d == null ? null : { d, line }
        }
        const bx = best([l, l + c.width / 2, l + c.width], xs)
        const by = best([tp, tp + c.height / 2, tp + c.height], ys)
        if (bx) {
          dx += bx.d
          guides.x = bx.line
        } else if (snap.active) dx += snap.adjust('x', [l, l + c.width / 2, l + c.width])
        if (by) {
          dy += by.d
          guides.y = by.line
        } else if (snap.active) dy += snap.adjust('y', [tp, tp + c.height / 2, tp + c.height])
      }
      setDrag({ ...drag, dx, dy, moved: true, guides })
    } else if (drag.kind === 'resize') {
      const dx = p[0] - drag.start[0]
      const dy = p[1] - drag.start[1]
      let { left, top, width, height } = drag.box
      if (drag.dir.includes('w')) {
        left += dx
        width -= dx
      }
      if (drag.dir.includes('e')) width += dx
      if (drag.dir.includes('n')) {
        top += dy
        height -= dy
      }
      if (drag.dir.includes('s')) height += dy
      if (snap.active && !e.altKey) {
        if (drag.dir.includes('e')) width += snap.adjust('x', [left + width])
        if (drag.dir.includes('s')) height += snap.adjust('y', [top + height])
        if (drag.dir.includes('w')) {
          const d = snap.adjust('x', [left])
          left += d
          width -= d
        }
        if (drag.dir.includes('n')) {
          const d = snap.adjust('y', [top])
          top += d
          height -= d
        }
      }
      // Keep the opposite edge anchored when the box hits its minimum size.
      const MIN = 6
      if (width < MIN) {
        if (drag.dir.includes('w')) left = drag.box.left + drag.box.width - MIN
        width = MIN
      }
      if (height < MIN) {
        if (drag.dir.includes('n')) top = drag.box.top + drag.box.height - MIN
        height = MIN
      }
      setDrag({ ...drag, cur: { left, top, width, height } })
    }
  }

  const onPointerUp = (e: React.PointerEvent<HTMLDivElement>) => {
    const d = drag
    setDrag(null)
    if (!d) return
    const s = useViewer.getState()
    if (d.kind === 'create' && tool) {
      const r = normCss(d.start, d.cur)
      place(tool, d.start, r)
      if (!e.shiftKey) s.setDesign({ prepareTool: null })
    } else if (d.kind === 'marquee') {
      const r = normCss(d.start, d.cur)
      if (r.width < 3 && r.height < 3) {
        if (!d.additive) s.setDesign({ fieldSel: [] })
        return
      }
      const box = cssRectToPdf(geom, r)
      const hit = fields.filter((f) => rectsIntersect(f.rect, box)).map((f) => f.key)
      s.setDesign({ fieldSel: d.additive ? Array.from(new Set([...s.fieldSel, ...hit])) : hit })
    } else if (d.kind === 'move' && d.moved) {
      const [pdx, pdy] = cssDeltaToPdf(d.dx, d.dy)
      const moving = all.filter((f) => selected.has(f.key) && !f.deleted)
      patchFields(moving.map((f) => ({ key: f.key, patch: { rect: [f.rect[0] + pdx, f.rect[1] + pdy, f.rect[2] + pdx, f.rect[3] + pdy] as RectT } })))
    } else if (d.kind === 'resize') {
      patchFields([{ key: d.key, patch: { rect: cssRectToPdf(geom, d.cur) } }])
    }
  }

  // ---- field boxes ---------------------------------------------------------------------------
  const onFieldDown = (f: DesignField) => (e: React.PointerEvent<HTMLDivElement>) => {
    if (e.button !== 0) return
    e.stopPropagation()
    const s = useViewer.getState()
    if (view === 'taborder') {
      const cur = s.tabDraft[page] ?? []
      if (!cur.includes(f.key)) s.setDesign({ tabDraft: { ...s.tabDraft, [page]: [...cur, f.key] } })
      return
    }
    const additive = e.shiftKey || e.ctrlKey || e.metaKey
    if (additive) {
      s.setDesign({ fieldSel: selected.has(f.key) ? s.fieldSel.filter((k) => k !== f.key) : [...s.fieldSel, f.key] })
      return
    }
    if (!selected.has(f.key)) s.setDesign({ fieldSel: [f.key] })
    ref.current?.setPointerCapture(e.pointerId)
    setDrag({ kind: 'move', start: local(e), dx: 0, dy: 0, moved: false, guides: {} })
  }

  const onHandleDown = (f: DesignField, dir: string) => (e: React.PointerEvent<HTMLDivElement>) => {
    e.stopPropagation()
    ref.current?.setPointerCapture(e.pointerId)
    const box = fieldCss(f)
    setDrag({ kind: 'resize', key: f.key, dir, start: local(e), box, cur: box })
  }

  const onDrop = (e: React.DragEvent<HTMLDivElement>) => {
    const kind = e.dataTransfer.getData(FIELD_DND_TYPE) as DesignKind
    if (!kind) return
    e.preventDefault()
    const p = snapped(local(e), e)
    const [w, h] = defaultFieldSize(kind)
    const c = pdfToCssSize(geom, w, h)
    place(kind, [p[0] - c[0] / 2, p[1] - c[1] / 2])
  }

  const single = sel.length === 1 ? fields.find((f) => f.key === sel[0]) : undefined

  return (
    <div
      ref={ref}
      className={clsx('v-prepare absolute inset-0 z-[3]', tool && view === 'design' ? 'cursor-crosshair' : view === 'taborder' ? 'cursor-pointer' : 'cursor-default')}
      onPointerDown={onPointerDown}
      onPointerMove={onPointerMove}
      onPointerUp={onPointerUp}
      onPointerCancel={() => setDrag(null)}
      onDragOver={(e) => {
        if (e.dataTransfer.types.includes(FIELD_DND_TYPE)) {
          e.preventDefault()
          e.dataTransfer.dropEffect = 'copy'
        }
      }}
      onDrop={onDrop}
    >
      {fields.map((f) => {
        let css = fieldCss(f)
        if (drag?.kind === 'move' && drag.moved && selected.has(f.key)) css = { ...css, left: css.left + drag.dx, top: css.top + drag.dy }
        if (drag?.kind === 'resize' && drag.key === f.key) css = drag.cur
        const isSel = selected.has(f.key)
        const compact = f.kind === 'checkbox' || f.kind === 'radio' || css.height < 14
        return (
          <div
            key={f.key}
            role="button"
            tabIndex={0}
            aria-pressed={isSel}
            aria-label={t('fd.fieldAria', { kind: t(`fd.kind.${f.kind === 'unknown' ? 'text' : f.kind}`), name: f.name })}
            data-design-key={f.key}
            className={clsx('v-design-field', isSel && 'selected', f.source === 'new' && 'new', f.dirty && 'dirty', f.kind === 'radio' && 'radio', f.props.visibility === 'hidden' && 'hidden-field')}
            style={{ left: css.left, top: css.top, width: css.width, height: css.height, ...(f.props.fill_color ? { background: `color-mix(in srgb, ${f.props.fill_color} 55%, transparent)` } : {}), ...(f.props.border_color ? { borderColor: f.props.border_color } : {}) }}
            title={`${f.name}${f.props.tooltip ? ` — ${f.props.tooltip}` : ''}`}
            onPointerDown={onFieldDown(f)}
            onDoubleClick={(e) => {
              e.stopPropagation()
              useViewer.getState().setPropsOpen(true)
            }}
            onFocus={(e) => {
              // Keyboard focus (Tab) selects; pointer focus is handled by the pointer handlers.
              if (!e.currentTarget.matches(':focus-visible')) return
              const s = useViewer.getState()
              if (!s.fieldSel.includes(f.key) && view === 'design') s.setDesign({ fieldSel: [f.key] })
            }}
            onKeyDown={(e) => {
              if ((e.key === 'Enter' || e.key === ' ') && view === 'taborder') {
                e.preventDefault()
                const s = useViewer.getState()
                const cur = s.tabDraft[page] ?? []
                if (!cur.includes(f.key)) s.setDesign({ tabDraft: { ...s.tabDraft, [page]: [...cur, f.key] } })
              } else if (e.key === 'Enter') {
                e.preventDefault()
                useViewer.getState().setPropsOpen(true)
              }
            }}
          >
            <span className={clsx('v-design-label', compact && 'compact')}>
              {KIND_ICONS[f.kind]}
              {!compact && <span className="truncate">{f.kind === 'button' && f.props.caption ? f.props.caption : f.name}</span>}
            </span>
            {f.props.required && <span className="v-design-req" aria-hidden>*</span>}
            {view === 'taborder' && <span className={clsx('v-tab-badge', tabDraft?.includes(f.key) && 'set')}>{tabNumbers.get(f.key) ?? '·'}</span>}
            {single?.key === f.key && view === 'design' && !drag && ['nw', 'n', 'ne', 'e', 'se', 's', 'sw', 'w'].map((d) => <div key={d} className={clsx('v-handle', d)} onPointerDown={onHandleDown(f, d)} />)}
          </div>
        )
      })}

      {/* auto-detected proposals */}
      {pageProposals.map((p) => {
        const css = pdfRectToCss(geom, p.rect)
        return (
          <div key={p.id} className="v-design-ghost" style={{ left: css.left, top: css.top, width: css.width, height: css.height }} title={p.label || p.suggested_name}>
            <span className="v-design-label compact">{KIND_ICONS[p.type]}</span>
            <span className="v-ghost-actions">
              <button
                type="button"
                aria-label={t('fd.acceptProposal', { name: p.suggested_name })}
                className="bg-emerald-600"
                onPointerDown={(e) => e.stopPropagation()}
                onClick={() => acceptProposals([p.id])}
              >
                <Check size={10} />
              </button>
              <button
                type="button"
                aria-label={t('fd.rejectProposal', { name: p.suggested_name })}
                className="bg-neutral-500"
                onPointerDown={(e) => e.stopPropagation()}
                onClick={() => {
                  const s = useViewer.getState()
                  s.setDesign({ proposals: s.proposals.filter((x) => x.id !== p.id) })
                }}
              >
                <X size={10} />
              </button>
            </span>
          </div>
        )
      })}

      {/* smart guides */}
      {drag?.kind === 'move' && drag.guides.x != null && <div className="v-smart-guide v" style={{ left: drag.guides.x }} />}
      {drag?.kind === 'move' && drag.guides.y != null && <div className="v-smart-guide h" style={{ top: drag.guides.y }} />}

      {(drag?.kind === 'create' || drag?.kind === 'marquee') && <div className={drag.kind === 'create' ? 'v-design-draft' : 'v-marquee'} style={cssStyle(normCss(drag.start, drag.cur))} />}
    </div>
  )
}

function normCss(a: PointT, b: PointT): CssRect {
  return { left: Math.min(a[0], b[0]), top: Math.min(a[1], b[1]), width: Math.abs(b[0] - a[0]), height: Math.abs(b[1] - a[1]) }
}

function cssStyle(r: CssRect): React.CSSProperties {
  return { left: r.left, top: r.top, width: r.width, height: r.height }
}

function pdfToCssSize(g: PageGeom, w: number, h: number): [number, number] {
  const swapped = g.rotation === 90 || g.rotation === 270
  return swapped ? [h * g.scale, w * g.scale] : [w * g.scale, h * g.scale]
}
