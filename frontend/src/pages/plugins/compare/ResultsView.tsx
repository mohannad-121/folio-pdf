/** Compare results workspace: summary, view modes, page-pair navigator, change list and navigation. */
import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { ChevronDown, ChevronLeft, ChevronRight, ChevronUp, Columns2, Download, ExternalLink, Eye, EyeOff, Info, Layers, Link2, Link2Off, Settings2, SquareSplitHorizontal, ZoomIn, ZoomOut } from 'lucide-react'
import clsx from 'clsx'
import { downloadUrl } from '../../../lib/api'
import { handleGatingError } from '../../../lib/upgrade'
import { Badge, Button, Kbd, Segmented, toast } from '../../../components/ui'
import { useRecentFiles } from '../../../tools/store'
import { ChangeList } from './ChangeList'
import { OverlayView } from './OverlayView'
import { SideBySide, type ViewHandle } from './SideBySide'
import { errorMessage, isTypingTarget, pairKey, pairLabel, runAnnotate, runExport, STATUS_META, TONE_DOT, type Change, type ChangeType, type CompareInput, type CompareResult } from './compareApi'
import { useT } from '../../../lib/i18n'

type ViewMode = 'side' | 'overlay' | 'swipe'

interface Props {
  input: CompareInput
  result: CompareResult
  onEdit: () => void
}

const ZOOMS = [50, 75, 100, 125, 150, 200]

function similarityTone(p: number): string {
  if (p >= 95) return 'text-emerald-600 dark:text-emerald-400'
  if (p >= 75) return 'text-amber-600 dark:text-amber-400'
  return 'text-red-600 dark:text-red-400'
}

export function ResultsView({ input, result, onEdit }: Props) {
  const tr = useT()
  const { data, report, warnings } = result
  const { summary, pairs } = data
  const all = useMemo(() => data.changes ?? [], [data.changes])
  const navigate = useNavigate()
  const addRecent = useRecentFiles((s) => s.add)

  const [view, setView] = useState<ViewMode>('side')
  const [sync, setSync] = useState(true)
  const [showMarks, setShowMarks] = useState(true)
  const [zoom, setZoom] = useState(100)
  const [hidden, setHidden] = useState<Set<ChangeType>>(new Set())
  const [exporting, setExporting] = useState<'pdf' | 'json' | null>(null)
  const [selectedId, setSelectedId] = useState<number | null>(null)
  const [currentPair, setCurrentPair] = useState(0)
  const [navTick, setNavTick] = useState(0)
  const [annotating, setAnnotating] = useState<number | null>(null)
  const viewRef = useRef<ViewHandle>(null)
  const overlayRef = useRef<HTMLDivElement>(null)

  const pairIndex = useMemo(() => {
    const m = new Map<string, number>()
    pairs.forEach((p, k) => m.set(pairKey(p.old_page, p.new_page), k))
    return m
  }, [pairs])
  const pairOf = useCallback(
    (c: Change) => pairIndex.get(pairKey(c.old_page, c.new_page)) ?? pairIndex.get(pairKey(null, c.new_page)) ?? pairIndex.get(pairKey(c.old_page, null)) ?? 0,
    [pairIndex],
  )

  const visible = useMemo(() => all.filter((c) => !hidden.has(c.type)), [all, hidden])
  const byPair = useMemo(() => {
    const m = new Map<number, Change[]>()
    for (const c of visible) {
      const k = pairOf(c)
      const list = m.get(k)
      if (list) list.push(c)
      else m.set(k, [c])
    }
    return m
  }, [visible, pairOf])

  const select = useCallback(
    (id: number) => {
      const c = all.find((x) => x.id === id)
      if (!c) return
      setSelectedId(id)
      setCurrentPair(pairOf(c))
      setNavTick((t) => t + 1)
    },
    [all, pairOf],
  )

  // bring the selected change into view after the (possibly new) pair has rendered
  useEffect(() => {
    if (!navTick || selectedId == null) return
    const c = all.find((x) => x.id === selectedId)
    if (!c) return
    const id = requestAnimationFrame(() => {
      if (view === 'side') viewRef.current?.scrollToChange(c, pairOf(c))
      else overlayRef.current?.querySelector<HTMLElement>(`[data-change="${c.id}"]`)?.scrollIntoView({ block: 'center', inline: 'center' })
    })
    return () => cancelAnimationFrame(id)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [navTick])

  const step = useCallback(
    (dir: 1 | -1) => {
      if (!visible.length) return
      const i = visible.findIndex((c) => c.id === selectedId)
      let next: number
      if (i < 0) {
        // start from the pair in view
        const after = visible.findIndex((c) => pairOf(c) >= currentPair)
        next = dir === 1 ? (after < 0 ? 0 : after) : after <= 0 ? visible.length - 1 : after - 1
      } else next = (i + dir + visible.length) % visible.length
      select(visible[next].id)
    },
    [visible, selectedId, select, pairOf, currentPair],
  )

  const goPair = useCallback(
    (k: number) => {
      const n = Math.min(Math.max(0, k), pairs.length - 1)
      setCurrentPair(n)
      if (view === 'side') viewRef.current?.scrollToPair(n)
    },
    [pairs.length, view],
  )

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.ctrlKey || e.metaKey || e.altKey || isTypingTarget(e.target)) return
      const k = e.key.toLowerCase()
      if (k === 'n') {
        e.preventDefault()
        step(1)
      } else if (k === 'p') {
        e.preventDefault()
        step(-1)
      } else if (view !== 'side' && (e.key === 'PageDown' || e.key === ']')) {
        e.preventDefault()
        goPair(currentPair + 1)
      } else if (view !== 'side' && (e.key === 'PageUp' || e.key === '[')) {
        e.preventDefault()
        goPair(currentPair - 1)
      }
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [step, goPair, view, currentPair])

  // when switching to side-by-side, land on the pair that was being looked at
  useEffect(() => {
    if (view !== 'side') return
    const id = requestAnimationFrame(() => viewRef.current?.scrollToPair(currentPair))
    return () => cancelAnimationFrame(id)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [view])

  const toggleType = (t: ChangeType) =>
    setHidden((s) => {
      const n = new Set(s)
      if (n.has(t)) n.delete(t)
      else n.add(t)
      return n
    })

  const openAnnotated = async () => {
    setAnnotating(0)
    try {
      const out = await runAnnotate(input, (f) => setAnnotating(f), hidden)
      addRecent(out, 'output')
      navigate(`/view/${out.file_id}`)
    } catch (e) {
      if (!handleGatingError(e)) toast.error(tr('compare.resultsView.couldNotCreateTheAnnotated'), errorMessage(e))
    } finally {
      setAnnotating(null)
    }
  }

  const exportReport = async (kind: 'pdf' | 'json') => {
    setExporting(kind)
    try {
      const out = await runExport(input, kind, hidden)
      const a = document.createElement('a')
      a.href = downloadUrl(out)
      a.download = out.name
      document.body.appendChild(a)
      a.click()
      a.remove()
    } catch (e) {
      if (!handleGatingError(e)) toast.error(tr('compare.resultsView.couldNotCreateTheReport'), errorMessage(e))
    } finally {
      setExporting(null)
    }
  }

  const selIndex = visible.findIndex((c) => c.id === selectedId)
  const pair = pairs[currentPair]
  const stats: { label: string; value: number; tone?: string }[] = [
    { label: 'changes', value: summary.total },
    { label: tr('compare.resultsView.pagesChanged'), value: summary.pages_changed },
    { label: 'matched', value: summary.pages_matched },
    { label: 'moved', value: summary.pages_moved, tone: 'text-blue-600 dark:text-blue-400' },
    { label: 'inserted', value: summary.pages_inserted, tone: 'text-emerald-600 dark:text-emerald-400' },
    { label: 'deleted', value: summary.pages_deleted, tone: 'text-red-600 dark:text-red-400' },
  ]

  return (
    <div className="flex flex-col gap-4">
      <header className="flex flex-col gap-4 rounded-2xl border border-border bg-surface p-4 shadow-card lg:flex-row lg:items-center">
        <div className="flex items-center gap-4">
          <div className="text-center">
            <div className={clsx('text-3xl font-semibold tabular-nums tracking-tight', similarityTone(summary.similarity_percent))}>{summary.similarity_percent.toFixed(summary.similarity_percent % 1 ? 1 : 0)}%</div>
            <div className="text-[11px] text-muted">{tr('compare.resultsView.similar')}</div>
          </div>
          <div className="min-w-0">
            <div className="flex min-w-0 flex-wrap items-center gap-x-2 text-sm font-medium">
              <span className="max-w-[14rem] truncate text-red-700 dark:text-red-300" title={data.files.old}>
                {data.files.old}
              </span>
              <ChevronRight size={14} className="text-muted" aria-hidden="true" />
              <span className="max-w-[14rem] truncate text-emerald-700 dark:text-emerald-300" title={data.files.new}>
                {data.files.new}
              </span>
            </div>
            <div className="mt-0.5 flex flex-wrap items-center gap-1.5 text-xs text-muted">
              <Badge tone="neutral" title={data.mode_reason}>
                {data.mode}
              </Badge>
              <span>{data.mode_reason}</span>
            </div>
          </div>
        </div>
        <dl className="flex flex-wrap gap-x-5 gap-y-1 lg:ml-4 lg:border-l lg:border-border lg:pl-5">
          {stats.map((s) => (
            <div key={s.label} className="flex items-baseline gap-1">
              <dt className="sr-only">{s.label}</dt>
              <dd className={clsx('text-lg font-semibold tabular-nums', s.value ? s.tone : 'text-muted')}>{s.value}</dd>
              <span className="text-xs text-muted" aria-hidden="true">
                {s.label}
              </span>
            </div>
          ))}
        </dl>
        <div className="flex flex-wrap gap-2 lg:ml-auto">
          <Button variant="ghost" size="sm" leftIcon={<Settings2 />} onClick={onEdit}>
            {tr('compare.resultsView.editSettings')}
          </Button>
          {report && hidden.size === 0 ? (
            <a href={downloadUrl(report)} className="inline-flex h-8 items-center gap-2 rounded-lg border border-border-strong bg-surface px-3 text-sm font-medium hover:bg-surface-2 focus-visible:outline-2 focus-visible:outline-brand-500" download>
              <Download size={16} aria-hidden="true" /> {tr('compare.resultsView.reportPdf')}
            </a>
          ) : (
            <Button variant="secondary" size="sm" leftIcon={<Download />} loading={exporting === 'pdf'} disabled={exporting !== null || visible.length === 0} onClick={() => void exportReport('pdf')} title={hidden.size ? tr('compare.resultsView.onlyTheChangeTypesShown') : undefined}>
              {hidden.size ? tr('compare.resultsView.filteredReportPdf') : tr('compare.resultsView.reportPdf')}
            </Button>
          )}
          <Button variant="secondary" size="sm" leftIcon={<Download />} loading={exporting === 'json'} disabled={exporting !== null} onClick={() => void exportReport('json')} title={hidden.size ? tr('compare.resultsView.onlyTheChangeTypesShown') : tr('compare.resultsView.machineReadableListOfEvery')}>
            JSON
          </Button>
          <Button size="sm" leftIcon={<ExternalLink />} onClick={() => void openAnnotated()} loading={annotating !== null} loadingLabel={annotating ? `${Math.round(annotating * 100)}%` : undefined}>
            {tr('compare.resultsView.openAnnotatedNewVersion')}
          </Button>
        </div>
      </header>

      {(warnings.length > 0 || data.changes_notice) && (
        <div className="flex gap-2 rounded-xl border border-amber-300 bg-amber-50 px-3 py-2 text-xs text-amber-900 dark:border-amber-500/40 dark:bg-amber-500/10 dark:text-amber-200" role="status">
          <Info size={14} className="mt-0.5 shrink-0" aria-hidden="true" />
          <ul className="flex flex-col gap-0.5">
            {[...new Set([...(data.changes_notice ? [data.changes_notice] : []), ...warnings])].map((w) => (
              <li key={w}>{w}</li>
            ))}
          </ul>
        </div>
      )}

      {/* page-pair navigator */}
      <nav aria-label={tr('compare.resultsView.pagePairs')} className="flex items-center gap-2">
        <Button variant="ghost" size="xs" aria-label={tr('compare.resultsView.previousPagePair')} disabled={currentPair <= 0} onClick={() => goPair(currentPair - 1)}>
          <ChevronLeft />
        </Button>
        <ol className="flex min-w-0 flex-1 gap-1.5 overflow-x-auto pb-1">
          {pairs.map((p, k) => {
            const meta = STATUS_META[p.status]
            const cur = k === currentPair
            return (
              <li key={k} className="shrink-0">
                <button
                  type="button"
                  onClick={() => goPair(k)}
                  aria-current={cur ? 'true' : undefined}
                  title={`${pairLabel(p)} · ${meta.label}${p.changes ? tr('compare.resultsView.changesChanges', { changes: p.changes }) : ''}`}
                  className={clsx(
                    'flex items-center gap-1.5 rounded-lg border px-2 py-1 text-xs tabular-nums transition-colors focus-visible:outline-2 focus-visible:outline-brand-500',
                    cur ? 'border-brand-500 bg-brand-50 text-fg dark:bg-brand-500/15' : 'border-border bg-surface text-muted hover:bg-surface-2 hover:text-fg',
                  )}
                >
                  <span className={clsx('size-2 rounded-full', p.status === 'matched' && !p.changes ? 'bg-slate-300 dark:bg-slate-600' : TONE_DOT[meta.tone])} aria-hidden="true" />
                  <span>
                    {p.old_page ?? '–'}
                    <span className="text-muted">↔</span>
                    {p.new_page ?? '–'}
                  </span>
                  {p.changes > 0 && <span className="rounded bg-surface-2 px-1 text-[10px] text-muted">{p.changes}</span>}
                  <span className="sr-only">{meta.label}</span>
                </button>
              </li>
            )
          })}
        </ol>
        <Button variant="ghost" size="xs" aria-label={tr('compare.resultsView.nextPagePair')} disabled={currentPair >= pairs.length - 1} onClick={() => goPair(currentPair + 1)}>
          <ChevronRight />
        </Button>
      </nav>

      <div className="flex flex-col gap-4 lg:h-[calc(100dvh-9rem)] lg:min-h-[34rem] lg:flex-row">
        <section aria-label={tr('common.pages')} className="flex h-[70dvh] min-h-[26rem] min-w-0 flex-1 flex-col overflow-hidden rounded-2xl border border-border bg-surface lg:h-auto">
          <div className="flex flex-wrap items-center gap-2 border-b border-border px-3 py-2">
            <Segmented
              size="sm"
              aria-label={tr('common.view')}
              value={view}
              onChange={setView}
              options={[
                { value: 'side', label: tr('compare.resultsView.sideBySide'), icon: <Columns2 size={14} /> },
                { value: 'overlay', label: tr('compare.resultsView.overlay'), icon: <Layers size={14} /> },
                { value: 'swipe', label: tr('compare.resultsView.swipe'), icon: <SquareSplitHorizontal size={14} /> },
              ]}
            />
            {view === 'side' && (
              <Button variant={sync ? 'secondary' : 'ghost'} size="xs" aria-pressed={sync} onClick={() => setSync((v) => !v)} leftIcon={sync ? <Link2 /> : <Link2Off />}>
                {tr('compare.resultsView.syncScroll')}
              </Button>
            )}
            <Button variant={showMarks ? 'secondary' : 'ghost'} size="xs" aria-pressed={showMarks} onClick={() => setShowMarks((v) => !v)} leftIcon={showMarks ? <Eye /> : <EyeOff />}>
              {tr('compare.resultsView.highlights')}
            </Button>
            <div className="flex items-center gap-0.5">
              <Button variant="ghost" size="xs" aria-label={tr('common.zoomOut')} disabled={zoom <= ZOOMS[0]} onClick={() => setZoom(ZOOMS[Math.max(0, ZOOMS.indexOf(zoom) - 1)])}>
                <ZoomOut />
              </Button>
              <span className="w-10 text-center text-xs tabular-nums text-muted" aria-live="polite">
                {zoom}%
              </span>
              <Button variant="ghost" size="xs" aria-label={tr('common.zoomIn')} disabled={zoom >= ZOOMS[ZOOMS.length - 1]} onClick={() => setZoom(ZOOMS[Math.min(ZOOMS.length - 1, ZOOMS.indexOf(zoom) + 1)])}>
                <ZoomIn />
              </Button>
            </div>
            <div className="ml-auto flex items-center gap-1">
              <span className="mr-1 hidden text-xs text-muted tabular-nums sm:inline">{visible.length ? (selIndex >= 0 ? `${selIndex + 1} / ${visible.length}` : tr('compare.resultsView.lengthChanges', { length: visible.length })) : tr('compare.resultsView.noChanges')}</span>
              <Button variant="secondary" size="xs" aria-label={tr('compare.resultsView.previousChangeP')} title={tr('compare.resultsView.previousChangeP')} disabled={!visible.length} onClick={() => step(-1)}>
                <ChevronUp />
              </Button>
              <Button variant="secondary" size="xs" aria-label={tr('compare.resultsView.nextChangeN')} title={tr('compare.resultsView.nextChangeN')} disabled={!visible.length} onClick={() => step(1)}>
                <ChevronDown />
              </Button>
              <span className="ml-1 hidden items-center gap-1 text-[11px] text-muted xl:flex">
                <Kbd>N</Kbd>/<Kbd>P</Kbd>
              </span>
            </div>
          </div>
          {view === 'side' ? (
            <SideBySide
              ref={viewRef}
              old={input.old}
              new={input.new}
              pairs={pairs}
              changesByPair={byPair}
              selectedId={selectedId}
              onSelect={select}
              showMarks={showMarks}
              sync={sync}
              zoom={zoom}
              onPairInView={setCurrentPair}
            />
          ) : pair ? (
            <div ref={overlayRef} className="flex min-h-0 flex-1 flex-col">
              <OverlayView kind={view} old={input.old} new={input.new} pair={pair} changes={byPair.get(currentPair) ?? []} selectedId={selectedId} onSelect={select} showMarks={showMarks} zoom={zoom} />
            </div>
          ) : null}
        </section>
        <aside aria-label={tr('compare.resultsView.changeList')} className="flex h-[28rem] min-h-0 flex-col overflow-hidden rounded-2xl border border-border bg-surface lg:h-auto lg:w-80 xl:w-96">
          <ChangeList all={all} visible={visible} pairs={pairs} pairOf={pairOf} hidden={hidden} onToggleType={toggleType} onSetHidden={setHidden} selectedId={selectedId} onSelect={select} />
        </aside>
      </div>
    </div>
  )
}
