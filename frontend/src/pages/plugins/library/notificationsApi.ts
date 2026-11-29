/** Typed client for /api/notifications (backend/app/tools/notifications.py). */
import { getJson, sendJson } from '../../../lib/api'

export interface AppNotification {
  id: string
  kind: string
  title: string
  body: string
  link: string
  read: boolean
  read_at: string | null
  created: string
  data: Record<string, unknown>
}

export interface NotificationPage {
  items: AppNotification[]
  total: number
  unread: number
  page: number
  page_size: number
}

const P = '/api/notifications'

export const listNotifications = (page = 1, pageSize = 20, unreadOnly = false) =>
  getJson<NotificationPage>(`${P}?page=${page}&page_size=${pageSize}${unreadOnly ? '&unread_only=true' : ''}`)
export const unreadCount = () => getJson<{ unread: number }>(`${P}/unread-count`)
export const markRead = (id: string) => sendJson<AppNotification & { unread: number }>('POST', `${P}/${id}/read`)
export const markAllRead = () => sendJson<{ updated: number; unread: number }>('POST', `${P}/read-all`)
export const deleteNotification = (id: string) => sendJson<{ deleted: boolean; unread: number }>('DELETE', `${P}/${id}`)

/** Tell every mounted bell to refresh (e.g. after reading on the notifications page). */
export function announceNotificationsChanged() {
  window.dispatchEvent(new Event('folio:notifications-changed'))
}

export function isExternal(link: string): boolean {
  return /^https?:\/\//i.test(link)
}
