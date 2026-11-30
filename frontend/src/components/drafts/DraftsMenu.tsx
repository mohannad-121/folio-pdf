/**
 * Header "Drafts" button: shown while unsaved drafts exist (badge with the count). The dropdown
 * lists them, newest first, with Continue editing and Discard. Keyboard: arrows, Home/End, Esc.
 */
import { useEffect, useId, useRef, useState, type KeyboardEvent } from 'react'
import { useLocation } from 'react-router-dom'
import { FileClock, FilePen, Trash, X } from 'lucide-react'
import clsx from 'clsx'
import { useLang } from '../../lib/i18n'
import { relativeTime } from '../services/relativeTime'
import { useD, useDraftActions, useVisibleDrafts } from './useDraftActions'

export default function DraftsMenu() {
  const d = useD()
  const lang = useLang((s) => s.lang)
  const drafts = useVisibleDrafts()
  const { open: openDraft, discard, busy } = useDraftActions()
  const [open, setOpen] = useState(false)
  const btn = useRef<HTMLButtonElement>(null)
  const menu = useRef<HTMLDivElement>(null)
  const id = useId()
  const { pathname } = useLocation()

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

  // Close when the route changes (a draft was opened).
  const [lastPath, setLastPath] = useState(pathname)
  if (lastPath !== pathname) {
    setLastPath(pathname)
    if (open) setOpen(false)
  }
  if (!drafts.length && open) setOpen(false)
  if (!drafts.length) return null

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

  const label = d('drafts.menu', 'Unsaved drafts')
  const latest = drafts[0]
  return (
    <div className="relative">
      <button
        ref={btn}
        type="button"
        onClick={() => setOpen((o) => !o)}
        aria-haspopup="menu"
        aria-expanded={open}
        aria-controls={open ? id : undefined}
        aria-label={`${label} (${drafts.length})`}
        title={d('drafts.menuHint', 'Continue editing “{name}” and other unsaved drafts', { name: latest.name })}
        className={clsx(
          'relative inline-flex h-9 shrink-0 items-center gap-1.5 rounded-lg border px-2.5 text-sm font-medium whitespace-nowrap transition',
          'border-amber-300/80 bg-amber-50 text-amber-900 hover:bg-amber-100 dark:border-amber-700/60 dark:bg-amber-950/40 dark:text-amber-100 dark:hover:bg-amber-900/50',
          'focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-brand-500',
        )}
      >
        <FilePen size={16} aria-hidden="true" />
        <span className="hidden whitespace-nowrap 2xl:inline">{d('drafts.continue', 'Continue editing')}</span>
        <span className="grid min-w-5 place-items-center rounded-full bg-amber-500 px-1 text-[11px] leading-5 font-semibold text-white tabular-nums dark:bg-amber-500" aria-hidden="true">
          {drafts.length}
        </span>
      </button>
      {open && (
        <div
          ref={menu}
          id={id}
          role="menu"
          aria-label={label}
          onKeyDown={onKey}
          className="absolute end-0 top-full z-50 mt-2 w-[min(22rem,calc(100vw-2rem))] overflow-hidden rounded-xl border border-border bg-surface shadow-lift"
        >
          <div className="flex items-center gap-2 border-b border-border px-3 py-2">
            <FileClock size={15} className="text-amber-600 dark:text-amber-400" aria-hidden="true" />
            <span className="flex-1 text-sm font-semibold text-fg">{label}</span>
            <button type="button" onClick={() => setOpen(false)} className="grid size-6 place-items-center rounded-md text-muted-2 hover:bg-surface-2 hover:text-fg" aria-label={d('drafts.close', 'Close')}>
              <X size={14} />
            </button>
          </div>
          <ul className="max-h-80 overflow-y-auto py-1">
            {drafts.map((x) => (
              <li key={x.id} className="group flex items-center gap-1 px-1.5">
                <button
                  type="button"
                  role="menuitem"
                  disabled={busy === x.id}
                  onClick={() => void openDraft(x.id)}
                  className="flex min-w-0 flex-1 items-center gap-2.5 rounded-lg px-2 py-2 text-start hover:bg-surface-2 focus:bg-surface-2 focus:outline-none disabled:opacity-60"
                >
                  <span className="grid size-8 shrink-0 place-items-center rounded-lg bg-amber-100 text-amber-700 dark:bg-amber-900/50 dark:text-amber-200">
                    <FilePen size={15} aria-hidden="true" />
                  </span>
                  <span className="min-w-0 flex-1">
                    <span className="block truncate text-sm font-medium text-fg">{x.name}</span>
                    <span className="block truncate text-xs text-muted">
                      {d('drafts.meta', 'Edited {when} · {n} change(s)', { when: relativeTime(new Date(x.updatedAt).toISOString(), lang), n: x.changes })}
                    </span>
                  </span>
                  <span className="shrink-0 text-xs font-medium text-brand-700 dark:text-brand-300">{busy === x.id ? d('drafts.opening', 'Opening…') : d('drafts.open', 'Open')}</span>
                </button>
                <button
                  type="button"
                  role="menuitem"
                  disabled={busy === x.id}
                  onClick={() => void discard(x.id)}
                  aria-label={d('drafts.discardNamed', 'Discard draft “{name}”', { name: x.name })}
                  title={d('drafts.discard', 'Discard')}
                  className="grid size-8 shrink-0 place-items-center rounded-lg text-muted-2 hover:bg-red-50 hover:text-red-600 focus:bg-red-50 focus:text-red-600 focus:outline-none dark:hover:bg-red-950/40 dark:focus:bg-red-950/40"
                >
                  <Trash size={14} />
                </button>
              </li>
            ))}
          </ul>
          <p className="border-t border-border px-3 py-2 text-[11px] text-muted-2">{d('drafts.footnote', 'Drafts are kept on this device for 30 days. Save the document to keep the changes in the PDF.')}</p>
        </div>
      )}
    </div>
  )
}
