import type { ReactNode } from 'react'
import { Link, useLocation } from 'react-router-dom'
import { ArrowLeft, LoaderCircle, TriangleExclamationPoint } from 'lucide-react'
import clsx from 'clsx'
import { Badge, type BadgeTone } from '../../../components/ui'
import { STATUS_LABEL } from './esignApi'
import { useT } from '../../../lib/i18n'

export const inputCls =
  'h-9 w-full rounded-lg border border-border-strong bg-surface px-3 text-sm text-fg placeholder:text-muted focus-visible:outline-2 focus-visible:outline-brand-500 disabled:opacity-60'
export const textareaCls =
  'w-full rounded-lg border border-border-strong bg-surface px-3 py-2 text-sm text-fg placeholder:text-muted focus-visible:outline-2 focus-visible:outline-brand-500'
export const labelCls = 'mb-1 block text-xs font-medium text-muted'

const TONES: Record<string, BadgeTone> = {
  draft: 'neutral',
  out_for_signature: 'info',
  completed: 'success',
  cancelled: 'neutral',
  expired: 'warning',
  declined: 'danger',
  waiting: 'neutral',
  notified: 'info',
  viewed: 'brand',
  signed: 'success',
  approved: 'success',
  delegated: 'neutral',
  bounced: 'danger',
}

export function StatusChip({ status, className }: { status: string; className?: string }) {
  return (
    <Badge tone={TONES[status] ?? 'neutral'} dot className={className}>
      {STATUS_LABEL[status] ?? status}
    </Badge>
  )
}

export function PageHeader({ eyebrow, title, description, actions, back }: { eyebrow?: string; title: ReactNode; description?: ReactNode; actions?: ReactNode; back?: { to: string; label: string } }) {
  return (
    <header className="mb-6 flex flex-wrap items-end justify-between gap-4">
      <div className="min-w-0">
        {back && (
          <Link to={back.to} className="mb-2 inline-flex items-center gap-1 text-sm text-muted hover:text-fg focus-visible:outline-2 focus-visible:outline-brand-500">
            <ArrowLeft size={14} aria-hidden="true" /> {back.label}
          </Link>
        )}
        {eyebrow && <div className="text-eyebrow mb-1 text-brand-600 dark:text-brand-300">{eyebrow}</div>}
        <h1 className="text-title truncate text-2xl sm:text-3xl">{title}</h1>
        {description && <p className="mt-1 max-w-2xl text-sm text-muted">{description}</p>}
      </div>
      {actions && <div className="flex flex-wrap items-center gap-2">{actions}</div>}
    </header>
  )
}

export function Spinner({ label = 'Loading' }: { label?: string }) {
  return (
    <div className="flex items-center justify-center gap-2 py-16 text-sm text-muted" role="status" aria-live="polite">
      <LoaderCircle className="animate-spin" size={18} aria-hidden="true" /> {label}…
    </div>
  )
}

export function ErrorNote({ children, className }: { children: ReactNode; className?: string }) {
  return (
    <div role="alert" className={clsx('flex items-start gap-2 rounded-lg border border-red-200 bg-red-50 px-3 py-2 text-sm text-red-700 dark:border-red-500/30 dark:bg-red-500/10 dark:text-red-300', className)}>
      <TriangleExclamationPoint size={16} className="mt-0.5 shrink-0" aria-hidden="true" />
      <div className="min-w-0">{children}</div>
    </div>
  )
}

export function FormRow({ label, htmlFor, children, hint, className }: { label: string; htmlFor?: string; children: ReactNode; hint?: ReactNode; className?: string }) {
  return (
    <div className={className}>
      <label htmlFor={htmlFor} className={labelCls}>
        {label}
      </label>
      {children}
      {hint && <p className="mt-1 text-xs text-muted">{hint}</p>}
    </div>
  )
}

export function SubNav() {
  const t = useT()
  const items = [
    { to: '/esign', label: t('esign.ui.agreements') },
    { to: '/esign/templates', label: t('common.templates') },
    { to: '/esign/bulk', label: t('esign.ui.bulkSend') },
    { to: '/esign/webforms', label: t('esign.ui.webForms') },
    { to: '/esign/workflows', label: t('common.workflows') },
    { to: '/esign/branding', label: t('common.branding') },
  ]
  const here = useLocation().pathname
  return (
    <nav aria-label={t('esign.ui.eSignSections')} className="mb-6 flex flex-wrap gap-1 border-b border-border">
      {items.map((i) => {
        const active = i.to === '/esign' ? here === '/esign' : here.startsWith(i.to)
        return (
          <Link
            key={i.to}
            to={i.to}
            aria-current={active ? 'page' : undefined}
            className={clsx(
              '-mb-px border-b-2 px-3 py-2 text-sm font-medium transition focus-visible:outline-2 focus-visible:outline-brand-500',
              active ? 'border-brand-500 text-fg' : 'border-transparent text-muted hover:text-fg',
            )}
          >
            {i.label}
          </Link>
        )
      })}
    </nav>
  )
}
