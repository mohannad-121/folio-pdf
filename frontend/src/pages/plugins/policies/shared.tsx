/** Small building blocks shared by the security-policy and redaction-code pages. */
import { useId, type ReactNode } from 'react'
import { Link } from 'react-router-dom'
import { ChevronRight, Download, TriangleExclamationPoint } from 'lucide-react'
import clsx from 'clsx'
import { downloadUrl, formatBytes, type FileOut } from '../../../lib/api'
import { CATEGORY_LABELS } from '../../../lib/tools'
import { acc, checkboxCls } from './sharedUtils'
import { useT } from '../../../lib/i18n'

export function Field({ label, help, children, className }: { label: ReactNode; help?: ReactNode; children: ReactNode; className?: string }) {
  return (
    <label className={clsx('block text-sm', className)}>
      <span className="mb-1 block font-medium">{label}</span>
      {children}
      {help && <span className="mt-1 block text-xs text-muted">{help}</span>}
    </label>
  )
}

export function Check({ checked, onChange, label, help, disabled }: { checked: boolean; onChange: (v: boolean) => void; label: ReactNode; help?: ReactNode; disabled?: boolean }) {
  const id = useId()
  return (
    <div className="flex items-start gap-2.5">
      <input id={id} type="checkbox" className={clsx(checkboxCls, 'mt-0.5')} checked={checked} disabled={disabled} onChange={(e) => onChange(e.target.checked)} />
      <label htmlFor={id} className={clsx('text-sm leading-5', disabled && 'opacity-60')}>
        <span className="font-medium">{label}</span>
        {help && <span className="block text-xs text-muted">{help}</span>}
      </label>
    </div>
  )
}

export function Notice({ tone = 'warning', children, className }: { tone?: 'warning' | 'error' | 'info' | 'success'; children: ReactNode; className?: string }) {
  const tones = {
    warning: 'border-amber-300 bg-amber-50 text-amber-900 dark:border-amber-500/40 dark:bg-amber-500/10 dark:text-amber-200',
    error: 'border-red-300 bg-red-50 text-red-800 dark:border-red-500/40 dark:bg-red-500/10 dark:text-red-200',
    info: 'border-sky-300 bg-sky-50 text-sky-900 dark:border-sky-500/40 dark:bg-sky-500/10 dark:text-sky-200',
    success: 'border-emerald-300 bg-emerald-50 text-emerald-900 dark:border-emerald-500/40 dark:bg-emerald-500/10 dark:text-emerald-200',
  }
  return (
    <div role={tone === 'error' ? 'alert' : 'status'} className={clsx('flex items-start gap-2 rounded-xl border px-4 py-3 text-sm', tones[tone], className)}>
      {(tone === 'warning' || tone === 'error') && <TriangleExclamationPoint size={16} className="mt-0.5 shrink-0" aria-hidden="true" />}
      <div className="min-w-0 flex-1">{children}</div>
    </div>
  )
}

export function Warnings({ items }: { items: string[] }) {
  if (!items.length) return null
  return (
    <Notice>
      <ul className="list-disc space-y-0.5 pl-4">
        {items.map((w, i) => (
          <li key={i}>{w}</li>
        ))}
      </ul>
    </Notice>
  )
}

export function Downloads({ files }: { files: FileOut[] }) {
  if (!files.length) return null
  return (
    <ul className="space-y-1.5">
      {files.map((f) => (
        <li key={f.file_id}>
          <a
            href={downloadUrl(f)}
            download={f.name}
            className="inline-flex max-w-full items-center gap-1.5 rounded text-sm font-medium text-brand-600 hover:underline focus-visible:outline-2 focus-visible:outline-brand-500 dark:text-brand-300"
          >
            <Download size={14} className="shrink-0" aria-hidden="true" />
            <span className="truncate">{f.name}</span>
            <span className="shrink-0 text-xs font-normal text-muted">{formatBytes(f.size)}</span>
          </a>
        </li>
      ))}
    </ul>
  )
}

export function PageHeader({ icon, title, children }: { icon: ReactNode; title: string; children?: ReactNode }) {
  const t = useT()
  return (
    <header className="card-wash-strong relative mb-8 overflow-hidden rounded-3xl border border-border bg-surface p-6 shadow-card sm:p-8">
      <nav aria-label={t('common.breadcrumb')} className="relative mb-4 flex items-center gap-1 text-xs text-muted">
        <Link to="/" className="rounded transition hover:text-fg">
          {t('common.allTools')}
        </Link>
        <ChevronRight size={12} aria-hidden="true" className="rtl:rotate-180" />
        <Link to="/#cat-security" className={clsx('rounded font-medium transition hover:underline', acc.text)}>
          {CATEGORY_LABELS.security}
        </Link>
      </nav>
      <div className="relative flex items-start gap-4 sm:gap-5">
        <span className={clsx('grid size-14 shrink-0 place-items-center rounded-2xl sm:size-16', acc.tile)}>{icon}</span>
        <div className="min-w-0">
          <h1 className="text-title text-[1.75rem] sm:text-4xl">{title}</h1>
          {children && <div className="mt-2 max-w-[66ch] text-[15px] leading-relaxed text-pretty text-muted">{children}</div>}
        </div>
      </div>
    </header>
  )
}

