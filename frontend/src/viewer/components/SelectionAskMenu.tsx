/**
 * "Ask AI" on a text selection (read mode): Explain, Summarize selection, or a free question. The
 * assistant side panel opens with the question prefilled (its ask-on-ready prop), quoting the
 * selected text and its page ("p. N") so the answer can cite it. Hidden when AI is disabled.
 *
 * Mounted per page by PageView; it watches selections inside that page only.
 */
import clsx from 'clsx'
import { BookOpenText, MessageCircleQuestion, Send, Sparkles, X } from 'lucide-react'
import { useCallback, useRef, useState, type RefObject } from 'react'
import { pdfRectToCss, type PageGeom } from '../coords'
import { useTextSelection } from '../hooks/useTextSelection'
import { askAssistant, useAiEnabled } from '../services'
import { useT } from '../../lib/i18n'

const MAX_QUOTE = 4000

function quoteFor(text: string): string {
  const clean = text.replace(/\s+/g, ' ').trim()
  return clean.length > MAX_QUOTE ? `${clean.slice(0, MAX_QUOTE)}…` : clean
}

function selectionQuestion(kind: 'explain' | 'summarize' | 'ask', text: string, page: number, question = ''): string {
  const quote = `"${quoteFor(text)}" (p. ${page})`
  if (kind === 'explain') return `Explain this passage from p. ${page} in plain language:\n\n${quote}`
  if (kind === 'summarize') return `Summarize this selection from p. ${page}:\n\n${quote}`
  return `${question.trim()}\n\nAbout this passage from p. ${page}:\n\n${quote}`
}

export default function SelectionAskMenu({ page, geom, pageRef }: { page: number; geom: PageGeom; pageRef: RefObject<HTMLDivElement | null> }) {
  const t = useT()
  const enabled = useAiEnabled()
  const geomFor = useCallback((p: number) => (p === page ? geom : null), [page, geom])
  const { selection, clear } = useTextSelection(pageRef, geomFor, enabled)
  const [asking, setAsking] = useState(false)
  const [q, setQ] = useState('')
  const inputRef = useRef<HTMLInputElement>(null)

  // A new selection resets the free-question box (state adjusted while rendering, not in an effect).
  const [prevSel, setPrevSel] = useState(selection)
  if (prevSel !== selection) {
    setPrevSel(selection)
    setAsking(false)
    setQ('')
  }

  if (!enabled || !selection) return null
  const rects = selection.byPage.get(page)
  if (!rects?.length || !selection.text.trim()) return null
  // Above the first line of the selection, so it does not cover the markup toolbar shown below it.
  const css = rects.map((r) => pdfRectToCss(geom, r))
  const top = Math.min(...css.map((c) => c.top))
  const left = Math.min(...css.map((c) => c.left))
  const right = Math.max(...css.map((c) => c.left + c.width))

  const send = (kind: 'explain' | 'summarize' | 'ask') => {
    if (kind === 'ask' && !q.trim()) {
      inputRef.current?.focus()
      return
    }
    askAssistant(selectionQuestion(kind, selection.text, page, q))
    clear()
  }
  const btn = 'inline-flex h-7 items-center gap-1 rounded px-2 text-xs font-medium hover:bg-white/15 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-white/60'
  return (
    <div
      data-selection-popover
      role="toolbar"
      aria-label={t('viewer.selectionAskMenu.askAiAboutTheSelection')}
      className="v-fade-in absolute z-30 flex -translate-x-1/2 -translate-y-full items-center gap-0.5 rounded-lg bg-brand-700 p-1 text-white shadow-xl dark:bg-brand-600"
      style={{ left: (left + right) / 2, top: Math.max(0, top - 8) }}
      onPointerDown={(e) => e.stopPropagation()}
      onKeyDown={(e) => {
        e.stopPropagation()
        if (e.key === 'Escape') clear()
      }}
    >
      {!asking ? (
        <>
          <Sparkles size={14} className="mx-1 shrink-0 opacity-80" aria-hidden />
          <button type="button" className={btn} onClick={() => send('explain')}>
            <BookOpenText size={13} /> {t('viewer.selectionAskMenu.explain')}
          </button>
          <button type="button" className={btn} onClick={() => send('summarize')}>
            {t('viewer.selectionAskMenu.summarizeSelection')}
          </button>
          <button type="button" className={btn} onClick={() => (setAsking(true), setTimeout(() => inputRef.current?.focus(), 0))}>
            <MessageCircleQuestion size={13} /> {t('viewer.selectionAskMenu.askAi')}
          </button>
        </>
      ) : (
        <form
          className="flex items-center gap-1"
          onSubmit={(e) => {
            e.preventDefault()
            send('ask')
          }}
        >
          <input ref={inputRef} value={q} onChange={(e) => setQ(e.target.value)} maxLength={1000} placeholder={t('viewer.selectionAskMenu.askAboutThisPassage')} aria-label={t('viewer.selectionAskMenu.yourQuestion')} className="h-7 w-56 rounded bg-white/95 px-2 text-xs text-neutral-900 placeholder:text-neutral-500 focus:outline-none" />
          <button type="submit" className={clsx(btn, 'px-1.5')} aria-label={t('common.ask')} disabled={!q.trim()}>
            <Send size={13} />
          </button>
          <button type="button" className={clsx(btn, 'px-1.5')} aria-label={t('common.back')} onClick={() => setAsking(false)}>
            <X size={13} />
          </button>
        </form>
      )}
    </div>
  )
}
