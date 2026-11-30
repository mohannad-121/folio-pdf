import { Check, Globe } from 'lucide-react'
import { useEffect, useRef, useState } from 'react'
import clsx from 'clsx'
import { LANGUAGES, detectLanguage, useLang, useT, type LangPref } from '../lib/i18n'
import { navigateToLang } from '../lib/langPath'
import { Tooltip } from './ui'

/** Header language menu (globe). "Match browser" follows navigator.language. Remembered locally. */
export default function LanguageSwitcher({ className }: { className?: string }) {
  const t = useT()
  const pref = useLang((s) => s.pref)
  const setPref = useLang((s) => s.setPref)
  const [open, setOpen] = useState(false)
  const btn = useRef<HTMLButtonElement>(null)
  const list = useRef<HTMLUListElement>(null)
  const detected = LANGUAGES.find((l) => l.code === detectLanguage()) ?? LANGUAGES[0]
  const options: { value: LangPref; label: string; hint?: string; lang?: string }[] = [
    { value: 'auto', label: t('layout.languageAuto', { name: detected.name }) },
    ...LANGUAGES.map((l) => ({ value: l.code as LangPref, label: l.name, hint: l.english, lang: l.code })),
  ]

  useEffect(() => {
    if (!open) return
    const onDown = (e: PointerEvent) => {
      const el = e.target as Node
      if (!list.current?.contains(el) && !btn.current?.contains(el)) setOpen(false)
    }
    window.addEventListener('pointerdown', onDown)
    requestAnimationFrame(() => list.current?.querySelector<HTMLElement>('[aria-selected="true"]')?.focus())
    return () => window.removeEventListener('pointerdown', onDown)
  }, [open])

  const choose = (v: LangPref) => {
    setPref(v)
    // Public pages have one URL per language (/ar/tools/merge); move the address bar along.
    navigateToLang(v === 'auto' ? detectLanguage() : v)
    setOpen(false)
    btn.current?.focus()
  }
  const onKey = (e: React.KeyboardEvent<HTMLUListElement>) => {
    const items = Array.from(e.currentTarget.querySelectorAll<HTMLElement>('[role="option"]'))
    const i = items.indexOf(document.activeElement as HTMLElement)
    if (e.key === 'Escape') {
      e.preventDefault()
      setOpen(false)
      btn.current?.focus()
    } else if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
      e.preventDefault()
      items[(i + (e.key === 'ArrowDown' ? 1 : -1) + items.length) % items.length]?.focus()
    } else if (e.key === 'Home' || e.key === 'End') {
      e.preventDefault()
      items[e.key === 'Home' ? 0 : items.length - 1]?.focus()
    } else if (e.key === 'Tab') setOpen(false)
  }

  return (
    <div className={clsx('relative', className)}>
      <Tooltip label={t('layout.language')} side="bottom">
        <button
          ref={btn}
          type="button"
          onClick={() => setOpen((o) => !o)}
          aria-haspopup="listbox"
          aria-expanded={open}
          aria-label={`${t('layout.language')}: ${LANGUAGES.find((l) => l.code === t.lang)?.name ?? ''}`}
          className="grid size-9 place-items-center rounded-lg text-muted transition hover:bg-surface-2 hover:text-fg"
        >
          <Globe size={17} />
        </button>
      </Tooltip>
      {open && (
        <ul
          ref={list}
          role="listbox"
          aria-label={t('layout.language')}
          onKeyDown={onKey}
          className="absolute end-0 top-full z-50 mt-2 w-60 rounded-xl border border-border bg-surface p-1 text-sm shadow-lift"
        >
          {options.map((o) => {
            const sel = o.value === pref
            return (
              <li
                key={o.value}
                role="option"
                aria-selected={sel}
                tabIndex={-1}
                lang={o.lang}
                onClick={() => choose(o.value)}
                onKeyDown={(e) => {
                  if (e.key === 'Enter' || e.key === ' ') {
                    e.preventDefault()
                    choose(o.value)
                  }
                }}
                className={clsx('flex cursor-pointer items-center gap-2 rounded-lg px-2.5 py-1.5 outline-none hover:bg-surface-2 focus-visible:bg-surface-2', sel ? 'font-medium text-fg' : 'text-muted')}
              >
                <span className="flex-1">{o.label}</span>
                {o.hint && o.hint !== o.label && <span className="text-xs text-muted-2">{o.hint}</span>}
                <Check size={14} className={clsx('shrink-0 text-brand-500', !sel && 'invisible')} aria-hidden="true" />
              </li>
            )
          })}
          <li role="presentation" className="mt-1 border-t border-border px-2.5 pt-1.5 pb-1 text-[11px] text-muted-2">
            {t('layout.languageNote')}
          </li>
        </ul>
      )}
    </div>
  )
}
