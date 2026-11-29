/**
 * Find (client-side, over pdf.js text content; hits are highlighted on the overlay) and Replace
 * (queues `replace_text` ops from the text-span geometry; see editing.ts). Ctrl+F / Ctrl+H.
 *
 * Large documents with an embedded AM PDF Editor index (FolioIndex.json.gz) scan only its candidate
 * pages; a stale index is reported. "Include bookmarks / comments" also list matching personal
 * bookmarks and comments from the viewer store next to the text hits.
 */
import clsx from 'clsx'
import { AlertTriangle, Bookmark, CaseSensitive, ChevronDown, ChevronUp, DatabaseZap, MessageSquare, Regex, Replace, Search, WholeWord, X } from 'lucide-react'
import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { replaceAll, replaceCurrent } from '../editing'
import { fetchComments } from '../comments'
import { planSearch, searchBookmarks, searchComments, searchDocument, type ExtraHit, type SearchPlan } from '../search'
import { useViewer } from '../store'
import { buildMatcher, matchRanges, type MatchOptions } from '../textedit'
import { IconButton, inputCls, Spinner } from './ui'
import { useShortcutLabel } from '../shortcuts'
import type { CommentItem } from '../types'
import { useT } from '../../lib/i18n'

const EXTRA_KEY = 'folio.viewer.find.extras'

function loadExtras(): { bookmarks: boolean; comments: boolean } {
  try {
    const raw = JSON.parse(localStorage.getItem(EXTRA_KEY) ?? '{}') as Record<string, unknown>
    return { bookmarks: raw.bookmarks === true, comments: raw.comments === true }
  } catch {
    return { bookmarks: false, comments: false }
  }
}

export default function SearchPanel() {
  const t = useT()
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
  const [plan, setPlan] = useState<SearchPlan | null>(null)
  const [extras, setExtras] = useState(loadExtras)
  const fileId = useViewer((s) => s.fileId)
  const bookmarks = useViewer((s) => s.bookmarks)
  const storeComments = useViewer((s) => s.comments)
  const [ownComments, setOwnComments] = useState<{ fileId: string; items: CommentItem[] } | null>(null)
  const [commentsFailure, setCommentsFailure] = useState<{ fileId: string; message: string } | null>(null)
  const commentsError = commentsFailure && commentsFailure.fileId === fileId ? commentsFailure.message : null
  const commentItems = storeComments.status === 'ready' && storeComments.fileId === fileId ? storeComments.items : ownComments?.fileId === fileId ? ownComments.items : null

  // Comments come from the store when the Comments panel has loaded them; otherwise fetch once.
  useEffect(() => {
    if (!extras.comments || !fileId || commentItems) return
    let gone = false
    fetchComments(fileId, useViewer.getState().password)
      .then((r) => {
        if (gone) return
        setOwnComments({ fileId, items: r.comments })
        setCommentsFailure(null)
      })
      .catch((e: Error) => !gone && setCommentsFailure({ fileId, message: e.message }))
    return () => {
      gone = true
    }
  }, [extras.comments, fileId, commentItems])

  const setExtra = (patch: Partial<typeof extras>) => {
    const next = { ...extras, ...patch }
    setExtras(next)
    try {
      localStorage.setItem(EXTRA_KEY, JSON.stringify(next))
    } catch {
      /* private mode */
    }
  }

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
        const st = useViewer.getState()
        const p = await planSearch(doc, q, opts, { fileId: st.fileId, password: st.password }).catch(() => null)
        if (signal.cancelled) return
        setPlan(p)
        const hits = await searchDocument(
          doc,
          re,
          signal,
          (partial) => {
            if (!signal.cancelled) setSearch({ hits: partial })
          },
          p?.pages,
        )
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

  const extraHits = useMemo<ExtraHit[]>(() => {
    if (!search.query.trim() || (!extras.bookmarks && !extras.comments)) return []
    const re = buildMatcher(search.query, { matchCase: search.matchCase, wholeWord: search.wholeWord, regex: search.regex })
    if (re instanceof Error) return []
    return [...(extras.bookmarks ? searchBookmarks(bookmarks, re) : []), ...(extras.comments && commentItems ? searchComments(commentItems, re) : [])]
  }, [search.query, search.matchCase, search.wholeWord, search.regex, extras.bookmarks, extras.comments, bookmarks, commentItems])

  const openExtra = (h: ExtraHit) => {
    const st = useViewer.getState()
    if (h.rect) st.focusRect(h.page, h.rect)
    else st.scrollToPage(h.page)
  }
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
          <IconButton label={replaceOpen ? t('viewer.searchPanel.hideReplace') : t('viewer.searchPanel.showReplace')} active={replaceOpen} onClick={() => useViewer.getState().setReplaceOpen(!replaceOpen)} className="h-7 w-7" shortcut={replaceKey}>
            <Replace size={15} />
          </IconButton>
          <div className="relative min-w-0 flex-1">
            <Search size={14} className="pointer-events-none absolute left-2 top-1/2 -translate-y-1/2 text-neutral-400" />
            <input
              data-search-input
              aria-label={t('common.find')}
              aria-invalid={!!patternError}
              value={query}
              onChange={(e) => setQuery(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === 'Enter' && e.shiftKey) {
                  e.preventDefault()
                  goto(search.index - 1)
                }
              }}
              placeholder={t('viewer.searchPanel.findInDocument')}
              className={clsx(inputCls, 'pl-7 pr-6', patternError && 'border-red-500 focus:border-red-500')}
              autoFocus
            />
            {query && (
              <button
                type="button"
                aria-label={t('common.clear')}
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
        <div className="flex items-center gap-0.5 pl-8" role="group" aria-label={t('viewer.searchPanel.matchOptions')}>
          <IconButton label={t('viewer.searchPanel.matchCase')} active={search.matchCase} onClick={() => toggle({ matchCase: !search.matchCase })} className="h-6 w-6">
            <CaseSensitive size={15} />
          </IconButton>
          <IconButton label={t('viewer.searchPanel.wholeWords')} active={search.wholeWord} onClick={() => toggle({ wholeWord: !search.wholeWord })} className="h-6 w-6">
            <WholeWord size={15} />
          </IconButton>
          <IconButton label={t('viewer.searchPanel.regularExpression')} active={search.regex} onClick={() => toggle({ regex: !search.regex })} className="h-6 w-6">
            <Regex size={14} />
          </IconButton>
          <span className="mx-1 h-4 w-px bg-neutral-200 dark:bg-neutral-700" aria-hidden="true" />
          <IconButton label={t('viewer.searchPanel.includeBookmarks')} active={extras.bookmarks} onClick={() => setExtra({ bookmarks: !extras.bookmarks })} className="h-6 w-6">
            <Bookmark size={14} />
          </IconButton>
          <IconButton label={t('viewer.searchPanel.includeComments')} active={extras.comments} onClick={() => setExtra({ comments: !extras.comments })} className="h-6 w-6">
            <MessageSquare size={14} />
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
              aria-label={t('viewer.searchPanel.replaceWith')}
              value={replacement}
              onChange={(e) => setReplacement(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === 'Enter') {
                  e.preventDefault()
                  if (e.ctrlKey || e.metaKey) void doReplaceAll('all')
                  else void doReplace()
                }
              }}
              placeholder={search.regex ? t('viewer.searchPanel.replaceWith1ForGroups') : t('viewer.searchPanel.replaceWith2')}
              className={inputCls}
            />
            <div className="flex flex-wrap gap-1">
              <button type="button" disabled={replaceDisabled} onClick={() => void doReplace()} className="inline-flex items-center gap-1 rounded-md border border-neutral-300 px-2 py-1 text-xs hover:bg-neutral-50 disabled:cursor-not-allowed disabled:opacity-50 dark:border-neutral-600 dark:hover:bg-neutral-800" title={t('viewer.searchPanel.replaceThisMatchEnter')}>
                {busy === 'one' && <Spinner className="h-3 w-3" />} {t('common.replace')}
              </button>
              <button type="button" disabled={replaceDisabled} onClick={() => void doReplaceAll('page')} className="inline-flex items-center gap-1 rounded-md border border-neutral-300 px-2 py-1 text-xs hover:bg-neutral-50 disabled:cursor-not-allowed disabled:opacity-50 dark:border-neutral-600 dark:hover:bg-neutral-800">
                {busy === 'page' && <Spinner className="h-3 w-3" />} {t('viewer.searchPanel.allOnPage')}
              </button>
              <button type="button" disabled={replaceDisabled} onClick={() => void doReplaceAll('all')} className="inline-flex items-center gap-1 rounded-md bg-brand-600 px-2 py-1 text-xs font-medium text-white hover:bg-brand-700 disabled:cursor-not-allowed disabled:opacity-50" title={t('viewer.searchPanel.replaceInEveryPageCtrl')}>
                {busy === 'all' && <Spinner className="h-3 w-3 border-white/40 border-t-white" />} {t('viewer.searchPanel.replaceAll')}
              </button>
            </div>
            {pendingReplacements > 0 && (
              <p className="text-[11px] text-neutral-500">
                {t('viewer.searchPanel.pendingreplacementsEditedLineValuePending', { pendingReplacements, value: pendingReplacements === 1 ? '' : 's' })}
                <button type="button" className="text-brand-600 underline dark:text-brand-300" onClick={() => useViewer.getState().undo()}>
                  {t('common.undo')}
                </button>
              </p>
            )}
            <p className="text-[11px] leading-snug text-neutral-400">{t('viewer.searchPanel.editedLinesAreRetypedIn')}</p>
          </div>
        )}
      </form>
      <div className="flex items-center gap-1 px-2 py-1 text-xs text-neutral-500" aria-live="polite">
        {search.running ? (
          <>
            <Spinner className="h-3 w-3" /> {t('viewer.searchPanel.searchingLengthSoFar', { length: search.hits.length })}
          </>
        ) : search.query ? (
          <span>
            {t('viewer.searchPanel.lengthResultValue', { length: search.hits.length, value: search.hits.length === 1 ? '' : 's' })}
            {search.hits.length > 0 && t('viewer.searchPanel.countOfLength', { count: search.index + 1, length: search.hits.length })}
          </span>
        ) : (
          <span>{t('viewer.searchPanel.pressEnterToSearch')}</span>
        )}
        <span className="flex-1" />
        <IconButton label={t('common.previous')} disabled={!search.hits.length} onClick={() => goto(search.index - 1)} className="h-6 w-6" shortcut="Shift+Enter">
          <ChevronUp size={14} />
        </IconButton>
        <IconButton label={t('common.next')} disabled={!search.hits.length} onClick={() => goto(search.index + 1)} className="h-6 w-6" shortcut="Enter">
          <ChevronDown size={14} />
        </IconButton>
      </div>
      {plan?.index && (plan.stale || plan.pages || plan.note) && (
        <div className={clsx('mx-2 mb-1 flex items-start gap-1.5 rounded-md px-2 py-1 text-[11px] leading-snug', plan.stale ? 'bg-amber-50 text-amber-800 dark:bg-amber-900/30 dark:text-amber-200' : 'bg-neutral-100 text-neutral-600 dark:bg-neutral-800 dark:text-neutral-300')} role={plan.stale ? 'alert' : 'status'}>
          {plan.stale ? <AlertTriangle size={12} className="mt-0.5 shrink-0" aria-hidden="true" /> : <DatabaseZap size={12} className="mt-0.5 shrink-0" aria-hidden="true" />}
          <span>
            {plan.stale
              ? t('viewer.searchPanel.staleIndexTheEmbeddedSearch')
              : plan.pages
                ? t('viewer.searchPanel.embeddedIndexSearchedLengthCandidate', { length: plan.pages.length, value: plan.pages.length === 1 ? '' : 's', numPages: doc?.numPages ?? plan.index.pageCount })
                : plan.note}
          </span>
        </div>
      )}
      <ul className="min-h-0 flex-1 overflow-auto text-xs">
        {(extras.bookmarks || extras.comments) && search.query && !search.running && (
          <li className="border-b border-neutral-100 pb-1 dark:border-neutral-800">
            <p className="px-3 pb-0.5 pt-1.5 text-[10px] font-semibold uppercase tracking-wide text-neutral-400">
              {t('viewer.searchPanel.bookmarksCommentsLength', { length: extraHits.length })}
            </p>
            {extras.comments && !commentItems && !commentsError && (
              <p className="flex items-center gap-1.5 px-3 py-1 text-neutral-500">
                <Spinner className="h-3 w-3" /> {t('viewer.searchPanel.loadingComments')}
              </p>
            )}
            {commentsError && <p className="px-3 py-1 text-red-600 dark:text-red-400">{t('viewer.searchPanel.commentsCouldNotBeLoaded', { commentsError })}</p>}
            {extraHits.length === 0 && (commentItems || !extras.comments) && <p className="px-3 py-1 text-neutral-500">{t('viewer.searchPanel.noMatching')} {extras.bookmarks && extras.comments ? t('viewer.searchPanel.bookmarksOrComments') : extras.bookmarks ? 'bookmarks' : 'comments'}.</p>}
            <ul aria-label={t('viewer.searchPanel.matchingBookmarksAndComments')}>
              {extraHits.map((h) => (
                <li key={h.id}>
                  <button type="button" onClick={() => openExtra(h)} className="flex w-full items-start gap-2 px-3 py-1.5 text-left hover:bg-neutral-100 focus-visible:bg-neutral-100 focus-visible:outline-none dark:hover:bg-neutral-800 dark:focus-visible:bg-neutral-800">
                    {h.kind === 'bookmark' ? <Bookmark size={12} className="mt-0.5 shrink-0 text-brand-500" aria-label={t('viewer.searchPanel.bookmark')} /> : <MessageSquare size={12} className="mt-0.5 shrink-0 text-amber-500" aria-label={t('common.comment')} />}
                    <span className="shrink-0 tabular-nums text-neutral-400">p.{h.page}</span>
                    <span className="min-w-0">
                      {h.kind === 'comment' && <span className="block truncate font-medium text-neutral-600 dark:text-neutral-300">{h.title}</span>}
                      <span className="line-clamp-2 text-neutral-700 dark:text-neutral-300">{highlightSnippet(h.text, search.query, opts)}</span>
                    </span>
                  </button>
                </li>
              ))}
            </ul>
          </li>
        )}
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
