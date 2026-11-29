import type { ReactNode } from 'react'
import { ListTree, LoaderCircle } from 'lucide-react'
import { Button, EmptyState } from '../../../components/ui'
import { useWorkspace } from './context'
import { useT } from '../../../lib/i18n'

/** Empty state for panels that work on the tag tree of an untagged PDF. */
export function NeedsTags({ what }: { what: string }) {
  const t = useT()
  const ws = useWorkspace()
  return (
    <EmptyState
      compact
      icon={<ListTree />}
      title={t('accessibility.common.thisPdfHasNoTags')}
      description={t('accessibility.common.autoTagItFirstWhat', { what })}
      action={
        <Button
          size="sm"
          loading={ws.busy}
          onClick={() => void ws.apply('/api/a11y/autotag', { reading_order: 'column' }, 'Auto-tag')}
        >
          {t('accessibility.common.autoTagNow')}
        </Button>
      }
    />
  )
}

export function PanelHeading({ title, children }: { title: string; children?: ReactNode }) {
  return (
    <div className="mb-2 flex items-center justify-between gap-2">
      <h2 className="text-sm font-semibold tracking-tight">{title}</h2>
      {children}
    </div>
  )
}

export function Loading({ label }: { label: string }) {
  return (
    <p role="status" className="flex items-center gap-2 py-6 text-sm text-muted">
      <LoaderCircle size={16} className="animate-spin" aria-hidden="true" /> {label}
    </p>
  )
}

export function ErrorNote({ children }: { children: ReactNode }) {
  return (
    <p role="alert" className="rounded-lg bg-red-50 px-3 py-2 text-sm text-red-700 dark:bg-red-500/10 dark:text-red-300">
      {children}
    </p>
  )
}

export function Hint({ children }: { children: ReactNode }) {
  return <p className="text-xs leading-relaxed text-muted">{children}</p>
}
