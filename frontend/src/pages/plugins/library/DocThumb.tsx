import { useEffect, useRef, useState } from 'react'
import { File, FileImage, FileText } from 'lucide-react'
import clsx from 'clsx'
import type { LibraryDoc } from '../../../lib/libraryClient'
import { invalidateThumb, thumbUrl } from './thumbs'

function FallbackIcon({ doc, className }: { doc: LibraryDoc; className?: string }) {
  const Icon = doc.mime.startsWith('image/') ? FileImage : doc.is_pdf || doc.mime.startsWith('text/') ? FileText : File
  return <Icon className={className} aria-hidden="true" />
}

/** Lazily rendered page-1 preview (only once scrolled into view). */
export default function DocThumb({ doc, className }: { doc: LibraryDoc; className?: string }) {
  const ref = useRef<HTMLDivElement>(null)
  const [visible, setVisible] = useState(false)
  const [src, setSrc] = useState<string | null>(null)
  const [failed, setFailed] = useState(false)
  const retried = useRef(false)

  useEffect(() => {
    const el = ref.current
    if (!el || visible) return
    if (typeof IntersectionObserver === 'undefined') {
      setVisible(true)
      return
    }
    const io = new IntersectionObserver(
      (entries) => {
        if (entries.some((e) => e.isIntersecting)) {
          setVisible(true)
          io.disconnect()
        }
      },
      { rootMargin: '200px' },
    )
    io.observe(el)
    return () => io.disconnect()
  }, [visible])

  useEffect(() => {
    if (!visible || !doc.is_pdf) return
    let alive = true
    thumbUrl(doc).then(
      (u) => alive && setSrc(u),
      () => alive && setFailed(true),
    )
    return () => {
      alive = false
    }
  }, [visible, doc])

  const onError = () => {
    invalidateThumb(doc)
    setSrc(null)
    if (retried.current) {
      setFailed(true)
      return
    }
    retried.current = true
    thumbUrl(doc).then(setSrc, () => setFailed(true))
  }

  return (
    <div ref={ref} className={clsx('relative grid place-items-center overflow-hidden bg-surface-2', className)}>
      {src && !failed ? (
        <img src={src} alt="" loading="lazy" draggable={false} onError={onError} className="size-full object-cover object-top" />
      ) : (
        <FallbackIcon doc={doc} className={clsx('size-8 text-muted', doc.is_pdf && !failed && visible && 'animate-pulse')} />
      )}
    </div>
  )
}
