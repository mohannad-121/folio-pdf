/**
 * Editing images that already exist in the PDF: the selection frame on the page, a live canvas
 * preview of a pending `edit_image` op, the crop box, and the controls (popover + properties).
 */
import clsx from 'clsx'
import { Crop, Download, ExternalLink, FlipHorizontal2, FlipVertical2, PenTool, RotateCcw, RotateCw, Trash2, Undo2, Upload } from 'lucide-react'
import { useEffect, useRef, useState, useSyncExternalStore, type CSSProperties } from 'react'
import { uploadFiles } from '../../lib/api'
import { imageUrl } from '../api'
import { canEditImageExternally, editImageExternally } from '../desktop'
import { cssRectToPdf, pdfRectToCss, type CssRect, type PageGeom } from '../coords'
import { editedImageRect, imageFilterCss, newId, newImageEdit, sameRect, type EditImageOp } from '../ops'
import { useViewer } from '../store'
import type { PageImage, QuarterTurn, RectT } from '../types'
import { translate, useT } from '../../lib/i18n'

// ---- image loading -----------------------------------------------------------------------------

const imageCache = new Map<string, Promise<HTMLImageElement>>()

function loadImage(url: string): Promise<HTMLImageElement> {
  let p = imageCache.get(url)
  if (!p) {
    p = new Promise((resolve, reject) => {
      // Drawn into a canvas that is never read back, so no CORS mode is needed.
      const img = new Image()
      img.onload = () => resolve(img)
      img.onerror = () => {
        imageCache.delete(url)
        reject(new Error(translate('viewer.imageEditor.couldNotLoadTheImage')))
      }
      img.src = url
    })
    imageCache.set(url, p)
  }
  return p
}

function useImage(url: string | null): HTMLImageElement | null {
  const [state, setState] = useState<{ url: string; img: HTMLImageElement } | null>(null)
  useEffect(() => {
    if (!url) return
    let alive = true
    loadImage(url)
      .then((img) => alive && setState({ url, img }))
      .catch(() => undefined)
    return () => {
      alive = false
    }
  }, [url])
  return state && state.url === url ? state.img : null
}

/** The pending edit of one placement of an image (`bbox` tells copies of the same image apart). */
export function useImageEdit(page: number, xref: number, bbox: RectT): EditImageOp | null {
  return useViewer((s) => {
    const p = s.ops.find((x) => x.op.type === 'edit_image' && x.op.xref === xref && x.op.page === page && sameRect(x.op.bbox, bbox))
    return p?.op.type === 'edit_image' ? p.op : null
  })
}

// The placement being cropped: its preview shows the untransformed original, which is what the crop
// rectangle is relative to (the server crops first, then flips and turns).
let croppingKey: string | null = null
const croppingListeners = new Set<() => void>()
function setCropping(key: string | null) {
  croppingKey = key
  croppingListeners.forEach((l) => l())
}
function useCroppingKey(): string | null {
  return useSyncExternalStore(
    (l) => {
      croppingListeners.add(l)
      return () => croppingListeners.delete(l)
    },
    () => croppingKey,
  )
}
const placementKey = (page: number, xref: number, bbox: RectT) => `${page}:${xref}:${bbox.map((v) => v.toFixed(1)).join(',')}`

/**
 * Colour of the page around `r` (CSS px inside the page box), sampled from the rendered page canvas:
 * the original image is hidden under that colour instead of plain white while an edit is pending.
 */
function pageColorAround(el: HTMLElement | null, r: CssRect): string {
  const canvas = el?.closest('.v-page')?.querySelector('canvas')
  if (!canvas || !canvas.clientWidth) return '#ffffff'
  try {
    const ctx = canvas.getContext('2d', { willReadFrequently: true })
    if (!ctx) return '#ffffff'
    const k = canvas.width / canvas.clientWidth
    const pts: [number, number][] = []
    const out = 3
    for (const t of [0.2, 0.5, 0.8]) {
      pts.push([r.left + r.width * t, r.top - out], [r.left + r.width * t, r.top + r.height + out])
      pts.push([r.left - out, r.top + r.height * t], [r.left + r.width + out, r.top + r.height * t])
    }
    const counts = new Map<string, number>()
    for (const [x, y] of pts) {
      const px = Math.round(x * k)
      const py = Math.round(y * k)
      if (px < 0 || py < 0 || px >= canvas.width || py >= canvas.height) continue
      const d = ctx.getImageData(px, py, 1, 1).data
      const key = `rgb(${d[0]}, ${d[1]}, ${d[2]})`
      counts.set(key, (counts.get(key) ?? 0) + 1)
    }
    let best = '#ffffff'
    let n = 0
    for (const [c, m] of counts) if (m > n) [best, n] = [c, m]
    return best
  } catch {
    return '#ffffff'
  }
}

// ---- preview -----------------------------------------------------------------------------------

/**
 * Canvas preview of a pending image edit, drawn exactly like the backend does it: crop (relative to
 * the displayed image), flips, then the clockwise turn; tone via the same CSS filter factors.
 */
export function ImageEditPreview({ op, geom }: { op: EditImageOp; geom: PageGeom }) {
  const fileId = useViewer((s) => s.fileId)
  const password = useViewer((s) => s.password)
  const img = useImage(fileId ? imageUrl(fileId, op.page, op.xref, { password }) : null)
  const canvasRef = useRef<HTMLCanvasElement>(null)
  const coverRef = useRef<HTMLDivElement>(null)
  const target = pdfRectToCss(geom, editedImageRect(op))
  const cover = pdfRectToCss(geom, op.bbox)
  const cropping = useCroppingKey() === placementKey(op.page, op.xref, op.bbox)
  const [bg, setBg] = useState('#ffffff')
  const { left: cl, top: ct, width: cw0, height: ch0 } = cover
  useEffect(() => {
    // after the page canvas has painted
    const id = requestAnimationFrame(() => setBg(pageColorAround(coverRef.current, { left: cl, top: ct, width: cw0, height: ch0 })))
    return () => cancelAnimationFrame(id)
  }, [cl, ct, cw0, ch0, geom.scale])

  useEffect(() => {
    const canvas = canvasRef.current
    if (!canvas || !img) return
    const dpr = Math.min(2, window.devicePixelRatio || 1)
    const cw = Math.max(1, Math.round(target.width * dpr))
    const ch = Math.max(1, Math.round(target.height * dpr))
    canvas.width = cw
    canvas.height = ch
    const ctx = canvas.getContext('2d')
    if (!ctx) return
    const W = img.naturalWidth
    const H = img.naturalHeight
    const [cx0, cy0, cx1, cy1] = op.crop ?? [0, 0, 1, 1]
    const sx = cx0 * W
    const sy = cy0 * H
    const sw = Math.max(1, (cx1 - cx0) * W)
    const sh = Math.max(1, (cy1 - cy0) * H)
    const turn = (op.rotate + geom.rotation) % 360
    const quarter = turn === 90 || turn === 270
    // size of the (cropped, flipped) image before turning, in canvas pixels
    const dw = quarter ? ch : cw
    const dh = quarter ? cw : ch
    ctx.clearRect(0, 0, cw, ch)
    ctx.save()
    ctx.translate(cw / 2, ch / 2)
    ctx.rotate((turn * Math.PI) / 180)
    ctx.scale(op.flip_h ? -1 : 1, op.flip_v ? -1 : 1)
    ctx.drawImage(img, sx, sy, sw, sh, -dw / 2, -dh / 2, dw, dh)
    ctx.restore()
  }, [img, op.crop, op.rotate, op.flip_h, op.flip_v, geom.rotation, target.width, target.height, cropping])

  return (
    <>
      {/* hides the original while the edit is pending */}
      <div ref={coverRef} className="pointer-events-none absolute" style={{ ...rectStyle(cover), background: bg }} />
      {cropping && img ? (
        <img className="v-image-preview" style={{ ...rectStyle(cover), filter: imageFilterCss(op) }} src={img.src} alt="" aria-hidden draggable={false} />
      ) : (
        <div className="v-image-preview" style={rectStyle(target)} aria-hidden>
          <canvas ref={canvasRef} style={{ filter: imageFilterCss(op) }} />
        </div>
      )}
    </>
  )
}

// ---- frame + crop on the page -----------------------------------------------------------------

export function ExistingImageFrame({
  im,
  page,
  geom,
  selected,
  deleted,
  replaced,
}: {
  im: PageImage
  page: number
  geom: PageGeom
  selected: boolean
  deleted: boolean
  replaced: boolean
}) {
  const tr = useT()
  const [cropping, setCroppingState] = useState(false)
  if (cropping && !selected) setCroppingState(false) // deselecting ends a crop
  const key = placementKey(page, im.xref, im.bbox)
  const setCroppingOn = (on: boolean) => {
    setCroppingState(on)
    setCropping(on ? key : null)
  }
  useEffect(() => {
    if (!cropping || !selected) return
    return () => {
      if (croppingKey === key) setCropping(null)
    }
  }, [cropping, selected, key])
  const edit = useImageEdit(page, im.xref, im.bbox)
  const [draft, setDraft] = useState<CssRect | null>(null)
  const shown = pdfRectToCss(geom, edit ? editedImageRect(edit) : im.bbox)
  const css = draft ?? shown
  const select = () => useViewer.getState().select({ kind: 'image', xref: im.xref, page })
  const resizeTo = (r: CssRect, live: boolean) => {
    useViewer.getState().upsertImageEdit(page, im.xref, im.bbox, { rect: roundPdf(cssRectToPdf(geom, r)) }, live)
  }
  const onKeyResize = (e: React.KeyboardEvent) => {
    // Alt+arrows resize from the bottom-right corner (Shift: 10 pt steps)
    const d = e.shiftKey ? 10 : 1
    const deltas: Record<string, [number, number]> = { ArrowLeft: [-d, 0], ArrowRight: [d, 0], ArrowUp: [0, -d], ArrowDown: [0, d] }
    const mv = deltas[e.key]
    if (!mv || !e.altKey) return false
    e.preventDefault()
    const s = geom.scale
    resizeTo({ ...shown, width: Math.max(8, shown.width + mv[0] * s), height: Math.max(8, shown.height + mv[1] * s) }, false)
    return true
  }
  return (
    <>
      <div
        role="button"
        tabIndex={0}
        aria-label={tr('viewer.imageEditor.imageWidthHeightValue', { width: im.width, height: im.height, value: selected ? tr('viewer.imageEditor.selectedAltArrowKeysResize') : '' })}
        aria-pressed={selected}
        className={clsx('v-image-frame', selected && 'selected', deleted && 'v-annot-outline deleted')}
        style={rectStyle(css)}
        title={tr('viewer.imageEditor.imageWidthHeight', { width: im.width, height: im.height })}
        onPointerDown={(e) => e.stopPropagation()}
        onClick={(e) => {
          e.stopPropagation()
          select()
        }}
        onDoubleClick={(e) => {
          e.stopPropagation()
          select()
          if (!deleted) setCroppingOn(true)
        }}
        onKeyDown={(e) => {
          if (selected && !deleted && onKeyResize(e)) return
          if (e.key === 'Enter' || e.key === ' ') {
            e.preventDefault()
            select()
          }
        }}
      >
        {replaced && <span className="absolute left-1 top-1 rounded bg-violet-600 px-1 text-[10px] text-white">{tr('viewer.imageEditor.replaced')}</span>}
        {selected && !cropping && !deleted && <ResizeHandles box={shown} onDraft={setDraft} onCommit={(r) => resizeTo(r, false)} />}
      </div>
      {selected && cropping && <CropBox im={im} page={page} geom={geom} onDone={() => setCroppingOn(false)} />}
      {selected && !cropping && !deleted && (
        <div
          data-selection-popover
          className="v-fade-in absolute z-20 w-64 max-w-[calc(100vw-2rem)] rounded-lg border border-neutral-200 bg-white p-2 text-xs shadow-xl dark:border-neutral-700 dark:bg-neutral-900"
          style={{ left: Math.max(0, css.left), top: css.top + css.height + 6 }}
          onPointerDown={(e) => e.stopPropagation()}
          onClick={(e) => e.stopPropagation()}
          onDoubleClick={(e) => e.stopPropagation()}
          onKeyDown={(e) => e.stopPropagation()}
        >
          <ImageEditControls im={im} page={page} onCrop={() => setCroppingOn(true)} compact />
        </div>
      )}
    </>
  )
}

function roundPdf(r: RectT): RectT {
  return r.map((v) => Math.round(v * 100) / 100) as RectT
}

/** Resize handles of an existing image: corners keep the aspect ratio (Shift frees it). */
function ResizeHandles({ box, onDraft, onCommit }: { box: CssRect; onDraft: (r: CssRect | null) => void; onCommit: (r: CssRect) => void }) {
  const start = useRef<{ x: number; y: number; dir: string } | null>(null)
  const compute = (e: React.PointerEvent): CssRect | null => {
    const s = start.current
    if (!s) return null
    const dx = e.clientX - s.x
    const dy = e.clientY - s.y
    let { left, top, width, height } = box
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
    width = Math.max(8, width)
    height = Math.max(8, height)
    if (s.dir.length === 2 && !e.shiftKey && box.width > 0 && box.height > 0) {
      const aspect = box.width / box.height
      if (width / height > aspect) width = height * aspect
      else height = width / aspect
    }
    if (s.dir.includes('w')) left = box.left + box.width - width
    if (s.dir.includes('n')) top = box.top + box.height - height
    return { left, top, width, height }
  }
  const down = (dir: string) => (e: React.PointerEvent<HTMLSpanElement>) => {
    e.stopPropagation()
    e.preventDefault()
    start.current = { x: e.clientX, y: e.clientY, dir }
    e.currentTarget.setPointerCapture(e.pointerId)
  }
  const move = (e: React.PointerEvent) => {
    const r = compute(e)
    if (r) onDraft({ left: r.left, top: r.top, width: r.width, height: r.height })
  }
  const up = (e: React.PointerEvent) => {
    const r = compute(e)
    start.current = null
    onDraft(null)
    if (r && (Math.abs(r.width - box.width) > 0.5 || Math.abs(r.height - box.height) > 0.5 || Math.abs(r.left - box.left) > 0.5 || Math.abs(r.top - box.top) > 0.5)) onCommit(r)
  }
  return (
    <>
      {['nw', 'ne', 'sw', 'se', 'n', 's', 'e', 'w'].map((d) => (
        <span key={d} className={clsx('v-handle', d)} style={{ pointerEvents: 'auto', cursor: `${d}-resize` }} aria-hidden onPointerDown={down(d)} onPointerMove={move} onPointerUp={up} onClick={(e) => e.stopPropagation()} />
      ))}
    </>
  )
}

const MIN_CROP = 0.02

function CropBox({ im, page, geom, onDone }: { im: PageImage; page: number; geom: PageGeom; onDone: () => void }) {
  const tr = useT()
  const edit = useImageEdit(page, im.xref, im.bbox)
  const frame = pdfRectToCss(geom, im.bbox)
  const [crop, setCrop] = useState<RectT>(edit?.crop ?? [0, 0, 1, 1])
  const drag = useRef<{ x: number; y: number; start: RectT; dir: string } | null>(null)
  const boxRef = useRef<HTMLDivElement>(null)

  useEffect(() => boxRef.current?.focus(), [])

  // crop (relative to the displayed bbox, PDF space) <-> CSS rect inside the frame
  const [bx0, by0, bx1, by1] = im.bbox
  const bw = bx1 - bx0
  const bh = by1 - by0
  const cropCss = (c: RectT): CssRect => {
    const r = pdfRectToCss(geom, [bx0 + c[0] * bw, by0 + c[1] * bh, bx0 + c[2] * bw, by0 + c[3] * bh])
    return { left: r.left - frame.left, top: r.top - frame.top, width: r.width, height: r.height }
  }
  const cssToCrop = (r: CssRect): RectT => {
    const p = cssRectToPdf(geom, { left: r.left + frame.left, top: r.top + frame.top, width: r.width, height: r.height })
    const clamp = (v: number) => Math.min(1, Math.max(0, v))
    return [clamp((p[0] - bx0) / bw), clamp((p[1] - by0) / bh), clamp((p[2] - bx0) / bw), clamp((p[3] - by0) / bh)]
  }

  const apply = () => {
    const full = crop[0] <= 0.001 && crop[1] <= 0.001 && crop[2] >= 0.999 && crop[3] >= 0.999
    const rounded = crop.map((v) => Math.round(v * 10000) / 10000) as RectT
    // a new crop changes the footprint: drop an earlier resize
    useViewer.getState().upsertImageEdit(page, im.xref, im.bbox, { crop: full ? undefined : rounded, rect: undefined })
    onDone()
  }

  const onDown = (dir: string) => (e: React.PointerEvent) => {
    e.stopPropagation()
    e.preventDefault()
    drag.current = { x: e.clientX, y: e.clientY, start: crop, dir }
    ;(e.currentTarget as HTMLElement).setPointerCapture(e.pointerId)
  }
  const onMove = (e: React.PointerEvent) => {
    const d = drag.current
    if (!d) return
    const dx = e.clientX - d.x
    const dy = e.clientY - d.y
    const s = cropCss(d.start)
    let { left, top, width, height } = s
    if (d.dir === 'move') {
      left = Math.min(Math.max(0, left + dx), frame.width - width)
      top = Math.min(Math.max(0, top + dy), frame.height - height)
    } else {
      if (d.dir.includes('w')) {
        const nl = Math.min(Math.max(0, left + dx), left + width - frame.width * MIN_CROP)
        width += left - nl
        left = nl
      }
      if (d.dir.includes('e')) width = Math.min(Math.max(frame.width * MIN_CROP, width + dx), frame.width - left)
      if (d.dir.includes('n')) {
        const nt = Math.min(Math.max(0, top + dy), top + height - frame.height * MIN_CROP)
        height += top - nt
        top = nt
      }
      if (d.dir.includes('s')) height = Math.min(Math.max(frame.height * MIN_CROP, height + dy), frame.height - top)
    }
    setCrop(cssToCrop({ left, top, width, height }))
  }
  const onUp = () => {
    drag.current = null
  }
  const onKey = (e: React.KeyboardEvent) => {
    e.stopPropagation()
    if (e.key === 'Enter') {
      e.preventDefault()
      apply()
      return
    }
    if (e.key === 'Escape') {
      e.preventDefault()
      onDone()
      return
    }
    const step = e.shiftKey ? 0.05 : 0.01
    const moves: Record<string, [number, number]> = { ArrowLeft: [-step, 0], ArrowRight: [step, 0], ArrowUp: [0, -step], ArrowDown: [0, step] }
    const mv = moves[e.key]
    if (!mv) return
    e.preventDefault()
    // move in on-screen directions: convert through CSS space
    const c = cropCss(crop)
    const nc = { ...c, left: Math.min(Math.max(0, c.left + mv[0] * frame.width), frame.width - c.width), top: Math.min(Math.max(0, c.top + mv[1] * frame.height), frame.height - c.height) }
    setCrop(cssToCrop(nc))
  }

  const box = cropCss(crop)
  return (
    <div className="absolute z-20" style={rectStyle(frame)} onPointerDown={(e) => e.stopPropagation()} onClick={(e) => e.stopPropagation()}>
      <div className="absolute inset-0 overflow-hidden">
        <div
          ref={boxRef}
          tabIndex={0}
          role="group"
          aria-label={tr('viewer.imageEditor.cropAreaDragOrUse')}
          className="v-crop-box"
          style={rectStyle(box)}
          onPointerDown={onDown('move')}
          onPointerMove={onMove}
          onPointerUp={onUp}
          onKeyDown={onKey}
        >
          {['nw', 'n', 'ne', 'e', 'se', 's', 'sw', 'w'].map((d) => (
            <div key={d} className={clsx('v-handle', d)} onPointerDown={onDown(d)} onPointerMove={onMove} onPointerUp={onUp} />
          ))}
        </div>
      </div>
      <div data-selection-popover className="v-fade-in absolute left-0 top-full z-20 mt-1.5 flex items-center gap-1 rounded-lg border border-neutral-200 bg-white p-1 text-xs shadow-xl dark:border-neutral-700 dark:bg-neutral-900">
        <span className="px-1 font-medium text-neutral-600 dark:text-neutral-300">{tr('viewer.imageEditor.crop')}</span>
        <button type="button" className="rounded-md px-2 py-1 text-neutral-600 hover:bg-neutral-100 dark:text-neutral-300 dark:hover:bg-neutral-800" onClick={() => setCrop([0, 0, 1, 1])}>
          {tr('common.reset')}
        </button>
        <button type="button" className="rounded-md px-2 py-1 text-neutral-600 hover:bg-neutral-100 dark:text-neutral-300 dark:hover:bg-neutral-800" onClick={onDone}>
          {tr('common.cancel')}
        </button>
        <button type="button" className="rounded-md bg-brand-600 px-2 py-1 font-medium text-white hover:bg-brand-700" onClick={apply}>
          {tr('common.apply')}
        </button>
      </div>
    </div>
  )
}

// ---- controls ----------------------------------------------------------------------------------

const toolBtn = 'grid h-7 w-7 shrink-0 place-items-center rounded-md text-neutral-600 hover:bg-neutral-100 hover:text-neutral-900 disabled:opacity-40 dark:text-neutral-300 dark:hover:bg-neutral-800 dark:hover:text-white'
const toolBtnOn = 'bg-brand-100 text-brand-700 dark:bg-brand-900/60 dark:text-brand-200'

/** Crop / turn / flip / tone / replace / download for an existing image (popover and properties). */
export function ImageEditControls({ im, page, onCrop, compact = false }: { im: Pick<PageImage, 'xref' | 'bbox'>; page: number; onCrop?: () => void; compact?: boolean }) {
  const tr = useT()
  const fileId = useViewer((s) => s.fileId)
  const password = useViewer((s) => s.password)
  const edit = useImageEdit(page, im.xref, im.bbox)
  const cur = edit ?? newImageEdit(page, im.xref, im.bbox)
  const fileRef = useRef<HTMLInputElement>(null)
  const gesture = useRef(false)

  const set = (patch: Partial<EditImageOp>, live = false) => {
    useViewer.getState().upsertImageEdit(page, im.xref, im.bbox, patch, live && gesture.current)
    gesture.current = live
  }
  const endGesture = () => {
    gesture.current = false
  }
  const turn = (d: number) => {
    const rotate = ((((cur.rotate + d) % 360) + 360) % 360) as QuarterTurn
    if (!cur.rect) return set({ rotate })
    // a resized image turns about its centre
    const [x0, y0, x1, y1] = cur.rect
    const cx = (x0 + x1) / 2
    const cy = (y0 + y1) / 2
    const hw = (y1 - y0) / 2
    const hh = (x1 - x0) / 2
    set({ rotate, rect: roundPdf([cx - hw, cy - hh, cx + hw, cy + hh]) })
  }

  const onReplace = async (f: File | undefined, message = 'Image will be replaced on save') => {
    if (!f) return
    try {
      const [out] = await uploadFiles([f])
      // a replacement supersedes pending edits of the old picture (read the store after the upload)
      const s = useViewer.getState()
      const next = s.ops.filter((p) => !((p.op.type === 'edit_image' || p.op.type === 'replace_image') && p.op.xref === im.xref))
      s.commitOps([...next, { id: newId(), op: { type: 'replace_image', page, xref: im.xref, image_file_id: out.file_id } }])
      s.notify('success', message)
    } catch (e) {
      useViewer.getState().notify('error', (e as Error).message)
    }
  }

  // Desktop only: open the picture in the system's image editor; every save there replaces it here.
  const external = useRef<(() => void) | null>(null)
  const [editingOutside, setEditingOutside] = useState(false)
  useEffect(() => () => external.current?.(), [])
  const editOutside = async () => {
    if (!fileId) return
    external.current?.()
    external.current = null
    try {
      const stop = await editImageExternally(
        fileId,
        page,
        im.xref,
        (bytes) => {
          const copy = new Uint8Array(bytes)
          void onReplace(new File([copy], `image-p${page}-${im.xref}.png`, { type: 'image/png' }), 'Edited image will replace the original on save')
        },
        password || undefined,
      )
      external.current = stop
      setEditingOutside(!!stop)
      if (stop) useViewer.getState().notify('info', 'Edit the image in your app and save it: AM PDF Editor picks up every save.')
    } catch (e) {
      setEditingOutside(false)
      useViewer.getState().notify('error', (e as Error).message)
    }
  }

  const slider = (label: string, key: 'brightness' | 'contrast' | 'grayscale', min: number, max: number, fmt: (v: number) => string) => (
    <label className="flex items-center gap-2 text-[11px] text-neutral-600 dark:text-neutral-400">
      <span className="w-16 shrink-0">{label}</span>
      <input
        type="range"
        min={min}
        max={max}
        step={0.05}
        value={cur[key]}
        onChange={(e) => set({ [key]: Number(e.target.value) }, true)}
        onPointerUp={endGesture}
        onKeyUp={endGesture}
        onBlur={endGesture}
        onDoubleClick={() => set({ [key]: key === 'grayscale' ? 0 : 1 })}
        className="min-w-0 flex-1 accent-brand-600"
        aria-label={label}
      />
      <span className="w-9 shrink-0 text-right tabular-nums">{fmt(cur[key])}</span>
    </label>
  )

  return (
    <div className="space-y-2">
      <div className="flex flex-wrap items-center gap-0.5" role="toolbar" aria-label={tr('viewer.imageEditor.imageTools')}>
        {onCrop && (
          <button type="button" className={clsx(toolBtn, cur.crop && toolBtnOn)} aria-label={tr('viewer.imageEditor.crop')} title={tr('viewer.imageEditor.cropOrDoubleClickThe')} onClick={onCrop}>
            <Crop size={15} />
          </button>
        )}
        <button type="button" className={toolBtn} aria-label={tr('common.rotateLeft')} title={tr('common.rotateLeft')} onClick={() => turn(-90)}>
          <RotateCcw size={15} />
        </button>
        <button type="button" className={toolBtn} aria-label={tr('common.rotateRight')} title={tr('common.rotateRight')} onClick={() => turn(90)}>
          <RotateCw size={15} />
        </button>
        <button type="button" className={clsx(toolBtn, cur.flip_h && toolBtnOn)} aria-label={tr('viewer.imageEditor.flipHorizontally')} aria-pressed={cur.flip_h} title={tr('viewer.imageEditor.flipHorizontally')} onClick={() => set({ flip_h: !cur.flip_h })}>
          <FlipHorizontal2 size={15} />
        </button>
        <button type="button" className={clsx(toolBtn, cur.flip_v && toolBtnOn)} aria-label={tr('viewer.imageEditor.flipVertically')} aria-pressed={cur.flip_v} title={tr('viewer.imageEditor.flipVertically')} onClick={() => set({ flip_v: !cur.flip_v })}>
          <FlipVertical2 size={15} />
        </button>
        <button type="button" className={toolBtn} aria-label={tr('viewer.imageEditor.resetImageEdits')} title={tr('viewer.imageEditor.resetEdits')} disabled={!edit} onClick={() => set({ crop: undefined, rect: undefined, rotate: 0, flip_h: false, flip_v: false, brightness: 1, contrast: 1, grayscale: 0 })}>
          <Undo2 size={15} />
        </button>
        <span className="flex-1" />
        <span className="tabular-nums text-[10px] text-neutral-400">{cur.rotate ? `${cur.rotate}°` : ''}</span>
      </div>
      {slider(tr('viewer.imageEditor.brightness'), 'brightness', 0, 2, (v) => `${Math.round(v * 100)}%`)}
      {slider(tr('viewer.imageEditor.contrast'), 'contrast', 0, 2, (v) => `${Math.round(v * 100)}%`)}
      {slider(tr('viewer.imageEditor.grayscale'), 'grayscale', 0, 1, (v) => `${Math.round(v * 100)}%`)}
      <div className={clsx('flex flex-wrap gap-1 border-t border-neutral-100 pt-2 dark:border-neutral-800', compact && 'text-[11px]')}>
        <input ref={fileRef} type="file" accept="image/*" className="hidden" onChange={(e) => void onReplace(e.target.files?.[0]).then(() => (e.target.value = ''))} />
        <button type="button" className="inline-flex items-center gap-1 rounded-md px-1.5 py-1 text-neutral-700 hover:bg-neutral-100 dark:text-neutral-200 dark:hover:bg-neutral-800" onClick={() => fileRef.current?.click()}>
          <Upload size={13} /> {tr('viewer.imageEditor.replaceWithFile')}
        </button>
        {fileId && canEditImageExternally() && (
          <button type="button" className={clsx('inline-flex items-center gap-1 rounded-md px-1.5 py-1 text-neutral-700 hover:bg-neutral-100 dark:text-neutral-200 dark:hover:bg-neutral-800', editingOutside && toolBtnOn)} onClick={() => void editOutside()} title={tr('viewer.imageEditor.openInYourImageEditor')}>
            <PenTool size={13} /> {tr('viewer.imageEditor.editInExternalApp')}
          </button>
        )}
        {fileId && (
          <>
            <a className="inline-flex items-center gap-1 rounded-md px-1.5 py-1 text-neutral-700 hover:bg-neutral-100 dark:text-neutral-200 dark:hover:bg-neutral-800" href={imageUrl(fileId, page, im.xref, { original: true, password })} download>
              <Download size={13} /> {tr('viewer.imageEditor.exportImage')}
            </a>
            <a className="inline-flex items-center gap-1 rounded-md px-1.5 py-1 text-neutral-700 hover:bg-neutral-100 dark:text-neutral-200 dark:hover:bg-neutral-800" href={imageUrl(fileId, page, im.xref, { password })} target="_blank" rel="noopener noreferrer">
              <ExternalLink size={13} /> {tr('viewer.imageEditor.newTab')}
            </a>
          </>
        )}
        <button type="button" className="inline-flex items-center gap-1 rounded-md px-1.5 py-1 text-red-600 hover:bg-red-50 dark:text-red-400 dark:hover:bg-red-950/40" onClick={() => useViewer.getState().addOp({ type: 'delete_image', page, xref: im.xref }, false)}>
          <Trash2 size={13} /> {tr('common.delete')}
        </button>
      </div>
    </div>
  )
}

function rectStyle(r: CssRect): CSSProperties {
  return { left: r.left, top: r.top, width: r.width, height: r.height }
}
