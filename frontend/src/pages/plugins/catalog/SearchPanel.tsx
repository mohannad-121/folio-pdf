import { useId, useState, type FormEvent } from 'react'
import { useNavigate } from 'react-router-dom'
import { motion, useReducedMotion } from 'motion/react'
import { Bookmark, ChevronLeft, ChevronRight, Download, FileText, Info, MessageSquare, Paperclip, Plus, Search, SlidersHorizontal, TextCursorInput } from 'lucide-react'
import clsx from 'clsx'
import { downloadUrl } from '../../../lib/api'
import { Badge, Button, Card, EmptyState, toast } from '../../../components/ui'
import {
  errorMessage,
  exportSearch,
  openDocument,
  search,
  SCOPES,
  type CatalogIndex,
  type Scope,
  type SearchBody,
  type SearchHit,
  type SearchResponse,
} from './catalogApi'

const SCOPE_ICON: Record<Scope, typeof FileText> = {
  text: FileText,
  comments: MessageSquare,
  bookmarks: Bookmark,
  fields: TextCursorInput,
  metadata: Info,
  attachments: Paperclip,
}

const SCOPE_LABEL: Record<Scope, string> = Object.fromEntries(SCOPES.map((s) => [s.value, s.label])) as Record<Scope, string>

const PAGE_SIZE = 20

export function SearchPanel({ indexes, searchIds, onCreate }: { indexes: CatalogIndex[]; searchIds: string[] | 'all'; onCreate: () => void }) {
  const navigate = useNavigate()
  const reduce = useReducedMotion()
  const qId = useId()
  const [q, setQ] = useState('')
  const [scopes, setScopes] = useState<Scope[]>(SCOPES.map((s) => s.value))
  const [showOptions, setShowOptions] = useState(false)
  const [matchCase, setMatchCase] = useState(false)
  const [wholeWords, setWholeWords] = useState(true)
  const [proximity, setProximity] = useState(0)
  const [sort, setSort] = useState<SearchBody['sort']>('relevance')
  const [author, setAuthor] = useState('')
  const [titleContains, setTitleContains] = useState('')
  const [after, setAfter] = useState('')
  const [before, setBefore] = useState('')
  const [busy, setBusy] = useState(false)
  const [exporting, setExporting] = useState(false)
  const [opening, setOpening] = useState<string | null>(null)
  const [result, setResult] = useState<SearchResponse | null>(null)
  const [lastBody, setLastBody] = useState<SearchBody | null>(null)
  const [error, setError] = useState<string | null>(null)

  const noTargets = indexes.length === 0 || (searchIds !== 'all' && searchIds.length === 0)

  const body = (page: number): SearchBody => ({
    index_ids: searchIds,
    q: q.trim(),
    scope: scopes,
    filters: { author, title_contains: titleContains, modified_after: after, modified_before: before },
    match_case: matchCase,
    whole_words: wholeWords,
    proximity,
    page,
    page_size: PAGE_SIZE,
    sort,
  })

  const run = async (b: SearchBody) => {
    setBusy(true)
    setError(null)
    try {
      setResult(await search(b))
      setLastBody(b)
    } catch (e) {
      setError(errorMessage(e))
      setResult(null)
    } finally {
      setBusy(false)
    }
  }

  const submit = (e: FormEvent) => {
    e.preventDefault()
    if (!q.trim() || scopes.length === 0 || noTargets) return
    void run(body(1))
  }

  const goPage = (page: number) => {
    if (lastBody) void run({ ...lastBody, page })
  }

  const doExport = async () => {
    if (!lastBody) return
    setExporting(true)
    try {
      const res = await exportSearch(lastBody)
      const file = res.outputs[0]
      if (file) {
        const a = document.createElement('a')
        a.href = downloadUrl(file)
        a.download = file.name
        a.click()
      }
    } catch (e) {
      toast.error('Export failed', errorMessage(e))
    } finally {
      setExporting(false)
    }
  }

  const openHit = async (docId: string, hit: SearchHit | null) => {
    const key = `${docId}:${hit?.page ?? ''}`
    setOpening(key)
    try {
      const res = await openDocument(docId, hit?.page ?? null)
      navigate(`/view/${res.file.file_id}?page=${res.page}`)
    } catch (e) {
      toast.error('Could not open the document', errorMessage(e))
    } finally {
      setOpening(null)
    }
  }

  const toggleScope = (s: Scope) => setScopes((cur) => (cur.includes(s) ? cur.filter((x) => x !== s) : [...cur, s]))

  return (
    <div className="space-y-4">
      <Card padding="md">
        <form onSubmit={submit} className="space-y-4" role="search">
          <label htmlFor={qId} className="sr-only">
            Search query
          </label>
          <div className="flex flex-col gap-2 sm:flex-row">
            <div className="relative flex-1">
              <Search className="pointer-events-none absolute top-1/2 left-3 size-4 -translate-y-1/2 text-muted" aria-hidden="true" />
              <input
                id={qId}
                className="field pl-9"
                value={q}
                onChange={(e) => setQ(e.target.value)}
                placeholder='budget "fiscal year" OR forecast*'
                autoComplete="off"
              />
            </div>
            <Button type="submit" loading={busy} disabled={!q.trim() || scopes.length === 0 || noTargets}>
              Search
            </Button>
          </div>
          <fieldset>
            <legend className="mb-2 text-xs font-medium text-muted">Look in</legend>
            <div className="flex flex-wrap gap-2">
              {SCOPES.map(({ value, label }) => {
                const Icon = SCOPE_ICON[value]
                const on = scopes.includes(value)
                return (
                  <label
                    key={value}
                    className={clsx(
                      'inline-flex cursor-pointer items-center gap-1.5 rounded-full px-3 py-1 text-xs font-medium ring-1 ring-inset transition-colors',
                      on ? 'bg-brand-50 text-brand-700 ring-brand-200 dark:bg-brand-500/15 dark:text-brand-300 dark:ring-brand-500/30' : 'bg-surface text-muted ring-border hover:text-fg',
                    )}
                  >
                    <input type="checkbox" className="sr-only" checked={on} onChange={() => toggleScope(value)} />
                    <Icon size={13} aria-hidden="true" />
                    {label}
                  </label>
                )
              })}
              <button
                type="button"
                className="ml-auto inline-flex items-center gap-1.5 rounded-full px-3 py-1 text-xs font-medium text-muted hover:bg-surface-2 hover:text-fg"
                aria-expanded={showOptions}
                onClick={() => setShowOptions((v) => !v)}
              >
                <SlidersHorizontal size={13} aria-hidden="true" /> Options
              </button>
            </div>
          </fieldset>
          {showOptions && (
            <motion.div initial={reduce ? false : { opacity: 0, height: 0 }} animate={{ opacity: 1, height: 'auto' }} className="overflow-hidden">
              <div className="grid gap-4 rounded-xl bg-surface-2/60 p-4 ring-1 ring-inset ring-border sm:grid-cols-2 lg:grid-cols-3">
                <label className="flex items-center gap-2 text-sm">
                  <input type="checkbox" className="size-4 accent-brand-600" checked={matchCase} onChange={(e) => setMatchCase(e.target.checked)} /> Match case
                </label>
                <label className="flex items-center gap-2 text-sm">
                  <input type="checkbox" className="size-4 accent-brand-600" checked={wholeWords} onChange={(e) => setWholeWords(e.target.checked)} /> Whole words only
                </label>
                <label className="text-sm">
                  <span className="mb-1 block font-medium">Proximity (words apart)</span>
                  <input
                    type="number"
                    min={0}
                    max={100}
                    className="field tabular"
                    value={proximity}
                    onChange={(e) => setProximity(Math.max(0, Math.min(100, Number(e.target.value) || 0)))}
                  />
                </label>
                <label className="text-sm">
                  <span className="mb-1 block font-medium">Author contains</span>
                  <input className="field" value={author} onChange={(e) => setAuthor(e.target.value)} />
                </label>
                <label className="text-sm">
                  <span className="mb-1 block font-medium">Title or file name contains</span>
                  <input className="field" value={titleContains} onChange={(e) => setTitleContains(e.target.value)} />
                </label>
                <label className="text-sm">
                  <span className="mb-1 block font-medium">Sort documents by</span>
                  <select className="field" value={sort} onChange={(e) => setSort(e.target.value as SearchBody['sort'])}>
                    <option value="relevance">Relevance</option>
                    <option value="name">Name</option>
                    <option value="modified">Date modified</option>
                  </select>
                </label>
                <label className="text-sm">
                  <span className="mb-1 block font-medium">Modified after</span>
                  <input type="date" className="field" value={after} onChange={(e) => setAfter(e.target.value)} />
                </label>
                <label className="text-sm">
                  <span className="mb-1 block font-medium">Modified before</span>
                  <input type="date" className="field" value={before} onChange={(e) => setBefore(e.target.value)} />
                </label>
                <p className="text-xs text-muted sm:col-span-2 lg:col-span-3">
                  Query syntax: words are combined with AND; use "quotes" for phrases, <code>word*</code> for prefixes, <code>OR</code>, <code>NOT</code>, parentheses and{' '}
                  <code>NEAR(a b, 5)</code>.
                </p>
              </div>
            </motion.div>
          )}
          <p className="text-xs text-muted">
            {indexes.length === 0
              ? 'No indexes yet.'
              : searchIds === 'all'
                ? `Searching all ${indexes.length} ${indexes.length === 1 ? 'index' : 'indexes'}.`
                : searchIds.length === 0
                  ? 'Tick at least one index on the left.'
                  : `Searching ${indexes
                      .filter((i) => searchIds.includes(i.id))
                      .map((i) => i.name)
                      .join(', ')}.`}
          </p>
        </form>
      </Card>

      {indexes.length === 0 && (
        <Card padding="md">
          <EmptyState
            icon={<Search />}
            title="Build an index first"
            description="Create an index and add PDFs to it. Searching is instant afterwards, even across thousands of pages."
            action={
              <Button size="sm" leftIcon={<Plus />} onClick={onCreate}>
                New index
              </Button>
            }
          />
        </Card>
      )}

      {error && (
        <Card padding="sm" className="border-red-300 text-sm text-red-700 dark:border-red-500/40 dark:text-red-300" role="alert">
          {error}
        </Card>
      )}

      {result && (
        <div className="space-y-3" aria-live="polite">
          <div className="flex flex-wrap items-center justify-between gap-2 px-1">
            <p className="text-sm text-muted">
              <span className="font-semibold text-fg tabular">{result.total_hits}</span> {result.total_hits === 1 ? 'hit' : 'hits'} in{' '}
              <span className="font-semibold text-fg tabular">{result.total_docs}</span> {result.total_docs === 1 ? 'document' : 'documents'}
              <span className="ml-2 text-xs tabular">({result.took_ms} ms)</span>
            </p>
            {result.total_hits > 0 && (
              <Button size="sm" variant="secondary" leftIcon={<Download />} loading={exporting} onClick={() => void doExport()}>
                Export CSV
              </Button>
            )}
          </div>
          {result.warnings.map((w) => (
            <p key={w} className="rounded-lg bg-amber-50 px-3 py-2 text-xs text-amber-800 ring-1 ring-inset ring-amber-200 dark:bg-amber-500/10 dark:text-amber-300 dark:ring-amber-500/30">
              {w}
            </p>
          ))}
          {result.results.length === 0 ? (
            <Card padding="md">
              <EmptyState compact icon={<Search />} title="No matches" description="Try fewer words, a prefix search (word*), or include more places to look in." />
            </Card>
          ) : (
            <ul className="space-y-3">
              {result.results.map((doc) => (
                <li key={doc.doc_id}>
                  <Card padding="none" className="overflow-hidden">
                    <div className="flex flex-wrap items-start gap-3 border-b border-border px-4 py-3">
                      <FileText className="mt-0.5 size-5 shrink-0 text-muted" aria-hidden="true" />
                      <div className="min-w-0 flex-1">
                        <button
                          type="button"
                          className="truncate text-left text-sm font-semibold hover:text-brand-600 hover:underline dark:hover:text-brand-300"
                          onClick={() => void openHit(doc.doc_id, null)}
                        >
                          {doc.title || doc.name}
                        </button>
                        <div className="mt-0.5 flex flex-wrap gap-x-3 text-xs text-muted">
                          {doc.title && <span className="truncate">{doc.name}</span>}
                          {doc.author && <span>{doc.author}</span>}
                          <span>
                            {doc.pages} {doc.pages === 1 ? 'page' : 'pages'}
                          </span>
                          {indexes.length > 1 && <span>in {doc.index_name}</span>}
                        </div>
                      </div>
                      <div className="flex items-center gap-2">
                        <Badge tone="brand">
                          {doc.total_hits} {doc.total_hits === 1 ? 'hit' : 'hits'}
                        </Badge>
                        <span className="h-1.5 w-16 overflow-hidden rounded-full bg-surface-3" title={`Relevance ${doc.relevance}%`}>
                          <span className="block h-full rounded-full bg-brand-500" style={{ width: `${Math.max(6, doc.relevance)}%` }} />
                        </span>
                      </div>
                    </div>
                    <ul className="divide-y divide-border">
                      {doc.hits.map((hit, i) => {
                        const Icon = SCOPE_ICON[hit.scope]
                        const key = `${doc.doc_id}:${hit.page ?? ''}`
                        return (
                          <li key={`${hit.scope}-${hit.page}-${i}`}>
                            <button
                              type="button"
                              className="flex w-full items-start gap-3 px-4 py-2.5 text-left transition-colors hover:bg-surface-2 focus-visible:bg-surface-2 focus-visible:outline-none"
                              onClick={() => void openHit(doc.doc_id, hit)}
                              disabled={opening === key}
                              aria-label={`Open ${doc.name}${hit.page ? ` on page ${hit.page}` : ''}`}
                            >
                              <span className="mt-0.5 flex w-20 shrink-0 items-center gap-1.5 text-xs text-muted" title={SCOPE_LABEL[hit.scope]}>
                                <Icon size={13} aria-hidden="true" />
                                <span className="tabular">{hit.page ? `p. ${hit.page}` : SCOPE_LABEL[hit.scope]}</span>
                              </span>
                              <span className="min-w-0 flex-1 text-sm leading-relaxed">
                                {/* Snippets are HTML-escaped by the server; only <mark> tags are added. */}
                                <span
                                  className="[&_mark]:rounded-sm [&_mark]:bg-amber-200 [&_mark]:px-0.5 [&_mark]:text-fg dark:[&_mark]:bg-amber-400/30"
                                  dangerouslySetInnerHTML={{ __html: hit.snippet }}
                                />
                                {hit.author && <span className="ml-2 text-xs text-muted">- {hit.author}</span>}
                              </span>
                            </button>
                          </li>
                        )
                      })}
                    </ul>
                    {doc.total_hits > doc.hits.length && (
                      <p className="border-t border-border px-4 py-2 text-xs text-muted">
                        {doc.total_hits - doc.hits.length} more {doc.total_hits - doc.hits.length === 1 ? 'hit' : 'hits'} in this document (export CSV to see them all).
                      </p>
                    )}
                  </Card>
                </li>
              ))}
            </ul>
          )}
          {result.pages > 1 && (
            <nav className="flex items-center justify-center gap-2" aria-label="Result pages">
              <Button size="sm" variant="secondary" leftIcon={<ChevronLeft />} disabled={result.page <= 1 || busy} onClick={() => goPage(result.page - 1)}>
                Previous
              </Button>
              <span className="text-sm text-muted tabular">
                {result.page} / {result.pages}
              </span>
              <Button size="sm" variant="secondary" rightIcon={<ChevronRight />} disabled={result.page >= result.pages || busy} onClick={() => goPage(result.page + 1)}>
                Next
              </Button>
            </nav>
          )}
        </div>
      )}
    </div>
  )
}
