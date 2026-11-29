import { useEffect, useId, useRef, useState, type KeyboardEvent } from 'react'
import { NavLink, useLocation } from 'react-router-dom'
import { AnimatePresence, motion, useReducedMotion } from 'motion/react'
import { ChevronDown } from 'lucide-react'
import clsx from 'clsx'
import { useT } from '../lib/i18n'
import { instant, pop, spring } from '../lib/motion'
import { isActivePath, type NavEntry } from './nav'

/** Header "More" menu: the secondary sections (keyboard: arrows, Home/End, Esc). */
export default function NavMore({ items }: { items: NavEntry[] }) {
  const t = useT()
  const reduce = useReducedMotion()
  const { pathname } = useLocation()
  const [open, setOpen] = useState(false)
  const btn = useRef<HTMLButtonElement>(null)
  const menu = useRef<HTMLDivElement>(null)
  const id = useId()
  const active = items.some((n) => isActivePath(pathname, n.to))

  useEffect(() => {
    if (!open) return
    const onDown = (e: PointerEvent) => {
      const el = e.target as Node
      if (!menu.current?.contains(el) && !btn.current?.contains(el)) setOpen(false)
    }
    window.addEventListener('pointerdown', onDown)
    requestAnimationFrame(() => menu.current?.querySelector<HTMLElement>('[role="menuitem"]')?.focus())
    return () => window.removeEventListener('pointerdown', onDown)
  }, [open])

  // Close when the route changes (a menu item was followed).
  const [lastPath, setLastPath] = useState(pathname)
  if (lastPath !== pathname) {
    setLastPath(pathname)
    if (open) setOpen(false)
  }

  if (!items.length) return null

  const onKey = (e: KeyboardEvent<HTMLDivElement>) => {
    const rows = Array.from(e.currentTarget.querySelectorAll<HTMLElement>('[role="menuitem"]'))
    const i = rows.indexOf(document.activeElement as HTMLElement)
    if (e.key === 'Escape') {
      e.preventDefault()
      setOpen(false)
      btn.current?.focus()
    } else if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
      e.preventDefault()
      rows[(i + (e.key === 'ArrowDown' ? 1 : -1) + rows.length) % rows.length]?.focus()
    } else if (e.key === 'Home' || e.key === 'End') {
      e.preventDefault()
      rows[e.key === 'Home' ? 0 : rows.length - 1]?.focus()
    } else if (e.key === 'Tab') setOpen(false)
  }

  return (
    <div className="relative">
      <button
        ref={btn}
        type="button"
        aria-haspopup="menu"
        aria-expanded={open}
        aria-controls={id}
        onClick={() => setOpen((o) => !o)}
        onKeyDown={(e) => {
          if (e.key === 'ArrowDown' && !open) {
            e.preventDefault()
            setOpen(true)
          }
        }}
        className={clsx('relative inline-flex items-center gap-1 rounded-md px-3 py-1.5 font-medium transition-colors', active || open ? 'text-fg' : 'text-muted hover:text-fg')}
      >
        {t('nav.more')}
        <ChevronDown size={14} className={clsx('transition-transform motion-reduce:transition-none', open && 'rotate-180')} aria-hidden="true" />
        {active && <motion.span layoutId="nav-underline" transition={reduce ? instant : spring} className="absolute inset-x-3 -bottom-[13px] h-0.5 rounded-full bg-linear-to-r from-brand-500 to-cat-organize-500" aria-hidden="true" />}
      </button>
      <AnimatePresence>
        {open && (
          <motion.div
            ref={menu}
            id={id}
            role="menu"
            aria-label={t('nav.more')}
            onKeyDown={onKey}
            variants={reduce ? undefined : pop}
            initial="initial"
            animate="animate"
            exit="exit"
            className="absolute start-0 top-full z-50 mt-3 w-56 rounded-xl border border-border bg-surface p-1 text-sm shadow-lift"
          >
            {items.map((n) => (
              <NavLink
                key={n.to}
                to={n.to}
                role="menuitem"
                tabIndex={-1}
                onClick={() => setOpen(false)}
                className={({ isActive }) =>
                  clsx('block rounded-lg px-3 py-2 font-medium outline-none transition focus-visible:bg-surface-2', isActive ? 'bg-brand-50 text-brand-700 dark:bg-brand-500/15 dark:text-brand-200' : 'text-muted hover:bg-surface-2 hover:text-fg')
                }
              >
                {n.label}
              </NavLink>
            ))}
          </motion.div>
        )}
      </AnimatePresence>
    </div>
  )
}
