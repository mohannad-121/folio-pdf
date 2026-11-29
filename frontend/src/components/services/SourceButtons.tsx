/**
 * "From library" / "From cloud" next to an upload dropzone: both hand back stored files
 * (FileOut) that skip the upload step.
 */
import { useState } from 'react'
import { CloudDownload, Library } from 'lucide-react'
import clsx from 'clsx'
import type { FileOut } from '../../lib/api'
import type { LibraryDoc } from '../../lib/libraryClient'
import { useT } from '../../lib/i18n'
import { toast } from '../ui'
import LibraryPicker from './LibraryPicker'
import ServiceBoundary from './ServiceBoundary'
import { LazyCloudPicker } from './lazy'

export interface SourceButtonsProps {
  /** Picked files; `docs[i]` is the library document `files[i]` came from (library picks only). */
  onPicked: (files: FileOut[], docs?: LibraryDoc[]) => void
  multiple?: boolean
  pdfOnly?: boolean
  /** Which stored files the consumer can use (by content type and name); others are skipped. */
  accepts?: (contentType: string, name: string) => boolean
  className?: string
}

const isPdf = (contentType: string, name: string) => contentType === 'application/pdf' || /\.pdf$/i.test(name)

const btn =
  'inline-flex h-9 items-center gap-2 rounded-lg border border-border bg-surface px-3 text-sm font-medium text-muted shadow-[0_1px_2px_rgb(15_23_42/0.04)] transition hover:border-border-strong hover:text-fg focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-brand-500'

export default function SourceButtons({ onPicked, multiple = false, pdfOnly = false, accepts, className }: SourceButtonsProps) {
  const t = useT()
  const [open, setOpen] = useState<'library' | 'cloud' | null>(null)
  const fits = (contentType: string, name: string) => (pdfOnly ? isPdf(contentType, name) : true) && (accepts ? accepts(contentType, name) : true)

  /** Hand over the usable picks; say how many were skipped and why. */
  const deliver = (files: FileOut[], docs?: LibraryDoc[]) => {
    const keep = files.map((f, i) => ({ f, d: docs?.[i] })).filter(({ f }) => fits(f.content_type, f.name))
    const skipped = files.length - keep.length
    if (skipped) toast.info(pdfOnly ? t('svc.cloudSkipped', { count: skipped }) : t('svc.skippedType', { count: skipped }))
    if (keep.length) onPicked(keep.map((k) => k.f), docs ? keep.map((k) => k.d as LibraryDoc) : undefined)
  }
  return (
    <div className={clsx('flex flex-wrap items-center justify-center gap-2', className)}>
      <span className="text-xs text-muted-2">{t('svc.orPick')}</span>
      <button type="button" className={btn} onClick={() => setOpen('library')}>
        <Library size={15} aria-hidden="true" /> {t('svc.fromLibrary')}
      </button>
      <button type="button" className={btn} onClick={() => setOpen('cloud')}>
        <CloudDownload size={15} aria-hidden="true" /> {t('svc.fromCloud')}
      </button>
      <LibraryPicker
        open={open === 'library'}
        onClose={() => setOpen(null)}
        onPicked={(files, docs) => deliver(files, docs)}
        multiple={multiple}
        pdfOnly={pdfOnly}
        filter={accepts ? (d) => accepts(d.mime, d.name) : undefined}
      />
      {open === 'cloud' && (
        <ServiceBoundary
          failed={null}
          onError={() => {
            setOpen(null)
            toast.error(t('svc.unavailable'))
          }}
        >
          <LazyCloudPicker
            open
            mode="open"
            multiple={multiple}
            onClose={() => setOpen(null)}
            onPicked={(files) => {
              setOpen(null)
              deliver(files)
            }}
          />
        </ServiceBoundary>
      )}
    </div>
  )
}
