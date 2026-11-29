/**
 * Per-page workspace layers drawn above the page canvas: the alignment grid, draggable guides and,
 * in night mode, "windows" over pictures that cancel the inversion so photos keep their colours.
 */
import { memo, useEffect, useId, useRef, useState } from 'react'
import { pdfRectToCss, type PageGeom } from '../coords'
import { getImages } from '../api'
import { useShell } from '../shell'
import { formatUnit, gridStepPt } from '../snap'
import { useViewer } from '../store'
import type { Guide } from '../types'
import { useT } from '../../lib/i18n'

export const GridLayer = memo(function GridLayer({ w, h, scale }: { w: number; h: number; scale: number }) {
  const view = useShell((s) => s.view)
  const id = useId().replace(/:/g, '')
  if (!view.grid) return null
  const major = gridStepPt(view) * scale
  if (major < 4) return null
  const sub = Math.max(1, view.gridSubdiv)
  const minor = major / sub
  return (
    <svg className="v-grid" width={w} height={h} aria-hidden>
      <defs>
        {minor >= 4 && sub > 1 && (
          <pattern id={`gm${id}`} width={minor} height={minor} patternUnits="userSpaceOnUse">
            <path d={`M ${minor} 0 L 0 0 0 ${minor}`} fill="none" stroke={view.gridColor} strokeOpacity={0.18} strokeWidth={0.5} />
          </pattern>
        )}
        <pattern id={`gM${id}`} width={major} height={major} patternUnits="userSpaceOnUse">
          {minor >= 4 && sub > 1 && <rect width={major} height={major} fill={`url(#gm${id})`} />}
          <path d={`M ${major} 0 L 0 0 0 ${major}`} fill="none" stroke={view.gridColor} strokeOpacity={0.45} strokeWidth={0.75} />
        </pattern>
      </defs>
      <rect width={w} height={h} fill={`url(#gM${id})`} />
    </svg>
  )
})

export function GuidesLayer({ w, h, scale }: { w: number; h: number; scale: number }) {
  const guides = useViewer((s) => s.guides)
  const view = useShell((s) => s.view)
  if (!view.showGuides || !guides.length) return null
  return (
    <div className="v-guides" aria-hidden={view.lockGuides}>
      {guides.map((g) => (
        <GuideLine key={g.id} guide={g} w={w} h={h} scale={scale} locked={view.lockGuides} unit={view.unit} />
      ))}
    </div>
  )
}

function GuideLine({ guide, w, h, scale, locked, unit }: { guide: Guide; w: number; h: number; scale: number; locked: boolean; unit: ReturnType<typeof useShell.getState>['view']['unit'] }) {
  const t = useT()
  const [drag, setDrag] = useState<number | null>(null)
  const start = useRef<{ client: number; pos: number } | null>(null)
  const pos = drag ?? guide.pos
  const px = pos * scale
  const vertical = guide.axis === 'x'
  const extent = vertical ? w : h
  const outside = px < -8 || px > extent + 8

  const onDown = (e: React.PointerEvent<HTMLDivElement>) => {
    if (locked || e.button !== 0) return
    e.stopPropagation()
    e.preventDefault()
    start.current = { client: vertical ? e.clientX : e.clientY, pos: guide.pos }
    e.currentTarget.setPointerCapture(e.pointerId)
    setDrag(guide.pos)
  }
  const onMove = (e: React.PointerEvent) => {
    const s = start.current
    if (!s) return
    setDrag(s.pos + ((vertical ? e.clientX : e.clientY) - s.client) / scale)
  }
  const onUp = () => {
    const s = start.current
    start.current = null
    if (!s || drag == null) return setDrag(null)
    const st = useViewer.getState()
    // Dragged off the page (back towards the ruler): remove it.
    if (drag * scale < -8 || drag * scale > extent + 8) st.removeGuide(guide.id)
    else st.updateGuide(guide.id, drag)
    setDrag(null)
  }
  const onKey = (e: React.KeyboardEvent) => {
    const st = useViewer.getState()
    const step = e.shiftKey ? 10 : 1
    if (e.key === 'Delete' || e.key === 'Backspace') st.removeGuide(guide.id)
    else if ((vertical && e.key === 'ArrowLeft') || (!vertical && e.key === 'ArrowUp')) st.updateGuide(guide.id, guide.pos - step)
    else if ((vertical && e.key === 'ArrowRight') || (!vertical && e.key === 'ArrowDown')) st.updateGuide(guide.id, guide.pos + step)
    else return
    e.preventDefault()
    e.stopPropagation()
  }

  return (
    <div
      role={locked ? undefined : 'slider'}
      tabIndex={locked ? -1 : 0}
      aria-label={t('viewer.pageGuides.valueGuideAtUnitArrow', { value: vertical ? t('viewer.pageGuides.vertical') : t('viewer.pageGuides.horizontal'), unit: formatUnit(guide.pos, unit) })}
      aria-orientation={vertical ? 'horizontal' : 'vertical'}
      aria-valuenow={Math.round(guide.pos)}
      className={vertical ? 'v-guide v-guide-x' : 'v-guide v-guide-y'}
      data-locked={locked || undefined}
      data-removing={outside || undefined}
      style={vertical ? { left: px - 4, height: h } : { top: px - 4, width: w }}
      onPointerDown={onDown}
      onPointerMove={onMove}
      onPointerUp={onUp}
      onPointerCancel={() => {
        start.current = null
        setDrag(null)
      }}
      onDoubleClick={(e) => {
        if (locked) return
        e.stopPropagation()
        useViewer.getState().removeGuide(guide.id)
      }}
      onKeyDown={onKey}
    >
      {drag != null && <span className="v-guide-label">{outside ? t('viewer.pageGuides.releaseToRemove') : formatUnit(drag, unit)}</span>}
    </div>
  )
}

/**
 * Night mode inverts the page canvas. Elements here use `backdrop-filter` to invert the area
 * behind each picture a second time, which restores its original colours.
 */
export function ImageUninvertLayer({ page, geom }: { page: number; geom: PageGeom }) {
  const fileId = useViewer((s) => s.fileId)
  const images = useViewer((s) => s.images[page])
  useEffect(() => {
    if (!fileId || images) return
    let cancelled = false
    getImages(fileId, page)
      .then((imgs) => !cancelled && useViewer.getState().setImages(page, imgs))
      .catch(() => !cancelled && useViewer.getState().setImages(page, []))
    return () => {
      cancelled = true
    }
  }, [fileId, page, images])
  if (!images?.length) return null
  return (
    <div className="v-uninvert" aria-hidden>
      {images.map((im) => {
        const r = pdfRectToCss(geom, im.bbox)
        // Skip full-page scans: un-inverting them would undo night mode for the whole page.
        if (r.width * r.height > 0.85 * geom.width * geom.height * geom.scale * geom.scale) return null
        return <div key={im.xref} style={{ left: r.left, top: r.top, width: r.width, height: r.height }} />
      })}
    </div>
  )
}
