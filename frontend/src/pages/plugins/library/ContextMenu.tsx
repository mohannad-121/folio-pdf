import { useEffect, useLayoutEffect, useRef, useState, type ReactNode } from 'react'
import { createPortal } from 'react-dom'
import clsx from 'clsx'

export interface MenuItem {
  id: string
  label: string
  icon?: ReactNode
  danger?: boolean
  disabled?: boolean
  onSelect: () => void
  /** Draw a divider above this item. */
  separator?: boolean
}

/** A small keyboard-accessible menu at a viewport position (right-click or the ⋮ button). */
export default function ContextMenu({ x, y, items, onClose, label }: { x: number; y: number; items: MenuItem[]; onClose: () => void; label: string }) {
  const ref = useRef<HTMLDivElement>(null)
  const [pos, setPos] = useState({ left: x, top: y })
  const restore = useRef<HTMLElement | null>(null)

  useLayoutEffect(() => {
    const el = ref.current
    if (!el) return
    const r = el.getBoundingClientRect()
    const left = Math.max(8, Math.min(x, window.innerWidth - r.width - 8))
    const top = Math.max(8, y + r.height > window.innerHeight - 8 ? y - r.height : y)
    setPos({ left, top })
  }, [x, y])

  useEffect(() => {
    restore.current = document.activeElement as HTMLElement | null
    ref.current?.querySelector<HTMLButtonElement>('button:not([disabled])')?.focus()
    const onDown = (e: MouseEvent) => {
      if (ref.current && !ref.current.contains(e.target as Node)) onClose()
    }
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        e.preventDefault()
        onClose()
      }
    }
    const onScroll = () => onClose()
    document.addEventListener('mousedown', onDown)
    document.addEventListener('keydown', onKey)
    window.addEventListener('resize', onScroll)
    window.addEventListener('scroll', onScroll, true)
    return () => {
      document.removeEventListener('mousedown', onDown)
      document.removeEventListener('keydown', onKey)
      window.removeEventListener('resize', onScroll)
      window.removeEventListener('scroll', onScroll, true)
      restore.current?.focus?.()
    }
  }, [onClose])

  const onKeyDown = (e: React.KeyboardEvent) => {
    const buttons = Array.from(ref.current?.querySelectorAll<HTMLButtonElement>('button:not([disabled])') ?? [])
    const i = buttons.indexOf(document.activeElement as HTMLButtonElement)
    let next = -1
    if (e.key === 'ArrowDown') next = (i + 1) % buttons.length
    else if (e.key === 'ArrowUp') next = (i - 1 + buttons.length) % buttons.length
    else if (e.key === 'Home') next = 0
    else if (e.key === 'End') next = buttons.length - 1
    else if (e.key === 'Tab') {
      e.preventDefault()
      onClose()
      return
    }
    if (next >= 0) {
      e.preventDefault()
      buttons[next]?.focus()
    }
  }

  return createPortal(
    <div
      ref={ref}
      role="menu"
      aria-label={label}
      onKeyDown={onKeyDown}
      onContextMenu={(e) => e.preventDefault()}
      style={{ left: pos.left, top: pos.top }}
      className="fixed z-[120] min-w-52 overflow-hidden rounded-xl border border-border bg-surface p-1 shadow-lift ring-1 ring-black/5 dark:ring-white/5"
    >
      {items.map((it) => (
        <div key={it.id}>
          {it.separator && <div className="my-1 h-px bg-border" role="separator" />}
          <button
            type="button"
            role="menuitem"
            disabled={it.disabled}
            onClick={() => {
              onClose()
              it.onSelect()
            }}
            className={clsx(
              'flex w-full items-center gap-2.5 rounded-lg px-2.5 py-1.5 text-left text-sm outline-none transition-colors disabled:opacity-40 [&_svg]:size-4 [&_svg]:shrink-0',
              it.danger ? 'text-red-600 hover:bg-red-50 focus:bg-red-50 dark:text-red-400 dark:hover:bg-red-500/10 dark:focus:bg-red-500/10' : 'text-fg hover:bg-surface-2 focus:bg-surface-2',
            )}
          >
            <span className={clsx(!it.danger && 'text-muted')}>{it.icon}</span>
            {it.label}
          </button>
        </div>
      ))}
    </div>,
    document.body,
  )
}
