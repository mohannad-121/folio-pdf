/**
 * "Rewrite with AI" for existing text (TextEditLayer): sends the line / paragraph to POST /api/ai/rewrite
 * with a mode, lists the alternatives and "Use" applies one as an undoable `replace_text` op in the
 * original font. Rendered only when the server has AI switched on (see `useAiEnabled`).
 */
import clsx from 'clsx'
import { Check, Loader2, RefreshCw, Sparkles, X } from 'lucide-react'
import { useEffect, useRef, useState } from 'react'
import { ApiError } from '../../lib/api'
import { handleGatingError } from '../../lib/upgrade'
import { aiRewrite, type RewriteMode, type RewriteResult } from '../api'
import { useAiEnabled } from '../services'
import { translate, useT } from '../../lib/i18n'

const MODES: { v: RewriteMode; label: string }[] = [
  { v: 'rewrite', get label() { return translate('common.rewrite') } },
  { v: 'fix-grammar', get label() { return translate('viewer.aiRewritePopover.fixSpellingGrammar') } },
  { v: 'shorten', get label() { return translate('viewer.aiRewritePopover.makeShorter') } },
  { v: 'expand', get label() { return translate('viewer.aiRewritePopover.makeLonger') } },
  { v: 'simplify', get label() { return translate('viewer.aiRewritePopover.simplify') } },
  { v: 'clarify', get label() { return translate('viewer.aiRewritePopover.makeClearer') } },
  { v: 'professional', get label() { return translate('viewer.aiRewritePopover.moreProfessional') } },
  { v: 'formal', get label() { return translate('viewer.aiRewritePopover.moreFormal') } },
  { v: 'casual', get label() { return translate('viewer.aiRewritePopover.moreCasual') } },
  { v: 'translate', get label() { return translate('viewer.aiRewritePopover.translate') } },
]
const MODE_KEY = 'folio.viewer.aiRewriteMode'

function initialMode(): RewriteMode {
  try {
    const v = localStorage.getItem(MODE_KEY) as RewriteMode | null
    return v && MODES.some((m) => m.v === v) ? v : 'rewrite'
  } catch {
    return 'rewrite'
  }
}

/** Toolbar button that opens the rewrite panel; renders nothing when AI is off. */
export function AiRewriteButton({ onClick, active, size = 14 }: { onClick: () => void; active?: boolean; size?: number }) {
  const t = useT()
  const enabled = useAiEnabled()
  if (!enabled) return null
  return (
    <button
      type="button"
      aria-label={t('viewer.aiRewritePopover.rewriteWithAi')}
      aria-pressed={active}
      title={t('viewer.aiRewritePopover.rewriteWithAi')}
      onMouseDown={(e) => e.preventDefault()}
      onClick={onClick}
      className={clsx('grid h-7 w-7 place-items-center rounded-md', active ? 'bg-violet-100 text-violet-700 dark:bg-violet-900/50 dark:text-violet-200' : 'text-violet-600 hover:bg-violet-50 dark:text-violet-300 dark:hover:bg-violet-950/50')}
    >
      <Sparkles size={size} />
    </button>
  )
}

export default function AiRewritePopover({ text, onUse, onClose, className }: { text: string; onUse: (text: string) => void; onClose: () => void; className?: string }) {
  const t = useT()
  const enabled = useAiEnabled()
  const [mode, setMode] = useState<RewriteMode>(initialMode)
  const [language, setLanguage] = useState('English')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [result, setResult] = useState<RewriteResult | null>(null)
  const panel = useRef<HTMLDivElement>(null)
  const seq = useRef(0)

  useEffect(() => {
    panel.current?.querySelector<HTMLElement>('select')?.focus()
  }, [])

  if (!enabled) return null
  const source = text.trim()

  const run = async () => {
    if (!source) {
      setError(t('viewer.aiRewritePopover.thereIsNoTextTo'))
      return
    }
    if (mode === 'translate' && !language.trim()) {
      setError(t('viewer.aiRewritePopover.typeTheLanguageToTranslate'))
      return
    }
    try {
      localStorage.setItem(MODE_KEY, mode)
    } catch {
      // storage unavailable: the mode just is not remembered
    }
    const my = ++seq.current
    setBusy(true)
    setError(null)
    try {
      const r = await aiRewrite(source, mode, { target_language: mode === 'translate' ? language.trim() : undefined, n_alternatives: 3 })
      if (my !== seq.current) return
      setResult(r)
      requestAnimationFrame(() => panel.current?.querySelector<HTMLElement>('[data-use]')?.focus())
    } catch (e) {
      if (my !== seq.current) return
      if (handleGatingError(e)) setError(t('viewer.aiRewritePopover.aiWritingNeedsAHigher'))
      else if (e instanceof ApiError && e.status === 503) setError(t('viewer.aiRewritePopover.theAiAssistantIsNot'))
      else setError((e as Error).message || t('viewer.aiRewritePopover.theRewriteFailed'))
    } finally {
      if (my === seq.current) setBusy(false)
    }
  }

  return (
    <div
      ref={panel}
      data-selection-popover
      role="dialog"
      aria-label={t('viewer.aiRewritePopover.rewriteWithAi')}
      className={clsx('v-fade-in z-20 w-80 max-w-[calc(100vw-2rem)] rounded-lg border border-neutral-200 bg-white p-2 text-xs text-neutral-800 shadow-xl dark:border-neutral-700 dark:bg-neutral-900 dark:text-neutral-100', className)}
      onPointerDown={(e) => e.stopPropagation()}
      onDoubleClick={(e) => e.stopPropagation()}
      onKeyDown={(e) => {
        e.stopPropagation()
        if (e.key === 'Escape') {
          e.preventDefault()
          onClose()
        }
      }}
    >
      <div className="mb-2 flex items-center gap-1.5">
        <Sparkles size={14} className="shrink-0 text-violet-600 dark:text-violet-300" aria-hidden />
        <span className="font-semibold">{t('viewer.aiRewritePopover.rewriteWithAi')}</span>
        <span className="flex-1" />
        <button type="button" aria-label={t('common.close')} onClick={onClose} className="grid h-6 w-6 place-items-center rounded text-neutral-500 hover:bg-neutral-100 dark:hover:bg-neutral-800">
          <X size={13} />
        </button>
      </div>
      <div className="flex items-center gap-1.5">
        <select
          aria-label={t('viewer.aiRewritePopover.howToRewrite')}
          value={mode}
          onChange={(e) => {
            setMode(e.target.value as RewriteMode)
            setResult(null)
          }}
          className="h-7 min-w-0 flex-1 rounded-md border border-neutral-300 bg-white px-1.5 text-xs outline-none focus:border-brand-500 dark:border-neutral-600 dark:bg-neutral-800"
        >
          {MODES.map((m) => (
            <option key={m.v} value={m.v}>
              {m.label}
            </option>
          ))}
        </select>
        <button type="button" onClick={() => void run()} disabled={busy} className="inline-flex h-7 shrink-0 items-center gap-1 rounded-md bg-violet-600 px-2 font-medium text-white hover:bg-violet-700 disabled:opacity-60">
          {busy ? <Loader2 size={13} className="animate-spin" /> : result ? <RefreshCw size={13} /> : <Sparkles size={13} />}
          {result ? t('viewer.aiRewritePopover.again') : t('common.generate')}
        </button>
      </div>
      {mode === 'translate' && (
        <input
          aria-label={t('viewer.aiRewritePopover.targetLanguage')}
          value={language}
          onChange={(e) => setLanguage(e.target.value)}
          onKeyDown={(e) => e.key === 'Enter' && void run()}
          placeholder={t('viewer.aiRewritePopover.languageEGSpanish')}
          className="mt-1.5 h-7 w-full rounded-md border border-neutral-300 bg-white px-1.5 text-xs outline-none focus:border-brand-500 dark:border-neutral-600 dark:bg-neutral-800"
        />
      )}
      <p className="mt-1.5 line-clamp-2 text-[11px] text-neutral-500" title={source}>
        {source || '(empty)'}
      </p>
      {error && (
        <p role="alert" className="mt-2 rounded-md bg-red-50 p-1.5 text-[11px] text-red-700 dark:bg-red-950/40 dark:text-red-300">
          {error}
        </p>
      )}
      {busy && !result && (
        <div className="mt-2 space-y-1.5" aria-live="polite" aria-busy="true">
          {[0, 1].map((i) => (
            <div key={i} className="h-10 animate-pulse rounded-md bg-neutral-100 dark:bg-neutral-800" />
          ))}
        </div>
      )}
      {result && (
        <ul className="mt-2 max-h-72 space-y-1.5 overflow-auto" aria-label={t('viewer.aiRewritePopover.alternatives')}>
          {result.alternatives.map((a, i) => (
            <li key={i} className="rounded-md border border-neutral-200 p-1.5 dark:border-neutral-700">
              <p className="whitespace-pre-wrap break-words text-[12px] leading-snug">{a.text}</p>
              <div className="mt-1 flex items-center gap-1">
                {a.note && <span className="min-w-0 flex-1 truncate text-[10px] text-neutral-500">{a.note}</span>}
                {!a.note && <span className="flex-1" />}
                <button
                  type="button"
                  data-use={i === 0 ? '' : undefined}
                  onClick={() => onUse(a.text)}
                  className="inline-flex h-6 shrink-0 items-center gap-1 rounded bg-brand-600 px-2 text-[11px] font-medium text-white hover:bg-brand-700"
                >
                  <Check size={12} /> {t('common.use')}
                </button>
              </div>
            </li>
          ))}
        </ul>
      )}
      <p className="mt-2 text-[10px] text-neutral-400">{t('viewer.aiRewritePopover.usesTheDocumentsOwnFont')}</p>
    </div>
  )
}
