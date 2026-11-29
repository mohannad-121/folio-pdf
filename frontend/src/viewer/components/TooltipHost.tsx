/**
 * Styled tooltips for every viewer control that carries `data-tip` (IconButton, PopoverButton,
 * panel tabs, rails...). One host renders them in a portal with fixed positioning, so toolbars
 * with `overflow: auto` never clip them (the old CSS ::after tips were cut off by the toolbar's
 * horizontal scroller).
 *
 *   data-tip        name of the control (required)
 *   data-tip-key    keyboard shortcut, shown as a key chip
 *   data-tip-desc   one short line saying what it does
 *   data-tip-group  group name shown above the name ("Annotate")
 *   data-tip-side   preferred side: bottom (default) | top | right | left (mirrored in RTL)
 *
 * Hover shows after a short delay (instantly while another tip was just visible), keyboard focus
 * shows at once, Escape / scroll / click hide it.
 */
import { useEffect, useLayoutEffect, useRef, useState } from 'react'
import { createPortal } from 'react-dom'
import { placeTip, type TipSide } from './tipPlace'

interface Tip {
  el: HTMLElement
  title: string
  key?: string
  desc?: string
  group?: string
  side: TipSide
}

const SHOW_DELAY = 280
const WARM_MS = 700
const ROOT_CLASS = 'v-tips-js'

function tipOf(el: HTMLElement): Tip | null {
  const title = el.dataset.tip
  if (!title) return null
  const raw = el.dataset.tipSide
  let side: Tip['side'] = raw === 'top' || raw === 'right' || raw === 'left' ? raw : 'bottom'
  // Logical sides: a tip "to the right" of a start-edge rail goes left in right-to-left layouts.
  const rtl = getComputedStyle(el).direction === 'rtl'
  if (rtl && side === 'right') side = 'left'
  else if (rtl && side === 'left') side = 'right'
  return { el, title, key: el.dataset.tipKey || undefined, desc: el.dataset.tipDesc || undefined, group: el.dataset.tipGroup || undefined, side }
}

export default function TooltipHost() {
  const [tip, setTip] = useState<Tip | null>(null)
  const [pos, setPos] = useState<{ left: number; top: number } | null>(null)
  const boxRef = useRef<HTMLDivElement>(null)
  const timer = useRef<number | null>(null)
  const lastHidden = useRef(0)
  const current = useRef<HTMLElement | null>(null)

  useEffect(() => {
    const root = document.documentElement
    root.classList.add(ROOT_CLASS)
    const clear = () => {
      if (timer.current != null) window.clearTimeout(timer.current)
      timer.current = null
    }
    const hide = () => {
      clear()
      if (current.current) {
        current.current.removeAttribute('aria-describedby')
        lastHidden.current = performance.now()
      }
      current.current = null
      setTip(null)
      setPos(null)
    }
    const show = (el: HTMLElement, immediate: boolean) => {
      const t = tipOf(el)
      if (!t) return
      clear()
      const go = () => {
        if (!el.isConnected) return
        current.current = el
        setPos(null)
        setTip(t)
      }
      if (immediate || performance.now() - lastHidden.current < WARM_MS) go()
      else timer.current = window.setTimeout(go, SHOW_DELAY)
    }
    const target = (e: Event) => (e.target instanceof Element ? (e.target.closest('[data-tip]') as HTMLElement | null) : null)
    const onOver = (e: PointerEvent) => {
      if (e.pointerType === 'touch') return
      const el = target(e)
      if (!el) return
      if (el === current.current) return
      if (current.current) hide()
      show(el, false)
    }
    const onOut = (e: PointerEvent) => {
      const el = target(e)
      if (!el) return
      const to = e.relatedTarget instanceof Node ? e.relatedTarget : null
      if (to && el.contains(to)) return
      if (el === current.current || timer.current != null) hide()
    }
    const onFocus = (e: FocusEvent) => {
      const el = target(e)
      if (!el) return
      let visible = true
      try {
        visible = el.matches(':focus-visible')
      } catch {
        // older engines: treat keyboard and mouse focus alike
      }
      if (visible) show(el, true)
    }
    const onBlur = () => hide()
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape' && current.current) hide()
    }
    document.addEventListener('pointerover', onOver, true)
    document.addEventListener('pointerout', onOut, true)
    document.addEventListener('focusin', onFocus, true)
    document.addEventListener('focusout', onBlur, true)
    document.addEventListener('pointerdown', hide, true)
    document.addEventListener('keydown', onKey, true)
    window.addEventListener('scroll', hide, true)
    window.addEventListener('blur', hide)
    return () => {
      clear()
      root.classList.remove(ROOT_CLASS)
      document.removeEventListener('pointerover', onOver, true)
      document.removeEventListener('pointerout', onOut, true)
      document.removeEventListener('focusin', onFocus, true)
      document.removeEventListener('focusout', onBlur, true)
      document.removeEventListener('pointerdown', hide, true)
      document.removeEventListener('keydown', onKey, true)
      window.removeEventListener('scroll', hide, true)
      window.removeEventListener('blur', hide)
    }
  }, [])

  // Measure, then place next to the control.
  useLayoutEffect(() => {
    if (!tip || !boxRef.current) return
    const b = boxRef.current.getBoundingClientRect()
    const r = tip.el.getBoundingClientRect()
    if (!r.width && !r.height) return
    const p = placeTip(r, b.width, b.height, tip.side, window.innerWidth, window.innerHeight)
    setPos({ left: p.left, top: p.top })
    if (tip.desc) tip.el.setAttribute('aria-describedby', 'v-tooltip')
  }, [tip])

  if (!tip) return null
  return createPortal(
    <div
      ref={boxRef}
      id="v-tooltip"
      role="tooltip"
      dir="auto"
      className="v-fade-in pointer-events-none fixed z-[200] max-w-[17rem] rounded-lg border border-white/10 bg-neutral-900/95 px-2.5 py-1.5 text-start text-xs text-white shadow-xl backdrop-blur dark:border-neutral-700 dark:bg-neutral-800/95"
      style={pos ? { left: pos.left, top: pos.top } : { left: -9999, top: -9999 }}
    >
      {tip.group && <div className="mb-0.5 text-[10px] font-semibold uppercase tracking-wide text-neutral-400">{tip.group}</div>}
      <div className="flex items-center gap-2">
        <span className="font-semibold">{tip.title}</span>
        {tip.key && <kbd className="ms-auto rounded border border-white/20 bg-white/10 px-1 font-sans text-[10px] font-medium text-neutral-200">{tip.key}</kbd>}
      </div>
      {tip.desc && <p className="mt-0.5 leading-snug text-neutral-300">{tip.desc}</p>}
    </div>,
    document.body,
  )
}
