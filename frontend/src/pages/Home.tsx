/**
 * Home: a short landing page a first-time visitor understands at a glance. One primary action
 * (open a PDF: upload, then the viewer), a "what do you want to do?" search that jumps straight to
 * a tool, the eight most used tools, and three short sections (benefits, how it works, pricing).
 * The full catalog lives on /tools (pages/AllTools), so this page stays light: no motion library
 * animations, no per-tool cards, and the returning-visitor pieces (workspace, recent files) load
 * on demand.
 */
import { lazy, Suspense, useEffect, useId, useMemo, useRef, useState, type CSSProperties, type DragEvent, type ReactNode } from 'react'
import { Link, useNavigate } from 'react-router-dom'
import { ArrowRight, Download, FileUp, Languages, MonitorSmartphone, MousePointerClick, Search, ShieldCheck, SlidersHorizontal, Sparkles } from 'lucide-react'
import clsx from 'clsx'
import { TOOLS, TOOLS_BY_ID, type ToolDef } from '../lib/tools'
import { categoryAccent } from '../lib/theme'
import { searchTools } from '../lib/search'
import { uploadFiles } from '../lib/api'
import { autoSaveFile } from '../lib/autoLibrary'
import { handleGatingError } from '../lib/upgrade'
import { useAccountsEnabled } from '../lib/auth'
import { useT } from '../lib/i18n'
import { selectFresh, useRecentFiles } from '../tools/store'
import { useRecentTools } from '../components/recentTools'
import { useLibraryAccess } from '../components/services/access'
import ToolIcon from '../components/ToolIcon'
import { toast } from '../components/ui'
import { loadAllTools } from './allToolsLoader'
import { d } from '../lib/drafts/store'
import { usePendingOpen } from '../components/MobileTabBar'

// Returning visitors only: both render nothing for a first visit, so they stay out of the entry chunk.
const WorkspaceStrip = lazy(() => import('../components/WorkspaceStrip').then((m) => ({ default: m.WorkspaceStrip })))
const HomeExtras = lazy(() => import('../components/HomeExtras'))

/** The tools most visitors come for, in display order. */
const POPULAR = ['merge', 'compress', 'pdf-to-word', 'edit', 'sign', 'split', 'protect', 'ocr']

const isPdf = (f: File) => f.type === 'application/pdf' || /\.pdf$/i.test(f.name)

/** Warm the /tools chunk when a link to it is about to be followed. */
const prefetchTools = () => void loadAllTools()

export default function Home() {
  // Fetch the returning-visitor chunks only when they have something to show.
  const workspace = useLibraryAccess() === 'ok'
  const recentFiles = useRecentFiles((s) => selectFresh(s.files).length > 0)
  const recentTools = useRecentTools((s) => s.ids.length > 0)
  const history = recentFiles || recentTools
  return (
    <div className="pb-20">
      <Hero />
      <Popular />
      <Suspense fallback={null}>
        {workspace && <WorkspaceStrip />}
        {history && <HomeExtras news={false} />}
      </Suspense>
      <Benefits />
      <HowItWorks />
      <Pricing />
    </div>
  )
}

// ---- hero -------------------------------------------------------------------------------------------

function Hero() {
  const t = useT()
  const navigate = useNavigate()
  const input = useRef<HTMLInputElement>(null)
  const [progress, setProgress] = useState<number | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [dragging, setDragging] = useState(false)
  // Nothing sent after a few seconds: the hosted server is waking up (or restarting). Say so.
  const [slow, setSlow] = useState(false)
  const waiting = progress === 0
  useEffect(() => {
    if (!waiting) return
    const id = window.setTimeout(() => setSlow(true), 5000)
    return () => {
      window.clearTimeout(id)
      setSlow(false)
    }
  }, [waiting])

  const open = async (files: FileList | File[] | null) => {
    const file = files ? [...files].find(isPdf) : undefined
    if (!file) {
      if (files?.length) setError(t('landing.notPdf'))
      return
    }
    setError(null)
    setProgress(0)
    try {
      const [out] = await uploadFiles([file], setProgress)
      useRecentFiles.getState().add(out, 'upload')
      // Signed in: kept in the Library too, and opened as that document (Save = new version).
      const doc = await autoSaveFile(out, 'upload')
      navigate(doc ? `/view/${out.file_id}?library=${encodeURIComponent(doc.id)}` : `/view/${out.file_id}`)
    } catch (e) {
      setProgress(null)
      if (!handleGatingError(e)) toast.error(t('landing.openFailed'), e instanceof Error ? e.message : undefined)
    }
  }

  // A PDF picked from the phone tab bar's Open button (components/MobileTabBar).
  const pending = usePendingOpen((s) => s.files)
  useEffect(() => {
    if (!pending) return
    usePendingOpen.getState().set(null)
    if (progress === null) void open(pending)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [pending])

  const onDrag = (e: DragEvent) => {
    if (!e.dataTransfer.types.includes('Files')) return
    e.preventDefault()
    if (e.type === 'dragleave') {
      if (!e.currentTarget.contains(e.relatedTarget as Node | null)) setDragging(false)
    } else setDragging(true)
  }

  return (
    <section
      onDragEnter={onDrag}
      onDragOver={onDrag}
      onDragLeave={onDrag}
      onDrop={(e) => {
        e.preventDefault()
        setDragging(false)
        if (progress === null) void open(e.dataTransfer.files)
      }}
      className="relative isolate border-b border-border/60"
    >
      <div className="pointer-events-none absolute inset-x-0 top-0 -z-10 h-full bg-[radial-gradient(60%_70%_at_50%_0%,color-mix(in_oklab,var(--color-brand-500)_13%,transparent),transparent)]" aria-hidden="true" />
      <div className="mx-auto max-w-3xl px-4 pt-8 pb-10 text-center sm:pt-20 sm:pb-16">
        <h1 className="text-display text-[1.85rem] leading-[1.1] text-balance sm:text-5xl lg:text-6xl">{t('landing.title')}</h1>
        <p className="mx-auto mt-4 max-w-[52ch] text-base leading-relaxed text-muted text-pretty sm:text-lg">{t('landing.subtitle')}</p>

        <div
          className={clsx(
            'mx-auto mt-8 flex max-w-xl flex-col items-center gap-3 rounded-2xl border-2 border-dashed px-4 py-6 sm:py-7',
            dragging ? 'border-brand-500 bg-brand-50/80 dark:bg-brand-500/10' : 'border-border-strong/70 bg-surface/70',
          )}
        >
          <input ref={input} type="file" accept="application/pdf,.pdf" className="sr-only" tabIndex={-1} aria-hidden="true" onChange={(e) => void open(e.target.files).finally(() => (e.target.value = ''))} />
          {progress === null ? (
            <>
              <button
                type="button"
                onClick={() => input.current?.click()}
                className="btn-press inline-flex h-12 items-center gap-2 rounded-xl bg-brand-600 px-6 text-base font-semibold text-white shadow-lift hover:bg-brand-700 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-brand-500"
              >
                <FileUp size={19} aria-hidden="true" />
                {t('landing.openPdf')}
              </button>
              <p className="text-sm text-muted">{dragging ? t('landing.dropNow') : t('landing.dropHint')}</p>
            </>
          ) : (
            <div className="w-full max-w-xs py-2" role="status">
              <p className="text-sm font-medium text-fg">{t('landing.opening', { pct: Math.round(progress * 100) })}</p>
              <div className="mt-2 h-1.5 overflow-hidden rounded-full bg-surface-2">
                <div className="h-full rounded-full bg-brand-500" style={{ width: `${Math.max(4, progress * 100)}%` }} />
              </div>
              {slow && <p className="mt-2 text-xs text-muted">{d('landing.waking', 'Starting the server… the first file after a quiet period can take up to a minute.')}</p>}
            </div>
          )}
          {error && (
            <p className="text-sm text-red-600 dark:text-red-400" role="alert">
              {error}
            </p>
          )}
        </div>

        <ToolSearch />
      </div>
    </section>
  )
}

/** "What do you want to do?": a combobox over the catalog; Enter opens the highlighted tool. */
function ToolSearch() {
  const t = useT()
  const navigate = useNavigate()
  const id = useId()
  const [q, setQ] = useState('')
  const [active, setActive] = useState(0)
  const [open, setOpen] = useState(false)
  const query = q.trim()
  const results = useMemo(() => (query ? searchTools(query).slice(0, 6) : []), [query])
  const showList = open && !!query
  // Options: the matches, then "search all tools" (index results.length).
  const count = results.length + 1
  const go = (i: number) => {
    const tool = results[i]
    navigate(tool ? `/tools/${tool.id}` : `/tools?q=${encodeURIComponent(query)}`)
  }

  return (
    <div className="relative mx-auto mt-6 max-w-xl text-start" onBlur={(e) => !e.currentTarget.contains(e.relatedTarget as Node | null) && setOpen(false)}>
      <label htmlFor={`${id}-q`} className="sr-only">
        {t('landing.searchLabel')}
      </label>
      <Search className="pointer-events-none absolute top-1/2 start-4 -translate-y-1/2 text-muted-2" size={18} aria-hidden="true" />
      <input
        id={`${id}-q`}
        type="search"
        role="combobox"
        aria-expanded={showList}
        aria-controls={`${id}-list`}
        aria-autocomplete="list"
        aria-activedescendant={showList ? `${id}-o${active}` : undefined}
        autoComplete="off"
        value={q}
        placeholder={t('landing.searchPlaceholder')}
        onChange={(e) => {
          setQ(e.target.value)
          setActive(0)
          setOpen(true)
        }}
        onFocus={() => setOpen(true)}
        onKeyDown={(e) => {
          if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
            e.preventDefault()
            setOpen(true)
            setActive((a) => (a + (e.key === 'ArrowDown' ? 1 : count - 1)) % count)
          } else if (e.key === 'Enter' && query) {
            e.preventDefault()
            go(active)
          } else if (e.key === 'Escape') {
            if (showList) setOpen(false)
            else setQ('')
          }
        }}
        className="field h-12 rounded-xl ps-11 text-base shadow-card [&::-webkit-search-cancel-button]:hidden"
      />
      {showList && (
        <ul id={`${id}-list`} role="listbox" aria-label={t('landing.searchLabel')} className="absolute inset-x-0 top-full z-20 mt-2 overflow-hidden rounded-xl border border-border bg-surface p-1 shadow-lift">
          {results.length === 0 && <li className="px-3 py-2 text-sm text-muted">{t('landing.searchNone', { q: query })}</li>}
          {results.map((tool, i) => (
            <li key={tool.id} id={`${id}-o${i}`} role="option" aria-selected={i === active}>
              <Link
                to={`/tools/${tool.id}`}
                tabIndex={-1}
                onMouseEnter={() => setActive(i)}
                className={clsx('flex items-center gap-3 rounded-lg px-3 py-2', i === active && 'bg-surface-2')}
                style={categoryAccent(tool.category).style as CSSProperties}
              >
                <ToolIcon name={tool.icon} size={17} className="shrink-0 text-[var(--accent)]" aria-hidden="true" />
                <span className="min-w-0">
                  <span className="block truncate text-sm font-medium text-fg">{tool.name}</span>
                  <span className="block truncate text-xs text-muted">{tool.description}</span>
                </span>
              </Link>
            </li>
          ))}
          <li id={`${id}-o${results.length}`} role="option" aria-selected={active === results.length} className="mt-1 border-t border-border pt-1">
            <Link
              to={`/tools?q=${encodeURIComponent(query)}`}
              tabIndex={-1}
              onMouseEnter={() => setActive(results.length)}
              onPointerEnter={prefetchTools}
              className={clsx('flex items-center gap-2 rounded-lg px-3 py-2 text-sm font-medium text-brand-700 dark:text-brand-300', active === results.length && 'bg-surface-2')}
            >
              {t('landing.searchAll', { q: query })} <ArrowRight size={14} className="rtl:-scale-x-100" aria-hidden="true" />
            </Link>
          </li>
        </ul>
      )}
    </div>
  )
}

// ---- popular tools ------------------------------------------------------------------------------------

function Popular() {
  const t = useT()
  const tools = POPULAR.map((id) => TOOLS_BY_ID[id]).filter((x): x is ToolDef => !!x)
  return (
    <section aria-labelledby="popular-h" className="mx-auto max-w-5xl px-4 pt-10">
      <div className="mb-4 flex flex-wrap items-baseline justify-between gap-2">
        <h2 id="popular-h" className="text-title text-lg">
          {t('landing.popular')}
        </h2>
        <SeeAllLink />
      </div>
      <ul className="grid grid-cols-2 gap-2.5 sm:grid-cols-4">
        {tools.map((tool) => (
          <li key={tool.id} className="min-w-0">
            <Link
              to={`/tools/${tool.id}`}
              style={categoryAccent(tool.category).style as CSSProperties}
              className="flex h-full items-center gap-3 rounded-xl border border-border bg-surface p-3 shadow-card hover:border-[color-mix(in_oklab,var(--accent)_50%,var(--color-border))] focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[var(--accent)]"
            >
              <span className="grid size-9 shrink-0 place-items-center rounded-lg bg-[color-mix(in_oklab,var(--accent)_14%,transparent)] text-[var(--accent)]">
                <ToolIcon name={tool.icon} size={18} aria-hidden="true" />
              </span>
              <span className="min-w-0 truncate text-sm font-semibold text-fg">{tool.name}</span>
            </Link>
          </li>
        ))}
      </ul>
    </section>
  )
}

function SeeAllLink({ className }: { className?: string }) {
  const t = useT()
  return (
    <Link to="/tools" onPointerEnter={prefetchTools} onFocus={prefetchTools} className={clsx('inline-flex items-center gap-1 text-sm font-semibold text-brand-700 hover:underline dark:text-brand-300', className)}>
      {t('landing.seeAll', { count: TOOLS.length })} <ArrowRight size={15} className="rtl:-scale-x-100" aria-hidden="true" />
    </Link>
  )
}

// ---- benefits / how it works / pricing ----------------------------------------------------------------

function Section({ id, title, children }: { id: string; title: string; children: ReactNode }) {
  return (
    <section aria-labelledby={id} className="mx-auto max-w-5xl px-4 pt-16">
      <h2 id={id} className="text-title mb-6 text-center text-2xl sm:text-3xl">
        {title}
      </h2>
      {children}
    </section>
  )
}

function Benefits() {
  const t = useT()
  const items = [
    { Icon: MonitorSmartphone, title: t('landing.b1Title'), text: t('landing.b1Text') },
    { Icon: ShieldCheck, title: t('landing.b2Title'), text: t('landing.b2Text') },
    { Icon: Languages, title: t('landing.b3Title'), text: t('landing.b3Text') },
  ]
  return (
    <Section id="why-h" title={t('landing.why')}>
      <ul className="grid gap-4 sm:grid-cols-3">
        {items.map(({ Icon, title, text }) => (
          <li key={title} className="rounded-2xl border border-border bg-surface p-5 shadow-card">
            <Icon size={22} className="text-brand-600 dark:text-brand-300" aria-hidden="true" />
            <h3 className="mt-3 font-semibold text-fg">{title}</h3>
            <p className="mt-1 text-sm leading-relaxed text-muted text-pretty">{text}</p>
          </li>
        ))}
      </ul>
    </Section>
  )
}

function HowItWorks() {
  const t = useT()
  const steps = [
    { Icon: MousePointerClick, title: t('landing.step1Title'), text: t('landing.step1Text') },
    { Icon: SlidersHorizontal, title: t('landing.step2Title'), text: t('landing.step2Text') },
    { Icon: Download, title: t('landing.step3Title'), text: t('landing.step3Text') },
  ]
  return (
    <Section id="how-h" title={t('landing.how')}>
      <ol className="grid gap-4 sm:grid-cols-3">
        {steps.map(({ Icon, title, text }, i) => (
          <li key={title} className="flex gap-3">
            <span className="grid size-9 shrink-0 place-items-center rounded-full bg-brand-50 text-sm font-bold text-brand-700 dark:bg-brand-500/15 dark:text-brand-200" aria-hidden="true">
              {i + 1}
            </span>
            <span>
              <span className="flex items-center gap-1.5 font-semibold text-fg">
                {title} <Icon size={15} className="text-muted-2" aria-hidden="true" />
              </span>
              <span className="mt-0.5 block text-sm leading-relaxed text-muted text-pretty">{text}</span>
            </span>
          </li>
        ))}
      </ol>
    </Section>
  )
}

function Pricing() {
  const t = useT()
  const hosted = useAccountsEnabled()
  return (
    <section className="mx-auto max-w-5xl px-4 pt-16">
      <div className="flex flex-col items-start gap-4 rounded-2xl border border-border bg-surface p-6 shadow-card sm:flex-row sm:items-center sm:p-7">
        <span className="grid size-11 shrink-0 place-items-center rounded-xl bg-brand-50 text-brand-700 dark:bg-brand-500/15 dark:text-brand-200">
          <Sparkles size={20} aria-hidden="true" />
        </span>
        <div className="min-w-0 flex-1">
          <h2 className="text-title text-lg">{t('landing.pricingTitle')}</h2>
          <p className="mt-1 text-sm leading-relaxed text-muted text-pretty">{hosted ? t('landing.pricingText') : t('landing.pricingSelf')}</p>
        </div>
        <div className="flex flex-wrap items-center gap-x-5 gap-y-2">
          {hosted && (
            <Link to="/pricing" className="btn-press inline-flex h-10 items-center rounded-lg bg-fg px-4 text-sm font-semibold text-canvas hover:opacity-90">
              {t('landing.pricingCta')}
            </Link>
          )}
          <SeeAllLink />
        </div>
      </div>
    </section>
  )
}
