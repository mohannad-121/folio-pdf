/**
 * Returning-visitor extras: a dismissible "What's new" card (lib/changelog.ts; shown on /tools), the
 * files from the last 24 hours (tools/store RecentFiles) and the tools used recently (shown on the
 * home page). Renders nothing for a first-time visitor.
 */
import { createElement, useState, type CSSProperties } from 'react'
import { Link } from 'react-router-dom'
import { motion, useReducedMotion } from 'motion/react'
import { ArrowRight, Clock, Sparkles, X } from 'lucide-react'
import clsx from 'clsx'
import { downloadUrl, formatBytes } from '../lib/api'
import { LATEST_RELEASE } from '../lib/changelog'
import { useT, type TFunction } from '../lib/i18n'
import { categoryAccent } from '../lib/theme'
import { TOOLS_BY_ID } from '../lib/tools'
import { tween } from '../lib/motion'
import { selectFresh, useRecentFiles, type RecentFile } from '../tools/store'
import { fileIconFor } from './ToolFileIcon'
import Icon3D from './Icon3D'
import { useRecentTools } from './recentTools'

const DISMISS_KEY = 'folio.whats-new.dismissed'

function readDismissed(): string | null {
  try {
    return localStorage.getItem(DISMISS_KEY)
  } catch {
    return null
  }
}

function ago(t: TFunction, ts: number): string {
  const min = Math.floor((Date.now() - ts) / 60_000)
  if (min < 1) return t('home.justNow')
  if (min < 60) return t('home.minutesAgo', { count: min })
  return t('home.hoursAgo', { count: Math.floor(min / 60) })
}

export default function HomeExtras({ news = true, history = true, className }: { news?: boolean; history?: boolean; className?: string }) {
  const t = useT()
  const allFiles = useRecentFiles((s) => s.files)
  const files = history ? selectFresh(allFiles).slice(0, 8) : []
  const toolIds = useRecentTools((s) => s.ids)
  const tools = history ? toolIds.map((id) => TOOLS_BY_ID[id]).filter(Boolean).slice(0, 8) : []
  const [dismissed, setDismissed] = useState(readDismissed)
  const showNews = news && dismissed !== LATEST_RELEASE.id
  if (!showNews && !files.length && !tools.length) return null

  return (
    <div className={clsx('mx-auto flex max-w-7xl flex-col gap-6 px-4', className ?? 'mt-8')}>
      {showNews && (
        <WhatsNew
          onDismiss={() => {
            try {
              localStorage.setItem(DISMISS_KEY, LATEST_RELEASE.id)
            } catch {
              /* remembered for this visit only */
            }
            setDismissed(LATEST_RELEASE.id)
          }}
        />
      )}
      {files.length > 0 && (
        <section aria-labelledby="recent-files-h">
          <RowHeader id="recent-files-h" icon={<Clock size={15} />} title={t('home.recentFiles')} hint={t('home.recentFilesHint')} clearLabel={t('home.clearRecent')} onClear={() => useRecentFiles.getState().clear()} />
          <ul className="flex gap-2 overflow-x-auto pb-1 [scrollbar-width:thin]">
            {files.map((f) => (
              <FileChip key={f.file_id} f={f} t={t} />
            ))}
          </ul>
        </section>
      )}
      {tools.length > 0 && (
        <section aria-labelledby="recent-tools-h">
          <RowHeader id="recent-tools-h" icon={<Clock size={15} />} title={t('home.recentTools')} clearLabel={t('home.clearTools')} onClear={() => useRecentTools.setState({ ids: [] })} />
          <ul className="flex flex-wrap gap-2">
            {tools.map((tool) => {
              const acc = categoryAccent(tool.category)
              return (
                <li key={tool.id}>
                  <Link to={`/tools/${tool.id}`} style={acc.style as CSSProperties} className={clsx('inline-flex items-center gap-1.5 rounded-full py-1 ps-1.5 pe-3 text-xs font-semibold ring-1 ring-inset ring-[color-mix(in_oklab,var(--accent)_30%,transparent)] transition hover:-translate-y-px hover:shadow-glow motion-reduce:hover:translate-y-0', acc.chip)}>
                    <Icon3D icon={tool.icon} palette={`cat-${tool.category}`} size={20} />
                    {tool.name}
                  </Link>
                </li>
              )
            })}
          </ul>
        </section>
      )}
    </div>
  )
}

function RowHeader({ id, icon, title, hint, clearLabel, onClear }: { id: string; icon: React.ReactNode; title: string; hint?: string; clearLabel: string; onClear: () => void }) {
  return (
    <div className="mb-2 flex items-center gap-2">
      <span className="text-muted-2">{icon}</span>
      <h2 id={id} className="text-sm font-semibold text-fg">
        {title}
      </h2>
      {hint && <span className="hidden text-xs text-muted-2 sm:inline">{hint}</span>}
      <button type="button" onClick={onClear} className="ms-auto rounded-md px-2 py-0.5 text-xs text-muted transition hover:bg-surface-2 hover:text-fg">
        {clearLabel}
      </button>
    </div>
  )
}

function FileChip({ f, t }: { f: RecentFile; t: TFunction }) {
  const pdf = f.content_type === 'application/pdf' || /\.pdf$/i.test(f.name)
  const meta = [f.page_count != null ? t('home.pages', { count: f.page_count }) : formatBytes(f.size), ago(t, f.ts)].join(' · ')
  const body = (
    <>
      <span className="grid size-9 shrink-0 place-items-center rounded-lg bg-surface-2 text-brand-600 dark:text-brand-300">
        {createElement(fileIconFor(f.content_type, f.name), { size: 18, 'aria-hidden': true })}
      </span>
      <span className="min-w-0">
        <span className="block truncate text-[13px] font-medium text-fg">{f.name}</span>
        <span className="block truncate text-[11px] text-muted-2">{meta}</span>
      </span>
    </>
  )
  const cls = 'flex w-56 shrink-0 items-center gap-2.5 rounded-xl border border-border bg-surface px-2.5 py-2 shadow-card transition hover:border-border-strong hover:shadow-soft focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-brand-500'
  return (
    <li>
      {pdf ? (
        <Link to={`/view/${f.file_id}`} className={cls} aria-label={t('home.openFile', { name: f.name })} title={f.name}>
          {body}
        </Link>
      ) : (
        <a href={downloadUrl(f.file_id)} download={f.name} className={cls} title={f.name}>
          {body}
        </a>
      )}
    </li>
  )
}

function WhatsNew({ onDismiss }: { onDismiss: () => void }) {
  const t = useT()
  const reduce = useReducedMotion()
  const [all, setAll] = useState(false)
  const items = all ? LATEST_RELEASE.items : LATEST_RELEASE.items.slice(0, 4)
  return (
    <motion.section
      aria-labelledby="whats-new-h"
      initial={reduce ? false : { opacity: 0, y: 8 }}
      animate={{ opacity: 1, y: 0 }}
      transition={tween}
      className="relative overflow-hidden rounded-2xl border border-brand-200/70 bg-[linear-gradient(135deg,color-mix(in_oklab,var(--color-brand-500)_9%,var(--color-surface)),var(--color-surface)_70%)] p-5 shadow-card dark:border-brand-500/25"
    >
      <button type="button" onClick={onDismiss} aria-label={t('common.dismiss')} className="absolute end-3 top-3 grid size-8 place-items-center rounded-lg text-muted transition hover:bg-surface-2 hover:text-fg">
        <X size={16} />
      </button>
      <div className="flex items-center gap-2 pe-10">
        <Sparkles size={16} className="text-brand-500" aria-hidden="true" />
        <h2 id="whats-new-h" className="text-sm font-semibold text-fg">
          {t('home.whatsNew')}
        </h2>
        <span className="text-xs text-muted-2">· {LATEST_RELEASE.title}</span>
      </div>
      <ul className="mt-3 grid gap-x-6 gap-y-2.5 sm:grid-cols-2">
        {items.map((it) => (
          <li key={it.title} className="text-sm">
            {it.to ? (
              <Link to={it.to} className="group inline-flex items-center gap-1 font-medium text-fg hover:text-brand-600 dark:hover:text-brand-300">
                {it.title} <ArrowRight size={13} className="transition-transform group-hover:translate-x-0.5 motion-reduce:transition-none rtl:-scale-x-100" aria-hidden="true" />
              </Link>
            ) : (
              <span className="font-medium text-fg">{it.title}</span>
            )}
            <p className="mt-0.5 text-[13px] leading-relaxed text-muted text-pretty">{it.text}</p>
          </li>
        ))}
      </ul>
      {LATEST_RELEASE.items.length > 4 && (
        <button type="button" onClick={() => setAll((a) => !a)} aria-expanded={all} className="mt-3 text-xs font-semibold text-brand-600 hover:underline dark:text-brand-300">
          {all ? t('home.whatsNewLess') : t('home.whatsNewSeeAll')}
        </button>
      )}
    </motion.section>
  )
}
