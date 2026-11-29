/**
 * Header bell: unread badge (polled every minute and on focus) and a popover with the latest
 * notifications. Mount it anywhere in the header: <NotificationsBell />.
 * Renders nothing while signed out on servers with accounts.
 */
import { useCallback, useEffect, useRef, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { Bell, CheckCheck, Inbox } from 'lucide-react'
import clsx from 'clsx'
import { Button, EmptyState, Skeleton } from '../../../components/ui'
import { useLibraryAccess } from './access'
import { relativeTime } from './format'
import { announceNotificationsChanged, isExternal, listNotifications, markAllRead, markRead, unreadCount, type AppNotification } from './notificationsApi'
import { useT } from '../../../lib/i18n'

const POLL_MS = 60_000

export default function NotificationsBell({ className }: { className?: string }) {
  const access = useLibraryAccess()
  if (access !== 'ok') return null
  return <Bell_ className={className} />
}

function Bell_({ className }: { className?: string }) {
  const tr = useT()
  const navigate = useNavigate()
  const [count, setCount] = useState(0)
  const [open, setOpen] = useState(false)
  const [items, setItems] = useState<AppNotification[] | null>(null)
  const [failed, setFailed] = useState(false)
  const wrap = useRef<HTMLDivElement>(null)
  const button = useRef<HTMLButtonElement>(null)

  const refreshCount = useCallback(() => {
    unreadCount().then(
      (r) => {
        setCount(r.unread)
        setFailed(false)
      },
      () => setFailed(true),
    )
  }, [])

  const loadItems = useCallback(() => {
    listNotifications(1, 8).then(
      (r) => {
        setItems(r.items)
        setCount(r.unread)
      },
      () => setItems([]),
    )
  }, [])

  useEffect(() => {
    refreshCount()
    const t = window.setInterval(() => document.visibilityState === 'visible' && refreshCount(), POLL_MS)
    const onFocus = () => refreshCount()
    const onChanged = () => {
      refreshCount()
      if (open) loadItems()
    }
    window.addEventListener('focus', onFocus)
    window.addEventListener('folio:notifications-changed', onChanged)
    return () => {
      window.clearInterval(t)
      window.removeEventListener('focus', onFocus)
      window.removeEventListener('folio:notifications-changed', onChanged)
    }
  }, [refreshCount, loadItems, open])

  useEffect(() => {
    if (!open) return
    loadItems()
    const onDown = (e: MouseEvent) => {
      if (wrap.current && !wrap.current.contains(e.target as Node)) setOpen(false)
    }
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        setOpen(false)
        button.current?.focus()
      }
    }
    document.addEventListener('mousedown', onDown)
    document.addEventListener('keydown', onKey)
    return () => {
      document.removeEventListener('mousedown', onDown)
      document.removeEventListener('keydown', onKey)
    }
  }, [open, loadItems])

  const activate = async (n: AppNotification) => {
    setOpen(false)
    if (!n.read) {
      try {
        const r = await markRead(n.id)
        setCount(r.unread)
        announceNotificationsChanged()
      } catch {
        /* still follow the link */
      }
    }
    if (!n.link) return
    if (isExternal(n.link)) window.open(n.link, '_blank', 'noopener,noreferrer')
    else navigate(n.link)
  }

  const readAll = async () => {
    try {
      await markAllRead()
      setCount(0)
      setItems((cur) => cur?.map((n) => ({ ...n, read: true })) ?? cur)
      announceNotificationsChanged()
    } catch {
      /* ignore */
    }
  }

  if (failed && count === 0 && !open) {
    // Server without the notifications API (or offline): keep the header clean.
    return null
  }

  return (
    <div ref={wrap} className={clsx('relative', className)}>
      <button
        ref={button}
        type="button"
        onClick={() => setOpen((v) => !v)}
        aria-haspopup="dialog"
        aria-expanded={open}
        aria-label={count ? tr('library.notificationsBell.notificationsCountUnread', { count }) : tr('library.notificationsBell.notifications')}
        className="relative grid size-9 place-items-center rounded-lg text-muted transition hover:bg-surface-2 hover:text-fg focus-visible:outline-2 focus-visible:outline-brand-500"
      >
        <Bell size={18} />
        {count > 0 && (
          <span className="absolute -end-0.5 -top-0.5 grid h-4 min-w-4 place-items-center rounded-full bg-red-600 px-1 text-[10px] font-bold leading-none text-white tabular" aria-hidden="true">
            {count > 99 ? '99+' : count}
          </span>
        )}
      </button>
      {open && (
        <div role="dialog" aria-label={tr('library.notificationsBell.notifications')} className="absolute end-0 top-full z-[110] mt-2 w-[min(22rem,calc(100vw-2rem))] overflow-hidden rounded-2xl border border-border bg-surface shadow-lift ring-1 ring-black/5 dark:ring-white/5">
          <div className="flex items-center gap-2 border-b border-border px-4 py-3">
            <h2 className="flex-1 text-sm font-semibold">{tr('library.notificationsBell.notifications')}</h2>
            <Button size="xs" variant="ghost" leftIcon={<CheckCheck />} onClick={readAll} disabled={count === 0}>
              {tr('library.notificationsBell.markAllRead')}
            </Button>
          </div>
          <div className="max-h-96 overflow-y-auto">
            {items === null ? (
              <div className="space-y-2 p-3">
                <Skeleton className="h-12 rounded-lg" />
                <Skeleton className="h-12 rounded-lg" />
              </div>
            ) : items.length === 0 ? (
              <EmptyState compact icon={<Inbox />} title={tr('library.notificationsBell.youreAllCaughtUp')} description={tr('library.notificationsBell.sharesSignatureRequestsAndTeam')} />
            ) : (
              <ul className="divide-y divide-border">
                {items.map((n) => (
                  <li key={n.id}>
                    <button type="button" onClick={() => void activate(n)} className="flex w-full gap-3 px-4 py-3 text-left transition-colors hover:bg-surface-2 focus-visible:bg-surface-2 focus-visible:outline-none">
                      <span className={clsx('mt-1.5 size-2 shrink-0 rounded-full', n.read ? 'bg-transparent' : 'bg-brand-500')} aria-hidden="true" />
                      <span className="min-w-0 flex-1">
                        <span className={clsx('block truncate text-sm', !n.read && 'font-semibold')}>{n.title}</span>
                        {n.body && <span className="line-clamp-2 block text-xs text-muted">{n.body}</span>}
                        <span className="mt-0.5 block text-[11px] text-muted">
                          {relativeTime(n.created)}
                          {!n.read && <span className="sr-only"> {tr('library.notificationsBell.unread')}</span>}
                        </span>
                      </span>
                    </button>
                  </li>
                ))}
              </ul>
            )}
          </div>
          <div className="border-t border-border p-2">
            <Button
              variant="ghost"
              size="sm"
              block
              onClick={() => {
                setOpen(false)
                navigate('/notifications')
              }}
            >
              {tr('library.notificationsBell.viewAllNotifications')}
            </Button>
          </div>
        </div>
      )}
    </div>
  )
}
