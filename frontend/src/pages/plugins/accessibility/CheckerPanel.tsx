/**
 * Checker: the accessibility audit (/api/review/accessibility) plus the PDF/UA-1 rules
 * (/api/standards/check), merged into one issue list with one-click fixes, and the two forms most
 * fixes need (auto-tag options, document title/language).
 */
import { useCallback, useEffect, useRef, useState } from 'react'
import { Link } from 'react-router-dom'
import { CircleCheck, CircleX, Info, RefreshCw, ShieldCheck, TriangleExclamationPoint, WandSparkles } from 'lucide-react'
import clsx from 'clsx'
import { runTool } from '../../../lib/api'
import { handleGatingError } from '../../../lib/upgrade'
import { Badge, Button, EmptyState, Switch } from '../../../components/ui'
import { LANG_RE, inputCls, labelCls, message } from './a11yApi'
import { useWorkspace, type PanelTab } from './context'
import { ErrorNote, Hint, Loading, PanelHeading } from './common'

type Status = 'pass' | 'fail' | 'warn' | 'na'

interface AuditCheck {
  id: string
  label: string
  status: Status
  detail: string
}

interface UaRule {
  standard: string
  id: string
  status: Status
  message: string
  hits: string[]
  source?: string
}

interface Results {
  fileId: string
  score: number | null
  audit: AuditCheck[]
  auditError: string | null
  rules: UaRule[]
  uaCompliant: boolean | null
  uaError: string | null
}

interface Issue {
  key: string
  source: 'Audit' | 'PDF/UA'
  status: Status
  title: string
  detail: string
  hits: string[]
  ruleId: string
}

const STATUS_ICON = {
  pass: <CircleCheck size={16} className="text-emerald-600 dark:text-emerald-400" aria-hidden="true" />,
  fail: <CircleX size={16} className="text-red-600 dark:text-red-400" aria-hidden="true" />,
  warn: <TriangleExclamationPoint size={16} className="text-amber-600 dark:text-amber-400" aria-hidden="true" />,
  na: <Info size={16} className="text-muted" aria-hidden="true" />,
}

/** Results survive the panel unmounting (tab switches); keyed by file id, small LRU. */
const resultCache = new Map<string, Results>()
function remember(r: Results) {
  resultCache.delete(r.fileId)
  resultCache.set(r.fileId, r)
  while (resultCache.size > 12) resultCache.delete(resultCache.keys().next().value as string)
}

export default function CheckerPanel() {
  const ws = useWorkspace()
  const { fileId, tags } = ws
  const [results, setResults] = useState<Results | null>(() => resultCache.get(fileId) ?? null)
  const [running, setRunning] = useState(false)
  const [showPassed, setShowPassed] = useState(false)
  const [title, setTitle] = useState('')
  const [lang, setLang] = useState('')
  const [displayTitle, setDisplayTitle] = useState(true)
  const [autoOpts, setAutoOpts] = useState({ reading_order: 'column', detect_lists: true, detect_tables: true, mark_headers_footers_as_artifacts: true, heading_detection: 'font-size' })
  const langRef = useRef<HTMLInputElement>(null)
  const titleRef = useRef<HTMLInputElement>(null)
  /** The file id of the newest run; older responses are dropped when they land. */
  const latest = useRef<string | null>(null)
  const seq = useRef(0)

  useEffect(() => {
    if (!tags) return
    setTitle((t) => t || tags.title || '')
    setLang((l) => l || tags.language || '')
  }, [tags])

  const run = useCallback(async () => {
    const mine = ++seq.current
    latest.current = fileId
    setRunning(true)
    const [a, u] = await Promise.allSettled([
      runTool('/api/review/accessibility', { file_id: fileId }),
      runTool('/api/standards/check', { file_id: fileId, standard: 'pdfua-1', use_verapdf: false }),
    ])
    const r: Results = { fileId, score: null, audit: [], auditError: null, rules: [], uaCompliant: null, uaError: null }
    if (a.status === 'fulfilled') {
      r.score = typeof a.value.data.score === 'number' ? a.value.data.score : null
      r.audit = (a.value.data.checks as AuditCheck[]) ?? []
    } else {
      handleGatingError(a.reason)
      r.auditError = message(a.reason)
    }
    if (u.status === 'fulfilled') {
      r.rules = ((u.value.data.rules as UaRule[]) ?? []).filter((x) => x.standard === 'pdfua-1')
      r.uaCompliant = typeof u.value.data.compliant === 'boolean' ? u.value.data.compliant : null
    } else {
      r.uaError = message(u.reason)
    }
    remember(r)
    // Drop stale responses: a newer run started, or the current file changed meanwhile.
    if (mine !== seq.current || latest.current !== r.fileId) return
    setResults(r)
    setRunning(false)
  }, [fileId])

  // Run once on open, and again after every change to the file.
  useEffect(() => {
    const cached = resultCache.get(fileId)
    if (cached) {
      latest.current = fileId
      seq.current++
      setResults(cached)
      setRunning(false)
    } else void run()
  }, [fileId, run])

  const tagged = !!tags?.tagged
  const autotag = (overwrite: boolean) => {
    const body: Record<string, unknown> = { ...autoOpts, overwrite_existing_tags: overwrite, tag_annotations: true, tag_figures: true }
    if (lang.trim()) body.language = lang.trim()
    if (title.trim()) body.title = title.trim()
    void ws.apply('/api/a11y/autotag', body, overwrite ? 'Re-tag document' : 'Auto-tag')
  }

  const langOk = !lang.trim() || LANG_RE.test(lang.trim())
  const saveProps = () => {
    if (!langOk) {
      langRef.current?.focus()
      return
    }
    const body: Record<string, unknown> = { display_doc_title: displayTitle, tab_order: 'structure' }
    if (title.trim()) body.title = title.trim()
    if (lang.trim()) body.lang = lang.trim()
    void ws.apply('/api/a11y/document', body, 'Set title and language')
  }

  const issues: Issue[] = []
  for (const c of results?.audit ?? []) {
    issues.push({ key: `a:${c.id}`, source: 'Audit', status: c.status, title: c.label, detail: c.detail, hits: [], ruleId: c.id })
  }
  for (const r of results?.rules ?? []) {
    issues.push({ key: `u:${r.id}:${r.message}`, source: 'PDF/UA', status: r.status, title: r.message, detail: r.source === 'verapdf' ? 'veraPDF' : '', hits: r.hits ?? [], ruleId: r.id })
  }
  const rank = { fail: 0, warn: 1, na: 2, pass: 3 }
  issues.sort((x, y) => rank[x.status] - rank[y.status])
  const open = issues.filter((i) => i.status === 'fail' || i.status === 'warn')
  const shown = showPassed ? issues : open

  const goTab = (t: PanelTab) => () => ws.setTab(t)

  const fixFor = (i: Issue): { label: string; run: () => void } | null => {
    switch (i.ruleId) {
      case 'tagged':
      case 'struct-tree':
      case 'suspects':
      case 'annotations-tagged':
        return { label: tagged ? 'Re-tag' : 'Auto-tag', run: () => autotag(tagged) }
      case 'untagged-content':
        return tagged
          ? { label: 'Headers/footers → artifacts', run: () => void ws.apply('/api/a11y/artifacts', { mode: 'headers-footers' }, 'Mark headers and footers as artifacts') }
          : { label: 'Auto-tag', run: () => autotag(false) }
      case 'language':
      case 'lang':
        return {
          label: 'Set language',
          run: () => (lang.trim() && langOk ? saveProps() : langRef.current?.focus()),
        }
      case 'title':
      case 'display-doc-title':
      case 'tab-order':
        return { label: 'Set title', run: () => (title.trim() ? saveProps() : titleRef.current?.focus()) }
      case 'alt_text':
      case 'figures-alt':
        return { label: 'Add alt text', run: goTab('figures') }
      case 'headings':
      case 'role-map':
        return { label: 'Open tags', run: goTab('tags') }
      case 'tables':
        return { label: 'Fix tables', run: goTab('tables') }
      case 'reading_order':
        return tagged ? { label: 'Reading order', run: goTab('order') } : { label: 'Auto-tag', run: () => autotag(false) }
      case 'link_text':
      case 'link-alt':
        return { label: 'Describe links', run: () => void ws.apply('/api/a11y/links/alt', { auto: true }, 'Describe links') }
      case 'identification':
        return {
          label: 'Declare PDF/UA',
          run: () => {
            const body: Record<string, unknown> = {}
            if (title.trim()) body.title = title.trim()
            if (lang.trim() && langOk) body.lang = lang.trim()
            void ws.apply('/api/standards/pdfua/declare', body, 'Declare PDF/UA-1')
          },
        }
      default:
        return null
    }
  }

  return (
    <div className="space-y-5">
      <section aria-labelledby="chk-results">
        <PanelHeading title="Accessibility check">
          <Button size="xs" variant="secondary" onClick={() => void run()} loading={running} leftIcon={<RefreshCw />}>
            Run again
          </Button>
        </PanelHeading>
        <h3 id="chk-results" className="sr-only">
          Results
        </h3>
        {running && !results && <Loading label="Checking the document…" />}
        {results && (
          <div className={clsx('space-y-3', running && 'opacity-60')} aria-busy={running}>
            <div className="grid grid-cols-3 gap-2 text-center">
              <Stat label="Score" value={results.score != null ? `${results.score}` : '—'} tone={results.score == null ? 'neutral' : results.score >= 90 ? 'success' : results.score >= 60 ? 'warning' : 'danger'} />
              <Stat label="PDF/UA-1" value={results.uaCompliant == null ? '—' : results.uaCompliant ? 'Pass' : 'Fail'} tone={results.uaCompliant == null ? 'neutral' : results.uaCompliant ? 'success' : 'danger'} />
              <Stat label="Open issues" value={String(open.length)} tone={open.length ? 'warning' : 'success'} />
            </div>
            {results.auditError && <ErrorNote>Audit: {results.auditError}</ErrorNote>}
            {results.uaError && <ErrorNote>PDF/UA check: {results.uaError}</ErrorNote>}
            {shown.length === 0 ? (
              <EmptyState compact icon={<ShieldCheck />} title="No open issues" description="Everything the checker can test passes. Review the reading order and alt text by hand too." />
            ) : (
              <ul className="divide-y divide-border rounded-xl border border-border">
                {shown.map((i) => {
                  const fix = i.status === 'fail' || i.status === 'warn' ? fixFor(i) : null
                  return (
                    <li key={i.key} className="flex items-start gap-2 p-2.5">
                      <span className="mt-0.5 shrink-0">{STATUS_ICON[i.status]}</span>
                      <div className="min-w-0 flex-1">
                        <p className="text-sm font-medium leading-snug">
                          {i.title} <span className="sr-only">({i.status})</span>
                        </p>
                        {i.detail && <p className="mt-0.5 text-xs text-muted">{i.detail}</p>}
                        {i.hits.length > 0 && (
                          <p className="mt-0.5 line-clamp-2 text-xs text-muted" title={i.hits.join(', ')}>
                            {i.hits.slice(0, 6).join(', ')}
                            {i.hits.length > 6 && ` +${i.hits.length - 6} more`}
                          </p>
                        )}
                        <Badge tone="neutral" className="mt-1">
                          {i.source}
                        </Badge>
                      </div>
                      {fix && (
                        <Button size="xs" variant="secondary" className="shrink-0" onClick={fix.run} disabled={ws.busy}>
                          {fix.label}
                        </Button>
                      )}
                      {!fix && i.ruleId === 'scanned' && i.status !== 'pass' && (
                        <Link to="/tools/ocr" className="shrink-0 rounded-md px-2 py-1 text-xs font-medium text-brand-600 hover:underline dark:text-brand-300">
                          Run OCR
                        </Link>
                      )}
                    </li>
                  )
                })}
              </ul>
            )}
            <Switch size="sm" checked={showPassed} onChange={setShowPassed} label="Show passed and not-applicable checks" />
          </div>
        )}
      </section>

      <section aria-labelledby="chk-props" className="rounded-xl border border-border p-3">
        <h3 id="chk-props" className="mb-2 text-sm font-semibold">
          Title and language
        </h3>
        <div className="grid gap-2 sm:grid-cols-[1fr_8rem]">
          <div>
            <label htmlFor="a11y-title" className={labelCls}>
              Document title
            </label>
            <input id="a11y-title" ref={titleRef} className={inputCls} value={title} onChange={(e) => setTitle(e.target.value)} placeholder="Annual Report 2026" maxLength={1000} />
          </div>
          <div>
            <label htmlFor="a11y-lang" className={labelCls}>
              Language
            </label>
            <input
              id="a11y-lang"
              ref={langRef}
              className={clsx(inputCls, !langOk && 'border-red-500')}
              value={lang}
              onChange={(e) => setLang(e.target.value)}
              placeholder="en-US"
              maxLength={35}
              aria-invalid={!langOk}
              aria-describedby="a11y-lang-hint"
            />
          </div>
        </div>
        <p id="a11y-lang-hint" className={clsx('mt-1 text-xs', langOk ? 'text-muted' : 'text-red-600 dark:text-red-400')}>
          {langOk ? 'BCP 47 tag such as en-US, de or fr-CA.' : 'Not a valid language tag (use en-US, de, fr-CA…).'}
        </p>
        <div className="mt-2 flex flex-wrap items-center justify-between gap-2">
          <Switch size="sm" checked={displayTitle} onChange={setDisplayTitle} label="Show the title in the window title bar" />
          <Button size="sm" onClick={saveProps} disabled={ws.busy || (!title.trim() && !lang.trim())}>
            Apply
          </Button>
        </div>
      </section>

      <section aria-labelledby="chk-auto" className="rounded-xl border border-border p-3">
        <h3 id="chk-auto" className="mb-1 flex items-center gap-1.5 text-sm font-semibold">
          <WandSparkles size={15} aria-hidden="true" /> Auto-tag
        </h3>
        <Hint>
          {tagged
            ? 'The document is already tagged. Re-tagging replaces every tag, including your edits.'
            : 'Detects headings, paragraphs, lists, tables, figures and links without changing how pages look.'}
        </Hint>
        <div className="mt-2 grid gap-2">
          <div>
            <label htmlFor="a11y-ro" className={labelCls}>
              Reading order
            </label>
            <select id="a11y-ro" className={inputCls} value={autoOpts.reading_order} onChange={(e) => setAutoOpts({ ...autoOpts, reading_order: e.target.value })}>
              <option value="column">Columns (each column top to bottom)</option>
              <option value="row">Rows (across columns)</option>
              <option value="ltr-ttb">Left to right, top to bottom</option>
              <option value="stream">Content order (as drawn)</option>
            </select>
          </div>
          <Switch size="sm" checked={autoOpts.heading_detection === 'font-size'} onChange={(v) => setAutoOpts({ ...autoOpts, heading_detection: v ? 'font-size' : 'none' })} label="Detect headings from font size" />
          <Switch size="sm" checked={autoOpts.detect_lists} onChange={(v) => setAutoOpts({ ...autoOpts, detect_lists: v })} label="Detect lists" />
          <Switch size="sm" checked={autoOpts.detect_tables} onChange={(v) => setAutoOpts({ ...autoOpts, detect_tables: v })} label="Detect ruled tables" />
          <Switch
            size="sm"
            checked={autoOpts.mark_headers_footers_as_artifacts}
            onChange={(v) => setAutoOpts({ ...autoOpts, mark_headers_footers_as_artifacts: v })}
            label="Running headers, footers and page numbers are artifacts"
          />
        </div>
        <div className="mt-3 flex justify-end">
          <Button size="sm" variant={tagged ? 'secondary' : 'primary'} onClick={() => autotag(tagged)} disabled={ws.busy} leftIcon={<WandSparkles />}>
            {tagged ? 'Replace all tags' : 'Auto-tag document'}
          </Button>
        </div>
      </section>
    </div>
  )
}

function Stat({ label, value, tone }: { label: string; value: string; tone: 'success' | 'warning' | 'danger' | 'neutral' }) {
  return (
    <div
      className={clsx(
        'rounded-xl border px-2 py-2',
        tone === 'success' && 'border-emerald-200 bg-emerald-50 dark:border-emerald-500/30 dark:bg-emerald-500/10',
        tone === 'warning' && 'border-amber-200 bg-amber-50 dark:border-amber-500/30 dark:bg-amber-500/10',
        tone === 'danger' && 'border-red-200 bg-red-50 dark:border-red-500/30 dark:bg-red-500/10',
        tone === 'neutral' && 'border-border bg-surface-2',
      )}
    >
      <p className="text-lg font-semibold tabular leading-tight">{value}</p>
      <p className="text-[11px] text-muted">{label}</p>
    </div>
  )
}
