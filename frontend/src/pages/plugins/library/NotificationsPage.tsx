import { useCallback, useEffect, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { Bell, Check, CheckCheck, ExternalLink, Inbox, Trash } from 'lucide-react'
import clsx from 'clsx'
import { Button, Card, EmptyState, Segmented, Skeleton, toast } from '../../../components/ui'
import { useCheckout } from '../../../lib/paddle'
import { errorMessage } from '../../../lib/libraryClient'
import { useLibraryAccess } from './access'
import { formatDate, relativeTime } from './format'
import {
  announceNotificationsChanged,
  deleteNotification,
  isExternal,
  listNotifications,
  markAllRead,
  markRead,
  type AppNotification,
} from './notificationsApi'
import { useT } from '../../../lib/i18n'

const PAGE_SIZE = 30
type Filter = 'all' | 'unread'

export default function NotificationsPage() {
  const tr = useT()
  const access = useLibraryAccess()
  const openAuth = useCheckout((s) => s.openAuth)
  if (access === 'loading') {
    return (
      <div className="mx-auto max-w-3xl px-4 py-10">
        <Skeleton className="h-64 rounded-2xl" />
      </div>
    )
  }
  if (access === 'signin') {
    return (
      <div className="mx-auto max-w-xl px-4 py-16">
        <Card>
          <EmptyState icon={<Bell />} title={tr('library.notificationsPage.signInToSeeYour')} action={<Button onClick={() => openAuth('signin')}>{tr('common.signIn')}</Button>} />
        </Card>
      </div>
    )
  }
  return <Notifications />
}

function Notifications() {
  const tr = useT()
  const navigate = useNavigate()
  const [filter, setFilter] = useState<Filter>('all')
  const [items, setItems] = useState<AppNotification[] | null>(null)
  const [total, setTotal] = useState(0)
  const [unread, setUnread] = useState(0)
  const [page, setPage] = useState(1)
  const [error, setError] = useState<string | null>(null)
  const [more, setMore] = useState(false)

  const load = useCallback(
    async (p = 1) => {
      try {
        const r = await listNotifications(p, PAGE_SIZE, filter === 'unread')
        setItems((cur) => (p === 1 || !cur ? r.items : [...cur, ...r.items]))
        setTotal(r.total)
        setUnread(r.unread)
        setPage(p)
        setError(null)
      } catch (e) {
        setError(errorMessage(e))
        if (p === 1) setItems([])
      }
    },
    [filter],
  )

  useEffect(() => {
    setItems(null)
    void load(1)
  }, [load])

  useEffect(() => {
    const onChanged = () => void load(1)
    window.addEventListener('folio:notifications-changed', onChanged)
    return () => window.removeEventListener('folio:notifications-changed', onChanged)
  }, [load])

  const setRead = async (n: AppNotification) => {
    try {
      const r = await markRead(n.id)
      setUnread(r.unread)
      setItems((cur) => (filter === 'unread' ? cur?.filter((x) => x.id !== n.id) : cur?.map((x) => (x.id === n.id ? { ...x, read: true, read_at: r.read_at } : x))) ?? cur)
      announceNotificationsChanged()
    } catch (e) {
      toast.error(tr('common.couldNotUpdate'), errorMessage(e))
    }
  }

  const remove = async (n: AppNotification) => {
    try {
      const r = await deleteNotification(n.id)
      setUnread(r.unread)
      setItems((cur) => cur?.filter((x) => x.id !== n.id) ?? cur)
      setTotal((t) => t - 1)
      announceNotificationsChanged()
    } catch (e) {
      toast.error(tr('common.couldNotDelete'), errorMessage(e))
    }
  }

  const open = async (n: AppNotification) => {
    if (!n.read) await setRead(n)
    if (!n.link) return
    if (isExternal(n.link)) window.open(n.link, '_blank', 'noopener,noreferrer')
    else navigate(n.link)
  }

  return (
    <div className="mx-auto max-w-3xl px-4 py-8 sm:py-10">
      <header className="mb-6 flex flex-wrap items-end justify-between gap-4">
        <div>
          <div className="text-eyebrow mb-1 text-brand-600 dark:text-brand-300">{tr('library.notificationsPage.inbox')}</div>
          <h1 className="text-title text-2xl sm:text-3xl">{tr('library.notificationsPage.notifications')}</h1>
          <p className="mt-1 text-sm text-muted">{unread ? tr('library.notificationsPage.unreadUnread', { unread }) : tr('library.notificationsPage.youAreAllCaughtUp')}</p>
        </div>
        <div className="flex items-center gap-2">
          <Segmented<Filter>
            size="sm"
            value={filter}
            onChange={setFilter}
            aria-label={tr('library.notificationsPage.filterNotifications')}
            options={[
              { value: 'all', label: tr('common.all') },
              { value: 'unread', label: tr('library.notificationsPage.unread') },
            ]}
          />
          <Button
            size="sm"
            variant="secondary"
            leftIcon={<CheckCheck />}
            disabled={!unread}
            onClick={async () => {
              try {
                await markAllRead()
                announceNotificationsChanged()
                await load(1)
              } catch (e) {
                toast.error(tr('common.couldNotUpdate'), errorMessage(e))
              }
            }}
          >
            {tr('library.notificationsPage.markAllRead')}
          </Button>
        </div>
      </header>

      <Card padding="none" className="overflow-hidden">
        {items === null ? (
          <div className="space-y-2 p-4">
            <Skeleton className="h-16 rounded-xl" />
            <Skeleton className="h-16 rounded-xl" />
            <Skeleton className="h-16 rounded-xl" />
          </div>
        ) : items.length === 0 ? (
          <EmptyState
            icon={<Inbox />}
            title={error ? tr('library.notificationsPage.couldNotLoadNotifications') : filter === 'unread' ? tr('library.notificationsPage.noUnreadNotifications') : tr('library.notificationsPage.noNotificationsYet')}
            description={error ?? tr('library.notificationsPage.sharesSignatureRequestsAndTeam')}
          />
        ) : (
          <ul className="divide-y divide-border">
            {items.map((n) => (
              <li key={n.id} className={clsx('flex gap-3 px-4 py-3', !n.read && 'bg-brand-50/40 dark:bg-brand-500/5')}>
                <span className={clsx('mt-2 size-2 shrink-0 rounded-full', n.read ? 'bg-transparent' : 'bg-brand-500')} aria-hidden="true" />
                <div className="min-w-0 flex-1">
                  <div className={clsx('text-sm', !n.read && 'font-semibold')}>
                    {n.title}
                    {!n.read && <span className="sr-only"> {tr('library.notificationsPage.unread2')}</span>}
                  </div>
                  {n.body && <p className="mt-0.5 whitespace-pre-line text-sm text-muted">{n.body}</p>}
                  <div className="mt-1 text-xs text-muted" title={formatDate(n.created)}>
                    {relativeTime(n.created)} · {n.kind.replace(/[-_.:]/g, ' ')}
                  </div>
                </div>
                <div className="flex shrink-0 items-start gap-1">
                  {n.link && (
                    <Button size="xs" variant="ghost" leftIcon={<ExternalLink />} onClick={() => void open(n)}>
                      {tr('common.open')}
                    </Button>
                  )}
                  {!n.read && (
                    <Button size="xs" variant="ghost" onClick={() => void setRead(n)} aria-label={tr('library.notificationsPage.markTitleAsRead', { title: n.title })}>
                      <Check />
                    </Button>
                  )}
                  <Button size="xs" variant="ghost" onClick={() => void remove(n)} aria-label={tr('library.notificationsPage.deleteTitle', { title: n.title })}>
                    <Trash />
                  </Button>
                </div>
              </li>
            ))}
          </ul>
        )}
      </Card>
      {items && items.length < total && (
        <div className="mt-6 flex justify-center">
          <Button
            variant="secondary"
            loading={more}
            onClick={async () => {
              setMore(true)
              await load(page + 1)
              setMore(false)
            }}
          >
            {tr('library.notificationsPage.loadMore')}
          </Button>
        </div>
      )}
    </div>
  )
}
