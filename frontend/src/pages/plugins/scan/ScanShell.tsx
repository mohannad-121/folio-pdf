import type { CSSProperties, ReactNode } from 'react'
import { Link, useNavigate } from 'react-router-dom'
import { ChevronRight, CircleExclamationPoint } from 'lucide-react'
import clsx from 'clsx'
import { CATEGORY_LABELS, TOOLS_BY_ID } from '../../../lib/tools'
import { CATEGORY_META, categoryAccent } from '../../../lib/theme'
import { useEntitlement } from '../../../lib/auth'
import ToolIcon from '../../../components/ToolIcon'
import UpgradeCard from '../../../components/UpgradeCard'
import { ProgressBar } from '../../../components/ui'
import type { useScanRun } from './run'
import ResultsStep from '../../../tools/ResultsStep'
import { useT } from '../../../lib/i18n'

interface ShellProps {
  toolId: string
  state: ReturnType<typeof useScanRun>
  children: ReactNode
  /** Wider layout for page-image editors. */
  wide?: boolean
}

/** Header, plan gate, progress and results around a scan page's own UI. */
export default function ScanShell({ toolId, state, children, wide }: ShellProps) {
  const t = useT()
  const tool = TOOLS_BY_ID[toolId]
  const navigate = useNavigate()
  const entitlement = useEntitlement(toolId)
  const acc = categoryAccent(tool.category)

  return (
    <div className={clsx('mx-auto px-4 py-8', wide ? 'max-w-[90rem]' : 'max-w-7xl')} style={acc.style as CSSProperties}>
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
            {state.error && <ErrorNote message={state.error} />}
            {children}
          </>
        )}
      </div>
    </div>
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
