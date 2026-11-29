/** Sidebar: spell check of the whole document with one-click corrections (queued as text edits). */
import clsx from 'clsx'
import { Check, ChevronRight, EyeOff, SpellCheck } from 'lucide-react'
import { useState } from 'react'
import { fixSpelling, ignoreSpelling, occurrenceRect, runSpellcheck } from '../editing'
import { useViewer, type Misspelling } from '../store'
import { inputCls, Spinner } from './ui'
import { useT } from '../../lib/i18n'

const LANGUAGES: [string, string][] = [
  ['en', 'English'],
  ['de', 'Deutsch'],
  ['es', 'Español'],
  ['fr', 'Français'],
  ['it', 'Italiano'],
  ['nl', 'Nederlands'],
  ['pt', 'Português'],
  ['ru', 'Русский'],
  ['ar', 'العربية'],
  ['fa', 'فارسی'],
  ['lv', 'Latviešu'],
  ['eu', 'Euskara'],
]

export default function SpellingPanel() {
  const t = useT()
  const sp = useViewer((s) => s.spelling)
  const setSpelling = useViewer((s) => s.setSpelling)
  const running = sp.status === 'running'
  return (
    <div className="flex h-full flex-col">
      <div className="flex items-center gap-1.5 border-b border-neutral-200 p-2 dark:border-neutral-800">
        <select aria-label={t('viewer.spellingPanel.dictionaryLanguage')} value={sp.language} onChange={(e) => setSpelling({ language: e.target.value })} className={clsx(inputCls, 'h-8 min-w-0 flex-1 py-0 text-xs')}>
          {LANGUAGES.map(([v, label]) => (
            <option key={v} value={v}>
              {label}
            </option>
          ))}
        </select>
        <button type="button" disabled={running} onClick={() => void runSpellcheck()} className="inline-flex h-8 shrink-0 items-center gap-1.5 rounded-md bg-brand-600 px-2.5 text-xs font-medium text-white hover:bg-brand-700 disabled:opacity-60">
          {running ? <Spinner className="h-3.5 w-3.5 border-white/40 border-t-white" /> : <SpellCheck size={14} />}
          {sp.status === 'done' ? t('viewer.spellingPanel.checkAgain') : t('viewer.spellingPanel.checkSpelling')}
        </button>
      </div>
      <div className="px-3 py-1.5 text-xs text-neutral-500" aria-live="polite">
        {sp.status === 'idle' && t('viewer.spellingPanel.findsMisspelledWordsInThe')}
        {running && t('viewer.spellingPanel.checking')}
        {sp.status === 'done' && (sp.items.length ? t('viewer.spellingPanel.lengthWordValueToReview', { length: sp.items.length, value: sp.items.length === 1 ? '' : 's', wordsChecked: sp.wordsChecked }) : t('viewer.spellingPanel.noSpellingIssuesInWordschecked', { wordsChecked: sp.wordsChecked }))}
        {(sp.status === 'error' || sp.status === 'unavailable') && <span className={sp.status === 'error' ? 'text-red-600 dark:text-red-400' : undefined}>{sp.message}</span>}
        {sp.status === 'done' && sp.message && <span className="mt-1 block text-amber-600 dark:text-amber-400">{sp.message}</span>}
      </div>
      <ul className="min-h-0 flex-1 overflow-auto pb-2">
        {sp.items.map((m) => (
          <SpellingItem key={m.word} item={m} />
        ))}
      </ul>
      <p className="border-t border-neutral-200 px-3 py-2 text-[11px] leading-snug text-neutral-400 dark:border-neutral-800">{t('viewer.spellingPanel.asYouTypeInText')}</p>
    </div>
  )
}

function SpellingItem({ item }: { item: Misspelling }) {
  const t = useT()
  const [open, setOpen] = useState(false)
  const [custom, setCustom] = useState('')
  const [busy, setBusy] = useState(false)
  const first = item.occurrences[0]
  const show = async () => {
    if (!first) return
    const rect = await occurrenceRect(first)
    useViewer.getState().scrollToPage(first.page, rect)
  }
  const fix = async (replacement: string, all: boolean) => {
    if (!replacement || busy) return
    setBusy(true)
    try {
      const n = await fixSpelling(item, replacement, all ? item.occurrences : item.occurrences.slice(0, 1))
      if (n) useViewer.getState().notify('success', `“${item.word}” → “${replacement}” (${n}) — save to apply`, { label: t('common.undo'), onClick: () => useViewer.getState().undo() })
    } finally {
      setBusy(false)
    }
  }
  return (
    <li className="border-b border-neutral-100 dark:border-neutral-800/70">
      <div className="flex items-center gap-1 px-2 py-1.5">
        <button
          type="button"
          aria-expanded={open}
          onClick={() => {
            setOpen(!open)
            if (!open) void show()
          }}
          className="flex min-w-0 flex-1 items-center gap-1.5 rounded px-1 py-0.5 text-left text-sm hover:bg-neutral-100 dark:hover:bg-neutral-800"
        >
          <ChevronRight size={13} className={clsx('shrink-0 text-neutral-400 transition-transform motion-reduce:transition-none', open && 'rotate-90')} />
          <span className="truncate font-medium text-red-600 underline decoration-red-400 decoration-wavy underline-offset-2 dark:text-red-400">{item.word}</span>
          <span className="shrink-0 text-[11px] tabular-nums text-neutral-400">
            ×{item.count} · p.{first?.page ?? '?'}
          </span>
        </button>
        <button type="button" aria-label={t('viewer.spellingPanel.ignoreWord', { word: item.word })} title={t('viewer.spellingPanel.ignore')} onClick={() => ignoreSpelling(item)} className="grid h-6 w-6 shrink-0 place-items-center rounded text-neutral-400 hover:bg-neutral-100 hover:text-neutral-700 dark:hover:bg-neutral-800 dark:hover:text-neutral-200">
          <EyeOff size={13} />
        </button>
      </div>
      {open && (
        <div className="space-y-1.5 px-3 pb-2">
          {item.suggestions.length ? (
            <div className="flex flex-wrap gap-1">
              {item.suggestions.map((sug) => (
                <span key={sug} className="inline-flex overflow-hidden rounded-md border border-neutral-300 text-xs dark:border-neutral-600">
                  <button type="button" disabled={busy} onClick={() => void fix(sug, false)} className="px-1.5 py-0.5 hover:bg-brand-50 disabled:opacity-50 dark:hover:bg-brand-900/30" title={t('viewer.spellingPanel.replaceThisOneWithSug', { sug })}>
                    {sug}
                  </button>
                  {item.occurrences.length > 1 && (
                    <button type="button" disabled={busy} onClick={() => void fix(sug, true)} className="border-l border-neutral-300 px-1 py-0.5 text-[10px] text-neutral-500 hover:bg-brand-50 disabled:opacity-50 dark:border-neutral-600 dark:hover:bg-brand-900/30" title={t('viewer.spellingPanel.replaceAllLengthWithSug', { length: item.occurrences.length, sug })}>
                      {t('viewer.spellingPanel.all')}
                    </button>
                  )}
                </span>
              ))}
            </div>
          ) : (
            <p className="text-[11px] text-neutral-500">{t('viewer.spellingPanel.noSuggestions')}</p>
          )}
          <form
            className="flex items-center gap-1"
            onSubmit={(e) => {
              e.preventDefault()
              void fix(custom.trim(), item.occurrences.length > 1)
            }}
          >
            <input value={custom} onChange={(e) => setCustom(e.target.value)} placeholder={t('viewer.spellingPanel.correctSpelling')} aria-label={t('viewer.spellingPanel.correctSpellingOfWord', { word: item.word })} className={clsx(inputCls, 'h-7 py-0 text-xs')} spellCheck />
            <button type="submit" aria-label={t('common.replace')} disabled={!custom.trim() || busy} className="grid h-7 w-7 shrink-0 place-items-center rounded-md bg-brand-600 text-white hover:bg-brand-700 disabled:opacity-50">
              {busy ? <Spinner className="h-3 w-3 border-white/40 border-t-white" /> : <Check size={13} />}
            </button>
          </form>
        </div>
      )}
    </li>
  )
}
