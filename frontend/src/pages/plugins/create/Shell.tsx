import { type CSSProperties, type ReactNode } from 'react'
import { Link, useNavigate } from 'react-router-dom'
import { ChevronRight, CircleExclamationPoint } from 'lucide-react'
import clsx from 'clsx'
import { CATEGORY_LABELS, TOOLS_BY_ID } from '../../../lib/tools'
import { CATEGORY_META, categoryAccent } from '../../../lib/theme'
import { useEntitlement } from '../../../lib/auth'
import ToolIcon from '../../../components/ToolIcon'
import UpgradeCard from '../../../components/UpgradeCard'
import { ProgressBar } from '../../../components/ui'
import ResultsStep from '../../../tools/ResultsStep'
import type { useCreateRun } from './run'
import { useT } from '../../../lib/i18n'

interface ShellProps {
  toolId: string
  state: ReturnType<typeof useCreateRun>
  children: ReactNode
  aside?: ReactNode
}

/** Header, plan gate, progress and results around a create page's own form. */
export default function Shell({ toolId, state, children, aside }: ShellProps) {
  const t = useT()
  const tool = TOOLS_BY_ID[toolId]
  const navigate = useNavigate()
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
            <p className="mt-2 max-w-[60ch] text-[15px] leading-relaxed text-muted text-pretty">{tool.description}</p>
          </div>
        </div>
      </header>

      <div className={clsx('grid gap-8', aside && 'lg:grid-cols-[minmax(0,1fr)_300px]')}>
        <div className="min-w-0 space-y-6">
          {!entitlement.allowed && state.phase !== 'done' && <UpgradeCard tier={entitlement.requiredPlan} toolName={tool.name} />}
          {state.phase === 'done' && state.result ? (
            <ResultsStep
              tool={tool}
              result={state.result}
              inputs={[]}
              elapsedMs={state.elapsedMs}
              onStartOver={state.reset}
              onContinue={(id, fileId) => navigate(`/tools/${id}?file=${encodeURIComponent(fileId)}`)}
            />
          ) : state.phase === 'running' ? (
            <div className="rounded-2xl border border-border bg-surface p-6 shadow-card" role="status" aria-live="polite">
              <p className="mb-3 text-sm font-medium">{state.progress.message || t('common.working')}</p>
              <ProgressBar value={state.progress.frac} size="md" />
            </div>
          ) : (
            <>
              {state.error && (
                <div className="flex items-start gap-2 rounded-xl border border-red-200 bg-red-50 px-4 py-3 text-sm text-red-800 dark:border-red-500/30 dark:bg-red-500/10 dark:text-red-200" role="alert">
                  <CircleExclamationPoint size={16} className="mt-0.5 shrink-0" />
                  <span className="min-w-0 break-words">{state.error}</span>
                </div>
              )}
              {children}
            </>
          )}
        </div>
        {aside && <aside className="space-y-4">{aside}</aside>}
      </div>
    </div>
  )
}

/** Labelled form control wrapper matching OptionsForm. */
export function Field({ label, htmlFor, help, children, className }: { label: string; htmlFor?: string; help?: ReactNode; children: ReactNode; className?: string }) {
  return (
    <div className={clsx('min-w-0', className)}>
      <label htmlFor={htmlFor} className="mb-1.5 block text-sm font-medium">
        {label}
      </label>
      {children}
      {help && <p className="mt-1.5 text-xs text-muted">{help}</p>}
    </div>
  )
}

/** A card section on a create page. */
export function Section({ title, children, actions }: { title: string; children: ReactNode; actions?: ReactNode }) {
  return (
    <section className="rounded-2xl border border-border bg-surface p-5 shadow-card sm:p-6">
      <div className="mb-5 flex items-center justify-between gap-3">
        <h2 className="text-title text-lg">{title}</h2>
        {actions}
      </div>
      {children}
    </section>
  )
}
