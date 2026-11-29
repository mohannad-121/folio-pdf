/** Multi-select popover for choosing redaction codes from the active code set (plus free codes). */
import { useEffect, useId, useMemo, useRef, useState, type KeyboardEvent } from 'react'
import { ChevronDown, Plus } from 'lucide-react'
import clsx from 'clsx'
import type { Code } from './policiesApi'
import { checkboxCls, inputCls } from './sharedUtils'
import { useT } from '../../../lib/i18n'

export interface CodePickerProps {
  codes: Code[]
  value: string[]
  onChange: (v: string[]) => void
  /** Accessible name, e.g. "Codes for hit 3". */
  label: string
  size?: 'xs' | 'sm'
  placeholder?: string
  align?: 'left' | 'right'
}

export default function CodePicker({ codes, value, onChange, label, size = 'xs', placeholder = 'No code', align = 'left' }: CodePickerProps) {
  const t = useT()
  const [open, setOpen] = useState(false)
  const [query, setQuery] = useState('')
  const root = useRef<HTMLDivElement>(null)
  const button = useRef<HTMLButtonElement>(null)
  const search = useRef<HTMLInputElement>(null)
  const panelId = useId()

  useEffect(() => {
    if (!open) return
    const onDown = (e: PointerEvent) => {
      if (root.current && !root.current.contains(e.target as Node)) setOpen(false)
    }
    document.addEventListener('pointerdown', onDown)
    window.setTimeout(() => search.current?.focus(), 0)
    return () => document.removeEventListener('pointerdown', onDown)
  }, [open])

  const all = useMemo(() => {
    const known = new Set(codes.map((c) => c.code))
    return [...codes, ...value.filter((v) => !known.has(v)).map((v) => ({ code: v, description: t('policies.codePicker.customCode') }))]
  }, [codes, value, t])
  const q = query.trim().toLowerCase()
  const shown = q ? all.filter((c) => c.code.toLowerCase().includes(q) || c.description.toLowerCase().includes(q)) : all
  const canAdd = !!query.trim() && query.trim().length <= 64 && !all.some((c) => c.code.toLowerCase() === q)

  const toggle = (code: string) => onChange(value.includes(code) ? value.filter((v) => v !== code) : [...value, code])
  const close = () => {
    setOpen(false)
    setQuery('')
    button.current?.focus()
  }
  const onKey = (e: KeyboardEvent) => {
    if (e.key === 'Escape') {
      e.stopPropagation()
      close()
    }
  }

  return (
    <div ref={root} className="relative inline-block max-w-full" onKeyDown={onKey}>
      <button
        ref={button}
        type="button"
        aria-haspopup="dialog"
        aria-expanded={open}
        aria-controls={open ? panelId : undefined}
        aria-label={`${label}: ${value.length ? value.join(', ') : placeholder}`}
        onClick={() => setOpen((o) => !o)}
        className={clsx(
          'inline-flex max-w-full items-center gap-1 rounded-md border border-border-strong bg-surface font-mono text-fg transition hover:bg-surface-2 focus-visible:outline-2 focus-visible:outline-brand-500',
          size === 'xs' ? 'h-7 px-2 text-[11px]' : 'h-9 px-3 text-xs',
          !value.length && 'font-sans text-muted',
        )}
      >
        <span className="min-w-0 truncate">{value.length ? value.join(', ') : placeholder}</span>
        <ChevronDown size={12} className="shrink-0" aria-hidden="true" />
      </button>
      {open && (
        <div id={panelId} role="dialog" aria-label={label} className={clsx('absolute z-30 mt-1 w-72 max-w-[80vw] rounded-xl border border-border bg-surface p-2 shadow-lift', align === 'right' ? 'right-0' : 'left-0')}>
          <input
            ref={search}
            className={clsx(inputCls, 'mb-2 h-8 py-1 text-xs')}
            placeholder={t('policies.codePicker.filterOrTypeANew')}
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === 'Enter') {
                e.preventDefault()
                if (canAdd) {
                  onChange([...value, query.trim()])
                  setQuery('')
                } else if (shown.length === 1) toggle(shown[0].code)
              }
            }}
            aria-label={t('policies.codePicker.filterCodes')}
          />
          <ul className="max-h-60 space-y-0.5 overflow-y-auto">
            {shown.map((c) => (
              <li key={c.code}>
                <label className="flex cursor-pointer items-start gap-2 rounded-md px-2 py-1.5 hover:bg-surface-2">
                  <input type="checkbox" className={clsx(checkboxCls, 'mt-0.5')} checked={value.includes(c.code)} onChange={() => toggle(c.code)} />
                  <span className="min-w-0">
                    <span className="block font-mono text-xs font-semibold">{c.code}</span>
                    {c.description && <span className="line-clamp-2 block text-[11px] text-muted">{c.description}</span>}
                  </span>
                </label>
              </li>
            ))}
            {!shown.length && !canAdd && <li className="px-2 py-3 text-center text-xs text-muted">{t('policies.codePicker.noCodesMatch')}</li>}
          </ul>
          {canAdd && (
            <button
              type="button"
              className="mt-1 flex w-full items-center gap-1.5 rounded-md px-2 py-1.5 text-left text-xs font-medium text-brand-600 hover:bg-surface-2 dark:text-brand-300"
              onClick={() => {
                onChange([...value, query.trim()])
                setQuery('')
              }}
            >
              <Plus size={12} aria-hidden="true" /> {t('policies.codePicker.addQuery', { query: query.trim() })}
            </button>
          )}
          <div className="mt-2 flex items-center justify-between border-t border-border pt-2">
            <button type="button" className="rounded px-1.5 py-1 text-xs text-muted hover:text-fg disabled:opacity-40" disabled={!value.length} onClick={() => onChange([])}>
              {t('common.clear')}
            </button>
            <button type="button" className="rounded px-2 py-1 text-xs font-medium text-fg hover:bg-surface-2" onClick={close}>
              {t('common.done')}
            </button>
          </div>
        </div>
      )}
    </div>
  )
}
