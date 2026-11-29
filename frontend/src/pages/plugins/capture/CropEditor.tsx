/**
 * Full-screen per-page editor: drag the four corners (with a magnifier loupe), keyboard nudging,
 * auto-detect / whole-photo presets, rotation and a per-page filter.
 */
import { useEffect, useLayoutEffect, useRef, useState, type KeyboardEvent as ReactKeyboardEvent, type PointerEvent as ReactPointerEvent } from 'react'
import clsx from 'clsx'
import { Check, Maximize, RotateCw, ScanSearch, X } from 'lucide-react'
import { isConvexQuad, type Pt, type Quad } from './detect'
import { FILTERS, type FilterName } from './imaging'
import type { CapturedPage } from './pages'
import { useLockBodyScroll } from './hooks'
import { useT } from '../../../lib/i18n'

export interface CropResult {
  quad: Quad
  rotation: number
  filter: FilterName | null
}

interface Props {
  page: CapturedPage
  docFilter: FilterName
  onCancel: () => void
  onSave: (r: CropResult) => void
}

const CORNER_LABELS = ['Top-left corner', 'Top-right corner', 'Bottom-right corner', 'Bottom-left corner']
const LOUPE = 112
const ZOOM = 2.5

export default function CropEditor({ page, docFilter, onCancel, onSave }: Props) {
  const t = useT()
  useLockBodyScroll()
  const boxRef = useRef<HTMLDivElement>(null)
  const [box, setBox] = useState({ w: 0, h: 0 })
  const [quad, setQuad] = useState<Quad>(page.quad)
  const [rotation, setRotation] = useState(page.rotation)
  const [filter, setFilter] = useState<FilterName | null>(page.filter)
  const [drag, setDrag] = useState<number | null>(null)
  const dialogRef = useRef<HTMLDivElement>(null)

  useLayoutEffect(() => {
    const el = boxRef.current
    if (!el) return
    const ro = new ResizeObserver(() => setBox({ w: el.clientWidth, h: el.clientHeight }))
    ro.observe(el)
    setBox({ w: el.clientWidth, h: el.clientHeight })
    return () => ro.disconnect()
  }, [])

  useEffect(() => {
    dialogRef.current?.focus()
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') onCancel()
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [onCancel])

  // displayed image rect (object-contain) inside the box
  const s = box.w && box.h ? Math.min(box.w / page.width, box.h / page.height) : 0
  const iw = page.width * s
  const ih = page.height * s
  const ox = (box.w - iw) / 2
  const oy = (box.h - ih) / 2

  const toNorm = (clientX: number, clientY: number): Pt => {
    const r = boxRef.current!.getBoundingClientRect()
    const x = (clientX - r.left - ox) / iw
    const y = (clientY - r.top - oy) / ih
    return [Math.min(1, Math.max(0, x)), Math.min(1, Math.max(0, y))]
  }

  const setCorner = (i: number, p: Pt) =>
    setQuad((q) => {
      const next = q.map((c, k) => (k === i ? p : c)) as Quad
      return next
    })

  const onPointerDown = (i: number) => (e: ReactPointerEvent<HTMLButtonElement>) => {
    e.preventDefault()
    e.currentTarget.setPointerCapture(e.pointerId)
    setDrag(i)
  }
  const onPointerMove = (i: number) => (e: ReactPointerEvent<HTMLButtonElement>) => {
    if (drag !== i) return
    setCorner(i, toNorm(e.clientX, e.clientY))
  }
  const onPointerUp = (e: ReactPointerEvent<HTMLButtonElement>) => {
    e.currentTarget.releasePointerCapture?.(e.pointerId)
    setDrag(null)
  }
  const onHandleKey = (i: number) => (e: ReactKeyboardEvent<HTMLButtonElement>) => {
    const step = e.shiftKey ? 0.02 : 0.004
    const d: Record<string, Pt> = { ArrowLeft: [-step, 0], ArrowRight: [step, 0], ArrowUp: [0, -step], ArrowDown: [0, step] }
    const v = d[e.key]
    if (!v) return
    e.preventDefault()
    const [x, y] = quad[i]
    setCorner(i, [Math.min(1, Math.max(0, x + v[0])), Math.min(1, Math.max(0, y + v[1]))])
  }

  const valid = isConvexQuad(quad)
  const pts = quad.map(([x, y]) => `${x},${y}`).join(' ')
  const active = drag !== null ? quad[drag] : null

  const chip = (on: boolean) =>
    clsx(
      'min-h-10 shrink-0 rounded-full px-4 text-sm font-medium transition focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-white',
      on ? 'bg-white text-black' : 'bg-white/10 text-white hover:bg-white/20',
    )
  const tool =
    'inline-flex min-h-11 items-center gap-2 rounded-xl px-3 text-sm font-medium text-white hover:bg-white/10 focus-visible:outline-2 focus-visible:outline-white disabled:opacity-40 [&_svg]:size-5'

  return (
    <div
      ref={dialogRef}
      tabIndex={-1}
      role="dialog"
      aria-modal="true"
      aria-label={t('capture.cropEditor.adjustPageCorners')}
      className="fixed inset-0 z-[60] flex flex-col bg-neutral-950 text-white outline-none"
    >
      <div className="flex items-center justify-between gap-2 px-3 pt-[max(0.75rem,env(safe-area-inset-top))] pb-2">
        <button type="button" className={tool} onClick={onCancel}>
          <X aria-hidden="true" /> {t('common.cancel')}
        </button>
        <p className="text-sm font-semibold">{t('capture.cropEditor.adjustCorners')}</p>
        <button
          type="button"
          className={clsx(tool, 'bg-brand-600 hover:bg-brand-500')}
          disabled={!valid}
          onClick={() => onSave({ quad, rotation, filter })}
        >
          <Check aria-hidden="true" /> {t('common.done')}
        </button>
      </div>

      <div className="relative min-h-0 flex-1 touch-none select-none px-6 py-4" >
        <div ref={boxRef} className="relative size-full">
          {s > 0 && (
            <>
              <img
                src={page.url}
                alt={t('capture.cropEditor.capturedPage')}
                draggable={false}
                className="absolute"
                style={{ left: ox, top: oy, width: iw, height: ih }}
              />
              <svg className="pointer-events-none absolute" style={{ left: ox, top: oy, width: iw, height: ih }} viewBox="0 0 1 1" preserveAspectRatio="none" aria-hidden="true">
                <defs>
                  <mask id="crop-mask">
                    <rect x="0" y="0" width="1" height="1" fill="white" />
                    <polygon points={pts} fill="black" />
                  </mask>
                </defs>
                <rect x="0" y="0" width="1" height="1" fill="rgb(0 0 0 / 0.5)" mask="url(#crop-mask)" />
                <polygon points={pts} fill="none" stroke={valid ? '#7b93ff' : '#ef4444'} strokeWidth="2" vectorEffect="non-scaling-stroke" />
              </svg>
              {quad.map(([x, y], i) => (
                <button
                  key={i}
                  type="button"
                  aria-label={t('capture.cropEditor.valueUseArrowKeysTo', { value: CORNER_LABELS[i] })}
                  className="absolute grid size-11 -translate-x-1/2 -translate-y-1/2 cursor-grab place-items-center rounded-full focus-visible:outline-2 focus-visible:outline-white active:cursor-grabbing"
                  style={{ left: ox + x * iw, top: oy + y * ih, touchAction: 'none' }}
                  onPointerDown={onPointerDown(i)}
                  onPointerMove={onPointerMove(i)}
                  onPointerUp={onPointerUp}
                  onPointerCancel={onPointerUp}
                  onKeyDown={onHandleKey(i)}
                >
                  <span className={clsx('block size-6 rounded-full border-[3px] bg-white/25 shadow', valid ? 'border-brand-400' : 'border-red-500')} />
                </button>
              ))}
              {active && (
                <div
                  aria-hidden="true"
                  className="pointer-events-none absolute overflow-hidden rounded-full border-2 border-white shadow-2xl"
                  style={{
                    width: LOUPE,
                    height: LOUPE,
                    left: Math.min(box.w - LOUPE, Math.max(0, ox + active[0] * iw - LOUPE / 2)),
                    top: oy + active[1] * ih - LOUPE - 40 < 0 ? oy + active[1] * ih + 40 : oy + active[1] * ih - LOUPE - 40,
                    backgroundImage: `url(${page.url})`,
                    backgroundRepeat: 'no-repeat',
                    backgroundSize: `${iw * ZOOM}px ${ih * ZOOM}px`,
                    backgroundPosition: `${LOUPE / 2 - active[0] * iw * ZOOM}px ${LOUPE / 2 - active[1] * ih * ZOOM}px`,
                  }}
                >
                  <span className="absolute top-1/2 left-1/2 size-3 -translate-x-1/2 -translate-y-1/2 rounded-full border-2 border-brand-400" />
                </div>
              )}
            </>
          )}
        </div>
      </div>

      {!valid && (
        <p role="alert" className="px-4 text-center text-sm text-red-300">
          {t('capture.cropEditor.theCornersCrossOverDrag')}
        </p>
      )}

      <div className="space-y-3 px-3 pt-2 pb-[max(1rem,env(safe-area-inset-bottom))]">
        <div className="flex flex-wrap items-center justify-center gap-1">
          <button type="button" className={tool} disabled={!page.detected} onClick={() => page.detected && setQuad(page.detected)}>
            <ScanSearch aria-hidden="true" /> {t('capture.cropEditor.autoDetect')}
          </button>
          <button
            type="button"
            className={tool}
            onClick={() =>
              setQuad([
                [0, 0],
                [1, 0],
                [1, 1],
                [0, 1],
              ])
            }
          >
            <Maximize aria-hidden="true" /> {t('capture.cropEditor.wholePhoto')}
          </button>
          <button type="button" className={tool} onClick={() => setRotation((r) => (r + 90) % 360)}>
            <RotateCw aria-hidden="true" /> {t('capture.cropEditor.rotateValue', { value: rotation ? ` (${rotation}°)` : '' })}
          </button>
        </div>
        <div className="flex gap-2 overflow-x-auto pb-1" role="radiogroup" aria-label={t('capture.cropEditor.filterForThisPage')}>
          <button type="button" role="radio" aria-checked={filter === null} className={chip(filter === null)} onClick={() => setFilter(null)}>
            {t('capture.cropEditor.sameAsDocument')}{FILTERS.find((f) => f.value === docFilter)?.label})
          </button>
          {FILTERS.map((f) => (
            <button key={f.value} type="button" role="radio" aria-checked={filter === f.value} className={chip(filter === f.value)} onClick={() => setFilter(f.value)}>
              {f.label}
            </button>
          ))}
        </div>
      </div>
    </div>
  )
}
