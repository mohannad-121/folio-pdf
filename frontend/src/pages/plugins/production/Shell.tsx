import type { CSSProperties, ReactNode } from 'react'
import { Link } from 'react-router-dom'
import { ChevronRight, CircleExclamationPoint } from 'lucide-react'
import clsx from 'clsx'
import { CATEGORY_LABELS, TOOLS_BY_ID } from '../../../lib/tools'
import { CATEGORY_META, categoryAccent } from '../../../lib/theme'
import { useEntitlement } from '../../../lib/auth'
import ToolIcon from '../../../components/ToolIcon'
import UpgradeCard from '../../../components/UpgradeCard'
import { useT } from '../../../lib/i18n'

/** Header and plan gate around a production page's own UI. */
export default function ProductionShell({ toolId, children }: { toolId: string; children: ReactNode }) {
  const t = useT()
  const tool = TOOLS_BY_ID[toolId]
  const entitlement = useEntitlement(toolId)
  const acc = categoryAccent(tool.category)
  return (
    <div className="mx-auto max-w-7xl px-4 py-8" style={acc.style as CSSProperties}>
      <header className="card-wash-strong relative mb-8 overflow-hidden rounded-3xl border border-border bg-surface p-6 shadow-card sm:p-8">
        <div className="pointer-events-none absolute -top-24 -right-24 size-80 rounded-full bg-[radial-gradient(closest-side,color-mix(in_oklab,var(--accent)_26%,transparent),transparent)]" aria-hidden="true" />
        <nav aria-label={t('common.breadcrumb')} className="relative mb-4 flex items-center gap-1 text-xs text-muted">
          <Link to="/" className="rounded transition hover:text-fg">
            {t('common.allTools')}
          </Link>
          <ChevronRight size={12} aria-hidden="true" />
          <Link to={`/#cat-${tool.category}`} className={clsx('rounded font-medium transition hover:underline', acc.text)}>
            {CATEGORY_LABELS[tool.category]}
          </Link>
        </nav>
        <div className="relative flex items-start gap-4 sm:gap-5">
          <span className={clsx('grid size-14 shrink-0 place-items-center rounded-2xl sm:size-16', acc.tile)}>
            <ToolIcon name={tool.icon} size={30} />
          </span>
          <div className="min-w-0">
            <div className={clsx('text-eyebrow mb-1', acc.text)}>{CATEGORY_META[tool.category].eyebrow}</div>
            <h1 className="text-title text-[1.75rem] sm:text-4xl">{tool.name}</h1>
            <p className="mt-2 max-w-[60ch] text-[15px] leading-relaxed text-pretty text-muted">{tool.description}</p>
          </div>
        </div>
      </header>
      <div className="min-w-0 space-y-6">
        {!entitlement.allowed && <UpgradeCard tier={entitlement.requiredPlan} toolName={tool.name} />}
        {children}
      </div>
    </div>
  )
}

/** A card section. */
export function Section({ title, children, actions, className }: { title: ReactNode; children: ReactNode; actions?: ReactNode; className?: string }) {
  return (
    <section className={clsx('rounded-2xl border border-border bg-surface p-5 shadow-card sm:p-6', className)}>
      <div className="mb-4 flex flex-wrap items-center justify-between gap-3">
        <h2 className="text-title text-lg">{title}</h2>
        {actions}
      </div>
      {children}
    </section>
  )
}

export function ErrorNote({ message }: { message: string }) {
  return (
    <div className="flex items-start gap-2 rounded-xl border border-red-200 bg-red-50 px-4 py-3 text-sm text-red-800 dark:border-red-500/30 dark:bg-red-500/10 dark:text-red-200" role="alert">
      <CircleExclamationPoint size={16} className="mt-0.5 shrink-0" />
      <span className="min-w-0 break-words">{message}</span>
    </div>
  )
}

export function Warnings({ items }: { items: string[] }) {
  if (!items.length) return null
  return (
    <ul className="space-y-1.5">
      {items.map((w) => (
        <li key={w} className="rounded-lg bg-amber-50 px-3 py-2 text-xs text-amber-800 dark:bg-amber-500/10 dark:text-amber-200">
          {w}
        </li>
      ))}
    </ul>
  )
}
