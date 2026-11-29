import { useEffect, useRef } from 'react'

/**
 * Touch gestures for the document view:
 *
 * - two-finger pinch zooms, anchored at the midpoint between the fingers;
 * - double-tap toggles between fit-width and 200 % at the tap point;
 * - a horizontal swipe turns the page (callers pass `onSwipe` only where that makes sense, e.g. the
 *   single-page layout, and it is ignored while the page is wider than the view).
 *
 * Only touch pointers are handled: mouse, pen and Ctrl+wheel keep their own behaviour. The scroll
 * container should have `touch-action: pan-x pan-y` so the browser still pans with one finger but
 * leaves pinch-zoom to us (viewer.css); while two fingers are down it is switched to `none`.
 */
export interface PinchZoomOptions {
  enabled?: boolean
  getZoom: () => number
  /** Set the zoom to `next`, keeping the container point (px, py) where it is. */
  zoomAt: (next: number, px: number, py: number) => void
  onDoubleTap?: (px: number, py: number) => void
  onSwipe?: (dir: 1 | -1) => void
  minZoom?: number
  maxZoom?: number
}

interface Pt {
  x: number
  y: number
  t: number
  x0: number
  y0: number
}

const TAP_MOVE = 10
const TAP_TIME = 280
const DOUBLE_TAP_GAP = 320
const DOUBLE_TAP_DIST = 32
const SWIPE_DIST = 60
const SWIPE_TIME = 650

export function usePinchZoom(ref: React.RefObject<HTMLElement | null>, opts: PinchZoomOptions): void {
  const optsRef = useRef(opts)
  useEffect(() => {
    optsRef.current = opts
  })

  useEffect(() => {
    const el = ref.current
    if (!el) return
    const pts = new Map<number, Pt>()
    let pinch: { d0: number; z0: number } | null = null
    let pinched = false
    let lastTap: { x: number; y: number; t: number } | null = null
    let frame = 0
    let pending: { z: number; px: number; py: number } | null = null

    const local = (e: PointerEvent) => {
      const r = el.getBoundingClientRect()
      return { x: e.clientX - r.left, y: e.clientY - r.top }
    }
    const flush = () => {
      frame = 0
      if (pending) optsRef.current.zoomAt(pending.z, pending.px, pending.py)
      pending = null
    }

    // Pinch is tracked with touch events: unlike pointer events they keep firing after the browser
    // starts a pan (Chrome Android sends pointercancel then), so a pinch never stops half way. While
    // two fingers are down the container also gets touch-action: none, and the two-finger touch
    // moves are cancelled so the browser does not pan underneath the zoom.
    let savedTouchAction: string | null = null
    const lockTouch = () => {
      if (savedTouchAction === null) {
        savedTouchAction = el.style.touchAction
        el.style.touchAction = 'none'
      }
    }
    const unlockTouch = () => {
      if (savedTouchAction !== null) {
        el.style.touchAction = savedTouchAction
        savedTouchAction = null
      }
    }
    const touchPair = (e: TouchEvent) => {
      const r = el.getBoundingClientRect()
      const a = e.touches[0]
      const b = e.touches[1]
      const ax = a.clientX - r.left
      const ay = a.clientY - r.top
      const bx = b.clientX - r.left
      const by = b.clientY - r.top
      return { d: Math.hypot(ax - bx, ay - by), mx: (ax + bx) / 2, my: (ay + by) / 2 }
    }
    const onTouchStart = (e: TouchEvent) => {
      if (optsRef.current.enabled === false || e.touches.length !== 2) return
      const { d } = touchPair(e)
      pinch = { d0: Math.max(1, d), z0: optsRef.current.getZoom() }
      pinched = true
      lastTap = null
      lockTouch()
      if (e.cancelable) e.preventDefault()
    }
    const onTouchMove = (e: TouchEvent) => {
      if (!pinch || e.touches.length < 2) return
      if (e.cancelable) e.preventDefault()
      const { d, mx, my } = touchPair(e)
      const o = optsRef.current
      const z = Math.max(o.minZoom ?? 0.1, Math.min(o.maxZoom ?? 8, (pinch.z0 * d) / pinch.d0))
      pending = { z, px: mx, py: my }
      if (!frame) frame = requestAnimationFrame(flush)
    }
    const onTouchEnd = (e: TouchEvent) => {
      if (e.touches.length < 2) {
        pinch = null
        unlockTouch()
      }
    }

    // Pointer events handle taps, double-taps and swipes (one finger).
    const onDown = (e: PointerEvent) => {
      if (e.pointerType !== 'touch' || optsRef.current.enabled === false) return
      const p = local(e)
      pts.set(e.pointerId, { x: p.x, y: p.y, t: e.timeStamp, x0: p.x, y0: p.y })
      if (pts.size >= 2) {
        pinched = true
        lastTap = null
      } else if (pts.size === 1 && !pinch) pinched = false
    }
    const onMove = (e: PointerEvent) => {
      const pt = pts.get(e.pointerId)
      if (!pt) return
      const p = local(e)
      pt.x = p.x
      pt.y = p.y
    }
    const onUp = (e: PointerEvent) => {
      const pt = pts.get(e.pointerId)
      if (!pt) return
      pts.delete(e.pointerId)
      if (pinch || pinched || pts.size) return
      const o = optsRef.current
      const dx = pt.x - pt.x0
      const dy = pt.y - pt.y0
      const dt = e.timeStamp - pt.t
      // Tap / double-tap.
      if (Math.abs(dx) < TAP_MOVE && Math.abs(dy) < TAP_MOVE && dt < TAP_TIME) {
        if (lastTap && e.timeStamp - lastTap.t < DOUBLE_TAP_GAP && Math.hypot(pt.x - lastTap.x, pt.y - lastTap.y) < DOUBLE_TAP_DIST) {
          lastTap = null
          o.onDoubleTap?.(pt.x, pt.y)
        } else lastTap = { x: pt.x, y: pt.y, t: e.timeStamp }
        return
      }
      lastTap = null
      // Horizontal swipe: page turn, unless the content can scroll sideways (zoomed in).
      if (o.onSwipe && dt < SWIPE_TIME && Math.abs(dx) > SWIPE_DIST && Math.abs(dy) < Math.abs(dx) * 0.6 && el.scrollWidth - el.clientWidth < 2) {
        const rtl = getComputedStyle(el).direction === 'rtl'
        o.onSwipe((dx < 0) !== rtl ? 1 : -1)
      }
    }
    // A cancelled pointer (the browser took over a pan) only ends the tap/swipe; the pinch goes on
    // through the touch events above.
    const onCancel = (e: PointerEvent) => {
      pts.delete(e.pointerId)
    }

    el.addEventListener('pointerdown', onDown, { passive: true })
    el.addEventListener('pointermove', onMove, { passive: true })
    el.addEventListener('pointerup', onUp, { passive: true })
    el.addEventListener('pointercancel', onCancel, { passive: true })
    el.addEventListener('touchstart', onTouchStart, { passive: false })
    el.addEventListener('touchmove', onTouchMove, { passive: false })
    el.addEventListener('touchend', onTouchEnd, { passive: true })
    el.addEventListener('touchcancel', onTouchEnd, { passive: true })
    return () => {
      if (frame) cancelAnimationFrame(frame)
      unlockTouch()
      el.removeEventListener('touchstart', onTouchStart)
      el.removeEventListener('touchmove', onTouchMove)
      el.removeEventListener('touchend', onTouchEnd)
      el.removeEventListener('touchcancel', onTouchEnd)
      el.removeEventListener('pointerdown', onDown)
      el.removeEventListener('pointermove', onMove)
      el.removeEventListener('pointerup', onUp)
      el.removeEventListener('pointercancel', onCancel)
    }
  }, [ref])
}
