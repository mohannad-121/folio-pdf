import clsx from 'clsx'
import { useEffect, useRef, useState, type ReactNode } from 'react'

/**
 * A toolbar button with a dropdown panel. Closes on outside click and Esc (focus returns to the
 * button). The panel is positioned under the button and kept inside the window.
 */
export function PopoverButton({
  label,
  icon,
  active,
  children,
  shortcut,
  panelClassName,
  align = 'left',
  onOpenChange,
  desc,
  group,
  showLabel,
  text,
}: {
  label: string
  icon: ReactNode
  active?: boolean
  children: (close: () => void) => ReactNode
  shortcut?: string
  panelClassName?: string
  align?: 'left' | 'right'
  onOpenChange?: (open: boolean) => void
  /** Tooltip line saying what the menu holds. */
  desc?: string
  group?: string
  /** Small label under the icon ("Show labels"). */
  showLabel?: boolean
  /** Visible text next to the icon (a labelled button such as "More tools"). */
  text?: string
}) {
  const [open, setOpen] = useState(false)
  const [pos, setPos] = useState<{ left: number; top: number } | null>(null)
  const btnRef = useRef<HTMLButtonElement>(null)
  const panelRef = useRef<HTMLDivElement>(null)

  useEffect(() => {
    onOpenChange?.(open)
    // eslint-disable-next-line react-hooks/exhaustive-deps -- report changes of `open` only
  }, [open])

  useEffect(() => {
    if (!open) return
    const place = () => {
      const b = btnRef.current?.getBoundingClientRect()
      const pw = panelRef.current?.offsetWidth ?? 288
      if (!b) return
      const left = align === 'right' ? b.right - pw : b.left
      setPos({ left: Math.max(8, Math.min(left, window.innerWidth - pw - 8)), top: b.bottom + 6 })
    }
    place()
    const onDown = (e: PointerEvent) => {
      const t = e.target as Node
      if (!panelRef.current?.contains(t) && !btnRef.current?.contains(t)) setOpen(false)
    }
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        e.stopPropagation()
        setOpen(false)
        btnRef.current?.focus()
      }
    }
    window.addEventListener('pointerdown', onDown)
    window.addEventListener('keydown', onKey, true)
    window.addEventListener('resize', place)
    requestAnimationFrame(() => {
      place()
      panelRef.current?.querySelector<HTMLElement>('button, input, select')?.focus()
    })
    return () => {
      window.removeEventListener('pointerdown', onDown)
      window.removeEventListener('keydown', onKey, true)
      window.removeEventListener('resize', place)
    }
  }, [open, align])

  return (
    <>
      <button
        ref={btnRef}
        type="button"
        aria-label={label}
        aria-haspopup="dialog"
        aria-expanded={open}
        data-tip={label}
        data-tip-key={shortcut}
        data-tip-desc={desc}
        data-tip-group={group}
        data-tip-side="bottom"
        onClick={() => setOpen((o) => !o)}
        className={clsx(
          'v-tip relative shrink-0 rounded-md transition focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand-500',
          showLabel ? 'flex h-12 min-w-12 max-w-20 flex-col items-center justify-center gap-0.5 px-1' : text ? 'inline-flex h-8 items-center gap-1.5 px-2 text-xs font-medium' : 'grid h-8 w-8 place-items-center',
          active || open ? 'bg-brand-100 text-brand-700 dark:bg-brand-900/60 dark:text-brand-200' : 'text-neutral-600 hover:bg-neutral-200/70 hover:text-neutral-900 dark:text-neutral-300 dark:hover:bg-neutral-700 dark:hover:text-white',
        )}
      >
        {icon}
        {showLabel ? <span className="max-w-full truncate text-[10px] leading-tight">{text ?? label}</span> : text ? <span className="whitespace-nowrap">{text}</span> : null}
      </button>
      {open && (
        <div
          ref={panelRef}
          role="dialog"
          aria-label={label}
          className={clsx('v-fade-in fixed z-[70] max-h-[calc(100vh-6rem)] w-72 overflow-y-auto rounded-xl border border-neutral-200 bg-white p-3 text-xs text-neutral-700 shadow-2xl dark:border-neutral-700 dark:bg-neutral-900 dark:text-neutral-200', panelClassName)}
          style={pos ?? { left: -9999, top: 0 }}
          onKeyDown={(e) => e.stopPropagation()}
        >
          {children(() => setOpen(false))}
        </div>
      )}
    </>
  )
}

export function MenuSection({ title, children }: { title: string; children: ReactNode }) {
  return (
    <section className="border-t border-neutral-100 py-2 first:border-t-0 first:pt-0 last:pb-0 dark:border-neutral-800">
      <h3 className="mb-1.5 text-[10px] font-semibold uppercase tracking-wide text-neutral-400">{title}</h3>
      <div className="flex flex-col gap-1.5">{children}</div>
    </section>
  )
}

/** A checkbox row with an optional shortcut hint. */
export function CheckRow({ label, checked, onChange, shortcut, disabled }: { label: string; checked: boolean; onChange: (b: boolean) => void; shortcut?: string; disabled?: boolean }) {
  return (
    <label className={clsx('flex cursor-pointer items-center gap-2 rounded px-1 py-0.5 hover:bg-neutral-50 dark:hover:bg-neutral-800/60', disabled && 'pointer-events-none opacity-40')}>
      <input type="checkbox" checked={checked} disabled={disabled} onChange={(e) => onChange(e.target.checked)} className="accent-brand-600" />
      <span className="flex-1">{label}</span>
      {shortcut && <kbd className="rounded border border-neutral-200 px-1 font-sans text-[10px] text-neutral-400 dark:border-neutral-700">{shortcut}</kbd>}
    </label>
  )
}

/** Segmented single-choice control. */
export function Segmented<T extends string>({ value, options, onChange, label }: { value: T; options: { v: T; label: string; icon?: ReactNode }[]; onChange: (v: T) => void; label: string }) {
  return (
    <div role="radiogroup" aria-label={label} className="flex items-center gap-0.5 rounded-md border border-neutral-200 p-0.5 dark:border-neutral-700">
      {options.map((o) => (
        <button
          key={o.v}
          type="button"
          role="radio"
          aria-checked={value === o.v}
          onClick={() => onChange(o.v)}
          className={clsx('flex flex-1 items-center justify-center gap-1 rounded px-1.5 py-1', value === o.v ? 'bg-brand-100 font-medium text-brand-700 dark:bg-brand-900/50 dark:text-brand-200' : 'hover:bg-neutral-100 dark:hover:bg-neutral-800')}
        >
          {o.icon}
          {o.label}
        </button>
      ))}
    </div>
  )
}
