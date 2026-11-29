import { useEffect } from 'react'
import clsx from 'clsx'
import { Skeleton } from '../../../components/ui'
import { previewPath, useBlobUrl, type StampItem } from './stampApi'
import { useT } from '../../../lib/i18n'

/** A stamp preview tile (button). Reports the artwork's aspect ratio once it has loaded. */
export default function StampThumb({
  stamp,
  name,
  selected,
  onSelect,
  onAspect,
  width = 220,
  className,
}: {
  stamp: StampItem
  name?: string
  selected?: boolean
  onSelect?: () => void
  onAspect?: (aspect: number) => void
  width?: number
  className?: string
}) {
  const t = useT()
  const { url, aspect } = useBlobUrl(previewPath(stamp, width, name))
  useEffect(() => {
    if (aspect && onAspect) onAspect(aspect)
  }, [aspect, onAspect])
  const body = url ? (
    <img src={url} alt="" className="mx-auto block max-h-14 w-auto max-w-full object-contain" draggable={false} />
  ) : (
    <Skeleton className="mx-auto h-10 w-4/5 rounded-md" />
  )
  if (!onSelect) return <div className={className}>{body}</div>
  return (
    <button
      type="button"
      onClick={onSelect}
      aria-pressed={selected}
      title={stamp.dynamic ? t('stamps.stampThumb.labelNameDateAndTime', { label: stamp.label }) : stamp.label}
      className={clsx(
        'flex h-20 w-full flex-col items-center justify-center gap-1 rounded-xl border bg-white p-2 transition dark:bg-white/95',
        selected ? 'border-brand-500 ring-2 ring-brand-500/40' : 'border-border hover:border-border-strong hover:shadow-card',
        className,
      )}
    >
      {body}
      <span className="sr-only">{stamp.label}</span>
    </button>
  )
}
