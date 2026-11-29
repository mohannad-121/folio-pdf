/** Brand-coloured monogram tiles (lucide ships no brand marks) plus per-item file icons. */
import { File, FileImage, FileSpreadsheet, FileText, Folder, HardDrive, Globe, Presentation } from 'lucide-react'
import clsx from 'clsx'
import type { CloudItem, ProviderId } from './connectorsClient'

const BRAND: Record<ProviderId, { bg: string; label: string; mark: string }> = {
  google: { bg: 'bg-linear-to-br from-[#1fa463] via-[#ffd04b] to-[#4688f4]', label: 'Google Drive', mark: 'G' },
  dropbox: { bg: 'bg-[#0061fe]', label: 'Dropbox', mark: 'D' },
  onedrive: { bg: 'bg-linear-to-br from-[#0364b8] to-[#28a8ea]', label: 'OneDrive', mark: 'O' },
  box: { bg: 'bg-[#0061d5]', label: 'Box', mark: 'b' },
}

export function ProviderLogo({ provider, size = 'md' }: { provider: ProviderId; size?: 'sm' | 'md' | 'lg' }) {
  const b = BRAND[provider]
  return (
    <span
      aria-hidden="true"
      className={clsx(
        'inline-grid shrink-0 place-items-center rounded-xl font-bold text-white shadow-sm ring-1 ring-black/10 ring-inset',
        b.bg,
        size === 'sm' && 'size-7 text-xs',
        size === 'md' && 'size-10 text-base',
        size === 'lg' && 'size-12 text-lg',
      )}
    >
      <span className="drop-shadow-[0_1px_1px_rgb(0_0_0/0.35)]">{b.mark}</span>
    </span>
  )
}

export function ItemIcon({ item, className }: { item: Pick<CloudItem, 'icon' | 'kind'>; className?: string }) {
  const cls = clsx('size-5 shrink-0', className)
  switch (item.icon) {
    case 'folder':
      return <Folder className={clsx(cls, 'text-amber-500')} aria-hidden="true" />
    case 'site':
      return <Globe className={clsx(cls, 'text-teal-600 dark:text-teal-400')} aria-hidden="true" />
    case 'drive':
      return <HardDrive className={clsx(cls, 'text-sky-600 dark:text-sky-400')} aria-hidden="true" />
    case 'pdf':
      return <FileText className={clsx(cls, 'text-red-600 dark:text-red-400')} aria-hidden="true" />
    case 'doc':
      return <FileText className={clsx(cls, 'text-blue-600 dark:text-blue-400')} aria-hidden="true" />
    case 'sheet':
      return <FileSpreadsheet className={clsx(cls, 'text-emerald-600 dark:text-emerald-400')} aria-hidden="true" />
    case 'slides':
      return <Presentation className={clsx(cls, 'text-orange-500')} aria-hidden="true" />
    case 'image':
      return <FileImage className={clsx(cls, 'text-violet-600 dark:text-violet-400')} aria-hidden="true" />
    default:
      return item.kind === 'folder' ? <Folder className={clsx(cls, 'text-amber-500')} aria-hidden="true" /> : <File className={clsx(cls, 'text-muted')} aria-hidden="true" />
  }
}
