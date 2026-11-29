/** Small building blocks of the left tools panel (icon tiles, headers, progress, result files). */
import clsx from 'clsx'
import { ArrowLeft, Download, ExternalLink, Library } from 'lucide-react'
import { useState } from 'react'
import { useNavigate } from 'react-router-dom'
import ToolIcon from '../../components/ToolIcon'
import { formatBytes, type FileOut } from '../../lib/api'
import { categoryAccent } from '../../lib/theme'
import type { ToolCategory } from '../../lib/tools'
import { Spinner } from '../components/ui'
import { downloadOutput, isPdf, openOutputFile, saveOutputToLibrary } from './run'
import { useW } from './text'

export function Tile({ icon, category, size = 'md' }: { icon: string; category: ToolCategory; size?: 'sm' | 'md' | 'lg' }) {
  const a = categoryAccent(category)
  const box = size === 'sm' ? 'size-6 rounded-md' : size === 'lg' ? 'size-10 rounded-xl' : 'size-8 rounded-lg'
  const px = size === 'sm' ? 13 : size === 'lg' ? 20 : 16
  return (
    <span className={clsx('grid shrink-0 place-items-center', box, a.tile)} aria-hidden>
      <ToolIcon name={icon} size={px} strokeWidth={2} />
    </span>
  )
}

export function PanelHeader({ title, icon, category, onBack, backLabel, children }: { title: string; icon?: string; category?: ToolCategory; onBack?: () => void; backLabel?: string; children?: React.ReactNode }) {
  return (
    <div className="flex items-center gap-2 border-b border-neutral-200 px-2 py-2 dark:border-neutral-800">
      {onBack && (
        <button type="button" onClick={onBack} aria-label={backLabel} data-tip={backLabel} data-tip-side="bottom" className="v-tip grid size-7 shrink-0 place-items-center rounded-md text-neutral-500 hover:bg-neutral-100 hover:text-neutral-900 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand-500 dark:hover:bg-neutral-800 dark:hover:text-white">
          <ArrowLeft size={16} className="rtl:rotate-180" />
        </button>
      )}
      {icon && category && <Tile icon={icon} category={category} size="sm" />}
      <h2 className="min-w-0 flex-1 truncate text-sm font-semibold text-neutral-900 dark:text-neutral-100">{title}</h2>
      {children}
    </div>
  )
}

export function Progress({ frac, message }: { frac: number | null; message: string }) {
  return (
    <div className="rounded-lg border border-brand-200 bg-brand-50/60 p-2.5 dark:border-brand-900 dark:bg-brand-950/30" role="status" aria-live="polite">
      <div className="mb-1.5 flex items-center gap-2 text-xs text-brand-800 dark:text-brand-200">
        <Spinner className="size-3.5" />
        <span className="min-w-0 flex-1 truncate">{message}</span>
        {frac != null && frac > 0 && <span className="tabular-nums">{Math.round(frac * 100)}%</span>}
      </div>
      <div className="h-1.5 overflow-hidden rounded-full bg-brand-100 dark:bg-brand-900/50">
        <div className={clsx('h-full rounded-full bg-brand-600 transition-[width]', frac == null || frac <= 0 ? 'w-1/3 animate-pulse' : '')} style={frac != null && frac > 0 ? { width: `${Math.max(4, Math.round(frac * 100))}%` } : undefined} />
      </div>
    </div>
  )
}

/** Output files of a tool run: open (PDFs in a new tab), download, save to the library. */
export function ResultFiles({ files }: { files: FileOut[] }) {
  const navigate = useNavigate()
  const w = useW()
  const [saving, setSaving] = useState<string | null>(null)
  const btn = 'inline-flex items-center gap-1 rounded-md border border-neutral-300 bg-white px-2 py-1 text-[11px] font-medium text-neutral-700 hover:bg-neutral-50 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand-500 disabled:opacity-50 dark:border-neutral-600 dark:bg-neutral-800 dark:text-neutral-200 dark:hover:bg-neutral-700'
  return (
    <ul className="flex flex-col gap-2">
      {files.map((f) => (
        <li key={f.file_id} className="rounded-lg border border-neutral-200 p-2 dark:border-neutral-700">
          <div className="mb-1.5 flex items-baseline gap-2 text-xs">
            <span className="min-w-0 flex-1 truncate font-medium" title={f.name}>
              {f.name}
            </span>
            <span className="shrink-0 tabular-nums text-neutral-500">{formatBytes(f.size)}</span>
          </div>
          <div className="flex flex-wrap gap-1.5">
            <button type="button" className={btn} onClick={() => openOutputFile(f, navigate)}>
              <ExternalLink size={12} /> {isPdf(f) ? w('ws.openInTab', 'Open in a new tab') : w('ws.open', 'Open')}
            </button>
            <button type="button" className={btn} onClick={() => downloadOutput(f)}>
              <Download size={12} /> {w('ws.download', 'Download')}
            </button>
            <button
              type="button"
              className={btn}
              disabled={saving === f.file_id}
              onClick={() => {
                setSaving(f.file_id)
                void saveOutputToLibrary(f).finally(() => setSaving(null))
              }}
            >
              {saving === f.file_id ? <Spinner className="size-3" /> : <Library size={12} />} {w('ws.saveToLibrary', 'Save to library')}
            </button>
          </div>
        </li>
      ))}
    </ul>
  )
}

export const primaryBtn = 'inline-flex w-full items-center justify-center gap-1.5 rounded-lg bg-brand-600 px-3 py-2 text-sm font-semibold text-white shadow-sm transition hover:bg-brand-700 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand-500 focus-visible:ring-offset-2 disabled:cursor-not-allowed disabled:opacity-50 dark:focus-visible:ring-offset-neutral-950'
export const secondaryBtn = 'inline-flex items-center justify-center gap-1.5 rounded-md border border-neutral-300 bg-white px-2.5 py-1.5 text-xs font-medium text-neutral-800 hover:bg-neutral-50 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand-500 disabled:cursor-not-allowed disabled:opacity-50 dark:border-neutral-600 dark:bg-neutral-800 dark:text-neutral-100 dark:hover:bg-neutral-700'
