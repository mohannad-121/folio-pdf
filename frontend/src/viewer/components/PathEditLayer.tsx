/**
 * Edit Object for vector paths: every painted path of the page (GET /api/edit/paths) gets a selectable
 * box; drag it to move, drag a handle to resize, arrow keys nudge (Shift: 10pt), Delete removes it.
 * Changes are pending `edit_path` ops (one per path, undoable) applied on save; the Properties panel
 * edits stroke, fill and width (see PathProps below).
 */
import clsx from 'clsx'
import { RotateCcw, Trash2, Undo2 } from 'lucide-react'
import { useEffect, useRef, useState } from 'react'
import { ApiError } from '../../lib/api'
import { getPaths } from '../api'
import { cssRectToPdf, pdfRectToCss, type CssRect, type PageGeom } from '../coords'
import { editedPathRect, isIdentityPathEdit, newId, type EditPathOp } from '../ops'
import { INK_COLORS, useViewer } from '../store'
import type { PagePath, PendingOp, PointT, RectT } from '../types'
import { ColorSwatches, Field, Spinner, btnCls, btnDangerCls, inputCls } from './ui'
import { translate, useT } from '../../lib/i18n'

const r2 = (n: number) => Math.round(n * 100) / 100

/** Pending edit_path op of a path, if any. */
export function pathEditOf(ops: PendingOp[], page: number, seqno: number): (PendingOp & { op: EditPathOp }) | undefined {
  return ops.find((p): p is PendingOp & { op: EditPathOp } => p.op.type === 'edit_path' && p.op.page === page && p.op.seqno === seqno)
}

/**
 * Create / merge / drop the pending edit of path `seqno`. `coalesce` joins the previous undo step
 * (slider drags); a change back to the original drops the op.
 */
export function upsertPathEdit(page: number, seqno: number, bbox: RectT, patch: Partial<EditPathOp>, coalesce = false): void {
  const s = useViewer.getState()
  const existing = pathEditOf(s.ops, page, seqno)
  const base: EditPathOp = existing?.op ?? { type: 'edit_path', page, seqno, bbox }
  const op: EditPathOp = { ...base, ...patch, type: 'edit_path', page, seqno, bbox: base.bbox ?? bbox }
  for (const k of Object.keys(op) as (keyof EditPathOp)[]) if (op[k] === undefined) delete op[k]
  let next: PendingOp[]
  if (isIdentityPathEdit(op)) next = s.ops.filter((p) => p !== existing)
  else if (existing) next = s.ops.map((p) => (p === existing ? { id: p.id, op } : p))
  else next = [...s.ops, { id: newId(), op }]
  if (coalesce) useViewer.setState({ ops: next, future: [] })
  else s.commitOps(next)
}

/** Paths of a page for the current version (cached in the store). */
export function usePagePaths(page: number): { items: PagePath[] | null; error: string | null } {
  const fileId = useViewer((s) => s.fileId)
  const password = useViewer((s) => s.password)
  const cached = useViewer((s) => s.paths[page])
  const [error, setError] = useState<{ key: string; msg: string } | null>(null)
  const fresh = cached && cached.fileId === fileId ? cached.items : null
  const key = `${fileId}:${page}`
  useEffect(() => {
    if (!fileId || fresh) return
    let live = true
    getPaths(fileId, page, password)
      .then((r) => {
        if (live && useViewer.getState().fileId === fileId) useViewer.getState().setPaths(page, fileId, r.paths)
      })
      .catch((e: Error) => {
        if (!live) return
        // A server without the route (an older backend still running, a stale desktop build).
        const missing = e instanceof ApiError && e.status === 404 && (e.code === 'not_implemented' || /^not found$/i.test(e.message))
        setError({ key, msg: missing ? translate('viewer.pathEditLayer.editObjectNeedsANewer') : e.message })
      })
    return () => {
      live = false
    }
  }, [fileId, page, password, fresh, key])
  return { items: fresh, error: error?.key === key ? error.msg : null }
}

type Drag = { kind: 'move' | string; seqno: number; start: PointT; box: CssRect; bbox: RectT; moved: boolean }

export default function PathEditLayer({ page, geom }: { page: number; geom: PageGeom }) {
  const tr = useT()
  const { items, error } = usePagePaths(page)
  const ops = useViewer((s) => s.ops)
  const selection = useViewer((s) => s.selection)
  const [draft, setDraft] = useState<{ seqno: number; rect: CssRect } | null>(null)
  const drag = useRef<Drag | null>(null)
  const selected = selection?.kind === 'path' && selection.page === page ? selection.seqno : null

  if (error) return <div className="absolute left-2 top-8 z-10 rounded bg-red-600/90 px-2 py-1 text-xs text-white">{tr('viewer.pathEditLayer.vectorObjectsUnavailableError', { error })}</div>
  if (!items)
    return (
      <div className="pointer-events-none absolute left-2 top-8 z-10 flex items-center gap-1.5 rounded bg-neutral-900/70 px-2 py-1 text-xs text-white">
        <Spinner className="h-3 w-3" /> {tr('viewer.pathEditLayer.findingVectorObjects')}
      </div>
    )

  const select = (seqno: number | null) => useViewer.getState().select(seqno == null ? null : { kind: 'path', page, seqno })
  const cssOf = (p: PagePath): { rect: CssRect | null; edit?: EditPathOp } => {
    const edit = pathEditOf(ops, page, p.seqno)?.op
    const r = editedPathRect(p.bbox, edit)
    return { rect: r ? pdfRectToCss(geom, r) : null, edit }
  }
  const commitRect = (p: PagePath, css: CssRect) => {
    const target = cssRectToPdf(geom, css)
    const [x0, y0, x1, y1] = p.bbox
    const w = Math.max(0.01, x1 - x0)
    const h = Math.max(0.01, y1 - y0)
    const sx = w > 0.5 ? (target[2] - target[0]) / w : 1
    const sy = h > 0.5 ? (target[3] - target[1]) / h : 1
    upsertPathEdit(page, p.seqno, p.bbox, { translate: [r2(target[0] - x0), r2(target[1] - y0)], scale: [Math.round(sx * 10000) / 10000, Math.round(sy * 10000) / 10000] })
  }
  const nudge = (p: PagePath, dx: number, dy: number) => {
    const edit = pathEditOf(useViewer.getState().ops, page, p.seqno)?.op
    const t = edit?.translate ?? [0, 0]
    upsertPathEdit(page, p.seqno, p.bbox, { translate: [r2(t[0] + dx), r2(t[1] + dy)] })
  }

  const onDown = (p: PagePath, kind: string, box: CssRect) => (e: React.PointerEvent<HTMLElement>) => {
    if (e.button !== 0) return
    e.stopPropagation()
    select(p.seqno)
    drag.current = { kind, seqno: p.seqno, start: [e.clientX, e.clientY], box, bbox: p.bbox, moved: false }
    e.currentTarget.setPointerCapture(e.pointerId)
  }
  const onMove = (e: React.PointerEvent<HTMLElement>) => {
    const d = drag.current
    if (!d) return
    const dx = e.clientX - d.start[0]
    const dy = e.clientY - d.start[1]
    if (!d.moved && Math.hypot(dx, dy) < 3) return
    d.moved = true
    let { left, top, width, height } = d.box
    if (d.kind === 'move') {
      left += dx
      top += dy
    } else {
      if (d.kind.includes('w')) {
        left += dx
        width -= dx
      }
      if (d.kind.includes('e')) width += dx
      if (d.kind.includes('n')) {
        top += dy
        height -= dy
      }
      if (d.kind.includes('s')) height += dy
      if (e.shiftKey && d.kind.length === 2 && d.box.width > 0 && d.box.height > 0) {
        const aspect = d.box.width / d.box.height
        if (width / Math.max(1, height) > aspect) width = height * aspect
        else height = width / aspect
        if (d.kind.includes('w')) left = d.box.left + d.box.width - width
        if (d.kind.includes('n')) top = d.box.top + d.box.height - height
      }
      width = Math.max(2, width)
      height = Math.max(2, height)
    }
    setDraft({ seqno: d.seqno, rect: { left, top, width, height } })
  }
  const onUp = () => {
    const d = drag.current
    drag.current = null
    const dr = draft
    setDraft(null)
    if (!d?.moved || !dr) return
    const p = items.find((x) => x.seqno === d.seqno)
    if (p) commitRect(p, dr.rect)
  }

  return (
    <div
      className="absolute inset-0 z-[3]"
      onPointerDown={(e) => {
        if (e.target === e.currentTarget) select(null)
      }}
      aria-label={tr('viewer.pathEditLayer.vectorObjectsOnPagePage', { page })}
    >
      {items.length === 0 && <div className="pointer-events-none absolute left-2 top-8 rounded bg-neutral-900/70 px-2 py-1 text-xs text-white">{tr('viewer.pathEditLayer.noVectorObjectsOnThis')}</div>}
      {items.map((p) => {
        const { rect, edit } = cssOf(p)
        const deleted = !!edit?.delete
        const base = deleted ? pdfRectToCss(geom, p.bbox) : rect
        if (!base) return null
        const live = draft?.seqno === p.seqno ? draft.rect : base
        const pad = 3
        const box: CssRect = { left: live.left - pad, top: live.top - pad, width: Math.max(6, live.width + pad * 2), height: Math.max(6, live.height + pad * 2) }
        const isSel = selected === p.seqno
        const moved = !!edit && !deleted && (edit.translate || edit.scale)
        return (
          <div key={p.seqno}>
            {moved && (
              <div className="pointer-events-none absolute border border-dotted border-neutral-400 bg-white/60 dark:bg-neutral-900/40" style={pdfRectToCss(geom, p.bbox)} aria-hidden />
            )}
            <div
              role="button"
              tabIndex={0}
              aria-pressed={isSel}
              aria-label={tr('viewer.pathEditLayer.vectorObjectCountValueValue2', { count: p.seqno + 1, value: p.fill ? tr('viewer.pathEditLayer.fillFill', { fill: p.fill }) : '', value2: p.stroke ? tr('viewer.pathEditLayer.strokeStroke', { stroke: p.stroke }) : '', value3: deleted ? tr('viewer.pathEditLayer.willBeDeleted') : '' })}
              title={deleted ? tr('viewer.pathEditLayer.willBeDeletedOnSave') : tr('viewer.pathEditLayer.dragToMoveHandlesResize')}
              className={clsx(
                'absolute cursor-move rounded-[2px] outline-none transition-colors',
                deleted ? 'border border-dashed border-red-500 bg-red-500/10' : isSel ? 'border-2 border-brand-500 bg-brand-500/5' : 'border border-transparent hover:border-brand-400 hover:bg-brand-500/5 focus-visible:border-brand-500',
              )}
              style={box}
              onPointerDown={onDown(p, 'move', base)}
              onPointerMove={onMove}
              onPointerUp={onUp}
              onFocus={() => !isSel && select(p.seqno)}
              onKeyDown={(e) => {
                const step = e.shiftKey ? 10 : 1
                const keys: Record<string, [number, number]> = { ArrowLeft: [-step, 0], ArrowRight: [step, 0], ArrowUp: [0, -step], ArrowDown: [0, step] }
                if (keys[e.key]) {
                  e.preventDefault()
                  e.stopPropagation()
                  if (!deleted) nudge(p, ...keys[e.key])
                } else if (e.key === 'Delete' || e.key === 'Backspace') {
                  e.preventDefault()
                  e.stopPropagation()
                  upsertPathEdit(page, p.seqno, p.bbox, { delete: !deleted })
                } else if (e.key === 'Escape') {
                  e.stopPropagation()
                  select(null)
                  ;(e.currentTarget as HTMLElement).blur()
                }
              }}
            >
              {moved && edit?.fill && edit.fill !== 'none' && <div className="pointer-events-none absolute inset-[3px] opacity-40" style={{ background: edit.fill }} aria-hidden />}
              {deleted && <span className="absolute -top-4 left-0 rounded bg-red-600 px-1 text-[9px] font-medium text-white">{tr('viewer.pathEditLayer.deleted')}</span>}
            </div>
            {isSel && !deleted && (
              <>
                {['nw', 'n', 'ne', 'e', 'se', 's', 'sw', 'w'].map((d) => {
                  const x = d.includes('w') ? live.left : d.includes('e') ? live.left + live.width : live.left + live.width / 2
                  const y = d.includes('n') ? live.top : d.includes('s') ? live.top + live.height : live.top + live.height / 2
                  return (
                    <div
                      key={d}
                      aria-hidden
                      className="absolute z-10 h-2.5 w-2.5 -translate-x-1/2 -translate-y-1/2 rounded-sm border border-brand-600 bg-white shadow dark:bg-neutral-900"
                      style={{ left: x, top: y, cursor: `${d}-resize` }}
                      onPointerDown={onDown(p, d, base)}
                      onPointerMove={onMove}
                      onPointerUp={onUp}
                    />
                  )
                })}
              </>
            )}
          </div>
        )
      })}
    </div>
  )
}

/** Properties panel for the selected vector path: stroke, fill, width, position and size. */
export function PathProps({ page, seqno }: { page: number; seqno: number }) {
  const tr = useT()
  const { items } = usePagePaths(page)
  const ops = useViewer((s) => s.ops)
  const p = items?.find((x) => x.seqno === seqno)
  const pending = pathEditOf(ops, page, seqno)
  if (!items) return <div className="text-xs text-neutral-500">{tr('common.loading2')}</div>
  if (!p) return <div className="text-xs text-neutral-500">{tr('viewer.pathEditLayer.thisObjectIsNoLonger')}</div>
  const edit = pending?.op
  const upd = (patch: Partial<EditPathOp>, coalesce = false) => upsertPathEdit(page, seqno, p.bbox, patch, coalesce)
  if (edit?.delete)
    return (
      <>
        <div className="rounded-md bg-red-50 p-2 text-xs text-red-700 dark:bg-red-950/40 dark:text-red-300">{tr('viewer.pathEditLayer.willBeDeletedOnSave2')}</div>
        <button type="button" className={clsx(btnCls, 'w-full')} onClick={() => upd({ delete: undefined })}>
          <Undo2 size={14} /> {tr('viewer.pathEditLayer.keepIt')}
        </button>
      </>
    )
  const stroke = edit?.stroke ?? p.stroke
  const fill = edit?.fill ?? p.fill
  const hasStroke = !!stroke && stroke !== 'none'
  const hasFill = !!fill && fill !== 'none'
  const width = edit?.width ?? p.width
  const rect = editedPathRect(p.bbox, edit) ?? p.bbox
  const setRect = (i: 0 | 1 | 2 | 3, v: number) => {
    if (!Number.isFinite(v)) return
    const [x0, y0, x1, y1] = rect
    const w = x1 - x0
    const h = y1 - y0
    const next: RectT = i === 0 ? [v, y0, v + w, y1] : i === 1 ? [x0, v, x1, v + h] : i === 2 ? [x0, y0, x0 + Math.max(1, v), y1] : [x0, y0, x1, y0 + Math.max(1, v)]
    const [bx0, by0, bx1, by1] = p.bbox
    const bw = Math.max(0.01, bx1 - bx0)
    const bh = Math.max(0.01, by1 - by0)
    upd({ translate: [r2(next[0] - bx0), r2(next[1] - by0)], scale: [bw > 0.5 ? (next[2] - next[0]) / bw : 1, bh > 0.5 ? (next[3] - next[1]) / bh : 1] })
  }
  const num = (label: string, value: number, onSet: (v: number) => void) => (
    <label className="text-[11px] text-neutral-500">
      {label}
      <input type="number" step={1} value={Math.round(value * 10) / 10} onChange={(e) => onSet(Number(e.target.value))} className={clsx(inputCls, 'mt-0.5 py-0.5 text-xs')} />
    </label>
  )
  return (
    <>
      <div className="text-xs text-neutral-500">
        {tr('viewer.pathEditLayer.pagePageObjectCount', { page, count: seqno + 1 })}
        {pending && <span className="ms-1 rounded bg-violet-100 px-1 text-[10px] text-violet-700 dark:bg-violet-950/50 dark:text-violet-300">{tr('viewer.pathEditLayer.edited')}</span>}
      </div>
      <Field label={tr('viewer.pathEditLayer.stroke')}>
        <div className="flex flex-wrap items-center gap-2">
          <label className="flex items-center gap-1 text-xs">
            <input type="checkbox" className="accent-brand-600" checked={hasStroke} onChange={(e) => upd({ stroke: e.target.checked ? (p.stroke && p.stroke !== 'none' ? p.stroke : '#000000') : 'none' })} />
            {tr('viewer.pathEditLayer.stroke')}
          </label>
          {hasStroke && <ColorSwatches colors={INK_COLORS} value={stroke!} onChange={(c) => upd({ stroke: c })} size="sm" />}
        </div>
      </Field>
      <Field label={tr('common.fill')}>
        <div className="flex flex-wrap items-center gap-2">
          <label className="flex items-center gap-1 text-xs">
            <input type="checkbox" className="accent-brand-600" checked={hasFill} onChange={(e) => upd({ fill: e.target.checked ? (p.fill && p.fill !== 'none' ? p.fill : '#ffd400') : 'none' })} />
            {tr('common.fill')}
          </label>
          {hasFill && <ColorSwatches colors={INK_COLORS} value={fill!} onChange={(c) => upd({ fill: c })} size="sm" />}
        </div>
      </Field>
      {hasStroke && (
        <Field label={tr('viewer.pathEditLayer.strokeWidthCountPt', { count: Math.round(width * 10) / 10 })}>
          <input type="range" min={0.25} max={20} step={0.25} value={width || 1} onChange={(e) => upd({ width: Number(e.target.value) })} className="accent-brand-600" aria-label={tr('viewer.pathEditLayer.strokeWidth')} />
        </Field>
      )}
      <div className="grid grid-cols-2 gap-1.5">
        {num(tr('viewer.pathEditLayer.xPt'), rect[0], (v) => setRect(0, v))}
        {num(tr('viewer.pathEditLayer.yPt'), rect[1], (v) => setRect(1, v))}
        {num(tr('common.width'), rect[2] - rect[0], (v) => setRect(2, v))}
        {num(tr('viewer.pathEditLayer.height'), rect[3] - rect[1], (v) => setRect(3, v))}
      </div>
      {pending && (
        <button type="button" className={clsx(btnCls, 'w-full')} onClick={() => useViewer.getState().removeOp(pending.id)}>
          <RotateCcw size={14} /> {tr('viewer.pathEditLayer.resetChanges')}
        </button>
      )}
      <button type="button" className={clsx(btnDangerCls, 'w-full')} onClick={() => upd({ delete: true })}>
        <Trash2 size={14} /> {tr('viewer.pathEditLayer.deleteObject')}
      </button>
      <p className="text-[11px] leading-relaxed text-neutral-400">{tr('viewer.pathEditLayer.dragTheObjectToMove')}</p>
    </>
  )
}
