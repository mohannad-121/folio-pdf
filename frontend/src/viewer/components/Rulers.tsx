/**
 * Top and left rulers around the document view. Zero is the top-left corner of the current page,
 * ticks follow the zoom and the chosen unit, the page extent is highlighted, and the pointer
 * position is tracked. Dragging from a ruler onto a page creates a guide.
 */
import { useCallback, useEffect, useRef, useState, type RefObject } from 'react'
import { useTheme } from '../../lib/theme'
import { useShell } from '../shell'
import { formatUnit, gridStepPt, PT_PER_UNIT, rulerTicks, UNITS } from '../snap'
import { useViewer } from '../store'
import { useT } from '../../lib/i18n'

export const RULER = 20

export interface RulerPage {
  left: number
  top: number
  w: number
  h: number
}

interface Props {
  page: RulerPage | undefined
  scroll: { top: number; left: number }
  zoom: number
  width: number
  height: number
  containerRef: RefObject<HTMLDivElement | null>
  /** Page under a client point (falls back to the current page). */
  pageAt: (clientX: number, clientY: number) => RulerPage | undefined
}

interface Colors {
  bg: string
  page: string
  tick: string
  text: string
  marker: string
}

function colorsFor(dark: boolean): Colors {
  return dark
    ? { bg: '#171717', page: '#262626', tick: '#737373', text: '#a3a3a3', marker: '#60a5fa' }
    : { bg: '#f5f5f5', page: '#ffffff', tick: '#a3a3a3', text: '#525252', marker: '#2563eb' }
}

function fmt(v: number): string {
  return String(Math.round(v * 1000) / 1000)
}

function drawRuler(
  canvas: HTMLCanvasElement,
  length: number,
  horizontal: boolean,
  origin: number,
  pageLen: number,
  pxPerUnit: number,
  major: number,
  minorDiv: number,
  colors: Colors,
  marker: number | null,
) {
  const dpr = Math.min(window.devicePixelRatio || 1, 3)
  const w = horizontal ? length : RULER
  const h = horizontal ? RULER : length
  if (canvas.width !== Math.round(w * dpr) || canvas.height !== Math.round(h * dpr)) {
    canvas.width = Math.round(w * dpr)
    canvas.height = Math.round(h * dpr)
  }
  const ctx = canvas.getContext('2d')
  if (!ctx) return
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0)
  ctx.fillStyle = colors.bg
  ctx.fillRect(0, 0, w, h)
  // page extent
  ctx.fillStyle = colors.page
  if (horizontal) ctx.fillRect(origin, 0, pageLen, RULER)
  else ctx.fillRect(0, origin, RULER, pageLen)
  // ticks
  const step = major * pxPerUnit
  if (step <= 0) return
  const minorStep = step / minorDiv
  const first = Math.floor(-origin / minorStep)
  const last = Math.ceil((length - origin) / minorStep)
  ctx.strokeStyle = colors.tick
  ctx.fillStyle = colors.text
  ctx.lineWidth = 1
  ctx.font = '9px ui-sans-serif, system-ui, sans-serif'
  ctx.textBaseline = 'top'
  ctx.beginPath()
  for (let i = first; i <= last; i++) {
    const p = Math.round(origin + i * minorStep) + 0.5
    const isMajor = i % minorDiv === 0
    const half = minorDiv % 2 === 0 && i % (minorDiv / 2) === 0
    const len = isMajor ? RULER : half ? RULER * 0.45 : RULER * 0.28
    if (horizontal) {
      ctx.moveTo(p, RULER)
      ctx.lineTo(p, RULER - len)
    } else {
      ctx.moveTo(RULER, p)
      ctx.lineTo(RULER - len, p)
    }
  }
  ctx.stroke()
  for (let i = Math.ceil(first / minorDiv); i <= Math.floor(last / minorDiv); i++) {
    const p = origin + i * step
    const label = fmt(i * major)
    if (horizontal) ctx.fillText(label, p + 2, 2)
    else {
      ctx.save()
      ctx.translate(2, p + 2)
      ctx.rotate(Math.PI / 2)
      ctx.translate(0, -RULER + 4)
      ctx.fillText(label, 0, 0)
      ctx.restore()
    }
  }
  if (marker != null) {
    ctx.strokeStyle = colors.marker
    ctx.beginPath()
    const m = Math.round(marker) + 0.5
    if (horizontal) {
      ctx.moveTo(m, 0)
      ctx.lineTo(m, RULER)
    } else {
      ctx.moveTo(0, m)
      ctx.lineTo(RULER, m)
    }
    ctx.stroke()
  }
  // edge line
  ctx.strokeStyle = colors.tick
  ctx.beginPath()
  if (horizontal) {
    ctx.moveTo(0, RULER - 0.5)
    ctx.lineTo(w, RULER - 0.5)
  } else {
    ctx.moveTo(RULER - 0.5, 0)
    ctx.lineTo(RULER - 0.5, h)
  }
  ctx.stroke()
}

export default function Rulers({ page, scroll, zoom, width, height, containerRef, pageAt }: Props) {
  const t = useT()
  const unit = useShell((s) => s.view.unit)
  const dark = useTheme((s) => s.resolved) === 'dark'
  const topRef = useRef<HTMLCanvasElement>(null)
  const leftRef = useRef<HTMLCanvasElement>(null)
  const [marker, setMarker] = useState<{ x: number; y: number } | null>(null)
  const [creating, setCreating] = useState<{ axis: 'x' | 'y'; off: number; valid: boolean; label: string } | null>(null)

  const originX = page ? page.left - scroll.left : 0
  const originY = page ? page.top - scroll.top : 0

  useEffect(() => {
    const colors = colorsFor(dark)
    const ppu = PT_PER_UNIT[unit] * zoom
    const { major, minor } = rulerTicks(unit, zoom)
    if (topRef.current) drawRuler(topRef.current, width, true, originX, page?.w ?? 0, ppu, major, minor, colors, marker?.x ?? null)
    if (leftRef.current) drawRuler(leftRef.current, height, false, originY, page?.h ?? 0, ppu, major, minor, colors, marker?.y ?? null)
  }, [dark, unit, zoom, width, height, originX, originY, page, marker])

  // Pointer position markers.
  useEffect(() => {
    const el = containerRef.current
    if (!el) return
    let raf = 0
    const onMove = (e: PointerEvent) => {
      cancelAnimationFrame(raf)
      raf = requestAnimationFrame(() => {
        const r = el.getBoundingClientRect()
        setMarker({ x: e.clientX - r.left, y: e.clientY - r.top })
      })
    }
    const onLeave = () => {
      cancelAnimationFrame(raf)
      setMarker(null)
    }
    el.addEventListener('pointermove', onMove)
    el.addEventListener('pointerleave', onLeave)
    return () => {
      cancelAnimationFrame(raf)
      el.removeEventListener('pointermove', onMove)
      el.removeEventListener('pointerleave', onLeave)
    }
  }, [containerRef])

  /** Guide position (points from the page edge) for a client point, or null when off the page. */
  const guideAt = useCallback(
    (axis: 'x' | 'y', clientX: number, clientY: number): number | null => {
      const el = containerRef.current
      if (!el) return null
      const r = el.getBoundingClientRect()
      const inside = axis === 'y' ? clientY > r.top && clientY < r.bottom : clientX > r.left && clientX < r.right
      if (!inside) return null
      const pg = pageAt(clientX, clientY) ?? page
      if (!pg) return null
      const local = axis === 'y' ? clientY - r.top + el.scrollTop - pg.top : clientX - r.left + el.scrollLeft - pg.left
      const extent = axis === 'y' ? pg.h : pg.w
      if (local < 0 || local > extent) return null
      let pos = local / zoom
      const v = useShell.getState().view
      if (v.grid && v.snapGrid) {
        const g = gridStepPt(v)
        pos = Math.round(pos / g) * g
      }
      return pos
    },
    [containerRef, pageAt, page, zoom],
  )

  /** Offset of a client point inside the document view (rulers included), for the preview line. */
  const offsetIn = (axis: 'x' | 'y', e: React.PointerEvent) => {
    const root = containerRef.current?.parentElement?.getBoundingClientRect()
    if (!root) return 0
    return axis === 'y' ? e.clientY - root.top : e.clientX - root.left
  }
  const startGuide = (axis: 'x' | 'y') => (e: React.PointerEvent<HTMLCanvasElement>) => {
    if (e.button !== 0) return
    e.preventDefault()
    e.currentTarget.setPointerCapture(e.pointerId)
    setCreating({ axis, off: offsetIn(axis, e), valid: false, label: '' })
  }
  const moveGuide = (e: React.PointerEvent) => {
    if (!creating) return
    const pos = guideAt(creating.axis, e.clientX, e.clientY)
    setCreating({ ...creating, off: offsetIn(creating.axis, e), valid: pos != null, label: pos != null ? formatUnit(pos, unit) : t('viewer.rulers.dropOnAPage') })
  }
  const endGuide = (e: React.PointerEvent) => {
    if (!creating) return
    const pos = guideAt(creating.axis, e.clientX, e.clientY)
    setCreating(null)
    if (pos == null) return
    const v = useShell.getState().view
    if (!v.showGuides) useShell.getState().setView({ showGuides: true })
    useViewer.getState().addGuide(creating.axis, pos)
  }

  const cycleUnit = () => {
    const i = UNITS.findIndex((u) => u.v === unit)
    const next = UNITS[(i + 1) % UNITS.length].v
    useShell.getState().setView({ unit: next })
  }

  const preview = creating

  return (
    <>
      <button type="button" onClick={cycleUnit} className="v-ruler-corner absolute left-0 top-0 z-[6] grid place-items-center text-[9px] font-semibold uppercase text-neutral-500 hover:text-brand-600 dark:text-neutral-400" style={{ width: RULER, height: RULER }} aria-label={t('viewer.rulers.rulerUnitsUnitClickTo', { unit })} title={t('viewer.rulers.changeRulerUnits')}>
        {unit}
      </button>
      <canvas
        ref={topRef}
        className="v-ruler absolute top-0 z-[5] cursor-s-resize"
        style={{ left: RULER, width, height: RULER }}
        role="img"
        aria-label={t('viewer.rulers.horizontalRulerInUnitDrag', { unit })}
        onPointerDown={startGuide('y')}
        onPointerMove={moveGuide}
        onPointerUp={endGuide}
        onPointerCancel={() => setCreating(null)}
      />
      <canvas
        ref={leftRef}
        className="v-ruler absolute left-0 z-[5] cursor-e-resize"
        style={{ top: RULER, width: RULER, height }}
        role="img"
        aria-label={t('viewer.rulers.verticalRulerInUnitDrag', { unit })}
        onPointerDown={startGuide('x')}
        onPointerMove={moveGuide}
        onPointerUp={endGuide}
        onPointerCancel={() => setCreating(null)}
      />
      {preview && (
        <div className="pointer-events-none absolute z-[7]" style={preview.axis === 'y' ? { left: 0, right: 0, top: preview.off, height: 0 } : { top: 0, bottom: 0, left: preview.off, width: 0 }}>
          <div className={preview.axis === 'y' ? 'v-guide-preview-y' : 'v-guide-preview-x'} data-valid={preview.valid || undefined} />
          <span className="v-guide-label" style={preview.axis === 'y' ? { left: RULER + 6, top: 4 } : { top: RULER + 6, left: 6 }}>
            {preview.label || t('viewer.rulers.dropOnAPage')}
          </span>
        </div>
      )}
    </>
  )
}
