/**
 * Per-page overlay: renders pending ops optimistically, outlines existing
 * annotations/links/images, search hits, and handles pointer interactions for
 * the drawing/placement tools. Edit Object (vector paths) and Snapshot mount their own layers
 * on top; the content panel's hovered / selected object is outlined here.
 */
import clsx from 'clsx'
import { Check, ExternalLink, FlipHorizontal2, FlipVertical2, RotateCcw, StickyNote, Trash2, X } from 'lucide-react'
import { lazy, Suspense, useCallback, useEffect, useMemo, useRef, useState, type CSSProperties } from 'react'
import { downloadUrl } from '../../lib/api'
import { clampRect, cssRectToPdf, cssToPdf, normRect, pdfRectToCss, pdfToCss, roundRect, type CssRect, type PageGeom } from '../coords'
import { canMove, canResize, isVisualOp, linkSummary, opBounds, resizeOp, translateOp } from '../ops'
import { stampSubtext, useViewer } from '../store'
import { openExternal } from '../openExternal'
import { opFontCss } from '../fonts'
import { continueList } from '../textedit'
import { ExistingImageFrame, ImageEditPreview } from './ImageEditor'
import { NO_SNAP, type Snapper } from '../snap'
import type { EditOp, FieldType, PendingOp, PointT, RectT, TextTransform } from '../types'
import { usePageSnapper } from '../hooks/usePageSnapper'
import { MeasureShape } from './MeasureLayer'
import { placeLibraryStamp } from '../stampActions'
import { rememberSignatureSize, signatureSize } from '../signatureSize'
import { useT } from '../../lib/i18n'
import { PLACE_EVENT, type PlaceDetail } from '../placeDrop'

// Mode layers, loaded on first use (they are only needed while their tool is active).
const PathEditLayer = lazy(() => import('./PathEditLayer'))
const SnapshotLayer = lazy(() => import('./SnapshotLayer'))

const CAPTURE_MODES = new Set(['draw', 'eraser', 'shape', 'text', 'note', 'image', 'link', 'redact', 'sign', 'stamp'])
/** Placement modes: existing pending ops remain clickable/movable while the tool is active. */
const OPS_INTERACTIVE_MODES = new Set(['text', 'note', 'image', 'link', 'sign', 'stamp'])

type Draft =
  | { kind: 'rect'; start: PointT; current: PointT }
  | { kind: 'line'; start: PointT; current: PointT }
  | { kind: 'ink'; points: PointT[] }

interface Props {
  page: number
  geom: PageGeom
  cssW: number
  cssH: number
}

export default function OverlayLayer({ page, geom, cssW, cssH }: Props) {
  const tr = useT()
  const mode = useViewer((s) => s.mode)
  const fieldTool = useViewer((s) => s.fieldTool)
  const ops = useViewer((s) => s.ops)
  const selection = useViewer((s) => s.selection)
  const annotations = useViewer((s) => s.annotations)
  const links = useViewer((s) => s.links)
  const imagesByPage = useViewer((s) => s.images)
  const newFields = useViewer((s) => s.newFields)
  const searchHits = useViewer((s) => s.search.hits)
  const searchIndex = useViewer((s) => s.search.index)
  const redactMatches = useViewer((s) => s.redactMatches)
  const ref = useRef<HTMLDivElement>(null)
  const [draft, setDraft] = useState<Draft | null>(null)
  // Grid / guide snapping for placement and dragging (hold Alt to place freely).
  const snap = usePageSnapper(geom.scale)

  const pageOps = useMemo(() => ops.filter((p) => 'page' in p.op && p.op.page === page && isVisualOp(p.op)), [ops, page])
  const pageImageEdits = useMemo(() => ops.flatMap((p) => (p.op.type === 'edit_image' && p.op.page === page ? [{ id: p.id, op: p.op }] : [])), [ops, page])
  const pageAnnots = useMemo(() => annotations.filter((a) => a.page === page), [annotations, page])
  const pageLinks = useMemo(() => links.filter((l) => l.page === page), [links, page])
  const pageImages = imagesByPage[page] ?? []
  const pageFields = useMemo(() => newFields.map((f, i) => [f, i] as const).filter(([f]) => f.page === page), [newFields, page])
  const pageHits = useMemo(() => searchHits.map((h, i) => [h, i] as const).filter(([h]) => h.page === page), [searchHits, page])
  const pageRedactMatches = useMemo(() => redactMatches.filter((m) => m.page === page), [redactMatches, page])

  const capture = CAPTURE_MODES.has(mode) || (mode === 'forms' && !!fieldTool)
  const opsInteractive = !capture || OPS_INTERACTIVE_MODES.has(mode)

  const localPoint = (e: React.PointerEvent, snapped = false): PointT => {
    const r = ref.current!.getBoundingClientRect()
    let p: PointT = [e.clientX - r.left, e.clientY - r.top]
    if (snapped && !e.altKey) p = snap.point(p)
    return [Math.max(0, Math.min(cssW, p[0])), Math.max(0, Math.min(cssH, p[1]))]
  }

  // ---- creation handlers ---------------------------------------------------
  const onPointerDown = (e: React.PointerEvent<HTMLDivElement>) => {
    if (!capture || e.button !== 0) return
    const s = useViewer.getState()
    if (s.editingOpId) {
      s.setEditingOpId(null)
      return
    }
    const p = localPoint(e, mode !== 'draw' && mode !== 'eraser')
    const pdfP = cssToPdf(geom, p)
    e.currentTarget.setPointerCapture(e.pointerId)
    switch (mode) {
      case 'draw':
        setDraft({ kind: 'ink', points: [p] })
        break
      case 'eraser':
        eraseAt(p)
        break
      case 'shape':
        setDraft(s.shapeType === 'line' || s.shapeType === 'arrow' ? { kind: 'line', start: p, current: p } : { kind: 'rect', start: p, current: p })
        break
      case 'redact':
      case 'link':
      case 'forms':
        setDraft({ kind: 'rect', start: p, current: p })
        break
      case 'image':
        if (!s.pendingImage) {
          document.getElementById('v-image-input')?.click()
          return
        }
        setDraft({ kind: 'rect', start: p, current: p })
        break
      case 'text': {
        // The new box's textarea takes focus right away. Without this, the browser's own mousedown
        // focus then moves to the focusable scroll container, the empty box blurs and is removed:
        // clicking the page with Add text appeared to do nothing.
        e.preventDefault()
        const w = Math.min(200, geom.width - pdfP[0])
        const h = s.style.fontSize * 1.5
        const rect = clampRect(geom, roundRect([pdfP[0], pdfP[1], pdfP[0] + Math.max(60, w), pdfP[1] + h]))
        const base = { page, rect, text: '', font_size: s.style.fontSize, color: s.style.color === '#ffd400' ? '#000000' : s.style.color, font: s.style.font, align: s.style.align, underline: s.style.underline || undefined, strike: s.style.strike || undefined }
        // a "Document font" (embedded in this PDF or bundled) is written into the page content: baked text only
        const docFont = s.textBaked && s.textDocFont ? { font_xref: s.textDocFont.font_xref, fontfile: s.textDocFont.fontfile } : {}
        // a text box (annotation) embeds a downloaded / bundled font in its appearance (not a font of this PDF)
        const boxFont = !s.textBaked && s.textDocFont?.fontfile ? { fontfile: s.textDocFont.fontfile } : {}
        const id = s.addOp(s.textBaked ? { type: 'text', ...base, ...docFont } : { type: 'freetext', ...base, ...boxFont })
        s.setEditingOpId(id)
        break
      }
      case 'note':
        s.addOp({ type: 'note', page, point: [Math.round(pdfP[0]), Math.round(pdfP[1])], contents: '', author: 'AM PDF Editor' })
        break
      case 'sign':
        placeSignature(pdfP)
        break
      case 'stamp':
        placeStamp(pdfP)
        break
    }
  }

  const onPointerMove = (e: React.PointerEvent<HTMLDivElement>) => {
    if (!draft && mode !== 'eraser') return
    const p = localPoint(e, !!draft && draft.kind !== 'ink')
    if (mode === 'eraser') {
      if (e.buttons & 1) eraseAt(p)
      return
    }
    setDraft((d) => {
      if (!d) return d
      if (d.kind === 'ink') return { ...d, points: [...d.points, p] }
      return { ...d, current: p }
    })
  }

  const onPointerUp = () => {
    if (!draft) return
    const s = useViewer.getState()
    const d = draft
    setDraft(null)
    if (d.kind === 'ink') {
      if (d.points.length < 2) return
      const pts = simplify(d.points).map((p) => cssToPdf(geom, p).map((n) => Math.round(n * 10) / 10) as PointT)
      s.addOp({ type: 'ink', page, paths: [pts], color: s.style.color, width: s.style.strokeWidth, opacity: s.style.opacity }, false)
      return
    }
    if (d.kind === 'line') {
      const from = cssToPdf(geom, d.start)
      const to = cssToPdf(geom, d.current)
      if (Math.hypot(to[0] - from[0], to[1] - from[1]) < 2) return
      s.addOp({ type: s.shapeType === 'arrow' ? 'arrow' : 'line', page, from: roundPt(from), to: roundPt(to), stroke: s.style.color, width: s.style.strokeWidth })
      return
    }
    // rect-like
    const dragged = Math.abs(d.current[0] - d.start[0]) > 3 && Math.abs(d.current[1] - d.start[1]) > 3
    const cssRect: CssRect = {
      left: Math.min(d.start[0], d.current[0]),
      top: Math.min(d.start[1], d.current[1]),
      width: Math.abs(d.current[0] - d.start[0]),
      height: Math.abs(d.current[1] - d.start[1]),
    }
    const rect = clampRect(geom, roundRect(cssRectToPdf(geom, cssRect)))
    const startPdf = cssToPdf(geom, d.start)
    switch (mode) {
      case 'shape':
        if (!dragged) return
        s.addOp({ type: s.shapeType === 'ellipse' ? 'ellipse' : 'rect', page, rect, stroke: s.style.color, fill: s.style.fill, width: s.style.strokeWidth, opacity: s.style.opacity })
        return
      case 'redact':
        if (!dragged) return
        s.addOp({ type: 'redact', page, rects: [rect], fill: '#000000' })
        return
      case 'link':
        if (!dragged) return
        s.addOp({ type: 'link', page, rect })
        return
      case 'image': {
        const img = s.pendingImage
        if (!img) return
        let r = rect
        if (!dragged) {
          const w = Math.min(200, geom.width * 0.5)
          r = clampRect(geom, roundRect([startPdf[0], startPdf[1], startPdf[0] + w, startPdf[1] + w / img.aspect]))
        }
        s.addOp({ type: 'image', page, rect: r, image_file_id: img.fileId, rotate: 0 })
        return
      }
      case 'forms': {
        const t = s.fieldTool
        if (!t) return
        let r = rect
        if (!dragged) {
          const [w, h] = defaultFieldSize(t)
          r = clampRect(geom, roundRect([startPdf[0], startPdf[1], startPdf[0] + w, startPdf[1] + h]))
        }
        const n = s.newFields.length + s.fields.length + 1
        s.addField({
          type: t,
          name: `${t}_${n}`,
          page,
          rect: r,
          options: t === 'combobox' || t === 'listbox' || t === 'radio' ? ['Option 1', 'Option 2'] : undefined,
          multiline: t === 'text' && r[3] - r[1] > 30 ? true : undefined,
        })
        return
      }
    }
  }

  const eraseAt = (p: PointT) => {
    const s = useViewer.getState()
    for (const po of pageOps) {
      if (po.op.type !== 'ink') continue
      const hit = po.op.paths.some((path) =>
        path.some((pt) => {
          const c = pdfToCss(geom, pt)
          return Math.hypot(c[0] - p[0], c[1] - p[1]) < 8
        }),
      )
      if (hit) s.removeOp(po.id)
    }
  }

  const placeSignature = (pdfP: PointT) => {
    const s = useViewer.getState()
    if (s.signPlacement === 'date') {
      const text = new Date().toLocaleDateString(undefined, { year: 'numeric', month: 'short', day: 'numeric' })
      const w = text.length * 6 + 8
      const rect = clampRect(geom, roundRect([pdfP[0], pdfP[1], pdfP[0] + w, pdfP[1] + 16]))
      s.addOp({ type: 'text', page, rect, text, font_size: 11, color: '#000000', font: 'helv', align: 'left' })
      return
    }
    const sig = s.activeSignature
    if (!sig) {
      s.notify('info', 'Create or pick a signature first')
      s.setDialog('signature')
      return
    }
    const aspect = sig.aspect ?? 3
    // The size this signature was last resized to, else the default (bounded to the page).
    const saved = signatureSize(sig.file_id)
    let w = saved ? saved.w : s.signPlacement === 'initials' ? 60 : Math.min(180, geom.width * 0.4)
    let h = saved ? saved.h : w / aspect
    const fit = Math.min(1, (geom.width * 0.95) / w, (geom.height * 0.95) / h)
    w *= fit
    h *= fit
    const rect = clampRect(geom, roundRect([pdfP[0] - w / 2, pdfP[1] - h / 2, pdfP[0] + w / 2, pdfP[1] + h / 2]))
    s.addOp({ type: 'signature', page, rect, image_file_id: sig.file_id })
  }

  const placeStamp = (pdfP: PointT) => {
    const s = useViewer.getState()
    if (s.stampPick) {
      placeLibraryStamp(page, pdfP, geom)
      return
    }
    const st = s.stamp
    const text = st.text.trim().toUpperCase()
    if (!text) {
      s.notify('info', 'Type the stamp text first')
      return
    }
    const subtext = stampSubtext(st)
    // Size from the label (≈15pt per character at the default size), bounded to the page.
    const w = Math.min(geom.width * 0.7, Math.max(110, text.length * 15 + 36, subtext ? subtext.length * 5.5 + 36 : 0))
    const h = subtext ? 62 : 48
    const rect = clampRect(geom, roundRect([pdfP[0] - w / 2, pdfP[1] - h / 2, pdfP[0] + w / 2, pdfP[1] + h / 2]))
    s.addOp({ type: 'stamp', page, rect, text, ...(subtext ? { subtext } : {}), color: st.color, opacity: st.opacity, rotate: st.rotate })
  }

  // Drop from the Recent panel: the item is already armed; place it where it was dropped, through
  // the same code as a click (signature size memory, undo and save behave identically).
  const placeDropped = (d: PlaceDetail) => {
    const s = useViewer.getState()
    if (s.editingOpId) s.setEditingOpId(null)
    const r = ref.current!.getBoundingClientRect()
    let p: PointT = [d.clientX - r.left, d.clientY - r.top]
    if (!d.free) p = snap.point(p)
    p = [Math.max(0, Math.min(cssW, p[0])), Math.max(0, Math.min(cssH, p[1]))]
    if (s.mode === 'sign') placeSignature(cssToPdf(geom, p))
    else if (s.mode === 'stamp') placeStamp(cssToPdf(geom, p))
  }
  const placeDroppedRef = useRef(placeDropped)
  useEffect(() => {
    placeDroppedRef.current = placeDropped
  })
  useEffect(() => {
    const el = ref.current
    if (!el) return
    const on = (e: Event) => placeDroppedRef.current((e as CustomEvent<PlaceDetail>).detail)
    el.addEventListener(PLACE_EVENT, on)
    return () => el.removeEventListener(PLACE_EVENT, on)
  }, [])

  const onBackgroundClick = (e: React.MouseEvent) => {
    if (e.target === e.currentTarget && !capture) useViewer.getState().select(null)
  }

  const deletedAnnots = useMemo(() => new Set(ops.filter((p) => p.op.type === 'delete_annot').map((p) => (p.op as { xref: number }).xref)), [ops])
  const deletedLinks = useMemo(
    () => new Set(ops.filter((p) => p.op.type === 'delete_link' || (p.op.type === 'link' && p.op.remove_xref != null)).map((p) => (p.op.type === 'link' ? p.op.remove_xref! : (p.op as { xref: number }).xref))),
    [ops],
  )
  const deletedImages = useMemo(() => new Set(ops.filter((p) => p.op.type === 'delete_image').map((p) => (p.op as { xref: number }).xref)), [ops])
  const replacedImages = useMemo(() => new Set(ops.filter((p) => p.op.type === 'replace_image').map((p) => (p.op as { xref: number }).xref)), [ops])

  const showAnnots = mode === 'select'
  const showLinks = mode === 'link' || mode === 'select'
  const showImages = mode === 'edit-text' || mode === 'image'

  return (
    <>
    <div
      ref={ref}
      className={clsx('v-overlay', capture ? 'capture' : 'passthrough', opsInteractive && 'ops-interactive')}
      onPointerDown={onPointerDown}
      onPointerMove={onPointerMove}
      onPointerUp={onPointerUp}
      onPointerCancel={() => setDraft(null)}
      onClick={onBackgroundClick}
    >
      {/* search hits */}
      {pageHits.map(([h, i]) => (
        <div key={`hit-${i}`} className={clsx('v-search-hit', i === searchIndex && 'current')} style={rectStyle(pdfRectToCss(geom, h.rect))} />
      ))}
      {/* redact search matches */}
      {pageRedactMatches.map((m, i) => (
        <div key={`rm-${i}`} className="v-redact-match" style={rectStyle(pdfRectToCss(geom, m.rect))} title={tr('viewer.overlayLayer.willBeRedacted')} />
      ))}

      {/* existing annotations */}
      {showAnnots &&
        pageAnnots.map((a) => (
          <div
            key={`a-${a.xref}`}
            className={clsx('v-annot-outline', selection?.kind === 'annot' && selection.xref === a.xref && 'selected', deletedAnnots.has(a.xref) && 'deleted')}
            style={rectStyle(pdfRectToCss(geom, a.rect))}
            title={`${a.type}${a.contents ? ': ' + a.contents : ''}`}
            onClick={(e) => {
              e.stopPropagation()
              useViewer.getState().select({ kind: 'annot', xref: a.xref, page })
            }}
          />
        ))}

      {/* existing links */}
      {showLinks &&
        pageLinks.map((l) => (
          <div
            key={`l-${l.xref}`}
            className={clsx('v-annot-outline', selection?.kind === 'link' && selection.xref === l.xref && 'selected', deletedLinks.has(l.xref) && 'deleted')}
            style={{ ...rectStyle(pdfRectToCss(geom, l.rect)), borderColor: mode === 'link' ? 'rgba(37,99,235,0.7)' : undefined, borderStyle: 'dashed' }}
            title={l.uri ?? (l.target_page ? tr('viewer.overlayLayer.pageTargetPage', { target_page: l.target_page }) : l.kind)}
            onClick={(e) => {
              e.stopPropagation()
              useViewer.getState().select({ kind: 'link', xref: l.xref, page })
            }}
            onDoubleClick={(e) => {
              // follow a web / email link through the Trust Manager (never window.open directly)
              e.stopPropagation()
              if (l.uri) void openExternal(l.uri, { source: 'link' })
            }}
          />
        ))}

      {/* pending edits of existing images (previewed in every mode) */}
      {pageImageEdits.map((e) => (
        <ImageEditPreview key={e.id} op={e.op} geom={geom} />
      ))}

      {/* existing images */}
      {showImages &&
        pageImages.map((im) => (
          <ExistingImageFrame
            key={`im-${im.xref}`}
            im={im}
            page={page}
            geom={geom}
            selected={selection?.kind === 'image' && selection.xref === im.xref && selection.page === page}
            deleted={deletedImages.has(im.xref)}
            replaced={replacedImages.has(im.xref)}
          />
        ))}

      {/* pending new form fields */}
      {pageFields.map(([f, i]) => (
        <div key={`nf-${i}`} className="absolute border-2 border-dashed border-emerald-500 bg-emerald-100/50 text-[10px] text-emerald-800 dark:bg-emerald-900/40 dark:text-emerald-200" style={rectStyle(pdfRectToCss(geom, f.rect))}>
          <span className="absolute left-1 top-0.5 truncate font-medium">{f.type}: {f.name}</span>
          <button type="button" aria-label={tr('viewer.overlayLayer.removeField')} className="absolute -right-2 -top-2 grid h-4 w-4 place-items-center rounded-full bg-emerald-600 text-white" onClick={() => useViewer.getState().removeField(i)}>
            <X size={10} />
          </button>
        </div>
      ))}

      {/* pending ops */}
      {pageOps.map((po) => (
        <OpView key={po.id} po={po} geom={geom} selected={selection?.kind === 'op' && selection.id === po.id} interactive={opsInteractive} snap={snap} />
      ))}

      {/* in-progress draft */}
      {draft && <DraftView draft={draft} />}

      {/* content panel: hovered / selected object */}
      <ContentHighlight page={page} geom={geom} />
    </div>
    {mode === 'edit-object' && (
      <Suspense fallback={null}>
        <PathEditLayer page={page} geom={geom} />
      </Suspense>
    )}
    {mode === 'snapshot' && (
      <Suspense fallback={null}>
        <SnapshotLayer page={page} geom={geom} cssW={cssW} cssH={cssH} />
      </Suspense>
    )}
    </>
  )
}

/** Outline of the content-panel node under the pointer (and of the selected one). */
function ContentHighlight({ page, geom }: { page: number; geom: PageGeom }) {
  const hover = useViewer((s) => (s.contentHover?.page === page ? s.contentHover.rect : null))
  const sel = useViewer((s) => (s.contentSel?.page === page && s.contentSel.fileId === s.fileId ? s.contentSel.bbox : null))
  if (!hover && !sel) return null
  return (
    <>
      {sel && <div className="pointer-events-none absolute z-[5] outline outline-2 outline-offset-1 outline-brand-600" style={rectStyle(pdfRectToCss(geom, sel))} aria-hidden />}
      {hover && <div className="pointer-events-none absolute z-[5] bg-brand-500/15 outline outline-1 outline-offset-1 outline-brand-500" style={rectStyle(pdfRectToCss(geom, hover))} aria-hidden />}
    </>
  )
}

// ---- helpers -----------------------------------------------------------------

function rectStyle(r: CssRect): CSSProperties {
  return { left: r.left, top: r.top, width: r.width, height: r.height }
}

function roundPt(p: PointT): PointT {
  return [Math.round(p[0] * 10) / 10, Math.round(p[1] * 10) / 10]
}

function simplify(points: PointT[]): PointT[] {
  const out: PointT[] = []
  for (const p of points) {
    const last = out[out.length - 1]
    if (!last || Math.hypot(p[0] - last[0], p[1] - last[1]) >= 1.5) out.push(p)
  }
  return out
}

function defaultFieldSize(t: FieldType): [number, number] {
  switch (t) {
    case 'checkbox':
    case 'radio':
      return [14, 14]
    case 'signature':
      return [160, 40]
    case 'listbox':
      return [140, 60]
    default:
      return [140, 20]
  }
}

function DraftView({ draft }: { draft: Draft }) {
  const style = useViewer((s) => s.style)
  const mode = useViewer((s) => s.mode)
  const shapeType = useViewer((s) => s.shapeType)
  if (draft.kind === 'ink') {
    return (
      <svg>
        <polyline points={draft.points.map((p) => p.join(',')).join(' ')} fill="none" stroke={style.color} strokeWidth={Math.max(1, style.strokeWidth * 1.3)} strokeOpacity={style.opacity} strokeLinecap="round" strokeLinejoin="round" />
      </svg>
    )
  }
  if (draft.kind === 'line') {
    return (
      <svg>
        <line x1={draft.start[0]} y1={draft.start[1]} x2={draft.current[0]} y2={draft.current[1]} stroke={style.color} strokeWidth={Math.max(1, style.strokeWidth)} strokeLinecap="round" />
      </svg>
    )
  }
  const r = normRect(draft.start[0], draft.start[1], draft.current[0], draft.current[1])
  const css: CssRect = { left: r[0], top: r[1], width: r[2] - r[0], height: r[3] - r[1] }
  if (mode === 'shape') {
    return (
      <svg>
        {shapeType === 'ellipse' ? (
          <ellipse cx={css.left + css.width / 2} cy={css.top + css.height / 2} rx={css.width / 2} ry={css.height / 2} stroke={style.color} fill={style.fill ?? 'none'} strokeWidth={style.strokeWidth} />
        ) : (
          <rect x={css.left} y={css.top} width={css.width} height={css.height} stroke={style.color} fill={style.fill ?? 'none'} strokeWidth={style.strokeWidth} />
        )}
      </svg>
    )
  }
  const cls = mode === 'redact' ? 'border-2 border-red-500 bg-black/70' : mode === 'forms' ? 'border-2 border-dashed border-emerald-500 bg-emerald-200/30' : 'border-2 border-dashed border-brand-500 bg-brand-500/10'
  return <div className={clsx('absolute', cls)} style={rectStyle(css)} />
}

// ---- a single pending op -------------------------------------------------------

/** Added text (box or baked): corner drags scale the font, and it can be rotated and flipped. */
function isTextOp(op: EditOp): op is Extract<EditOp, { type: 'text' | 'freetext' }> {
  return op.type === 'text' || op.type === 'freetext'
}

function OpView({ po, geom, selected, interactive, snap = NO_SNAP }: { po: PendingOp; geom: PageGeom; selected: boolean; interactive: boolean; snap?: Snapper }) {
  const [draftOp, setDraftOp] = useState<EditOp | null>(null)
  const dragRef = useRef<{ start: PointT; moved: boolean } | null>(null)
  const editing = useViewer((s) => s.editingOpId === po.id)
  const onResize = useCallback(
    (r: CssRect, commit: boolean, scaled: boolean) => {
      const rect = cssRectToPdf(geom, r)
      let next = resizeOp(po.op, rect)
      // Corner drags of added text scale the text with the box (like a picture); edges only move the box edges.
      if (scaled && isTextOp(po.op) && isTextOp(next)) {
        const b = opBounds(po.op)
        const before = b ? pdfRectToCss(geom, b).width : 0
        if (before > 0) next = { ...next, font_size: Math.min(500, Math.max(2, Math.round(po.op.font_size * (r.width / before) * 10) / 10)) }
      }
      if (commit) {
        setDraftOp(null)
        useViewer.getState().updateOp(po.id, () => next)
        // The next signature placed with this image gets this size.
        if (next.type === 'signature') rememberSignatureSize(next.image_file_id, next.rect[2] - next.rect[0], next.rect[3] - next.rect[1])
      } else setDraftOp(next)
    },
    [geom, po],
  )
  const onRotate = useCallback(
    (deg: number, commit: boolean) => {
      if (!isTextOp(po.op)) return
      const next = { ...po.op, angle: deg || undefined }
      if (commit) {
        setDraftOp(null)
        useViewer.getState().updateOp(po.id, () => next)
      } else setDraftOp(next)
    },
    [po],
  )
  const op = draftOp ?? po.op
  const bounds = opBounds(op)
  if (!bounds) return null
  const movable = interactive && canMove(po.op)
  const resizable = interactive && canResize(po.op) && selected
  const text = isTextOp(op)
  const angle = text ? (op.angle ?? 0) : 0
  const pad = op.type === 'measure' ? 14 : op.type === 'ink' || op.type === 'line' || op.type === 'arrow' ? ('width' in op ? op.width * geom.scale : 2) + 2 : 0
  const css = pdfRectToCss(geom, bounds)
  const box: CssRect = { left: css.left - pad, top: css.top - pad, width: css.width + pad * 2, height: css.height + pad * 2 }

  const onPointerDown = (e: React.PointerEvent<HTMLDivElement>) => {
    if (!interactive || e.button !== 0) return
    e.stopPropagation()
    const s = useViewer.getState()
    if (!selected) s.select({ kind: 'op', id: po.id })
    if (!movable) return
    if (s.editingOpId === po.id) return
    dragRef.current = { start: [e.clientX, e.clientY], moved: false }
    e.currentTarget.setPointerCapture(e.pointerId)
  }
  const onPointerMove = (e: React.PointerEvent<HTMLDivElement>) => {
    const d = dragRef.current
    if (!d) return
    const dx = e.clientX - d.start[0]
    const dy = e.clientY - d.start[1]
    if (!d.moved && Math.hypot(dx, dy) < 3) return
    d.moved = true
    let sdx = dx
    let sdy = dy
    if (snap.active && !e.altKey && !angle) {
      // Snap the nearest edge (or the centre) of the object's box to a guide or the grid.
      const c = pdfRectToCss(geom, opBounds(po.op) ?? [0, 0, 0, 0])
      const l = c.left + dx
      const t = c.top + dy
      sdx += snap.adjust('x', [l, l + c.width / 2, l + c.width])
      sdy += snap.adjust('y', [t, t + c.height / 2, t + c.height])
    }
    const a = cssToPdf(geom, [0, 0])
    const b = cssToPdf(geom, [sdx, sdy])
    setDraftOp(translateOp(po.op, b[0] - a[0], b[1] - a[1]))
  }
  const onPointerUp = () => {
    const d = dragRef.current
    dragRef.current = null
    if (d?.moved && draftOp) useViewer.getState().updateOp(po.id, () => draftOp)
    setDraftOp(null)
  }

  const onDoubleClick = (e: React.MouseEvent) => {
    if (!interactive) return
    e.stopPropagation()
    if (op.type === 'text' || op.type === 'freetext' || op.type === 'note' || op.type === 'link' || op.type === 'replace_text') useViewer.getState().setEditingOpId(po.id)
  }

  const keepAspect = (op.type === 'image' && op.keep_proportion !== false) || op.type === 'signature' || text
  return (
    <>
      <div
        className={clsx('v-op', movable && 'movable', selected && 'selected')}
        style={{ left: box.left, top: box.top, width: box.width, height: box.height, transform: angle ? `rotate(${angle}deg)` : undefined }}
        onPointerDown={onPointerDown}
        onPointerMove={onPointerMove}
        onPointerUp={onPointerUp}
        onDoubleClick={onDoubleClick}
        data-op-id={po.id}
        data-angle={angle || undefined}
      >
        <OpBody op={op} geom={geom} box={box} pad={pad} id={po.id} selected={selected} />
        {resizable && <Handles box={box} angle={angle} onResize={onResize} snap={snap} keepAspect={keepAspect} cornersOnly={op.type === 'signature'} />}
        {resizable && text && !editing && <RotateHandle angle={angle} onRotate={onRotate} />}
      </div>
      {resizable && text && !editing && !draftOp && <TextActions id={po.id} op={op} box={box} angle={angle} />}
      {resizable && op.type === 'signature' && !draftOp && <ImageBoxActions id={po.id} box={box} />}
    </>
  )
}

/** Signature / stamp selected: a small Delete button just above its top-right corner. */
function ImageBoxActions({ id, box }: { id: string; box: CssRect }) {
  const tr = useT()
  return (
    <button
      type="button"
      aria-label={tr('common.delete')}
      title={tr('common.delete')}
      onPointerDown={(e) => e.stopPropagation()}
      onClick={(e) => {
        e.stopPropagation()
        const s = useViewer.getState()
        s.removeOp(id)
        s.select(null)
      }}
      className="absolute z-20 grid size-7 place-items-center rounded-full border border-neutral-200 bg-white text-red-600 shadow-md hover:bg-red-50 dark:border-neutral-700 dark:bg-neutral-900 dark:hover:bg-red-950/50"
      style={{ left: box.left + box.width - 14, top: Math.max(0, box.top - 34) }}
    >
      <Trash2 size={14} aria-hidden="true" />
    </button>
  )
}

/** Drag to turn added text about its centre; Shift snaps to 15° steps. */
function RotateHandle({ angle, onRotate }: { angle: number; onRotate: (deg: number, commit: boolean) => void }) {
  const tr = useT()
  const centre = useRef<{ x: number; y: number } | null>(null)
  const [live, setLive] = useState<number | null>(null)
  const calc = (e: React.PointerEvent): number => {
    const c = centre.current ?? { x: e.clientX, y: e.clientY - 1 }
    let a = (Math.atan2(e.clientY - c.y, e.clientX - c.x) * 180) / Math.PI + 90
    if (e.shiftKey) a = Math.round(a / 15) * 15
    else {
      a = Math.round(a * 10) / 10
      // A little stickiness at the right angles.
      const near = Math.round(a / 90) * 90
      if (Math.abs(a - near) < 2) a = near
    }
    a = ((((a + 180) % 360) + 360) % 360) - 180
    return a === -180 ? 180 : a
  }
  return (
    <>
      <span aria-hidden className="pointer-events-none absolute left-1/2 top-[-22px] h-[18px] w-px -translate-x-1/2 bg-brand-500" />
      <div
        role="slider"
        aria-label={tr('viewer.overlayLayer.rotateText')}
        aria-valuemin={-180}
        aria-valuemax={180}
        aria-valuenow={Math.round(angle)}
        tabIndex={-1}
        title={tr('viewer.overlayLayer.rotateTextHint')}
        data-rotate-handle
        className="absolute left-1/2 top-[-30px] z-[3] size-3.5 -translate-x-1/2 cursor-grab rounded-full border-2 border-brand-600 bg-white shadow active:cursor-grabbing"
        onPointerDown={(e) => {
          e.stopPropagation()
          e.preventDefault()
          const el = e.currentTarget.parentElement
          if (!el) return
          const r = el.getBoundingClientRect()
          centre.current = { x: r.left + r.width / 2, y: r.top + r.height / 2 }
          e.currentTarget.setPointerCapture(e.pointerId)
        }}
        onPointerMove={(e) => {
          if (!centre.current) return
          const a = calc(e)
          setLive(a)
          onRotate(a, false)
        }}
        onPointerUp={(e) => {
          if (!centre.current) return
          const a = calc(e)
          centre.current = null
          setLive(null)
          onRotate(a, true)
        }}
        onDoubleClick={(e) => e.stopPropagation()}
      />
      {live != null && (
        <span className="pointer-events-none absolute left-1/2 top-[-52px] rounded bg-neutral-900 px-1.5 py-0.5 text-[10px] tabular-nums text-white" style={{ transform: `translateX(-50%) rotate(${-live}deg)` }}>
          {Math.round(live)}°
        </span>
      )}
    </>
  )
}

/** The overlay stretches every svg over its box (`.v-overlay svg`); toolbar icons keep their size. */
const ICON_STYLE: CSSProperties = { position: 'static', width: 15, height: 15 }

/** Small toolbar under a selected text box: flip it, or undo its rotation. */
function TextActions({ id, op, box, angle }: { id: string; op: Extract<EditOp, { type: 'text' | 'freetext' }>; box: CssRect; angle: number }) {
  const tr = useT()
  const rad = (angle * Math.PI) / 180
  // Below the rotated box's bounding box.
  const halfH = Math.abs((box.width / 2) * Math.sin(rad)) + Math.abs((box.height / 2) * Math.cos(rad))
  const cx = box.left + box.width / 2
  const top = box.top + box.height / 2 + halfH + 8
  const set = (patch: TextTransform) => useViewer.getState().updateOp(id, (cur) => ({ ...cur, ...patch }) as EditOp)
  const btn = 'grid size-7 place-items-center rounded-md hover:bg-neutral-100 aria-pressed:bg-brand-50 aria-pressed:text-brand-700 dark:hover:bg-neutral-800 dark:aria-pressed:bg-brand-900/40 dark:aria-pressed:text-brand-200'
  return (
    <div
      data-selection-popover
      data-text-actions
      role="toolbar"
      aria-label={tr('viewer.overlayLayer.textActions')}
      className="v-fade-in absolute z-20 flex -translate-x-1/2 items-center gap-0.5 rounded-lg border border-neutral-200 bg-white p-0.5 text-neutral-700 shadow-lg dark:border-neutral-700 dark:bg-neutral-900 dark:text-neutral-200"
      style={{ left: cx, top }}
      onPointerDown={(e) => e.stopPropagation()}
      onClick={(e) => e.stopPropagation()}
      onDoubleClick={(e) => e.stopPropagation()}
    >
      <button type="button" className={btn} aria-pressed={!!op.flip_h} aria-label={tr('viewer.overlayLayer.flipHorizontal')} title={tr('viewer.overlayLayer.flipHorizontal')} onClick={() => set({ flip_h: !op.flip_h || undefined })}>
        <FlipHorizontal2 size={15} style={ICON_STYLE} />
      </button>
      <button type="button" className={btn} aria-pressed={!!op.flip_v} aria-label={tr('viewer.overlayLayer.flipVertical')} title={tr('viewer.overlayLayer.flipVertical')} onClick={() => set({ flip_v: !op.flip_v || undefined })}>
        <FlipVertical2 size={15} style={ICON_STYLE} />
      </button>
      {!!angle && (
        <button type="button" className={btn} aria-label={tr('viewer.overlayLayer.resetRotation')} title={tr('viewer.overlayLayer.resetRotation')} onClick={() => set({ angle: undefined })}>
          <RotateCcw size={15} style={ICON_STYLE} />
        </button>
      )}
    </div>
  )
}

function Handles({ box, angle = 0, onResize, snap, keepAspect = false, cornersOnly = false }: { box: CssRect; angle?: number; onResize: (r: CssRect, commit: boolean, scaled: boolean) => void; snap: Snapper; keepAspect?: boolean; cornersOnly?: boolean }) {
  const start = useRef<{ x: number; y: number; box: CssRect; dir: string } | null>(null)
  const onDown = (dir: string) => (e: React.PointerEvent<HTMLDivElement>) => {
    e.stopPropagation()
    start.current = { x: e.clientX, y: e.clientY, box, dir }
    e.currentTarget.setPointerCapture(e.pointerId)
  }
  const compute = (e: React.PointerEvent): { r: CssRect; scaled: boolean } | null => {
    const s = start.current
    if (!s) return null
    const rad = (angle * Math.PI) / 180
    const cos = Math.cos(rad)
    const sin = Math.sin(rad)
    // The pointer moved on screen; the box edges move along the (rotated) box's own axes.
    const sx = e.clientX - s.x
    const sy = e.clientY - s.y
    const dx = sx * cos + sy * sin
    const dy = -sx * sin + sy * cos
    let { left, top, width, height } = s.box
    if (s.dir.includes('w')) {
      left += dx
      width -= dx
    }
    if (s.dir.includes('e')) width += dx
    if (s.dir.includes('n')) {
      top += dy
      height -= dy
    }
    if (s.dir.includes('s')) height += dy
    if (snap.active && !e.altKey && !angle) {
      // Box coordinates are relative to the page overlay, like the snapper's.
      if (s.dir.includes('w')) {
        const d = snap.adjust('x', [left])
        left += d
        width -= d
      }
      if (s.dir.includes('e')) width += snap.adjust('x', [left + width])
      if (s.dir.includes('n')) {
        const d = snap.adjust('y', [top])
        top += d
        height -= d
      }
      if (s.dir.includes('s')) height += snap.adjust('y', [top + height])
    }
    if (width < 4) {
      if (s.dir.includes('w')) left = s.box.left + s.box.width - 4
      width = 4
    }
    if (height < 4) {
      if (s.dir.includes('n')) top = s.box.top + s.box.height - 4
      height = 4
    }
    // Corner drags keep the proportions of images, signatures and text (Shift toggles it).
    const scaled = s.dir.length === 2 && keepAspect !== e.shiftKey && s.box.width > 0 && s.box.height > 0
    if (scaled) {
      const aspect = s.box.width / s.box.height
      if (width / height > aspect) width = height * aspect
      else height = width / aspect
      if (s.dir.includes('w')) left = s.box.left + s.box.width - width
      if (s.dir.includes('n')) top = s.box.top + s.box.height - height
    }
    if (angle) {
      // Turned about its centre: keep the opposite corner / edge where it is on screen.
      const vx = left + width / 2 - (s.box.left + s.box.width / 2)
      const vy = top + height / 2 - (s.box.top + s.box.height / 2)
      left += cos * vx - sin * vy - vx
      top += sin * vx + cos * vy - vy
    }
    return { r: { left, top, width, height }, scaled }
  }
  const onMove = (e: React.PointerEvent<HTMLDivElement>) => {
    const c = compute(e)
    if (c) onResize(c.r, false, c.scaled)
  }
  const onUp = (e: React.PointerEvent<HTMLDivElement>) => {
    const c = compute(e)
    start.current = null
    if (c) onResize(c.r, true, c.scaled)
  }
  return (
    <>
      {(cornersOnly ? ['nw', 'ne', 'se', 'sw'] : ['nw', 'n', 'ne', 'e', 'se', 's', 'sw', 'w']).map((d) => (
        <div key={d} className={clsx('v-handle', d)} data-handle={d} onPointerDown={onDown(d)} onPointerMove={onMove} onPointerUp={onUp} />
      ))}
    </>
  )
}

function OpBody({ op, geom, box, pad, id, selected }: { op: EditOp; geom: PageGeom; box: CssRect; pad: number; id: string; selected: boolean }) {
  const s = geom.scale
  // Convert PDF point to coordinates relative to the box.
  const rel = (p: PointT): PointT => {
    const c = pdfToCss(geom, p)
    return [c[0] - box.left, c[1] - box.top]
  }
  const relRect = (r: RectT): CssRect => {
    const c = pdfRectToCss(geom, r)
    return { left: c.left - box.left, top: c.top - box.top, width: c.width, height: c.height }
  }

  switch (op.type) {
    case 'highlight':
      return (
        <svg className="v-highlight-multiply">
          {op.rects.map((r, i) => {
            const c = relRect(r)
            return <rect key={i} x={c.left} y={c.top} width={c.width} height={c.height} fill={op.color} fillOpacity={Math.min(0.9, op.opacity * 0.6)} rx={1} />
          })}
        </svg>
      )
    case 'underline':
    case 'strikeout':
      return (
        <svg>
          {op.rects.map((r, i) => {
            const c = relRect(r)
            const y = op.type === 'underline' ? c.top + c.height - Math.max(1, s) : c.top + c.height / 2
            return <line key={i} x1={c.left} x2={c.left + c.width} y1={y} y2={y} stroke={op.color} strokeOpacity={op.opacity} strokeWidth={Math.max(1, s * 1.2)} />
          })}
        </svg>
      )
    case 'squiggly':
      return (
        <svg>
          {op.rects.map((r, i) => {
            const c = relRect(r)
            const y = c.top + c.height - 1
            const amp = Math.max(1.5, s * 1.5)
            let d = `M ${c.left} ${y}`
            let up = true
            for (let x = c.left + amp; x <= c.left + c.width; x += amp) {
              d += ` L ${x} ${up ? y - amp : y}`
              up = !up
            }
            return <path key={i} d={d} fill="none" stroke={op.color} strokeOpacity={op.opacity} strokeWidth={Math.max(1, s)} />
          })}
        </svg>
      )
    case 'ink':
      return (
        <svg>
          {op.paths.map((path, i) => (
            <polyline key={i} points={path.map((p) => rel(p).join(',')).join(' ')} fill="none" stroke={op.color} strokeWidth={Math.max(0.75, op.width * s)} strokeOpacity={op.opacity} strokeLinecap="round" strokeLinejoin="round" />
          ))}
        </svg>
      )
    case 'rect':
    case 'ellipse': {
      const c = relRect(op.rect)
      const sw = Math.max(0.75, op.width * s)
      return (
        <svg>
          {op.type === 'rect' ? (
            <rect x={c.left + sw / 2} y={c.top + sw / 2} width={Math.max(0, c.width - sw)} height={Math.max(0, c.height - sw)} stroke={op.stroke} fill={op.fill ?? 'none'} strokeWidth={sw} opacity={op.opacity} />
          ) : (
            <ellipse cx={c.left + c.width / 2} cy={c.top + c.height / 2} rx={Math.max(0, c.width / 2 - sw / 2)} ry={Math.max(0, c.height / 2 - sw / 2)} stroke={op.stroke} fill={op.fill ?? 'none'} strokeWidth={sw} opacity={op.opacity} />
          )}
        </svg>
      )
    }
    case 'line':
    case 'arrow': {
      const a = rel(op.from)
      const b = rel(op.to)
      const sw = Math.max(0.75, op.width * s)
      const mid = `arrow-${id}`
      return (
        <svg>
          {op.type === 'arrow' && (
            <defs>
              <marker id={mid} markerWidth="8" markerHeight="8" refX="6" refY="4" orient="auto" markerUnits="strokeWidth">
                <path d="M0,0 L8,4 L0,8 z" fill={op.stroke} />
              </marker>
            </defs>
          )}
          <line x1={a[0]} y1={a[1]} x2={b[0]} y2={b[1]} stroke={op.stroke} strokeWidth={sw} strokeLinecap="round" markerEnd={op.type === 'arrow' ? `url(#${mid})` : undefined} />
        </svg>
      )
    }
    case 'measure': {
      const pts = op.points.map(rel)
      return (
        <svg>
          <MeasureShape kind={op.kind} pts={pts} label={op.label ?? null} />
        </svg>
      )
    }
    case 'note':
      return <NoteBody op={op} id={id} selected={selected} pad={pad} />
    case 'freetext':
    case 'text':
      return <TextBody op={op} id={id} scale={s} />
    case 'replace_text':
      return <ReplaceTextBody op={op} id={id} scale={s} boxHeight={box.height} erase={op.box ? relRect(op.rect) : null} />
    case 'image':
    case 'signature':
      return (
        <img
          src={downloadUrl(op.image_file_id, true)}
          alt=""
          draggable={false}
          className={clsx('absolute inset-0 h-full w-full select-none', op.type === 'image' && op.keep_proportion === false ? 'object-fill' : 'object-contain')}
          style={op.type === 'image' && op.rotate ? { transform: `rotate(${op.rotate}deg)` } : undefined}
        />
      )
    case 'stamp':
      return <StampBody op={op} />
    case 'link':
      return <LinkBody op={op} id={id} selected={selected} />
    case 'redact':
      return (
        <>
          {op.rects.map((r, i) => (
            <div key={i} className="v-redact-pending" style={rectStyle(relRect(r))} />
          ))}
        </>
      )
    case 'erase':
      return <div className="absolute inset-0 bg-white" style={{ outline: '1px dashed rgba(220,38,38,0.6)' }} />
    default:
      return null
  }
}

/**
 * Preview of a rubber stamp. Mirrors the backend's draw_stamp layout (border widths, padding, font
 * sizes as fractions of the box) in an SVG whose viewBox is the stamp's size in PDF points.
 */
function StampBody({ op }: { op: Extract<EditOp, { type: 'stamp' }> }) {
  const w = Math.max(1, op.rect[2] - op.rect[0])
  const h = Math.max(1, op.rect[3] - op.rect[1])
  const bw = Math.max(1, Math.min(w, h) * 0.045)
  const pad = bw * 4.5
  const availW = Math.max(4, w - 2 * pad)
  const availH = Math.max(4, h - 2 * pad)
  const label = op.text.trim().toUpperCase()
  const sub = op.subtext?.trim() ?? ''
  // Helvetica-Bold averages ~0.68em per upper-case glyph and ~0.58em for mixed text.
  const size = Math.min(availH * (sub ? 0.58 : 0.8), availW / Math.max(label.length * 0.68, 0.01))
  const subSize = sub ? Math.min(availH * 0.24, size * 0.45, availW / Math.max(sub.length * 0.58, 0.01)) : 0
  const cap = 0.72
  const gap = subSize * 0.75
  const block = size * cap + (sub ? gap + subSize * cap : 0)
  const base = h / 2 - block / 2 + size * cap
  const r = Math.min(w, h)
  const inset = bw * 2.4
  return (
    <svg viewBox={`0 0 ${w} ${h}`} preserveAspectRatio="none" className="pointer-events-none absolute inset-0 h-full w-full overflow-visible" style={{ transform: op.rotate ? `rotate(${op.rotate}deg)` : undefined, opacity: op.opacity }}>
      <rect x={bw / 2} y={bw / 2} width={w - bw} height={h - bw} rx={r * 0.18} fill="none" stroke={op.color} strokeWidth={bw} />
      {w > inset * 2 && h > inset * 2 && <rect x={inset} y={inset} width={w - inset * 2} height={h - inset * 2} rx={r * 0.14} fill="none" stroke={op.color} strokeWidth={bw * 0.45} />}
      <text x={w / 2} y={base} textAnchor="middle" fill={op.color} fontSize={size} fontWeight={700} fontFamily="Helvetica, Arial, sans-serif">
        {label}
      </text>
      {sub && (
        <text x={w / 2} y={base + gap + subSize * cap} textAnchor="middle" fill={op.color} fontSize={subSize} fontWeight={700} fontFamily="Helvetica, Arial, sans-serif">
          {sub}
        </text>
      )}
    </svg>
  )
}

function NoteBody({ op, id, selected, pad }: { op: Extract<EditOp, { type: 'note' }>; id: string; selected: boolean; pad: number }) {
  const tr = useT()
  const editing = useViewer((s) => s.editingOpId === id)
  const [text, setText] = useState(op.contents)
  const [prevContents, setPrevContents] = useState(op.contents)
  if (prevContents !== op.contents) {
    setPrevContents(op.contents)
    setText(op.contents)
  }
  const open = selected || editing
  return (
    <>
      <div className="absolute grid place-items-center rounded-sm bg-yellow-300 text-yellow-900 shadow" style={{ left: pad, top: pad, width: 20, height: 20 }} title={op.contents}>
        <StickyNote size={14} />
      </div>
      {open && (
        <div className="v-fade-in absolute left-6 top-0 z-10 w-56 rounded-lg border border-yellow-300 bg-yellow-50 p-2 text-xs shadow-xl dark:border-yellow-700 dark:bg-yellow-950" onPointerDown={(e) => e.stopPropagation()} onDoubleClick={(e) => e.stopPropagation()}>
          <textarea
            autoFocus
            value={text}
            onChange={(e) => setText(e.target.value)}
            onBlur={() => {
              if (text !== op.contents) useViewer.getState().updateOp(id, { contents: text })
              useViewer.getState().setEditingOpId(null)
            }}
            placeholder={tr('viewer.overlayLayer.typeAComment')}
            className="h-20 w-full resize-none rounded border border-yellow-200 bg-white p-1 text-xs text-neutral-900 outline-none focus:border-yellow-400 dark:border-yellow-800 dark:bg-neutral-900 dark:text-neutral-100"
          />
          <div className="mt-1 flex justify-between text-[10px] text-neutral-500">
            <span>{op.author}</span>
            <button type="button" className="text-red-600 hover:underline" onClick={() => useViewer.getState().removeOp(id)}>
              {tr('common.delete')}
            </button>
          </div>
        </div>
      )}
    </>
  )
}

function TextBody({ op, id, scale }: { op: Extract<EditOp, { type: 'text' | 'freetext' }>; id: string; scale: number }) {
  const tr = useT()
  const editing = useViewer((s) => s.editingOpId === id)
  const [value, setValue] = useState(op.text)
  const [prevText, setPrevText] = useState(op.text)
  if (prevText !== op.text) {
    setPrevText(op.text)
    setValue(op.text)
  }
  const common: CSSProperties = {
    fontSize: op.font_size * scale,
    ...opFontCss(op),
    color: op.color,
    textAlign: op.align,
    lineHeight: 1.2,
    padding: 1 * scale,
  }
  if (editing) {
    return (
      <textarea
        autoFocus
        value={value}
        onChange={(e) => setValue(e.target.value)}
        onPointerDown={(e) => e.stopPropagation()}
        onKeyDown={(e) => {
          if (e.key === 'Escape') (e.target as HTMLTextAreaElement).blur()
          e.stopPropagation()
        }}
        onBlur={() => {
          const s = useViewer.getState()
          if (!value.trim()) s.removeOp(id)
          else if (value !== op.text) s.updateOp(id, { text: value })
          s.setEditingOpId(null)
        }}
        placeholder={tr('viewer.overlayLayer.type')}
        spellCheck
        className="absolute inset-0 h-full w-full resize-none overflow-hidden bg-white/90 outline-none ring-2 ring-brand-500"
        style={common}
      />
    )
  }
  const flip = op.flip_h || op.flip_v ? `scale(${op.flip_h ? -1 : 1}, ${op.flip_v ? -1 : 1})` : undefined
  return (
    <div className={clsx('absolute inset-0 overflow-hidden whitespace-pre-wrap break-words', op.type === 'freetext' && 'bg-white/70', !op.text && 'text-neutral-400')} style={{ ...common, transform: flip }}>
      {op.text || tr('viewer.overlayLayer.doubleClickToEdit')}
    </div>
  )
}

/** A pending retype of existing text: white-out box with the new text; double-click to edit it again. */
function ReplaceTextBody({ op, id, scale, boxHeight, erase }: { op: Extract<EditOp, { type: 'replace_text' }>; id: string; scale: number; boxHeight: number; erase: CssRect | null }) {
  const tr = useT()
  const editing = useViewer((s) => s.editingOpId === id)
  const fromSearch = useViewer((s) => s.sidebarOpen && s.sidebarTab === 'search' && s.replaceOpen)
  const [value, setValue] = useState(op.text)
  const [prevText, setPrevText] = useState(op.text)
  if (prevText !== op.text) {
    setPrevText(op.text)
    setValue(op.text)
  }
  const multi = op.text.includes('\n')
  const cancelled = useRef(false)
  const caret = useRef<number | null>(null)
  const areaRef = useRef<HTMLTextAreaElement>(null)
  useEffect(() => {
    if (caret.current != null && areaRef.current) {
      areaRef.current.selectionStart = areaRef.current.selectionEnd = caret.current
      caret.current = null
    }
  })
  const style: CSSProperties = {
    fontSize: (op.font_size ?? 11) * scale,
    ...opFontCss(op),
    color: op.color ?? '#000',
    textAlign: op.align ?? 'left',
    lineHeight: multi ? (op.line_height ?? 1.2) : `${boxHeight}px`,
  }
  if (editing) {
    return (
      <textarea
        ref={areaRef}
        autoFocus
        spellCheck
        aria-label={tr('viewer.overlayLayer.editReplacementText')}
        value={value}
        onChange={(e) => setValue(e.target.value)}
        onPointerDown={(e) => e.stopPropagation()}
        onKeyDown={(e) => {
          e.stopPropagation()
          if (e.key === 'Escape') {
            // cancel: drop the typing, keep the pending replacement as it was
            e.preventDefault()
            cancelled.current = true
            setValue(op.text)
            e.currentTarget.blur()
            return
          }
          if (e.key === 'Enter' && (e.ctrlKey || e.metaKey || !multi)) {
            e.preventDefault()
            e.currentTarget.blur()
            return
          }
          if (e.key === 'Enter' && !e.shiftKey) {
            // list items continue with the next marker, like the paragraph editor
            const el = e.currentTarget
            if (el.selectionStart !== el.selectionEnd) return
            const next = continueList(el.value, el.selectionStart)
            if (!next) return
            e.preventDefault()
            caret.current = next.caret
            setValue(next.value)
          }
        }}
        onBlur={() => {
          const s = useViewer.getState()
          if (!cancelled.current && value !== op.text) s.updateOp(id, { text: value })
          cancelled.current = false
          s.setEditingOpId(null)
        }}
        className="absolute inset-0 h-full min-h-full w-full resize-none overflow-hidden whitespace-pre-wrap bg-white text-black outline-none ring-2 ring-brand-500"
        style={style}
      />
    )
  }
  if (erase) {
    // the text needs more room than the erased area: white-out only that area, lay the text out over the whole box
    return (
      <>
        <div className="absolute bg-white" style={{ left: erase.left, top: erase.top, width: erase.width, height: erase.height }} aria-hidden />
        <div className={clsx('v-replace-pending grown', multi ? 'whitespace-pre-wrap break-words' : 'whitespace-pre', fromSearch && 'from-search')} style={style}>
          {op.text}
        </div>
      </>
    )
  }
  return (
    <div className={clsx('v-replace-pending', multi ? 'whitespace-pre-wrap break-words' : 'whitespace-pre', fromSearch && 'from-search')} style={style}>
      {op.text}
    </div>
  )
}

function LinkBody({ op, id, selected }: { op: Extract<EditOp, { type: 'link' }>; id: string; selected: boolean }) {
  const tr = useT()
  const editing = useViewer((s) => s.editingOpId === id)
  const empty = !op.uri && !op.target_page && !op.name && !op.file && !op.email
  const label = linkSummary(op)
  const [uri, setUri] = useState(op.uri ?? '')
  const [target, setTarget] = useState(op.target_page ? String(op.target_page) : '')
  const pageCount = useViewer((s) => s.info?.page_count ?? 1)
  const open = editing || (selected && empty)
  const commit = () => {
    const s = useViewer.getState()
    const tp = Number(target)
    s.updateOp(id, (cur) => {
      const c = cur as Extract<EditOp, { type: 'link' }>
      const { border_width, border_style, color, highlight } = c
      const next: Extract<EditOp, { type: 'link' }> = { type: 'link', page: c.page, rect: c.rect, border_width, border_style, color, highlight }
      if (c.remove_xref != null) next.remove_xref = c.remove_xref
      const u = uri.trim()
      if (u) {
        if (/^mailto:/i.test(u)) Object.assign(next, { kind: 'email', uri: u })
        else Object.assign(next, { kind: 'uri', uri: /^[a-z]+:/i.test(u) ? u : `https://${u}` })
      } else if (tp >= 1 && tp <= pageCount) Object.assign(next, { kind: 'page', target_page: Math.floor(tp), zoom_mode: c.zoom_mode })
      else if (c.kind && c.kind !== 'uri' && c.kind !== 'page') return c // other kinds are edited in the Properties panel
      return next
    })
    s.setEditingOpId(null)
    s.select(null)
  }
  return (
    <>
      <div
        className={clsx('absolute inset-0 bg-blue-500/10', op.border_width ? '' : 'border-2 border-dashed border-blue-500')}
        style={op.border_width ? { border: `${Math.max(1, op.border_width)}px ${op.border_style === 'dashed' ? 'dashed' : 'solid'} ${op.color ?? '#000000'}`, borderTopStyle: op.border_style === 'underline' ? 'none' : undefined, borderLeftStyle: op.border_style === 'underline' ? 'none' : undefined, borderRightStyle: op.border_style === 'underline' ? 'none' : undefined } : undefined}
        title={label}
      >
        {!empty && (
          <span className="absolute -top-5 left-0 flex max-w-64 items-center gap-1 truncate rounded bg-blue-600 px-1 text-[10px] text-white">
            <ExternalLink size={10} /> {label}
          </span>
        )}
      </div>
      {open && (
        <div data-selection-popover className="v-fade-in absolute left-0 top-full z-10 mt-1 w-64 rounded-lg border border-neutral-200 bg-white p-2 text-xs shadow-xl dark:border-neutral-700 dark:bg-neutral-900" onPointerDown={(e) => e.stopPropagation()} onDoubleClick={(e) => e.stopPropagation()}>
          <label className="block text-[11px] font-medium text-neutral-600 dark:text-neutral-400">URL</label>
          <input
            autoFocus
            value={uri}
            onChange={(e) => setUri(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === 'Enter') commit()
              e.stopPropagation()
            }}
            aria-label={tr('viewer.overlayLayer.linkUrl')}
            placeholder="https://example.com"
            className="mb-1.5 w-full rounded border border-neutral-300 bg-white px-1.5 py-1 text-xs outline-none focus:border-brand-500 dark:border-neutral-600 dark:bg-neutral-800"
          />
          <label className="block text-[11px] font-medium text-neutral-600 dark:text-neutral-400">{tr('viewer.overlayLayer.orGoToPage')}</label>
          <div className="flex items-center gap-1">
            <input type="number" aria-label={tr('viewer.overlayLayer.goToPage')} min={1} max={pageCount} value={target} onChange={(e) => setTarget(e.target.value)} onKeyDown={(e) => e.stopPropagation()} className="w-20 rounded border border-neutral-300 bg-white px-1.5 py-1 text-xs outline-none focus:border-brand-500 dark:border-neutral-600 dark:bg-neutral-800" />
            <span className="text-neutral-500">{tr('viewer.overlayLayer.ofPagecount', { pageCount })}</span>
            <span className="flex-1" />
            <button type="button" aria-label={tr('viewer.overlayLayer.deleteLink')} className="rounded p-1 text-red-600 hover:bg-red-50 dark:hover:bg-red-950/40" onClick={() => useViewer.getState().removeOp(id)}>
              <Trash2 size={13} />
            </button>
            <button type="button" aria-label={tr('common.done')} className="rounded bg-brand-600 p-1 text-white hover:bg-brand-700" onClick={commit}>
              <Check size={13} />
            </button>
          </div>
        </div>
      )}
    </>
  )
}
