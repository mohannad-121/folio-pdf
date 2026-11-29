/** "Shared with me" section of the Library page: documents other people shared with this account. */
import { useEffect, useState } from 'react'
import { Link } from 'react-router-dom'
import { CircleCheck, Clock, FileText, Inbox, LogIn } from 'lucide-react'
import { Badge, Button, Card, EmptyState, Skeleton } from '../../../components/ui'
import type { LibrarySectionProps } from '../../../lib/libraryClient'
import { useAuth } from '../../../lib/auth'
import { ACCESS_LABELS, errorCode, errorMessage, fmtDate, sharedWithMe, timeAgo, type SharedWithMeItem } from './shareClient'
import { translate } from '../../../lib/i18n'

export default function SharedWithMe(_props: LibrarySectionProps) {
  const user = useAuth((s) => s.me?.user ?? null)
  const accounts = useAuth((s) => s.accountsEnabled ?? s.me?.accounts_enabled ?? null)
  const [items, setItems] = useState<SharedWithMeItem[] | null>(null)
  const [error, setError] = useState<{ code?: string; message: string } | null>(null)

  useEffect(() => {
    let alive = true
    setError(null)
    sharedWithMe().then(
      (xs) => alive && setItems(xs),
      (e: unknown) => {
        if (!alive) return
        setItems([])
        setError({ code: errorCode(e), message: errorMessage(e) })
      },
    )
    return () => {
      alive = false
    }
  }, [user?.id])

  if (accounts === false) {
    return (
      <Card>
        <EmptyState icon={<Inbox />} title={translate('share.sharedWithMe.sharedWithMeNeedsAccounts')} description={translate('share.sharedWithMe.thisServerRunsInSingle')} />
      </Card>
    )
  }
  if (error?.code === 'login_required') {
    return (
      <Card>
        <EmptyState
          icon={<Inbox />}
          title={translate('share.sharedWithMe.signInToSeeDocuments')}
          action={<Link to="/login?next=%2Flibrary%2Fs%2Fshared-with-me"><Button leftIcon={<LogIn />} tabIndex={-1}>{translate('common.signIn')}</Button></Link>}
        />
      </Card>
    )
  }
  if (items === null) {
    return <div className="space-y-2">{[0, 1, 2].map((i) => <Skeleton key={i} className="h-16 w-full" />)}</div>
  }
  if (error) return <p role="alert" className="rounded-lg bg-red-50 px-3 py-2 text-sm text-red-700 dark:bg-red-500/10 dark:text-red-300">{error.message}</p>
  if (!items.length) {
    return (
      <Card>
        <EmptyState icon={<Inbox />} title={translate('share.sharedWithMe.nothingSharedWithYouYet')} description={translate('share.sharedWithMe.whenSomeoneSharesAPdf')} />
      </Card>
    )
  }
  return (
    <ul className="space-y-2">
      {items.map((it) => (
        <li key={it.link_id}>
          <Link
            to={it.path}
            className="flex items-center gap-3 rounded-xl border border-border bg-surface p-3 transition hover:bg-surface-2 focus-visible:outline-2 focus-visible:outline-brand-500"
          >
            <span className="grid size-10 shrink-0 place-items-center rounded-lg bg-surface-2 text-muted"><FileText size={18} aria-hidden="true" /></span>
            <span className="min-w-0 flex-1">
              <span className="block truncate text-sm font-medium">{it.name}</span>
              <span className="block truncate text-xs text-muted">
                {translate('share.sharedWithMe.fromOwnerNameValueTimeago', { owner_name: it.owner_name, value: ACCESS_LABELS[it.access], timeAgo: timeAgo(it.shared_at) })}
              </span>
            </span>
            {it.completed ? (
              <Badge tone="success"><CircleCheck size={10} aria-hidden="true" /> {translate('share.sharedWithMe.reviewed')}</Badge>
            ) : it.due_date ? (
              <Badge tone="warning"><Clock size={10} aria-hidden="true" /> {translate('share.sharedWithMe.dueDate', { date: fmtDate(it.due_date) })}</Badge>
            ) : null}
          </Link>
        </li>
      ))}
    </ul>
  )
}
