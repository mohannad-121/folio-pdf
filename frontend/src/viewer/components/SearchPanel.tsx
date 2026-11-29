/**
 * Find (client-side, over pdf.js text content; hits are highlighted on the overlay) and Replace
 * (queues `replace_text` ops from the text-span geometry; see editing.ts). Ctrl+F / Ctrl+H.
 */
import clsx from 'clsx'
import { CaseSensitive, ChevronDown, ChevronUp, Regex, Replace, Search, WholeWord, X } from 'lucide-react'
import { useCallback, useEffect, useRef, useState } from 'react'
import { replaceAll, replaceCurrent } from '../editing'
import { getPage, getTextItems, type PDFDocumentProxy } from '../pdfjs'
import { useViewer } from '../store'
import { buildMatcher, matchRanges, type MatchOptions } from '../textedit'
import type { RectT, SearchHit } from '../types'
import { IconButton, inputCls, Spinner } from './ui'
import { useShortcutLabel } from '../shortcuts'

async function searchDocument(doc: PDFDocumentProxy, re: RegExp, signal: { cancelled: boolean }, onPage?: (hits: SearchHit[]) => void): Promise<SearchHit[]> {
  const all: SearchHit[] = []
  for (let p = 1; p <= doc.numPages; p++) {
    if (signal.cancelled) break
    const page = await getPage(doc, p)
    const items = await getTextItems(page)
    // Build a flat string with per-char item index.
    let text = ''
    const owner: number[] = []
    const offset: number[] = []
    items.forEach((it, idx) => {
      for (let c = 0; c < it.str.length; c++) {
        owner.push(idx)
        offset.push(c)
      }
      text += it.str
      if (it.hasEOL) {
        text += ' '
        owner.push(idx)
        offset.push(it.str.length)
      }
    })
    for (const [i, end] of matchRanges(text, re)) {
      // group matched chars by item → rects
      const rects: RectT[] = []
      let cur: { idx: number; a: number; b: number } | null = null
      for (let c = i; c < end; c++) {
        const idx = owner[c]
        const off = offset[c]
        if (cur && cur.idx === idx) cur.b = off + 1
        else {
          if (cur) rects.push(itemRect(items[cur.idx], cur.a, cur.b))
          cur = { idx, a: off, b: off + 1 }
        }
      }
      if (cur) rects.push(itemRect(items[cur.idx], cur.a, cur.b))
      const snippet = text.slice(Math.max(0, i - 30), Math.min(text.length, end + 30)).replace(/\s+/g, ' ')
      for (const r of rects) all.push({ page: p, rect: r, text: snippet })
    }
    onPage?.(all.slice())
  }
  return all
}

function itemRect(it: { str: string; rect: RectT }, a: number, b: number): RectT {
  const len = Math.max(1, it.str.length)
  const w = it.rect[2] - it.rect[0]
  return [it.rect[0] + (w * a) / len, it.rect[1], it.rect[0] + (w * b) / len, it.rect[3]]
}

export default function SearchPanel() {
  const doc = useViewer((s) => s.doc)
  const search = useViewer((s) => s.search)
  const setSearch = useViewer((s) => s.setSearch)
  const replaceOpen = useViewer((s) => s.replaceOpen)
  const replaceKey = useShortcutLabel('find-replace')
  const pendingReplacements = useViewer((s) => s.ops.filter((p) => p.op.type === 'replace_text').length)
  const [query, setQuery] = useState(search.query)
  const [replacement, setReplacement] = useState('')
  const [busy, setBusy] = useState<string | null>(null)
  const [patternError, setPatternError] = useState<string | null>(null)
  const runRef = useRef<{ cancelled: boolean } | null>(null)

  const run = useCallback(
    async (q: string, opts: MatchOptions) => {
      if (runRef.current) runRef.current.cancelled = true
      setPatternError(null)
      if (!doc || !q.trim()) {
        setSearch({ query: q, ...opts, hits: [], index: -1, running: false })
        return
      }
      const re = buildMatcher(q, opts)
      if (re instanceof Error) {
        setPatternError(re.message)
        setSearch({ query: q, ...opts, hits: [], index: -1, running: false })
        return
      }
      const signal = { cancelled: false }
      runRef.current = signal
      setSearch({ query: q, ...opts, hits: [], index: -1, running: true })
      try {
        const hits = await searchDocument(doc, re, signal, (partial) => {
          if (!signal.cancelled) setSearch({ hits: partial })
        })
        if (signal.cancelled) return
        setSearch({ hits, index: hits.length ? 0 : -1, running: false })
        if (hits.length) useViewer.getState().scrollToPage(hits[0].page, hits[0].rect)
      } catch (e) {
        if (!signal.cancelled) {
          setSearch({ running: false })
          useViewer.getState().notify('error', `Search failed: ${(e as Error).message}`)
        }
      }
    },
    [doc, setSearch],
  )

  useEffect(() => () => void (runRef.current && (runRef.current.cancelled = true)), [])

  const opts: MatchOptions = { matchCase: search.matchCase, wholeWord: search.wholeWord, regex: search.regex }
  const toggle = (patch: Partial<MatchOptions>) => void run(query, { ...opts, ...patch })

  const goto = (idx: number) => {
    const hits = search.hits
    if (!hits.length) return
    const i = ((idx % hits.length) + hits.length) % hits.length
    setSearch({ index: i })
    useViewer.getState().scrollToPage(hits[i].page, hits[i].rect)
  }

  const ensureSearched = async (): Promise<boolean> => {
    if (query !== search.query || !search.hits.length) {
      await run(query, opts)
      return useViewer.getState().search.hits.length > 0
    }
    return true
  }

  const doReplace = async () => {
    if (!(await ensureSearched())) return
    setBusy('one')
    try {
      await replaceCurrent(replacement)
    } finally {
      setBusy(null)
    }
  }
  const doReplaceAll = async (scope: 'page' | 'all') => {
    if (!query.trim()) return
    if (query !== search.query) await run(query, opts)
    setBusy(scope)
    try {
      await replaceAll(replacement, scope)
    } finally {
      setBusy(null)
    }
  }

  const replaceDisabled = !query.trim() || !!busy || search.running || !!patternError

  return (
    <div className="flex h-full flex-col">
      <form
        className="flex flex-col gap-1.5 border-b border-neutral-200 p-2 dark:border-neutral-800"
        onSubmit={(e) => {
          e.preventDefault()
          if (query === search.query && search.hits.length) goto(search.index + 1)
          else void run(query, opts)
        }}
      >
        <div className="flex items-center gap-1">
          <IconButton label={replaceOpen ? 'Hide replace' : 'Show replace'} active={replaceOpen} onClick={() => useViewer.getState().setReplaceOpen(!replaceOpen)} className="h-7 w-7" shortcut={replaceKey}>
            <Replace size={15} />
          </IconButton>
          <div className="relative min-w-0 flex-1">
            <Search size={14} className="pointer-events-none absolute left-2 top-1/2 -translate-y-1/2 text-neutral-400" />
            <input
              data-search-input
              aria-label="Find"
              aria-invalid={!!patternError}
              value={query}
              onChange={(e) => setQuery(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === 'Enter' && e.shiftKey) {
                  e.preventDefault()
                  goto(search.index - 1)
                }
              }}
              placeholder="Find in document…"
              className={clsx(inputCls, 'pl-7 pr-6', patternError && 'border-red-500 focus:border-red-500')}
              autoFocus
            />
            {query && (
              <button
                type="button"
                aria-label="Clear"
                onClick={() => {
                  setQuery('')
                  setPatternError(null)
                  setSearch({ query: '', hits: [], index: -1 })
                }}
                className="absolute right-1 top-1/2 -translate-y-1/2 rounded p-0.5 text-neutral-400 hover:text-neutral-700 dark:hover:text-neutral-200"
              >
                <X size={13} />
              </button>
            )}
          </div>
        </div>
        <div className="flex items-center gap-0.5 pl-8" role="group" aria-label="Match options">
          <IconButton label="Match case" active={search.matchCase} onClick={() => toggle({ matchCase: !search.matchCase })} className="h-6 w-6">
            <CaseSensitive size={15} />
          </IconButton>
          <IconButton label="Whole words" active={search.wholeWord} onClick={() => toggle({ wholeWord: !search.wholeWord })} className="h-6 w-6">
            <WholeWord size={15} />
          </IconButton>
          <IconButton label="Regular expression" active={search.regex} onClick={() => toggle({ regex: !search.regex })} className="h-6 w-6">
            <Regex size={14} />
          </IconButton>
        </div>
        {patternError && (
          <p role="alert" className="pl-8 text-[11px] text-red-600 dark:text-red-400">
            {patternError}
          </p>
        )}
        {replaceOpen && (
          <div className="flex flex-col gap-1.5 pl-8">
            <input
              data-replace-input
              aria-label="Replace with"
              value={replacement}
              onChange={(e) => setReplacement(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === 'Enter') {
                  e.preventDefault()
                  if (e.ctrlKey || e.metaKey) void doReplaceAll('all')
                  else void doReplace()
                }
              }}
              placeholder={search.regex ? 'Replace with ($1 for groups)…' : 'Replace with…'}
              className={inputCls}
            />
            <div className="flex flex-wrap gap-1">
              <button type="button" disabled={replaceDisabled} onClick={() => void doReplace()} className="inline-flex items-center gap-1 rounded-md border border-neutral-300 px-2 py-1 text-xs hover:bg-neutral-50 disabled:cursor-not-allowed disabled:opacity-50 dark:border-neutral-600 dark:hover:bg-neutral-800" title="Replace this match (Enter)">
                {busy === 'one' && <Spinner className="h-3 w-3" />} Replace
              </button>
              <button type="button" disabled={replaceDisabled} onClick={() => void doReplaceAll('page')} className="inline-flex items-center gap-1 rounded-md border border-neutral-300 px-2 py-1 text-xs hover:bg-neutral-50 disabled:cursor-not-allowed disabled:opacity-50 dark:border-neutral-600 dark:hover:bg-neutral-800">
                {busy === 'page' && <Spinner className="h-3 w-3" />} All on page
              </button>
              <button type="button" disabled={replaceDisabled} onClick={() => void doReplaceAll('all')} className="inline-flex items-center gap-1 rounded-md bg-brand-600 px-2 py-1 text-xs font-medium text-white hover:bg-brand-700 disabled:cursor-not-allowed disabled:opacity-50" title="Replace in every page (Ctrl+Enter)">
                {busy === 'all' && <Spinner className="h-3 w-3 border-white/40 border-t-white" />} Replace all
              </button>
            </div>
            {pendingReplacements > 0 && (
              <p className="text-[11px] text-neutral-500">
                {pendingReplacements} edited line{pendingReplacements === 1 ? '' : 's'} pending (outlined on the page) ·{' '}
                <button type="button" className="text-brand-600 underline dark:text-brand-300" onClick={() => useViewer.getState().undo()}>
                  Undo
                </button>
              </p>
            )}
            <p className="text-[11px] leading-snug text-neutral-400">Edited lines are retyped in one font on save; the document’s own font is kept when it is embedded.</p>
          </div>
        )}
      </form>
      <div className="flex items-center gap-1 px-2 py-1 text-xs text-neutral-500" aria-live="polite">
        {search.running ? (
          <>
            <Spinner className="h-3 w-3" /> Searching… {search.hits.length} so far
          </>
        ) : search.query ? (
          <span>
            {search.hits.length} result{search.hits.length === 1 ? '' : 's'}
            {search.hits.length > 0 && ` · ${search.index + 1} of ${search.hits.length}`}
          </span>
        ) : (
          <span>Press Enter to search</span>
        )}
        <span className="flex-1" />
        <IconButton label="Previous" disabled={!search.hits.length} onClick={() => goto(search.index - 1)} className="h-6 w-6" shortcut="Shift+Enter">
          <ChevronUp size={14} />
        </IconButton>
        <IconButton label="Next" disabled={!search.hits.length} onClick={() => goto(search.index + 1)} className="h-6 w-6" shortcut="Enter">
          <ChevronDown size={14} />
        </IconButton>
      </div>
      <ul className="min-h-0 flex-1 overflow-auto text-xs">
        {search.hits.map((h, i) => (
          <li key={i}>
            <button type="button" onClick={() => goto(i)} className={clsx('flex w-full items-start gap-2 px-3 py-1.5 text-left hover:bg-neutral-100 dark:hover:bg-neutral-800', i === search.index && 'bg-brand-50 dark:bg-brand-900/30')}>
              <span className="shrink-0 tabular-nums text-neutral-400">p.{h.page}</span>
              <span className="line-clamp-2 text-neutral-700 dark:text-neutral-300">{highlightSnippet(h.text, search.query, opts)}</span>
            </button>
          </li>
        ))}
      </ul>
    </div>
  )
}

function highlightSnippet(text: string, q: string, opts: MatchOptions): React.ReactNode {
  if (!q) return text
  const re = buildMatcher(q, opts)
  if (re instanceof Error) return text
  const [range] = matchRanges(text, re)
  if (!range) return text
  const [i, j] = range
  return (
    <>
      {text.slice(0, i)}
      <mark className="rounded bg-yellow-200 px-0.5 dark:bg-yellow-700/60">{text.slice(i, j)}</mark>
      {text.slice(j)}
    </>
  )
}
