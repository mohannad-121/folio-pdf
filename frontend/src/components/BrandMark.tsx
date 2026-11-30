import clsx from 'clsx'

/** The AM PDF Editor logo (public/logo.png, transparent background). */
export default function BrandMark({ size = 'md' }: { size?: 'sm' | 'md' | 'lg' }) {
  const s = size === 'sm' ? 'size-5' : size === 'lg' ? 'size-12' : 'size-8'
  return <img src="/logo.png" alt="" aria-hidden="true" draggable={false} className={clsx('shrink-0 object-contain select-none', s)} />
}
