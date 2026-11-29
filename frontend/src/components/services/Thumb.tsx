/**
 * Library document thumbnail: the library plugin's DocThumb, loaded on first use. While it loads,
 * or when the plugin is missing, a plain file icon stands in.
 */
import { File, FileImage, FileText } from 'lucide-react'
import clsx from 'clsx'
import type { LibraryDoc } from '../../lib/libraryClient'
import ServiceBoundary from './ServiceBoundary'
import { LazyDocThumb } from './lazy'

function Fallback({ doc, className }: { doc: LibraryDoc; className?: string }) {
  const Icon = doc.mime.startsWith('image/') ? FileImage : doc.is_pdf || doc.mime.startsWith('text/') ? FileText : File
  return (
    <div className={clsx('grid place-items-center overflow-hidden bg-surface-2', className)}>
      <Icon className="size-6 text-muted" aria-hidden="true" />
    </div>
  )
}

export default function LibraryThumb({ doc, className }: { doc: LibraryDoc; className?: string }) {
  const fallback = <Fallback doc={doc} className={className} />
  return (
    <ServiceBoundary fallback={fallback} failed={fallback}>
      <LazyDocThumb doc={doc} className={className} />
    </ServiceBoundary>
  )
}
