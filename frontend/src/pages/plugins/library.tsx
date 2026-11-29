/**
 * Library plugin: the Document Library (Acrobat Home) and the notifications inbox.
 * Also claims /tools/library so the catalog card opens the library page.
 * The header bell lives in ./library/NotificationsBell.tsx (mounted by Layout).
 */
import { lazy } from 'react'
import type { PluginNav, PluginRoute } from '../../lib/plugins'
import { translate } from '../../lib/i18n'

const library = { Component: lazy(() => import('./library/LibraryPage')) }
const notifications = { Component: lazy(() => import('./library/NotificationsPage')) }

export const routes: PluginRoute[] = [
  { path: 'library', ...library },
  { path: 'library/folder/:folderId', ...library },
  { path: 'library/recent', ...library },
  { path: 'library/starred', ...library },
  { path: 'library/trash', ...library },
  { path: 'library/s/:sectionId', ...library },
  { path: 'tools/library', ...library },
  { path: 'notifications', ...notifications },
]

export const nav: PluginNav[] = [{ to: '/library', get label() { return translate('common.library') }, requiresAuth: false }]
