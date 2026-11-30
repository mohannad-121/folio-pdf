/**
 * All tools (/tools, and /category/:id for one category): the full catalog with search and a
 * category filter. Every category owns a hue (see lib/theme HUES); sections, cards, pills and the
 * flat icon tiles pick it up through --accent and the c4..c7 shade variables. The home page stays
 * short and links here. Motion: staggered reveals; skipped under prefers-reduced-motion.
 */
import { useMemo, useRef, useState, type CSSProperties } from 'react'
import { Link, useParams, useSearchParams } from 'react-router-dom'
import { AnimatePresence, motion, useReducedMotion } from 'motion/react'
import { ArrowUpRight, Search, Star, WandSparkles, X } from 'lucide-react'
import clsx from 'clsx'
import { CATEGORY_LABELS, CATEGORY_ORDER, TOOLS, toolsInCategory, type ToolCategory, type ToolDef } from '../lib/tools'
import { CATEGORY_META, categoryAccent } from '../lib/theme'
import { ease, instant, spring, staggerContainer, staggerItem, tween } from '../lib/motion'
import Icon3D, { paletteVars, type Palette } from '../components/Icon3D'
import { useCommandPalette } from '../components/CommandPalette'
import { Kbd, modKey } from '../components/ui'
import TierBadge from '../components/TierBadge'
import { useLockedTier } from '../lib/auth'
import { toolTier, usePlans } from '../lib/plans'
import { searchTools } from '../lib/search'
import { hasMessage, useT, type TFunction } from '../lib/i18n'
import HomeExtras from '../components/HomeExtras'
import { ServiceTiles } from '../components/WorkspaceStrip'

/** Category label in the current language (falls back to the catalog's English label). */
function catLabel(t: TFunction, c: ToolCategory): string {
  const key = `cat.${c}`
  return hasMessage(key) ? t(key) : CATEGORY_LABELS[c]
}

type Filter = ToolCategory | 'all'

const categoryPath = (f: Filter) => (f === 'all' ? '/tools' : `/category/${f}`)

const pal = (cat: ToolCategory): Palette => `cat-${cat}`

export default function AllTools() {
  const [params] = useSearchParams()
  // The home page search hands its query over as ?q=.
  const [q, setQ] = useState(() => params.get('q') ?? '')
  const reduce = useReducedMotion()
  // /category/:categoryId (crawlable) or the older /?cat=<id>.
  const { categoryId } = useParams()
  const catParam = categoryId ?? params.get('cat')
  const filter: Filter = CATEGORY_ORDER.includes(catParam as ToolCategory) ? (catParam as ToolCategory) : 'all'
  const catalogRef = useRef<HTMLDivElement>(null)
  const results = useMemo(() => searchTools(q), [q])
  const t = useT()

  /** Called as a category link is followed (the links navigate): keep the catalog in view. */
  const keepInView = () => {
    const el = catalogRef.current
    if (el && el.getBoundingClientRect().top < 0) window.scrollTo({ top: el.getBoundingClientRect().top + window.scrollY - 64, behavior: reduce ? 'auto' : 'smooth' })
  }

  return (
    <div className="pb-24">
      <Header q={q} setQ={setQ} />
      <div ref={catalogRef} className="scroll-mt-16" />
      <AnimatePresence mode="wait" initial={false}>
        {q.trim() ? (
          <motion.section key="results" aria-label={t('home.searchResults')} initial={reduce ? false : { opacity: 0, y: 8 }} animate={{ opacity: 1, y: 0 }} exit={{ opacity: 0 }} transition={tween} className="mx-auto max-w-7xl px-4 pt-10">
            <div className="mb-6 flex flex-wrap items-baseline gap-x-3">
              <h2 className="text-title text-2xl">{results.length ? (results.length === 1 ? t('home.resultsOne', { q: q.trim() }) : t('home.results', { count: results.length, q: q.trim() })) : t('home.noResults', { q: q.trim() })}</h2>
              <button type="button" onClick={() => setQ('')} className="text-sm font-medium text-brand-600 hover:underline dark:text-brand-300">
                {t('home.clearSearch')}
              </button>
            </div>
            {results.length ? <ToolGrid tools={results} animate={!reduce} /> : <p className="text-muted">{t('home.tryHint')}</p>}
          </motion.section>
        ) : (
          <motion.div key="catalog" initial={reduce ? false : { opacity: 0 }} animate={{ opacity: 1 }} exit={{ opacity: 0 }} transition={tween}>
            <FilterBar filter={filter} setFilter={keepInView} />
            <HomeExtras history={false} />
            <div className="mx-auto max-w-7xl px-4">
              <Catalog filter={filter} />
            </div>
            <ServiceTiles />
          </motion.div>
        )}
      </AnimatePresence>
    </div>
  )
}

// ---- header -------------------------------------------------------------------------------------------

function Header({ q, setQ }: { q: string; setQ: (v: string) => void }) {
  const openPalette = useCommandPalette((s) => s.setOpen)
  const t = useT()
  return (
    <section className="border-b border-border/60">
      <div className="mx-auto max-w-7xl px-4 pt-10 pb-8 sm:pt-12">
        <h1 className="text-display text-3xl sm:text-4xl">{t('allTools.title')}</h1>
        <p className="mt-2 text-muted text-pretty">{t('allTools.subtitle', { count: TOOLS.length, cats: CATEGORY_ORDER.length })}</p>
        <div className="group relative mt-6 max-w-xl" style={{ '--accent': 'var(--color-brand-500)' } as CSSProperties}>
          <Search className="pointer-events-none absolute top-1/2 start-4 -translate-y-1/2 text-muted-2 group-focus-within:text-brand-500" size={18} aria-hidden="true" />
          <input
            type="search"
            value={q}
            onChange={(e) => setQ(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === 'Escape') setQ('')
            }}
            placeholder={t('home.searchPlaceholder', { count: TOOLS.length })}
            aria-label={t('layout.searchTools')}
            className="field h-12 rounded-xl ps-11 pe-24 text-base [&::-webkit-search-cancel-button]:hidden"
          />
          <div className="absolute top-1/2 end-2.5 flex -translate-y-1/2 items-center gap-1.5">
            {q && (
              <button type="button" onClick={() => setQ('')} className="grid size-7 place-items-center rounded-md text-muted-2 transition hover:bg-surface-2 hover:text-fg" aria-label={t('home.clearSearch')}>
                <X size={14} />
              </button>
            )}
            <button type="button" onClick={() => openPalette(true)} className="hidden items-center gap-0.5 rounded-md p-1 transition hover:bg-surface-2 sm:inline-flex" aria-label={t('home.openPalette')}>
              <Kbd>{modKey()}</Kbd>
              <Kbd>K</Kbd>
            </button>
          </div>
        </div>
      </div>
    </section>
  )
}

// ---- filter bar ----------------------------------------------------------------------------------------

function FilterBar({ filter, setFilter }: { filter: Filter; setFilter: () => void }) {
  const reduce = useReducedMotion()
  const t = useT()
  const items: { id: Filter; label: string; count: number; icon: string }[] = [
    { id: 'all', label: t('nav.allTools'), count: TOOLS.length, icon: 'LayoutGrid' },
    ...CATEGORY_ORDER.map((c) => ({ id: c as Filter, label: catLabel(t, c), count: toolsInCategory(c).length, icon: CATEGORY_META[c].icon })),
  ]
  return (
    <nav aria-label={t('home.categories')} className="glass sticky top-14 z-30 border-b border-border/60">
      <div role="tablist" aria-label={t('home.filter')} className="mx-auto flex max-w-7xl gap-1 overflow-x-auto px-4 py-2.5 [mask-image:linear-gradient(to_right,transparent,black_12px,black_calc(100%-28px),transparent)] [scrollbar-width:none] [&::-webkit-scrollbar]:hidden">
        {items.map((it) => {
          const active = it.id === filter
          const acc = it.id === 'all' ? null : categoryAccent(it.id)
          const palette: Palette = it.id === 'all' ? 'brand' : pal(it.id)
          return (
            <Link
              key={it.id}
              to={categoryPath(it.id)}
              replace
              preventScrollReset
              role="tab"
              aria-selected={active}
              onClick={(e) => {
                setFilter()
                e.currentTarget.scrollIntoView({ block: 'nearest', inline: 'center', behavior: reduce ? 'auto' : 'smooth' })
              }}
              style={(acc?.style ?? { '--accent': 'var(--color-brand-500)' }) as CSSProperties}
              className={clsx('group relative inline-flex shrink-0 items-center gap-2 rounded-full py-1.5 pe-3 ps-1.5 text-[13px] font-medium whitespace-nowrap transition-colors focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-[var(--accent)]', active ? 'text-fg' : 'text-muted hover:bg-surface-2 hover:text-fg')}
            >
              {active && <motion.span layoutId="cat-tab" transition={reduce ? instant : spring} className="absolute inset-0 rounded-full bg-[color-mix(in_oklab,var(--accent)_14%,var(--color-surface))] shadow-soft ring-1 ring-inset ring-[color-mix(in_oklab,var(--accent)_40%,transparent)]" aria-hidden="true" />}
              <Icon3D icon={it.icon} palette={palette} size={24} className="relative" />
              <span className="relative">{it.label}</span>
              <span className={clsx('relative rounded-full px-1.5 text-[11px] tabular transition-colors', active ? 'bg-[color-mix(in_oklab,var(--accent)_18%,transparent)] text-[var(--accent)]' : 'bg-surface-2 text-muted-2')}>{it.count}</span>
            </Link>
          )
        })}
      </div>
    </nav>
  )
}

// ---- catalog --------------------------------------------------------------------------------------------

function Catalog({ filter }: { filter: Filter }) {
  const reduce = useReducedMotion()
  const cats = filter === 'all' ? CATEGORY_ORDER : [filter]
  return (
    <AnimatePresence mode="wait" initial={false}>
      <motion.div key={filter} role="tabpanel" initial={reduce ? false : { opacity: 0, y: 14 }} animate={{ opacity: 1, y: 0, transition: { duration: 0.28, ease } }} exit={{ opacity: 0, y: -8, transition: { duration: 0.12 } }}>
        {cats.map((c) => (
          <CategorySection key={c} cat={c} />
        ))}
      </motion.div>
    </AnimatePresence>
  )
}

function CategorySection({ cat }: { cat: ToolCategory }) {
  const reduce = useReducedMotion()
  const acc = categoryAccent(cat)
  const meta = CATEGORY_META[cat]
  const tools = toolsInCategory(cat)
  const t = useT()
  return (
    <section id={`cat-${cat}`} className="pt-8 first:pt-10 [contain-intrinsic-size:auto_640px] [content-visibility:auto]" aria-labelledby={`cat-${cat}-h`} style={{ ...(acc.style as CSSProperties), ...paletteVars(pal(cat)) }}>
      <div className="section-wash rounded-[1.75rem] p-5 ring-1 ring-inset ring-[color-mix(in_oklab,var(--accent)_16%,transparent)] sm:p-7">
        <motion.header
          initial={reduce ? false : { opacity: 0, x: -12 }}
          whileInView={{ opacity: 1, x: 0 }}
          viewport={{ once: true, margin: '0px 0px -10% 0px' }}
          transition={{ duration: 0.35, ease }}
          className="group mb-6 flex items-center gap-4"
        >
          <Icon3D icon={meta.icon} palette={pal(cat)} size={60} />
          <div className="min-w-0 flex-1">
            <div className={clsx('text-eyebrow', acc.text)}>{meta.eyebrow}</div>
            <div className="flex flex-wrap items-baseline gap-x-3">
              <h2 id={`cat-${cat}-h`} className="text-title text-2xl sm:text-[1.75rem]">
                {catLabel(t, cat)}
              </h2>
              <span className="text-sm text-muted-2 tabular">{t('home.toolsCount', { count: tools.length })}</span>
            </div>
            <p className="mt-1 hidden max-w-[70ch] text-[15px] text-muted text-pretty sm:block">{meta.blurb}</p>
          </div>
        </motion.header>
        <ToolGrid tools={tools} animate={!reduce} />
      </div>
    </section>
  )
}

function ToolGrid({ tools, animate }: { tools: ToolDef[]; animate: boolean }) {
  return (
    <motion.ul variants={animate ? staggerContainer(0.03) : undefined} initial={animate ? 'initial' : false} whileInView={animate ? 'animate' : undefined} viewport={{ once: true, margin: '0px 0px -8% 0px' }} className="grid grid-cols-2 gap-3 lg:grid-cols-3 xl:grid-cols-4">
      {tools.map((t) => (
        <ToolCard key={t.id} tool={t} animate={animate} />
      ))}
    </motion.ul>
  )
}

function ToolCard({ tool, animate }: { tool: ToolDef; animate: boolean }) {
  const tr = useT()
  const acc = categoryAccent(tool.category)
  const required = usePlans((s) => toolTier(tool.id, s.plans))
  const locked = useLockedTier(required)
  return (
    <motion.li variants={animate ? staggerItem : undefined} className="min-w-0">
      <Link
        to={`/tools/${tool.id}`}
        style={acc.style as CSSProperties}
        className={clsx(
          'group card-wash relative flex h-full flex-col items-center gap-3 overflow-hidden rounded-2xl border border-[color-mix(in_oklab,var(--accent)_22%,var(--color-border))] bg-surface px-3 pt-5 pb-4 text-center shadow-card transition-[transform,box-shadow,border-color] duration-200 ease-out',
          'hover:-translate-y-1 hover:border-[color-mix(in_oklab,var(--accent)_55%,var(--color-border))] hover:shadow-glow focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[var(--accent)]',
          'sm:flex-row sm:items-start sm:gap-4 sm:p-4 sm:text-left',
        )}
      >
        <span className="pointer-events-none absolute -top-14 -right-14 size-36 rounded-full bg-[radial-gradient(closest-side,color-mix(in_oklab,var(--accent)_30%,transparent),transparent)] opacity-50 transition-[opacity,transform] duration-300 group-hover:scale-125 group-hover:opacity-100" aria-hidden="true" />
        <span className="pointer-events-none absolute inset-x-0 top-0 h-px bg-linear-to-r from-transparent via-[color-mix(in_oklab,var(--accent)_65%,transparent)] to-transparent opacity-0 transition-opacity duration-300 group-hover:opacity-100" aria-hidden="true" />

        <Icon3D icon={tool.icon} palette={pal(tool.category)} size={50} className="relative" />

        <span className="relative w-full min-w-0 flex-1 sm:pr-5">
          <span className="flex min-w-0 items-center justify-center gap-1.5 sm:justify-start">
            <span className="text-title text-[14px] leading-snug sm:truncate sm:text-[15px]">{tool.name}</span>
            {tool.featured && (
              <span className="inline-flex shrink-0 items-center text-amber-500" title={tr('common.popular')}>
                <Star size={12} fill="currentColor" aria-hidden="true" />
                <span className="sr-only">{tr('common.popular')}</span>
              </span>
            )}
          </span>
          <span className="mt-1 hidden text-[13px] leading-relaxed text-muted text-pretty sm:line-clamp-2">{tool.description}</span>
          {(tool.opensViewer || locked) && (
            <span className="mt-2 flex flex-wrap items-center justify-center gap-1.5 sm:justify-start">
              {tool.opensViewer && (
                <span className="inline-flex items-center gap-1 rounded-full bg-[color-mix(in_oklab,var(--accent)_14%,transparent)] px-1.5 py-0.5 text-[10px] font-semibold tracking-wide text-[var(--accent)] uppercase">
                  <WandSparkles size={10} aria-hidden="true" /> {tr('pages.home.editor')}
                </span>
              )}
              {locked && <TierBadge tier={locked} locked size="xs" srLabel={tr('pages.home.planRequired')} />}
            </span>
          )}
        </span>
        <ArrowUpRight size={16} className="absolute top-4 right-3.5 hidden -translate-x-1 translate-y-1 text-[var(--accent)] opacity-0 transition-[opacity,transform] duration-200 group-hover:translate-x-0 group-hover:translate-y-0 group-hover:opacity-100 sm:block" aria-hidden="true" />
      </Link>
    </motion.li>
  )
}
