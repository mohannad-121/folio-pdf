/**
 * Accessibility workspace (Acrobat "Prepare for accessibility"): page thumbnails, the page with
 * tagged-element overlays numbered by reading order, and panels for the checker, tags tree, reading
 * order, figures (alt text), tables and artifacts. Every change runs an /api/a11y endpoint, which
 * returns a new file; the workspace keeps the list of file ids as its undo/redo history.
 */
import { lazy, Suspense, useCallback, useEffect, useMemo, useRef, useState, type CSSProperties } from 'react'
import { Link, useLocation, useNavigate, useSearchParams } from 'react-router-dom'
import {
  Accessibility, ChevronRight, Download, EyeOff, ExternalLink, FileUp, Images, ListOrdered, ListTree, Redo2, ShieldCheck, Table, Undo2,
} from 'lucide-react'
import clsx from 'clsx'
import { downloadUrl, getFile, getPdfInfo, renderUrl, runTool, uploadFiles } from '../../../lib/api'
import { useEntitlement } from '../../../lib/auth'
import { handleGatingError } from '../../../lib/upgrade'
import { categoryAccent } from '../../../lib/theme'
import UploadDropzone from '../../../components/UploadDropzone'
import UpgradeCard from '../../../components/UpgradeCard'
import { Badge, Button, Kbd, ProgressBar, Skeleton, Tooltip, toast } from '../../../components/ui'
import { RegionContext, fetchOrder, fetchTags, findNode, flattenTree, message, nodeSig, type PageDims, type ReadingOrder, type RegionSelection, type RegionTool, type TagsReport } from './a11yApi'
import { WorkspaceContext, type Highlight, type PanelTab, type WorkspaceApi } from './context'
import PageCanvas from './PageCanvas'
import { translate, useT } from '../../../lib/i18n'

const CheckerPanel = lazy(() => import('./CheckerPanel'))
const TagsPanel = lazy(() => import('./TagsPanel'))
const ReadingOrderPanel = lazy(() => import('./ReadingOrderPanel'))
const FiguresPanel = lazy(() => import('./FiguresPanel'))
const TablesPanel = lazy(() => import('./TablesPanel'))
const ArtifactsPanel = lazy(() => import('./ArtifactsPanel'))

const TABS: { id: PanelTab; label: string; icon: typeof Accessibility }[] = [
  { id: 'checker', get label() { return translate('accessibility.a11yWorkspace.checker') }, icon: ShieldCheck },
  { id: 'tags', get label() { return translate('accessibility.a11yWorkspace.tags') }, icon: ListTree },
  { id: 'order', get label() { return translate('accessibility.a11yWorkspace.order') }, icon: ListOrdered },
  { id: 'figures', get label() { return translate('accessibility.a11yWorkspace.figures') }, icon: Images },
  { id: 'tables', get label() { return translate('accessibility.a11yWorkspace.tables') }, icon: Table },
  { id: 'artifacts', get label() { return translate('accessibility.a11yWorkspace.artifacts') }, icon: EyeOff },
]

/** Catalog tools whose /tools/<id> route lands here, and the panel each one opens. */
const TOOL_TABS: Record<string, PanelTab> = {
  'a11y-tags': 'tags',
  'a11y-tags-edit': 'tags',
  'a11y-figures': 'figures',
  'a11y-alt-text': 'figures',
  'a11y-table-headers': 'tables',
  'a11y-table-spans': 'tables',
}

interface HistoryEntry {
  fileId: string
  name: string
  label: string
}

const FILE_ID_RE = /^[A-Za-z0-9_-]{1,128}$/
/** Undo depth. The first entry (the opened file) is always kept. */
const MAX_HISTORY = 60

export default function A11yWorkspace() {
  const tr = useT()
  const location = useLocation()
  const navigate = useNavigate()
  const [params, setParams] = useSearchParams()
  const entitlement = useEntitlement('a11y-autotag')
  const acc = categoryAccent('review')
  const toolId = location.pathname.split('/').filter(Boolean).pop() ?? ''

  const [history, setHistory] = useState<HistoryEntry[]>([])
  const [idx, setIdx] = useState(-1)
  const [uploading, setUploading] = useState<number | null>(null)
  const [openError, setOpenError] = useState<string | null>(null)
  const [dims, setDims] = useState<PageDims[]>([])
  const [page, setPageState] = useState(1)
  const [tags, setTags] = useState<TagsReport | null>(null)
  const [tagsError, setTagsError] = useState<string | null>(null)
  const [order, setOrder] = useState<ReadingOrder | null>(null)
  const [orderError, setOrderError] = useState<string | null>(null)
  const [version, setVersion] = useState(0)
  const [busy, setBusy] = useState<string | null>(null)
  const [tab, setTab] = useState<PanelTab>(TOOL_TABS[toolId] ?? 'checker')
  const [selectedId, setSelectedId] = useState<string | null>(null)
  const [highlight, setHighlight] = useState<Highlight | null>(null)
  const [drawMode, setDrawMode] = useState(false)
  const [regions, setRegions] = useState<{ page: number; rect: [number, number, number, number] }[]>([])
  const [draftOrder, setDraftOrder] = useState<string[] | null>(null)
  const [selecting, setSelecting] = useState(false)
  const [selection, setSelection] = useState<RegionSelection | null>(null)
  const regionTool: RegionTool = useMemo(() => ({ selecting, setSelecting, selection, setSelection }), [selecting, selection])
  /** Fingerprint (page, box, text) of the selected tag, used to find it again after ids shift. */
  const selSig = useRef<string | null>(null)
  const tabRefs = useRef<Record<string, HTMLButtonElement | null>>({})

  const current = idx >= 0 ? history[idx] : null
  const fileId = current?.fileId ?? null

  // ---- open from ?file_id= ---------------------------------------------------------------------
  const queryId = params.get('file_id')
  // Only (re)open when the link names a file that is not part of this session's history: the URL
  // follows the current version (below), so undo/redo and the history cap never trigger a reopen.
  const knownIds = useMemo(() => new Set(history.map((h) => h.fileId)), [history])
  const queryKnown = !!queryId && knownIds.has(queryId)
  useEffect(() => {
    if (!queryId || queryKnown) return
    if (!FILE_ID_RE.test(queryId)) {
      setOpenError(translate('accessibility.a11yWorkspace.theLinkHasAnInvalid'))
      return
    }
    let alive = true
    getFile(queryId).then(
      (f) => {
        if (!alive) return
        setHistory([{ fileId: f.file_id, name: f.name, label: translate('common.opened') }])
        setIdx(0)
        setOpenError(null)
      },
      (e: unknown) => alive && setOpenError(message(e)),
    )
    return () => {
      alive = false
    }
  }, [queryId, queryKnown])

  // Keep ?file_id= on the current version so a reload or a shared link shows the edited file.
  // Runs only when the current version changes, so following a link to another file is not undone.
  useEffect(() => {
    if (!fileId) return
    setParams(
      (prev) => {
        if (prev.get('file_id') === fileId) return prev
        const next = new URLSearchParams(prev)
        next.set('file_id', fileId)
        return next
      },
      { replace: true },
    )
  }, [fileId, setParams])

  // Unsaved undo history is lost on reload; warn while there are changes.
  const changed = history.length > 1
  useEffect(() => {
    if (!changed) return
    const onUnload = (e: BeforeUnloadEvent) => {
      e.preventDefault()
      e.returnValue = ''
    }
    window.addEventListener('beforeunload', onUnload)
    return () => window.removeEventListener('beforeunload', onUnload)
  }, [changed])

  const openFiles = async (files: File[]) => {
    const f = files[0]
    if (!f) return
    setUploading(0)
    setOpenError(null)
    try {
      const [out] = await uploadFiles([f], (p) => setUploading(p))
      setHistory([{ fileId: out.file_id, name: out.name, label: tr('common.opened') }])
      setIdx(0)
      setPageState(1)
      setSelectedId(null)
      setRegions([])
      setSelection(null)
      setParams({ file_id: out.file_id }, { replace: true })
    } catch (e) {
      if (!handleGatingError(e)) setOpenError(message(e))
    } finally {
      setUploading(null)
    }
  }

  // ---- load the current file ---------------------------------------------------------------------
  useEffect(() => {
    if (!fileId) return
    let alive = true
    setTags(null)
    setTagsError(null)
    getPdfInfo(fileId).then(
      (info) => {
        if (!alive) return
        if (info.encrypted) {
          setOpenError(translate('accessibility.a11yWorkspace.thisPdfIsPasswordProtected'))
          return
        }
        setDims(info.pages.map((p) => ({ width: p.width, height: p.height, rotation: p.rotation })))
        setPageState((p) => Math.min(Math.max(1, p), Math.max(1, info.page_count)))
      },
      (e: unknown) => alive && setOpenError(message(e)),
    )
    fetchTags(fileId).then(
      (t) => alive && setTags(t),
      (e: unknown) => {
        if (!alive) return
        if (!handleGatingError(e)) setTagsError(message(e))
      },
    )
    return () => {
      alive = false
    }
  }, [fileId])

  useEffect(() => {
    if (!fileId) return
    let alive = true
    setOrder(null)
    setOrderError(null)
    setDraftOrder(null)
    fetchOrder(fileId, page).then(
      (o) => alive && setOrder(o),
      (e: unknown) => {
        if (!alive) return
        if (!handleGatingError(e)) setOrderError(message(e))
        else setOrderError(translate('accessibility.a11yWorkspace.yourPlanDoesNotInclude'))
      },
    )
    return () => {
      alive = false
    }
  }, [fileId, page, version])

  // When a new tree arrives, re-find the selected tag. Ids are paths and shift after moves, so the
  // id is only trusted when the node there still has the same fingerprint; otherwise look the
  // fingerprint up in the whole tree, and clear the selection when it is gone or ambiguous.
  useEffect(() => {
    if (!tags) return
    setSelectedId((id) => {
      if (!id) return id
      const sig = selSig.current
      const at = findNode(tags.tree, id)
      if (at && (!sig || nodeSig(at) === sig)) return id
      if (!sig) return null
      const hits = flattenTree(tags.tree).filter((n) => nodeSig(n) === sig)
      const hit = hits.length === 1 ? hits[0] : null
      if (!hit) selSig.current = null
      return hit ? hit.id : null
    })
  }, [tags])

  const pageCount = dims.length

  const setPage = useCallback((p: number) => setPageState((cur) => (p >= 1 && (pageCount === 0 || p <= pageCount) ? p : cur)), [pageCount])

  const apply = useCallback(
    async (path: string, body: Record<string, unknown>, label: string) => {
      if (!fileId || busy) return false
      setBusy(label)
      try {
        const res = await runTool(path, { file_id: fileId, ...body })
        const out = res.outputs?.[0]
        if (!out) {
          toast.error(tr('accessibility.a11yWorkspace.labelProducedNoFile', { label }))
          return false
        }
        const next = [...history.slice(0, idx + 1), { fileId: out.file_id, name: out.name, label }]
        // Over the cap, drop the oldest *changes* but keep the opened file as the first entry.
        const capped = next.length > MAX_HISTORY ? [next[0], ...next.slice(next.length - MAX_HISTORY + 1)] : next
        setHistory(capped)
        setIdx(capped.length - 1)
        setVersion((v) => v + 1)
        toast.success(label)
        for (const w of res.warnings ?? []) toast.info(tr('common.note'), w)
        return true
      } catch (e) {
        if (!handleGatingError(e)) toast.error(tr('accessibility.a11yWorkspace.labelFailed', { label }), message(e))
        return false
      } finally {
        setBusy(null)
      }
    },
    [fileId, busy, idx, history, tr],
  )

  const canUndo = idx > 0 && !busy
  const canRedo = idx >= 0 && idx < history.length - 1 && !busy
  const undo = useCallback(() => {
    if (!canUndo) return
    setIdx((i) => i - 1)
    setVersion((v) => v + 1)
    toast.info(tr('accessibility.a11yWorkspace.undidLabel', { label: history[idx].label }))
  }, [canUndo, history, idx, tr])
  const redo = useCallback(() => {
    if (!canRedo) return
    setIdx((i) => i + 1)
    setVersion((v) => v + 1)
    toast.info(tr('accessibility.a11yWorkspace.redidLabel', { label: history[idx + 1].label }))
  }, [canRedo, history, idx, tr])

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      const el = e.target as HTMLElement | null
      if (el && (el.isContentEditable || /^(INPUT|TEXTAREA|SELECT)$/.test(el.tagName))) return
      if (!(e.ctrlKey || e.metaKey)) return
      const k = e.key.toLowerCase()
      if (k === 'z' && !e.shiftKey) {
        e.preventDefault()
        undo()
      } else if ((k === 'z' && e.shiftKey) || k === 'y') {
        e.preventDefault()
        redo()
      }
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [undo, redo])

  const select = useCallback(
    (id: string | null) => {
      setSelectedId(id)
      const n0 = id && tags ? findNode(tags.tree, id) : null
      selSig.current = n0 ? nodeSig(n0) : null
      if (!id || !tags) return
      const n = n0
      if (n?.page && n.page !== page) setPageState(n.page)
    },
    [tags, page],
  )

  /** Point the selection at a predicted new id after a structural edit, keeping its fingerprint. */
  const reselect = useCallback((id: string | null) => setSelectedId(id), [])

  const ws: WorkspaceApi | null = useMemo(
    () =>
      fileId
        ? {
            fileId,
            fileName: current?.name ?? 'document.pdf',
            pageCount,
            dims,
            page,
            setPage,
            tags,
            tagsError,
            order,
            orderError,
            version,
            busy: !!busy,
            apply,
            selectedId,
            select,
            reselect,
            setTab,
            setHighlight,
            drawMode,
            setDrawMode,
            regions,
            setRegions,
            draftOrder,
            setDraftOrder,
          }
        : null,
    [fileId, current, pageCount, dims, page, setPage, tags, tagsError, order, orderError, version, busy, apply, selectedId, select, reselect, drawMode, regions, draftOrder],
  )

  const onTabKey = (e: React.KeyboardEvent) => {
    const i = TABS.findIndex((t) => t.id === tab)
    let n = -1
    if (e.key === 'ArrowRight') n = (i + 1) % TABS.length
    else if (e.key === 'ArrowLeft') n = (i - 1 + TABS.length) % TABS.length
    else if (e.key === 'Home') n = 0
    else if (e.key === 'End') n = TABS.length - 1
    if (n < 0) return
    e.preventDefault()
    setTab(TABS[n].id)
    tabRefs.current[TABS[n].id]?.focus()
  }

  // Leave draw mode when the artifacts panel is closed.
  useEffect(() => {
    if (tab !== 'artifacts') setDrawMode(false)
    else setSelecting(false)
  }, [tab])

  const header = (
    <header className="card-wash-strong relative mb-4 overflow-hidden rounded-3xl border border-border bg-surface p-5 shadow-card sm:p-6">
      <nav aria-label={tr('common.breadcrumb')} className="relative mb-3 flex items-center gap-1 text-xs text-muted">
        <Link to="/" className="rounded transition hover:text-fg">
          {tr('common.allTools')}
        </Link>
        <ChevronRight size={12} aria-hidden="true" />
        <Link to="/#cat-review" className={clsx('rounded font-medium transition hover:underline', acc.text)}>
          {tr('common.review')}
        </Link>
        <ChevronRight size={12} aria-hidden="true" />
        <span className="text-fg">{tr('accessibility.a11yWorkspace.accessibilityWorkspace')}</span>
      </nav>
      <div className="relative flex flex-wrap items-center gap-4">
        <span className={clsx('grid size-11 shrink-0 place-items-center rounded-2xl', acc.tile)} aria-hidden="true">
          <Accessibility size={22} />
        </span>
        <div className="min-w-0 flex-1">
          <h1 className="text-xl font-semibold tracking-tight sm:text-2xl">{tr('accessibility.a11yWorkspace.prepareForAccessibility')}</h1>
          <p className="mt-0.5 truncate text-sm text-muted">
            {current ? (
              <>
                <span className="font-medium text-fg">{current.name}</span>
                {pageCount > 0 && tr('accessibility.a11yWorkspace.pagecountPageValue', { pageCount, value: pageCount === 1 ? '' : 's' })}
                {tags && (tags.tagged ? tr('accessibility.a11yWorkspace.tagged') : tr('accessibility.a11yWorkspace.notTagged'))}
              </>
            ) : (
              tr('accessibility.a11yWorkspace.tagOrderAndDescribeA')
            )}
          </p>
        </div>
        {current && (
          <div className="flex flex-wrap items-center gap-2">
            <Tooltip label={<span>{tr('common.undo')} <Kbd>Ctrl Z</Kbd></span>}>
              <Button variant="secondary" size="sm" onClick={undo} disabled={!canUndo} leftIcon={<Undo2 />} aria-label={canUndo ? tr('accessibility.a11yWorkspace.undoLabel', { label: history[idx].label }) : tr('common.undo')}>
                {tr('common.undo')}
              </Button>
            </Tooltip>
            <Tooltip label={<span>{tr('accessibility.a11yWorkspace.redo')} <Kbd>Ctrl Y</Kbd></span>}>
              <Button variant="secondary" size="sm" onClick={redo} disabled={!canRedo} leftIcon={<Redo2 />} aria-label={canRedo ? tr('accessibility.a11yWorkspace.redoLabel', { label: history[idx + 1].label }) : tr('accessibility.a11yWorkspace.redo')}>
                {tr('accessibility.a11yWorkspace.redo')}
              </Button>
            </Tooltip>
            <a
              href={downloadUrl(current.fileId)}
              download={current.name}
              className="inline-flex h-8 items-center gap-2 rounded-lg border border-border-strong bg-surface px-3 text-sm font-medium text-fg hover:bg-surface-2 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-brand-500"
            >
              <Download size={16} aria-hidden="true" /> {tr('common.download')}
            </a>
            <Button size="sm" onClick={() => navigate(`/view/${encodeURIComponent(current.fileId)}`)} leftIcon={<ExternalLink />}>
              {tr('common.openInViewer')}
            </Button>
            <Button
              variant="ghost"
              size="sm"
              leftIcon={<FileUp />}
              onClick={() => {
                setHistory([])
                setIdx(-1)
                setTags(null)
                setDims([])
                setSelectedId(null)
                selSig.current = null
                setRegions([])
                setSelection(null)
                setSelecting(false)
                setParams({}, { replace: true })
              }}
            >
              {tr('accessibility.a11yWorkspace.otherFile')}
            </Button>
          </div>
        )}
      </div>
      {busy && (
        <div className="relative mt-4" role="status" aria-live="polite">
          <p className="mb-1 text-xs text-muted">{busy}…</p>
          <ProgressBar value={null} />
        </div>
      )}
    </header>
  )

  if (!entitlement.allowed) {
    return (
      <div className="mx-auto max-w-5xl px-4 py-8" style={acc.style as CSSProperties}>
        {header}
        <UpgradeCard tier={entitlement.requiredPlan} toolName="Accessibility workspace" />
      </div>
    )
  }

  if (!ws) {
    return (
      <div className="mx-auto max-w-5xl px-4 py-8" style={acc.style as CSSProperties}>
        {header}
        {queryId && !openError ? (
          <div className="space-y-3" aria-busy="true">
            <Skeleton className="h-10 w-1/2" />
            <Skeleton className="h-96 w-full" />
          </div>
        ) : (
          <div className="rounded-2xl border border-border bg-surface p-5 shadow-card">
            <UploadDropzone
              onFiles={openFiles}
              accept={{ 'application/pdf': ['.pdf'] }}
              multiple={false}
              disabled={uploading !== null}
              title={tr('accessibility.a11yWorkspace.dropAPdfToMake')}
              hint={tr('accessibility.a11yWorkspace.autoTagFixReadingOrder')}
              label={tr('common.chooseAPdf')}
            />
            {uploading !== null && (
              <div className="mt-4" role="status">
                <p className="mb-1 text-xs text-muted">{tr('common.uploading')}</p>
                <ProgressBar value={uploading} />
              </div>
            )}
            {openError && (
              <p role="alert" className="mt-4 rounded-lg bg-red-50 px-3 py-2 text-sm text-red-700 dark:bg-red-500/10 dark:text-red-300">
                {openError}
              </p>
            )}
          </div>
        )}
      </div>
    )
  }

  const untaggedByPage = new Map((tags?.untagged ?? []).map((u) => [u.page, u.untagged]))

  return (
    <WorkspaceContext.Provider value={ws}>
      <RegionContext.Provider value={regionTool}>
      <div className="mx-auto max-w-[1680px] px-4 py-6" style={acc.style as CSSProperties}>
        {header}
        {openError && (
          <p role="alert" className="mb-4 rounded-lg bg-red-50 px-3 py-2 text-sm text-red-700 dark:bg-red-500/10 dark:text-red-300">
            {openError}
          </p>
        )}
        <div className="grid gap-4 lg:h-[calc(100vh-12rem)] lg:min-h-[560px] lg:grid-cols-[124px_minmax(0,1fr)_minmax(340px,420px)]">
          {/* thumbnails */}
          <nav aria-label={tr('common.pages')} className="min-h-0 rounded-2xl border border-border bg-surface p-2 shadow-card">
            <ol className="flex gap-2 overflow-x-auto lg:h-full lg:flex-col lg:overflow-x-visible lg:overflow-y-auto">
              {dims.length === 0 &&
                Array.from({ length: 4 }, (_, i) => (
                  <li key={i}>
                    <Skeleton className="h-28 w-20 lg:w-full" />
                  </li>
                ))}
              {dims.map((d, i) => {
                const n = i + 1
                const un = untaggedByPage.get(n) ?? 0
                return (
                  <li key={n} className="shrink-0">
                    <button
                      type="button"
                      onClick={() => setPage(n)}
                      aria-current={n === page ? 'page' : undefined}
                      aria-label={tr('accessibility.a11yWorkspace.pageNValue', { n, value: un ? tr('accessibility.a11yWorkspace.unUntaggedItemValue', { un, value: un === 1 ? '' : 's' }) : '' })}
                      className={clsx(
                        'group block w-20 rounded-lg p-1 text-center transition lg:w-full',
                        'focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-brand-500',
                        n === page ? 'bg-[color-mix(in_oklab,var(--accent)_14%,transparent)] ring-2 ring-[var(--accent)]' : 'hover:bg-surface-2',
                      )}
                    >
                      <img
                        src={renderUrl(ws.fileId, n, 0.25)}
                        alt=""
                        loading="lazy"
                        className="mx-auto w-full rounded border border-border bg-white object-contain"
                        style={{ aspectRatio: `${d.width} / ${d.height}` }}
                      />
                      <span className="mt-1 flex items-center justify-center gap-1 text-[11px] text-muted">
                        {n}
                        {un > 0 && (
                          <Badge tone="warning" className="px-1.5!">
                            {un}
                          </Badge>
                        )}
                      </span>
                    </button>
                  </li>
                )
              })}
            </ol>
          </nav>

          {/* page */}
          <section aria-label={tr('accessibility.a11yWorkspace.pagePage', { page })} className="min-h-[420px] min-w-0 rounded-2xl border border-border bg-surface-2 shadow-card lg:min-h-0">
            <PageCanvas highlight={highlight} />
          </section>

          {/* panels */}
          <section aria-label={tr('accessibility.a11yWorkspace.accessibilityTools')} className="flex min-h-[480px] min-w-0 flex-col rounded-2xl border border-border bg-surface shadow-card lg:min-h-0">
            <div role="tablist" aria-label={tr('accessibility.a11yWorkspace.panels')} onKeyDown={onTabKey} className="flex shrink-0 gap-0.5 overflow-x-auto border-b border-border p-1.5">
              {TABS.map((t) => {
                const Icon = t.icon
                const active = t.id === tab
                return (
                  <button
                    key={t.id}
                    ref={(el) => {
                      tabRefs.current[t.id] = el
                    }}
                    type="button"
                    role="tab"
                    id={`a11y-tab-${t.id}`}
                    aria-selected={active}
                    aria-controls={active ? `a11y-panel-${t.id}` : undefined}
                    tabIndex={active ? 0 : -1}
                    onClick={() => setTab(t.id)}
                    className={clsx(
                      'inline-flex shrink-0 items-center gap-1.5 rounded-lg px-2.5 py-1.5 text-xs font-medium transition',
                      'focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-brand-500',
                      active ? 'bg-surface-2 text-fg ring-1 ring-border' : 'text-muted hover:bg-surface-2 hover:text-fg',
                    )}
                  >
                    <Icon size={14} aria-hidden="true" />
                    {t.label}
                  </button>
                )
              })}
            </div>
            <div role="tabpanel" id={`a11y-panel-${tab}`} aria-labelledby={`a11y-tab-${tab}`} className="min-h-0 flex-1 overflow-y-auto p-3">
              <Suspense fallback={<PanelSkeleton />}>
                {tab === 'checker' && <CheckerPanel />}
                {tab === 'tags' && <TagsPanel />}
                {tab === 'order' && <ReadingOrderPanel />}
                {tab === 'figures' && <FiguresPanel />}
                {tab === 'tables' && <TablesPanel />}
                {tab === 'artifacts' && <ArtifactsPanel />}
              </Suspense>
            </div>
          </section>
        </div>
        {history.length > 1 && (
          <details className="mt-4 rounded-2xl border border-border bg-surface p-3 text-sm shadow-card">
            <summary className="cursor-pointer select-none font-medium">{tr('accessibility.a11yWorkspace.historyCountChangeValue', { count: history.length - 1, value: history.length === 2 ? '' : 's' })}</summary>
            <ol className="mt-2 space-y-1">
              {history.map((h, i) => (
                <li key={`${h.fileId}-${i}`}>
                  <button
                    type="button"
                    disabled={!!busy}
                    onClick={() => {
                      setIdx(i)
                      setVersion((v) => v + 1)
                    }}
                    aria-current={i === idx ? 'step' : undefined}
                    className={clsx(
                      'w-full rounded-md px-2 py-1 text-left transition focus-visible:outline-2 focus-visible:outline-brand-500',
                      i === idx ? 'bg-surface-2 font-medium text-fg' : i > idx ? 'text-muted line-through hover:bg-surface-2' : 'text-muted hover:bg-surface-2 hover:text-fg',
                    )}
                  >
                    {i + 1}. {h.label}
                  </button>
                </li>
              ))}
            </ol>
          </details>
        )}
      </div>
      </RegionContext.Provider>
    </WorkspaceContext.Provider>
  )
}

function PanelSkeleton() {
  return (
    <div className="space-y-2" aria-busy="true">
      <Skeleton className="h-8 w-2/3" />
      <Skeleton className="h-20 w-full" />
      <Skeleton className="h-20 w-full" />
    </div>
  )
}
