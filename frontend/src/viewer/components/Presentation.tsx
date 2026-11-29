/**
 * Presentation (full-screen) mode: one page at a time, fit to the screen on black, no chrome.
 * Next: → ↓ PageDown Space Enter, click, swipe left, wheel down. Previous: ← ↑ PageUp Backspace,
 * right-click, swipe right, wheel up. Home/End, B/W blank the screen, Esc leaves.
 * Optional auto-advance timer, loop, and fade/slide transitions (none under reduced motion).
 */
import clsx from 'clsx'
import { ChevronLeft, ChevronRight, Pause, Play, X } from 'lucide-react'
import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { AnnotationMode, getPage, renderPage, type PDFDocumentProxy, type RenderTask } from '../pdfjs'
import { prefersReducedMotion } from '../prefs'
import { exitPresentation, presentationPages, stepPosition } from '../presentation'
import { useShell, type PresentationPrefs } from '../shell'
import { pageOrderOf, useViewer } from '../store'
import { acquireWakeLock } from '../wakeLock'
import { useT } from '../../lib/i18n'

interface Slide {
  key: number
  page: number
  dir: 1 | -1
}

export default function Presentation() {
  const tr = useT()
  const doc = useViewer((s) => s.doc)
  const ops = useViewer((s) => s.ops)
  const pageCount = useViewer((s) => s.info?.page_count ?? 0)
  const viewRotation = useViewer((s) => s.viewRotation)
  const prefs = useShell((s) => s.presentation)
  const pages = useMemo(() => {
    const deleted = new Set<number>()
    for (const p of ops) if (p.op.type === 'delete_page') deleted.add(p.op.page)
    return presentationPages(pageOrderOf(ops, pageCount), deleted)
  }, [ops, pageCount])
  const [pos, setPos] = useState(() => Math.max(0, pages.indexOf(useViewer.getState().currentPage)))
  const [slides, setSlides] = useState<Slide[]>(() => [{ key: 0, page: pages[Math.max(0, pages.indexOf(useViewer.getState().currentPage))] ?? 1, dir: 1 }])
  const [blank, setBlank] = useState<'black' | 'white' | null>(null)
  const [paused, setPaused] = useState(false)
  const [chrome, setChrome] = useState(true)
  const [size, setSize] = useState({ w: window.innerWidth, h: window.innerHeight })
  const rootRef = useRef<HTMLDivElement>(null)
  const keySeq = useRef(1)
  const posRef = useRef(pos)
  useEffect(() => {
    posRef.current = pos
  }, [pos])
  const reduced = prefersReducedMotion()
  const transition: PresentationPrefs['transition'] = reduced ? 'none' : prefs.transition

  const goTo = useCallback(
    (next: number, dir: 1 | -1) => {
      if (next === posRef.current || next < 0 || next >= pages.length) return
      posRef.current = next
      setPos(next)
      setBlank(null)
      setSlides((cur) => [...cur.slice(-1), { key: keySeq.current++, page: pages[next], dir }])
      setChrome(true)
    },
    [pages],
  )
  const step = useCallback(
    (delta: number) => {
      const next = stepPosition(posRef.current, delta, pages.length, useShell.getState().presentation.loop)
      if (next != null) goTo(next, delta > 0 ? 1 : -1)
    },
    [goTo, pages.length],
  )
  const exit = useCallback(() => {
    const page = pages[posRef.current]
    exitPresentation()
    if (page) useViewer.getState().scrollToPage(page)
  }, [pages])

  // Leave when the user exits full screen with the browser's own Esc / F11.
  useEffect(() => {
    const onFs = () => {
      if (!document.fullscreenElement) exit()
    }
    document.addEventListener('fullscreenchange', onFs)
    return () => document.removeEventListener('fullscreenchange', onFs)
  }, [exit])

  useEffect(() => {
    rootRef.current?.focus()
    const onResize = () => setSize({ w: window.innerWidth, h: window.innerHeight })
    window.addEventListener('resize', onResize)
    let lock: { release: () => void } | null = null
    let cancelled = false
    void acquireWakeLock().then((l) => {
      if (cancelled) l.release()
      else lock = l
    })
    return () => {
      cancelled = true
      window.removeEventListener('resize', onResize)
      lock?.release()
    }
  }, [])

  // Keyboard (capture phase so the viewer's shortcuts never see these keys).
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.ctrlKey || e.metaKey || e.altKey) return
      let handled = true
      switch (e.key) {
        case 'ArrowRight':
        case 'ArrowDown':
        case 'PageDown':
        case ' ':
        case 'Enter':
        case 'n':
        case 'N':
          step(e.shiftKey && e.key === ' ' ? -1 : 1)
          break
        case 'ArrowLeft':
        case 'ArrowUp':
        case 'PageUp':
        case 'Backspace':
        case 'p':
        case 'P':
          step(-1)
          break
        case 'Home':
          step(-Infinity)
          break
        case 'End':
          step(Infinity)
          break
        case 'b':
        case 'B':
        case '.':
          setBlank((b) => (b === 'black' ? null : 'black'))
          break
        case 'w':
        case 'W':
        case ',':
          setBlank((b) => (b === 'white' ? null : 'white'))
          break
        case 'Escape':
        case 'F5':
          exit()
          break
        default:
          handled = false
      }
      if (handled) {
        e.preventDefault()
        e.stopPropagation()
      }
    }
    window.addEventListener('keydown', onKey, true)
    return () => window.removeEventListener('keydown', onKey, true)
  }, [step, exit])

  // Auto-advance.
  useEffect(() => {
    if (!prefs.autoAdvance || paused || blank) return
    const last = pos >= pages.length - 1
    if (last && !prefs.loop) return
    const t = window.setTimeout(() => step(1), prefs.autoAdvance * 1000)
    return () => window.clearTimeout(t)
  }, [pos, prefs.autoAdvance, prefs.loop, paused, blank, pages.length, step])

  // Overlay + cursor hide after a short idle period.
  useEffect(() => {
    if (!chrome) return
    const t = window.setTimeout(() => setChrome(false), 2200)
    return () => window.clearTimeout(t)
  }, [chrome, pos])

  // Pointer: tap/click = next, swipe = next/prev, right-click = previous, wheel = step.
  const down = useRef<{ x: number; y: number; t: number } | null>(null)
  const wheelAt = useRef(0)
  const onPointerDown = (e: React.PointerEvent) => {
    if ((e.target as HTMLElement).closest('[data-pres-controls]')) return
    if (e.button === 0) down.current = { x: e.clientX, y: e.clientY, t: Date.now() }
  }
  const onPointerUp = (e: React.PointerEvent) => {
    const d = down.current
    down.current = null
    if (!d || e.button !== 0) return
    const dx = e.clientX - d.x
    const dy = e.clientY - d.y
    if (Math.abs(dx) > 50 && Math.abs(dx) > Math.abs(dy)) step(dx < 0 ? 1 : -1)
    else if (Math.hypot(dx, dy) < 10) step(1)
  }
  const onWheel = (e: React.WheelEvent) => {
    const now = Date.now()
    if (now - wheelAt.current < 350 || Math.abs(e.deltaY) < 10) return
    wheelAt.current = now
    step(e.deltaY > 0 ? 1 : -1)
  }

  const current = slides[slides.length - 1]
  return (
    <div
      ref={rootRef}
      role="dialog"
      aria-modal="true"
      aria-label={tr('viewer.presentation.presentation')}
      tabIndex={-1}
      className={clsx('v-presentation fixed inset-0 z-[100] select-none overflow-hidden bg-black outline-none', !chrome && 'cursor-none')}
      onPointerDown={onPointerDown}
      onPointerUp={onPointerUp}
      onPointerMove={(e) => {
        if (e.movementX || e.movementY) setChrome(true)
      }}
      onContextMenu={(e) => {
        e.preventDefault()
        step(-1)
      }}
      onWheel={onWheel}
    >
      {doc &&
        slides.map((sl) => (
          <SlideCanvas
            key={sl.key}
            doc={doc}
            page={sl.page}
            rotation={viewRotation}
            width={size.w}
            height={size.h}
            transition={sl.key === 0 ? 'none' : transition}
            dir={sl.dir}
            front={sl === current}
            onShown={() => setSlides((cur) => (cur[cur.length - 1]?.key === sl.key ? cur.slice(-1) : cur))}
          />
        ))}
      {blank && <div className={clsx('absolute inset-0 z-10', blank === 'black' ? 'bg-black' : 'bg-white')} aria-label={tr('viewer.presentation.screenBlankedBlankPressValue', { blank, value: blank === 'black' ? 'B' : 'W' })} />}
      <div aria-live="polite" className={clsx('pointer-events-none absolute bottom-5 left-1/2 z-20 -translate-x-1/2 rounded-full bg-black/60 px-3 py-1 text-xs font-medium tabular-nums text-white/90 transition-opacity duration-500 motion-reduce:transition-none', chrome ? 'opacity-100' : 'opacity-0')}>
        {pos + 1} / {pages.length}
      </div>
      <div data-pres-controls className={clsx('absolute right-4 top-4 z-20 flex items-center gap-1 rounded-lg bg-black/60 p-1 text-white transition-opacity duration-300 motion-reduce:transition-none', chrome ? 'opacity-100' : 'pointer-events-none opacity-0')}>
        <PresButton label={tr('common.previousPage')} onClick={() => step(-1)}>
          <ChevronLeft size={18} />
        </PresButton>
        <PresButton label={tr('common.nextPage')} onClick={() => step(1)}>
          <ChevronRight size={18} />
        </PresButton>
        {prefs.autoAdvance > 0 && (
          <PresButton label={paused ? tr('viewer.presentation.resumeAutoAdvanceEveryAutoadvance', { autoAdvance: prefs.autoAdvance }) : tr('viewer.presentation.pauseAutoAdvance')} onClick={() => setPaused((p) => !p)}>
            {paused ? <Play size={16} /> : <Pause size={16} />}
          </PresButton>
        )}
        <PresButton label={tr('viewer.presentation.exitPresentationEsc')} onClick={exit}>
          <X size={18} />
        </PresButton>
      </div>
    </div>
  )
}

function PresButton({ label, onClick, children }: { label: string; onClick: () => void; children: React.ReactNode }) {
  return (
    <button type="button" aria-label={label} title={label} onClick={onClick} className="grid size-8 place-items-center rounded-md hover:bg-white/15 focus-visible:outline-2 focus-visible:outline-white">
      {children}
    </button>
  )
}

function SlideCanvas({
  doc,
  page,
  rotation,
  width,
  height,
  transition,
  dir,
  front,
  onShown,
}: {
  doc: PDFDocumentProxy
  page: number
  rotation: number
  width: number
  height: number
  transition: PresentationPrefs['transition']
  dir: 1 | -1
  front: boolean
  onShown: () => void
}) {
  const tr = useT()
  const ref = useRef<HTMLCanvasElement>(null)
  const [ready, setReady] = useState(false)
  const [box, setBox] = useState<{ w: number; h: number } | null>(null)
  // The eye toggles of the layers panel apply to the slides too.
  const layerVisibility = useViewer((s) => s.layerVisibility)
  const shownRef = useRef(onShown)
  useEffect(() => {
    shownRef.current = onShown
  }, [onShown])

  useEffect(() => {
    const canvas = ref.current
    if (!canvas) return
    let cancelled = false
    let task: RenderTask | null = null
    void (async () => {
      try {
        const p = await getPage(doc, page)
        if (cancelled) return
        const rot = (p.rotate + rotation) % 360
        const vp = p.getViewport({ scale: 1, rotation: rot })
        const scale = Math.min(width / vp.width, height / vp.height)
        const off = document.createElement('canvas')
        const r = renderPage(p, off, scale, rot, AnnotationMode.ENABLE, layerVisibility)
        task = r.task
        if (!(await r.done) || cancelled) return
        canvas.width = off.width
        canvas.height = off.height
        canvas.getContext('2d')?.drawImage(off, 0, 0)
        setBox({ w: vp.width * scale, h: vp.height * scale })
        setReady(true)
        if (transition === 'none') shownRef.current()
      } catch (e) {
        if (!cancelled) console.warn('presentation render failed', page, e)
      }
    })()
    return () => {
      cancelled = true
      task?.cancel()
    }
  }, [doc, page, rotation, width, height, transition, layerVisibility])

  return (
    <canvas
      ref={ref}
      aria-label={tr('viewer.presentation.pagePage', { page })}
      onAnimationEnd={() => shownRef.current()}
      className={clsx('absolute left-1/2 top-1/2 bg-white', ready ? (transition === 'none' ? '' : `v-pres-${transition}-${dir > 0 ? 'next' : 'prev'}`) : 'invisible', front ? 'z-[2]' : 'z-[1]')}
      style={box ? { width: box.w, height: box.h, transform: 'translate(-50%, -50%)' } : { transform: 'translate(-50%, -50%)' }}
    />
  )
}
