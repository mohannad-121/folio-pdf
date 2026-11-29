/**
 * Snapshot tool: drag a rectangle on the page and that area is rendered with pdf.js at the chosen
 * resolution (72 / 150 / 300 dpi) and copied to the clipboard as a PNG (falls back to a download where
 * the browser does not allow writing images). The bar under the area also saves it as a PNG file or
 * turns it into a new PDF (images-to-pdf) opened in its own tab.
 */
import clsx from 'clsx'
import { Camera, Copy, Download, FilePlus2, Loader2, X } from 'lucide-react'
import { useEffect, useRef, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { runTool, uploadFiles } from '../../lib/api'
import { cssRectToPdf, pdfRectToCss, type CssRect, type PageGeom } from '../coords'
import { AnnotationMode, getPage, optionalContentConfigFor } from '../pdfjs'
import { openStoredInTabs } from '../serviceActions'
import { useViewer, type SnapshotDpi } from '../store'
import type { PointT, RectT } from '../types'
import { translate, useT } from '../../lib/i18n'

const DPIS: SnapshotDpi[] = [72, 150, 300]
const MAX_PIXELS = 40_000_000

/** Render `rect` (displayed page points) of a page to a PNG blob at `dpi`. */
export async function renderSnapshot(page: number, rect: RectT, dpi: number): Promise<Blob> {
  const s = useViewer.getState()
  if (!s.doc) throw new Error(translate('viewer.snapshotLayer.noDocumentIsOpen'))
  const pdfPage = await getPage(s.doc, page)
  let scale = dpi / 72
  const w = rect[2] - rect[0]
  const h = rect[3] - rect[1]
  if (w * h * scale * scale > MAX_PIXELS) scale = Math.sqrt(MAX_PIXELS / (w * h))
  const vp = pdfPage.getViewport({ scale, rotation: pdfPage.rotate })
  const canvas = document.createElement('canvas')
  canvas.width = Math.max(1, Math.round(w * scale))
  canvas.height = Math.max(1, Math.round(h * scale))
  const ctx = canvas.getContext('2d')
  if (!ctx) throw new Error(translate('viewer.snapshotLayer.canvasIsNotAvailable'))
  ctx.fillStyle = '#ffffff'
  ctx.fillRect(0, 0, canvas.width, canvas.height)
  const optionalContentConfigPromise = optionalContentConfigFor(pdfPage, s.layerVisibility)
  await pdfPage.render({
    canvas,
    viewport: vp,
    transform: [1, 0, 0, 1, -rect[0] * scale, -rect[1] * scale],
    annotationMode: AnnotationMode.ENABLE,
    background: 'rgba(255,255,255,1)',
    ...(optionalContentConfigPromise ? { optionalContentConfigPromise } : {}),
  }).promise
  return new Promise<Blob>((resolve, reject) => canvas.toBlob((b) => (b ? resolve(b) : reject(new Error(translate('viewer.snapshotLayer.couldNotEncodeTheImage')))), 'image/png'))
}

function fileName(page: number): string {
  const base = (useViewer.getState().info?.file.name ?? 'document').replace(/\.pdf$/i, '')
  return `${base}-p${page}-snapshot.png`
}

function download(blob: Blob, name: string): void {
  const url = URL.createObjectURL(blob)
  const a = document.createElement('a')
  a.href = url
  a.download = name
  document.body.appendChild(a)
  a.click()
  a.remove()
  setTimeout(() => URL.revokeObjectURL(url), 4000)
}

/** Copy a PNG to the clipboard; false when the browser refuses (the caller then offers a download). */
async function copyPng(blob: Promise<Blob>): Promise<boolean> {
  try {
    if (typeof ClipboardItem === 'undefined' || !navigator.clipboard?.write) return false
    // a promise keeps the user activation alive in Safari while the page renders
    await navigator.clipboard.write([new ClipboardItem({ 'image/png': blob })])
    return true
  } catch {
    return false
  }
}

export default function SnapshotLayer({ page, geom, cssW, cssH }: { page: number; geom: PageGeom; cssW: number; cssH: number }) {
  const t = useT()
  const dpi = useViewer((s) => s.snapshotDpi)
  const ref = useRef<HTMLDivElement>(null)
  const [drag, setDrag] = useState<{ start: PointT; cur: PointT } | null>(null)
  const [shot, setShot] = useState<RectT | null>(null)
  const [busy, setBusy] = useState<string | null>(null)
  const navigate = useNavigate()

  useEffect(() => {
    if (!shot) return
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') setShot(null)
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [shot])

  const local = (e: React.PointerEvent): PointT => {
    const r = ref.current!.getBoundingClientRect()
    return [Math.max(0, Math.min(cssW, e.clientX - r.left)), Math.max(0, Math.min(cssH, e.clientY - r.top))]
  }
  const cssRect = (a: PointT, b: PointT): CssRect => ({ left: Math.min(a[0], b[0]), top: Math.min(a[1], b[1]), width: Math.abs(a[0] - b[0]), height: Math.abs(a[1] - b[1]) })

  const copy = async (rect: RectT) => {
    const s = useViewer.getState()
    setBusy('copy')
    const blob = renderSnapshot(page, rect, s.snapshotDpi)
    const ok = await copyPng(blob)
    try {
      const b = await blob
      if (ok) s.notify('success', `Snapshot copied (${s.snapshotDpi} dpi)`)
      else {
        download(b, fileName(page))
        s.notify('info', 'The browser does not allow copying images here; the snapshot was downloaded instead')
      }
    } catch (e) {
      s.notify('error', `Snapshot failed: ${(e as Error).message}`)
    } finally {
      setBusy(null)
    }
  }
  const save = async () => {
    if (!shot) return
    setBusy('save')
    try {
      download(await renderSnapshot(page, shot, useViewer.getState().snapshotDpi), fileName(page))
    } catch (e) {
      useViewer.getState().notify('error', `Snapshot failed: ${(e as Error).message}`)
    } finally {
      setBusy(null)
    }
  }
  const toPdf = async () => {
    if (!shot) return
    setBusy('pdf')
    try {
      const blob = await renderSnapshot(page, shot, useViewer.getState().snapshotDpi)
      const [img] = await uploadFiles([new File([blob], fileName(page), { type: 'image/png' })])
      const res = await runTool('/api/convert/images-to-pdf', { file_ids: [img.file_id], page_size: 'fit' })
      const out = res.outputs?.[0]
      if (!out) throw new Error(t('viewer.snapshotLayer.noPdfWasCreated'))
      openStoredInTabs(navigate, [out])
      setShot(null)
    } catch (e) {
      useViewer.getState().notify('error', `Could not create the PDF: ${(e as Error).message}`)
    } finally {
      setBusy(null)
    }
  }

  const shotCss = shot ? pdfRectToCss(geom, shot) : null
  const live = drag ? cssRect(drag.start, drag.cur) : null
  const barBelow = shotCss ? shotCss.top + shotCss.height + 44 < cssH : true

  return (
    <div
      ref={ref}
      className="absolute inset-0 z-[4] cursor-crosshair touch-none"
      role="application"
      aria-label={t('viewer.snapshotLayer.snapshotDragOverPagePage', { page })}
      onPointerDown={(e) => {
        if (e.button !== 0 || (e.target as HTMLElement).closest('[data-snapshot-bar]')) return
        e.preventDefault()
        e.currentTarget.setPointerCapture(e.pointerId)
        const p = local(e)
        setShot(null)
        setDrag({ start: p, cur: p })
      }}
      onPointerMove={(e) => drag && setDrag({ ...drag, cur: local(e) })}
      onPointerUp={() => {
        if (!drag) return
        const r = cssRect(drag.start, drag.cur)
        setDrag(null)
        if (r.width < 4 || r.height < 4) return
        const rect = cssRectToPdf(geom, r)
        setShot(rect)
        void copy(rect)
      }}
      onPointerCancel={() => setDrag(null)}
    >
      {(live || shotCss) && <div className="pointer-events-none absolute inset-0 bg-black/20" style={{ clipPath: holePath(live ?? shotCss!, cssW, cssH) }} aria-hidden />}
      {live && <div className="pointer-events-none absolute border-2 border-dashed border-brand-500" style={live} />}
      {shotCss && !live && (
        <>
          <div className="pointer-events-none absolute border-2 border-brand-500" style={shotCss} />
          <div
            data-snapshot-bar
            role="toolbar"
            aria-label={t('viewer.snapshotLayer.snapshot')}
            className="v-fade-in absolute z-10 flex items-center gap-0.5 rounded-lg border border-neutral-200 bg-white p-1 text-xs text-neutral-700 shadow-lg dark:border-neutral-700 dark:bg-neutral-900 dark:text-neutral-200"
            style={{ left: Math.max(0, Math.min(shotCss.left, cssW - 330)), top: barBelow ? shotCss.top + shotCss.height + 6 : Math.max(0, shotCss.top - 40) }}
            onPointerDown={(e) => e.stopPropagation()}
          >
            <Camera size={14} className="mx-1 text-brand-600" aria-hidden />
            <select aria-label={t('common.resolution')} value={dpi} onChange={(e) => useViewer.getState().setSnapshotDpi(Number(e.target.value) as SnapshotDpi)} className="h-7 rounded-md border border-neutral-300 bg-white px-1 text-xs dark:border-neutral-600 dark:bg-neutral-800">
              {DPIS.map((d) => (
                <option key={d} value={d}>
                  {t('viewer.snapshotLayer.dDpi', { d })}
                </option>
              ))}
            </select>
            <BarButton label={t('common.copy')} busy={busy === 'copy'} onClick={() => void copy(shot!)} icon={<Copy size={13} />} />
            <BarButton label={t('viewer.snapshotLayer.savePng')} busy={busy === 'save'} onClick={() => void save()} icon={<Download size={13} />} />
            <BarButton label={t('viewer.snapshotLayer.newPdf')} busy={busy === 'pdf'} onClick={() => void toPdf()} icon={<FilePlus2 size={13} />} />
            <button type="button" aria-label={t('viewer.snapshotLayer.closeSnapshot')} onClick={() => setShot(null)} className="grid h-7 w-7 place-items-center rounded-md hover:bg-neutral-100 dark:hover:bg-neutral-800">
              <X size={13} />
            </button>
          </div>
        </>
      )}
    </div>
  )
}

function BarButton({ label, icon, busy, onClick }: { label: string; icon: React.ReactNode; busy: boolean; onClick: () => void }) {
  return (
    <button type="button" onClick={onClick} disabled={busy} className={clsx('inline-flex h-7 items-center gap-1 rounded-md px-2 hover:bg-neutral-100 disabled:opacity-60 dark:hover:bg-neutral-800')}>
      {busy ? <Loader2 size={13} className="animate-spin" /> : icon}
      {label}
    </button>
  )
}

/** CSS clip-path that darkens everything but `r`. */
function holePath(r: CssRect, w: number, h: number): string {
  const x0 = r.left
  const y0 = r.top
  const x1 = r.left + r.width
  const y1 = r.top + r.height
  return `polygon(evenodd, 0 0, ${w}px 0, ${w}px ${h}px, 0 ${h}px, 0 0, ${x0}px ${y0}px, ${x0}px ${y1}px, ${x1}px ${y1}px, ${x1}px ${y0}px, ${x0}px ${y0}px)`
}
