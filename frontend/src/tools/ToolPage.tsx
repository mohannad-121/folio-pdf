import { useCallback, useEffect, useMemo, useRef, useState, type CSSProperties } from 'react'
import { Link, useLocation, useNavigate, useParams, useSearchParams } from 'react-router-dom'
import { AnimatePresence, motion, useReducedMotion } from 'motion/react'
import { ArrowRight, Check, ChevronRight, CircleExclamationPoint, Copy, Lock, Sparkles, TriangleExclamationPoint } from 'lucide-react'
import clsx from 'clsx'
import { ApiError, getFile, getPdfInfo, runTool, uploadFiles, type FileOut, type ToolResult } from '../lib/api'
import { autoSaveFile, autoSaveFiles } from '../lib/autoLibrary'
import { CATEGORY_LABELS, TOOLS, TOOLS_BY_ID, type ToolDef } from '../lib/tools'
import { CATEGORY_META, categoryAccent } from '../lib/theme'
import { fade, instant, spring, step, tween } from '../lib/motion'
import ToolIcon from '../components/ToolIcon'
import NotFound from '../pages/NotFound'
import { useRecentTools } from '../components/recentTools'
import { Badge, Button, ProgressBar, toast } from '../components/ui'
import UploadStep from './UploadStep'
import OptionsForm from './OptionsForm'
import ResultsStep from './ResultsStep'
import RecentFiles from './RecentFiles'
import { allowsMultiple, fileMatches, maxFiles } from './accept'
import { isVisible } from './visibility'
import UpgradeCard from '../components/UpgradeCard'
import TrialBanner from '../components/TrialBanner'
import { useAuth, useEntitlement, useTier } from '../lib/auth'
import { optionTier, TIER_META, tierCovers, type Tier } from '../lib/plans'
import { handleGatingError, openUpgrade } from '../lib/upgrade'
import { useRecentFiles, type RecentFile } from './store'
import { inputFromFileOut, isPdfType, nextLocalId, type InputFile, type OptionValues } from './types'
import { useT, translate } from '../lib/i18n'
import type { LibraryDoc } from '../lib/libraryClient'


export default function ToolPage() {
  const { toolId } = useParams()
  const tool = toolId ? TOOLS_BY_ID[toolId] : undefined
  if (!tool) return <NotFound />
  // Key by tool id so switching tools resets all state.
  return <ToolPageInner key={tool.id} tool={tool} />
}

type Phase = 'input' | 'running' | 'done'

function defaultValues(tool: ToolDef): OptionValues {
  const v: OptionValues = {}
  for (const f of tool.options ?? []) {
    if ('default' in f && f.default !== undefined) v[f.key] = f.default
    else if (f.type === 'checkbox') v[f.key] = false
    else if (f.type === 'select') v[f.key] = f.options[0]?.value
  }
  return v
}

/** Swap untouched select defaults the user's tier cannot use for the best allowed option. */
function adjustForTier(tool: ToolDef, values: OptionValues, tier: Tier, touched: Set<string>): OptionValues {
  let out = values
  for (const f of tool.options ?? []) {
    if (f.type !== 'select' || touched.has(f.key)) continue
    const need = optionTier(tool.id, f.key, out[f.key])
    if (!need || tierCovers(tier, need)) continue
    const alt = f.options.find((o) => {
      const t = optionTier(tool.id, f.key, o.value)
      return !t || tierCovers(tier, t)
    })
    if (alt) out = { ...out, [f.key]: alt.value }
  }
  return out
}

function ToolPageInner({ tool }: { tool: ToolDef }) {
  const tr = useT()
  const t = useT()
  const navigate = useNavigate()
  const location = useLocation()
  const [searchParams, setSearchParams] = useSearchParams()
  const addRecent = useRecentFiles((s) => s.add)
  const reduce = useReducedMotion()
  const acc = categoryAccent(tool.category)

  const [files, setFiles] = useState<InputFile[]>([])
  const [values, setValues] = useState<OptionValues>(() => defaultValues(tool))
  const [invalid, setInvalid] = useState<Record<string, boolean>>({})
  const [phase, setPhase] = useState<Phase>('input')
  const [progress, setProgress] = useState<{ frac: number | null; message: string }>({ frac: null, message: '' })
  const [result, setResult] = useState<ToolResult | null>(null)
  const [elapsedMs, setElapsedMs] = useState<number | undefined>(undefined)
  const [error, setError] = useState<Error | null>(null)
  const [notice, setNotice] = useState<string | null>(null)
  const entitlement = useEntitlement(tool.id)
  const tier = useTier()
  const authLoading = useAuth((s) => s.loading)
  const touched = useRef(new Set<string>())
  // Once the session is known, move locked defaults (e.g. compress "medium" on Free) to an allowed option.
  useEffect(() => {
    if (authLoading) return
    setValues((v) => adjustForTier(tool, v, tier, touched.current))
  }, [authLoading, tier, tool])
  // Latest files for event handlers (kept in sync after each render).
  const filesRef = useRef(files)
  useEffect(() => {
    filesRef.current = files
  }, [files])

  // Remember this tool for the command palette's "Recent" group.
  useEffect(() => {
    useRecentTools.getState().touch(tool.id)
  }, [tool.id])

  const multiple = allowsMultiple(tool.input)
  const limit = maxFiles(tool.input)
  const isPair = tool.input.kind === 'pdf-pair'
  const isHtml = tool.input.kind === 'html'

  const patch = useCallback((localId: string, p: Partial<InputFile>) => {
    setFiles((fs) => fs.map((f) => (f.localId === localId ? { ...f, ...p } : f)))
  }, [])

  /** Open the editor; a document picked from the library keeps its link (Save adds a version). */
  const goToViewer = useCallback(
    (fileId: string, libraryDoc?: string) => navigate(`/view/${fileId}?tool=${tool.id}${libraryDoc ? `&library=${encodeURIComponent(libraryDoc)}` : ''}`),
    [navigate, tool.id],
  )

  /** Insert server-side files (from recent list / query / route state). */
  const addStored = useCallback(
    (outs: FileOut[], slot?: number, docs?: LibraryDoc[]) => {
      if (tool.opensViewer && outs[0]) {
        goToViewer(outs[0].file_id, docs?.[0]?.id)
        return
      }
      setFiles((fs) => {
        let next = [...fs]
        for (const o of outs) {
          const entry: InputFile = { ...inputFromFileOut(o), localId: nextLocalId(), slot }
          if (isPair) {
            const s = slot ?? (next.some((f) => f.slot === 0) ? 1 : 0)
            entry.slot = s
            next = next.filter((f) => f.slot !== s)
          } else if (!multiple) {
            next = []
          }
          if (next.length >= limit) break
          next.push(entry)
        }
        return isPair ? next.sort((a, b) => (a.slot ?? 0) - (b.slot ?? 0)) : next
      })
    },
    [goToViewer, isPair, limit, multiple, tool.opensViewer],
  )

  /** Add local files: create entries, upload each with its own progress. */
  const addLocal = useCallback(
    (picked: File[], slot?: number) => {
      setNotice(null)
      const current = filesRef.current
      let room = isPair ? 1 : multiple ? Math.max(0, limit - current.length) : 1
      if (!isPair && multiple && picked.length > room) setNotice(tr('tools.toolPage.onlyRoomMoreFileValue', { room, value: room === 1 ? '' : 's' }))
      const entries: InputFile[] = []
      for (const f of picked) {
        if (room <= 0) break
        room -= 1
        entries.push({
          localId: nextLocalId(),
          name: f.name,
          size: f.size,
          content_type: f.type || 'application/octet-stream',
          status: 'uploading',
          progress: 0,
          page_count: null,
          previewUrl: f.type.startsWith('image/') ? URL.createObjectURL(f) : undefined,
          slot: isPair ? slot ?? (current.some((x) => x.slot === 0) ? 1 : 0) : undefined,
        })
      }
      if (!entries.length) return

      setFiles((fs) => {
        let next = fs
        if (isPair) next = fs.filter((f) => f.slot !== entries[0].slot)
        else if (!multiple) next = []
        const merged = [...next, ...entries]
        return isPair ? merged.sort((a, b) => (a.slot ?? 0) - (b.slot ?? 0)) : merged
      })

      entries.forEach((entry, i) => {
        const file = picked[i]
        uploadFiles([file], (frac) => patch(entry.localId, { progress: frac }))
          .then(([out]) => {
            patch(entry.localId, {
              status: 'ready',
              progress: 1,
              file_id: out.file_id,
              page_count: out.page_count,
              content_type: out.content_type || entry.content_type,
              name: out.name || entry.name,
              size: out.size,
            })
            addRecent(out, 'upload')
            // Signed in: every upload is kept in the Library (a viewer tool opens it as that document).
            if (tool.opensViewer) void autoSaveFile(out, 'upload').then((doc) => goToViewer(out.file_id, doc?.id))
            else void autoSaveFile(out, 'upload')
          })
          .catch((e: unknown) => {
            const msg = e instanceof Error ? e.message : tr('common.uploadFailed')
            patch(entry.localId, { status: 'error', error: msg })
            if (!handleGatingError(e)) toast.error(t('tool.uploadFailed'), `${entry.name}: ${msg}`)
          })
      })
    },
    [addRecent, goToViewer, isPair, limit, multiple, patch, t, tool.opensViewer, tr],
  )

  const removeFile = useCallback((localId: string) => {
    setFiles((fs) => {
      const f = fs.find((x) => x.localId === localId)
      if (f?.previewUrl) URL.revokeObjectURL(f.previewUrl)
      return fs.filter((x) => x.localId !== localId)
    })
  }, [])

  // Hand-over: ?file=<id> query and/or route state { files: FileOut[] }.
  const handedOver = useRef(false)
  useEffect(() => {
    if (handedOver.current) return
    const stateFiles = (location.state as { files?: FileOut[] } | null)?.files
    const qid = searchParams.get('file')
    if (!stateFiles?.length && !qid) return
    handedOver.current = true
    const load = async () => {
      const outs: FileOut[] = [...(stateFiles ?? [])]
      if (qid) {
        try {
          const f = await getFile(qid)
          if (isPdfType(f.content_type, f.name) && f.page_count == null) {
            try {
              f.page_count = (await getPdfInfo(qid)).page_count
            } catch {
              /* not fatal */
            }
          }
          outs.push(f)
        } catch (e) {
          setNotice(e instanceof ApiError && e.status === 404 ? translate('tools.toolPage.thatFileHasExpiredOr') : translate('tools.toolPage.couldNotLoadTheHanded'))
        }
      }
      if (outs.length) addStored(outs)
      if (qid) setSearchParams({}, { replace: true })
    }
    void load()
  }, [addStored, location.state, searchParams, setSearchParams])

  // Paste files anywhere on the page.
  useEffect(() => {
    const onPaste = (e: ClipboardEvent) => {
      if (phase !== 'input') return
      const target = e.target as HTMLElement | null
      if (target && (target.tagName === 'INPUT' || target.tagName === 'TEXTAREA')) return
      const fs = Array.from(e.clipboardData?.files ?? []).filter((f) => fileMatches(tool.input, f.type, f.name))
      if (fs.length) {
        e.preventDefault()
        addLocal(fs)
      }
    }
    window.addEventListener('paste', onPaste)
    return () => window.removeEventListener('paste', onPaste)
  }, [addLocal, phase, tool.input])

  // Revoke preview URLs on unmount.
  useEffect(() => () => filesRef.current.forEach((f) => f.previewUrl && URL.revokeObjectURL(f.previewUrl)), [])

  const ready = files.filter((f) => f.status === 'ready' && f.file_id)
  const uploading = files.some((f) => f.status === 'uploading')
  const firstPdf = ready.find((f) => isPdfType(f.content_type, f.name))
  const pageCount = firstPdf?.page_count ?? null
  const urlValue = typeof values.url === 'string' ? values.url.trim() : ''
  const hasInvalid = Object.values(invalid).some(Boolean)

  const lockedOption = (() => {
    for (const f of tool.options ?? []) {
      if (!isVisible(tool.id, f.key, values)) continue
      const need = optionTier(tool.id, f.key, values[f.key])
      if (need && !tierCovers(tier, need)) return { field: f, need }
    }
    return null
  })()

  const blocker = useMemo<string | null>(() => {
    if (!entitlement.allowed) return `${tool.name} is part of ${TIER_META[entitlement.requiredPlan].name}. Start a free trial to run it.`
    if (lockedOption) return `This ${lockedOption.field.label.toLowerCase()} needs ${TIER_META[lockedOption.need].name}.`
    if (uploading) return 'Waiting for uploads to finish…'
    if (files.some((f) => f.status === 'error')) return 'Remove the failed upload to continue.'
    if (isPair && ready.length < 2) return 'Add both PDFs to compare.'
    if (isHtml && ready.length === 0 && !urlValue) return 'Upload an HTML file or enter a URL.'
    if (!isHtml && ready.length === 0) return null
    if (hasInvalid) return 'Fix the highlighted option.'
    return null
  }, [entitlement.allowed, entitlement.requiredPlan, files, hasInvalid, isHtml, isPair, lockedOption, ready.length, tool.name, uploading, urlValue])
  const canRun = !blocker && (ready.length > 0 || (isHtml && !!urlValue))
  const showOptions = files.length > 0 || isHtml

  const buildBody = (): Record<string, unknown> => {
    const body: Record<string, unknown> = {}
    const ids = ready.map((f) => f.file_id as string)
    if (isPair || multiple) body.file_ids = ids
    else if (ids[0]) body.file_id = ids[0]
    for (const f of tool.options ?? []) {
      if (!isVisible(tool.id, f.key, values)) continue
      const v = values[f.key]
      if (f.type === 'checkbox') body[f.key] = v === true
      else if (f.type === 'number') {
        if (typeof v === 'number' && Number.isFinite(v)) body[f.key] = v
      } else if (typeof v === 'string' && v !== '') body[f.key] = v
    }
    return body
  }

  const run = async () => {
    if (!canRun) return
    setError(null)
    setPhase('running')
    setProgress({ frac: null, message: tr('common.starting2') })
    const started = performance.now()
    try {
      const res = await runTool(tool.endpoint, buildBody(), (frac, message) => setProgress({ frac, message }))
      const took = performance.now() - started
      setResult(res)
      setElapsedMs(took)
      res.outputs?.forEach((o) => addRecent(o, 'output'))
      if (res.outputs?.length) void autoSaveFiles(res.outputs, `tool:${tool.id}`)
      setPhase('done')
      window.scrollTo({ top: 0, behavior: reduce ? 'auto' : 'smooth' })
    } catch (e) {
      setPhase('input')
      // Plan limits (402 / 413 / 429) open the upgrade dialog instead of the error panel.
      if (handleGatingError(e)) return
      const err = e instanceof Error ? e : new Error(String(e))
      setError(err)
      toast.error(tr('tools.toolPage.nameFailed', { name: tool.name }), err.message)
    }
  }

  const startOver = () => {
    files.forEach((f) => f.previewUrl && URL.revokeObjectURL(f.previewUrl))
    setFiles([])
    touched.current.clear()
    setValues(adjustForTier(tool, defaultValues(tool), tier, touched.current))
    setInvalid({})
    setResult(null)
    setElapsedMs(undefined)
    setError(null)
    setPhase('input')
  }

  const canUseRecent = (f: RecentFile): string | true => {
    if (phase !== 'input') return 'Start over to pick another file.'
    if (!fileMatches(tool.input, f.content_type, f.name)) return `${tool.name} does not accept this file type.`
    if (!isPair && multiple && files.length >= limit) return 'File limit reached.'
    return true
  }

  const related = TOOLS.filter((t) => t.category === tool.category && t.id !== tool.id)
  const runLabel = multiple && ready.length > 1 ? t('tool.processFiles', { count: ready.length }) : tool.name
  const onValidity = useCallback((key: string, ok: boolean) => setInvalid((m) => (m[key] === !ok ? m : { ...m, [key]: !ok })), [])

  return (
    <div className="mx-auto max-w-7xl px-4 py-8" style={acc.style as CSSProperties}>
      {/* Hero header */}
      <header className="card-wash-strong relative mb-8 overflow-hidden rounded-3xl border border-border bg-surface p-6 shadow-card sm:p-8">
        <div className="pointer-events-none absolute -top-24 -right-24 size-80 rounded-full bg-[radial-gradient(closest-side,color-mix(in_oklab,var(--accent)_26%,transparent),transparent)]" aria-hidden="true" />
        <div className="bg-grid pointer-events-none absolute inset-0 [mask-image:linear-gradient(to_left,black,transparent_60%)] opacity-70" aria-hidden="true" />
        <nav aria-label={t('tool.breadcrumb')} className="relative mb-4 flex items-center gap-1 text-xs text-muted">
          <Link to="/tools" className="rounded transition hover:text-fg">
            {t('nav.tools')}
          </Link>
          <ChevronRight size={12} aria-hidden="true" />
          <Link to={`/category/${tool.category}`} className={clsx('rounded font-medium transition hover:underline', acc.text)}>
            {CATEGORY_LABELS[tool.category]}
          </Link>
        </nav>
        <div className="relative flex items-start gap-4 sm:gap-5">
          <motion.span initial={reduce ? false : { scale: 0.8, rotate: -8, opacity: 0 }} animate={{ scale: 1, rotate: 0, opacity: 1 }} transition={spring} className={clsx('grid size-14 shrink-0 place-items-center rounded-2xl shadow-[0_12px_28px_-10px_var(--accent)] sm:size-16', acc.tile)}>
            <ToolIcon name={tool.icon} size={30} />
          </motion.span>
          <div className="min-w-0">
            <div className={clsx('text-eyebrow mb-1', acc.text)}>{CATEGORY_META[tool.category].eyebrow}</div>
            <h1 className="text-title text-[1.75rem] sm:text-4xl">{tool.name}</h1>
            <p className="mt-2 max-w-[60ch] text-[15px] leading-relaxed text-muted text-pretty">{tool.description}</p>
            {tool.opensViewer && (
              <Badge tone="accent" size="md" className="mt-3">
                <Sparkles size={12} /> {tr('tools.toolPage.opensInTheEditorAfter')}
              </Badge>
            )}
          </div>
        </div>
        {related.length > 0 && (
          <div className="relative mt-5 flex flex-wrap items-center gap-2 text-sm">
            <span className="text-xs text-muted">{tr('tools.toolPage.related')}</span>
            {related.slice(0, 8).map((t) => (
              <Link key={t.id} to={`/tools/${t.id}`} className="inline-flex items-center gap-1.5 rounded-full border border-border bg-surface px-2.5 py-1 text-xs transition hover:-translate-y-px hover:border-[color-mix(in_oklab,var(--accent)_45%,var(--color-border))] hover:shadow-glow">
                <ToolIcon name={t.icon} size={12} className={acc.text} />
                {t.name}
              </Link>
            ))}
          </div>
        )}
      </header>

      <div className="grid gap-8 lg:grid-cols-[minmax(0,1fr)_300px]">
        <div className="min-w-0 space-y-6">
          <TrialBanner />
          {!entitlement.allowed && phase !== 'done' && <UpgradeCard tier={entitlement.requiredPlan} toolName={tool.name} />}

          <Stepper phase={phase} hasFiles={files.length > 0} hasOptions={!!tool.options?.length} viewer={!!tool.opensViewer} />

          <AnimatePresence initial={false}>
            {notice && (
              <motion.p key="notice" variants={reduce ? undefined : fade} initial="initial" animate="animate" exit="exit" className="flex items-start gap-2 rounded-xl border border-amber-200 bg-amber-50 px-4 py-3 text-sm text-amber-800 dark:border-amber-500/30 dark:bg-amber-500/10 dark:text-amber-200" role="status">
                <TriangleExclamationPoint size={16} className="mt-0.5 shrink-0" /> {notice}
              </motion.p>
            )}
          </AnimatePresence>

          <AnimatePresence mode="wait" initial={false}>
            {phase === 'done' && result ? (
              <motion.div key="done" variants={reduce ? undefined : step} initial="initial" animate="animate" exit="exit">
                <ResultsStep tool={tool} result={result} inputs={ready} elapsedMs={elapsedMs} onStartOver={startOver} onContinue={(id, fileId) => navigate(`/tools/${id}?file=${encodeURIComponent(fileId)}`)} />
              </motion.div>
            ) : phase === 'running' ? (
              <motion.div key="running" variants={reduce ? undefined : step} initial="initial" animate="animate" exit="exit">
                <Processing tool={tool} frac={progress.frac} message={progress.message} />
              </motion.div>
            ) : (
              <motion.form
                key="input"
                variants={reduce ? undefined : step}
                initial="initial"
                animate="animate"
                exit="exit"
                onSubmit={(e) => {
                  e.preventDefault()
                  void run()
                }}
                className="space-y-6"
              >
                <section aria-labelledby="step-upload">
                  <h2 id="step-upload" className="sr-only">
                    {t('tool.upload')}
                  </h2>
                  <UploadStep tool={tool} files={files} onAdd={addLocal} onRemove={removeFile} onReorder={setFiles} onAddStored={addStored} />
                </section>

                <AnimatePresence initial={false}>{error && <ErrorPanel key="error" error={error} reduce={!!reduce} tool={tool} />}</AnimatePresence>

                <AnimatePresence initial={false}>
                  {showOptions && !tool.opensViewer && (
                    <motion.section
                      key="options"
                      initial={reduce ? false : { opacity: 0, y: 12 }}
                      animate={{ opacity: 1, y: 0 }}
                      exit={reduce ? undefined : { opacity: 0, y: 8 }}
                      transition={tween}
                      className="rounded-2xl border border-border bg-surface p-5 shadow-card sm:p-6"
                      aria-labelledby="step-options"
                    >
                      {tool.options?.length ? (
                        <>
                          <div className="mb-5 flex items-center justify-between gap-3">
                            <h2 id="step-options" className="text-title text-lg">
                              {t('tool.options')}
                            </h2>
                            {pageCount != null && (
                              <PageCountBadge count={pageCount} />
                            )}
                          </div>
                          <OptionsForm
                            tool={tool}
                            values={values}
                            onChange={(k, v) => {
                              touched.current.add(k)
                              setValues((o) => ({ ...o, [k]: v }))
                            }} pageCount={pageCount} onValidity={onValidity} onExtraUpload={(f) => addRecent(f, 'upload')} />
                        </>
                      ) : (
                        <h2 id="step-options" className="flex items-center gap-2 text-sm text-muted">
                          <Check size={16} className="text-emerald-500" /> {t('tool.noOptions')}
                        </h2>
                      )}
                      <div className="mt-6 flex flex-wrap items-center gap-3 border-t border-border pt-5">
                        {entitlement.allowed ? (
                          <Button type="submit" variant="accent" size="lg" disabled={!canRun} className={clsx('group min-w-48', acc.gradient)} rightIcon={<ArrowRight className="transition-transform duration-200 group-hover:translate-x-1" />}>
                            {runLabel}
                          </Button>
                        ) : (
                          <Button type="submit" variant="secondary" size="lg" disabled className="min-w-48" leftIcon={<Lock />}>
                            {t('tool.requires', { plan: TIER_META[entitlement.requiredPlan].name })}
                          </Button>
                        )}
                        {!entitlement.allowed && (
                          <Button variant="ghost" size="lg" onClick={() => openUpgrade({ requiredPlan: entitlement.requiredPlan, code: 'upgrade_required', feature: tool.name })}>
                            {t('tool.unlock')}
                          </Button>
                        )}
                        <AnimatePresence mode="wait" initial={false}>
                          {blocker && (
                            <motion.span key={blocker} initial={{ opacity: 0, x: -4 }} animate={{ opacity: 1, x: 0 }} exit={{ opacity: 0 }} transition={{ duration: 0.15 }} className="text-sm text-muted">
                              {blocker}
                            </motion.span>
                          )}
                        </AnimatePresence>
                      </div>
                    </motion.section>
                  )}
                </AnimatePresence>
              </motion.form>
            )}
          </AnimatePresence>
        </div>

        <RecentFiles canUse={canUseRecent} onPick={(f) => addStored([f])} />
      </div>
    </div>
  )
}

function PageCountBadge({ count }: { count: number }) {
  const t = useT()
  return (
    <Badge tone="neutral" className="tabular">
      {count === 1 ? t('tool.pageOne') : t('tool.pages', { count })}
    </Badge>
  )
}

function Stepper({ phase, hasFiles, hasOptions, viewer }: { phase: Phase; hasFiles: boolean; hasOptions: boolean; viewer: boolean }) {
  const reduce = useReducedMotion()
  const t = useT()
  const steps = viewer ? [t('tool.upload'), t('tool.editInViewer')] : [t('tool.upload'), hasOptions ? t('tool.options') : t('tool.run'), t('tool.result')]
  const current = phase === 'done' ? 2 : phase === 'running' ? 1 : hasFiles ? 1 : 0
  const progress = steps.length > 1 ? Math.min(1, current / (steps.length - 1)) : 1
  return (
    <ol className="relative grid text-sm" style={{ gridTemplateColumns: `repeat(${steps.length}, minmax(0, 1fr))` }} aria-label={t('tool.progress')}>
      {/* Track + animated fill between the first and last step circle. */}
      <div className="absolute top-3.5 end-[calc(100%/var(--n)/2)] start-[calc(100%/var(--n)/2)] h-0.5 -translate-y-1/2 rounded-full bg-border" style={{ '--n': steps.length } as CSSProperties} aria-hidden="true">
        <motion.div className="h-full rounded-full bg-[var(--accent)]" initial={false} animate={{ width: `${progress * 100}%` }} transition={reduce ? instant : { type: 'spring', stiffness: 180, damping: 26 }} />
      </div>
      {steps.map((s, i) => {
        const done = i < current
        const active = i === current
        return (
          <li key={s} className="relative flex flex-col items-center gap-2" aria-current={active ? 'step' : undefined}>
            <motion.span
              animate={active && !reduce ? { scale: [1, 1.08, 1] } : { scale: 1 }}
              transition={active ? { duration: 1.8, repeat: Infinity, ease: 'easeInOut' } : instant}
              className={clsx(
                'relative grid size-7 place-items-center rounded-full text-xs font-semibold ring-4 ring-canvas transition-colors duration-300',
                done ? 'bg-emerald-500 text-white' : active ? 'bg-[var(--accent)] text-white shadow-[0_0_0_4px_color-mix(in_oklab,var(--accent)_22%,transparent)]' : 'bg-surface-3 text-muted',
              )}
            >
              <AnimatePresence mode="wait" initial={false}>
                {done ? (
                  <motion.span key="check" initial={{ scale: 0.5, opacity: 0 }} animate={{ scale: 1, opacity: 1 }} exit={{ scale: 0.5, opacity: 0 }} transition={spring}>
                    <Check size={14} strokeWidth={3} />
                  </motion.span>
                ) : (
                  <motion.span key="n" initial={{ opacity: 0 }} animate={{ opacity: 1 }} exit={{ opacity: 0 }}>
                    {i + 1}
                  </motion.span>
                )}
              </AnimatePresence>
            </motion.span>
            <span className={clsx('text-center text-xs sm:text-sm', active ? 'font-medium text-fg' : 'text-muted')}>{s}</span>
          </li>
        )
      })}
    </ol>
  )
}

function Processing({ tool, frac, message }: { tool: ToolDef; frac: number | null; message: string }) {
  const tr = useT()
  const pct = frac === null ? null : Math.round(frac * 100)
  return (
    <div className="relative overflow-hidden rounded-2xl border border-border bg-surface p-8 text-center shadow-soft sm:p-12" role="status" aria-live="polite">
      <div className="pointer-events-none absolute inset-0 bg-[radial-gradient(420px_circle_at_50%_0%,color-mix(in_oklab,var(--accent)_12%,transparent),transparent)]" aria-hidden="true" />
      <div className="relative mx-auto grid size-20 place-items-center">
        <span className="absolute inset-0 animate-spin rounded-full bg-[conic-gradient(from_0deg,transparent_0%,var(--accent)_70%,transparent_100%)] [animation-duration:1.4s] [mask:radial-gradient(farthest-side,transparent_calc(100%-5px),black_calc(100%-4px))]" aria-hidden="true" />
        <span className={clsx('grid size-14 place-items-center rounded-full', categoryAccent(tool.category).tile)}>
          <ToolIcon name={tool.icon} size={26} />
        </span>
      </div>
      <h2 className="relative mt-5 text-lg font-semibold tracking-tight">
        {tr('tools.toolPage.runningName', { name: tool.name })}
        <span className="inline-block w-4 text-left" aria-hidden="true">
          <Dots />
        </span>
      </h2>
      <p className="relative mt-1 text-sm text-muted">{message || tr('tools.toolPage.thisMayTakeAMoment')}</p>
      <div className="relative mx-auto mt-6 max-w-md">
        <ProgressBar value={frac} size="md" label={tr('tools.toolPage.nameProgress', { name: tool.name })} />
        <div className="mt-2 flex justify-between text-xs text-muted-2 tabular">
          <span>{pct === null ? tr('common.working') : `${pct}%`}</span>
          <span>{tr('tools.toolPage.keepThisTabOpen')}</span>
        </div>
      </div>
    </div>
  )
}

function Dots() {
  return (
    <span className="inline-flex gap-0.5 align-baseline">
      {[0, 1, 2].map((i) => (
        <motion.span key={i} className="inline-block size-1 rounded-full bg-current" animate={{ opacity: [0.2, 1, 0.2] }} transition={{ duration: 1.1, repeat: Infinity, delay: i * 0.18, ease: 'easeInOut' }} />
      ))}
    </span>
  )
}

function ErrorPanel({ error, reduce, tool }: { error: Error; reduce: boolean; tool: ToolDef }) {
  const tr = useT()
  const status = error instanceof ApiError ? error.status : 0
  // Missing options: name them with this form's own labels ("Please fill in: Find text").
  const missing = error instanceof ApiError && Array.isArray(error.data?.missing) ? (error.data.missing as string[]) : []
  const labels = missing.map((k) => tool.options?.find((o) => o.key === k)?.label ?? k.replace(/_/g, ' '))
  const msg = labels.length ? tr('tools.err.fillIn', { fields: labels.join(', ') }) : error.message
  const missingBinary = status === 501 || /libreoffice|tesseract|not installed|not available/i.test(msg)
  // 4xx: something about this file or these options (the message says what). Calm, not alarming.
  const userFixable = !missingBinary && status >= 400 && status < 500
  const network = status === 0 && !missingBinary
  const title = missingBinary ? tr('tools.err.unavailable') : network ? tr('tools.err.network') : userFixable ? tr('tools.err.input') : tr('tools.err.server')
  const hint = missingBinary ? tr('tools.err.unavailableBody') : network ? tr('tools.err.networkBody') : userFixable ? null : tr('tools.err.serverBody')
  const copy = async () => {
    try {
      await navigator.clipboard.writeText(`${status ? `HTTP ${status}: ` : ''}${msg}`)
      toast.success(tr('tools.toolPage.copiedErrorDetails'))
    } catch {
      toast.error(tr('common.couldNotCopy'))
    }
  }
  return (
    <motion.div
      initial={reduce ? false : { opacity: 0, y: -8, scale: 0.98 }}
      animate={{ opacity: 1, y: 0, scale: 1 }}
      exit={reduce ? undefined : { opacity: 0, height: 0 }}
      transition={spring}
      className={clsx(
        'overflow-hidden rounded-2xl border p-5 text-sm shadow-soft',
        userFixable
          ? 'border-amber-200 bg-amber-50 text-amber-900 dark:border-amber-500/30 dark:bg-amber-500/10 dark:text-amber-100'
          : 'border-red-200 bg-linear-to-br from-red-50 to-surface text-red-900 dark:border-red-500/30 dark:from-red-500/10 dark:to-surface dark:text-red-100',
      )}
      role="alert"
    >
      <div className="flex items-start gap-3">
        <span className={clsx('grid size-9 shrink-0 place-items-center rounded-xl', userFixable ? 'bg-amber-500/15 text-amber-600 dark:text-amber-300' : 'bg-red-500/15 text-red-600 dark:text-red-400')}>
          <CircleExclamationPoint size={18} />
        </span>
        <div className="min-w-0 flex-1">
          <div className="font-semibold">{title}</div>
          {msg && <p className="mt-1 wrap-break-word opacity-90">{msg}</p>}
          {hint && <p className="mt-1 opacity-80">{hint}</p>}
        </div>
        {!userFixable && (
          <Button variant="ghost" size="xs" onClick={copy} aria-label={tr('tools.toolPage.copyErrorDetails')} className="shrink-0 text-red-700 hover:bg-red-500/10 dark:text-red-300">
            <Copy /> {tr('common.copy')}
          </Button>
        )}
      </div>
    </motion.div>
  )
}
