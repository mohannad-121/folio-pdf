/**
 * Sharing & shared review plugin: the public shared-document page (/s/:token, bare), the owner's
 * "Shared" page (/shared, also /tools/share and /tools/shared-review for the catalog cards) and the
 * "Shared with me" section of the Library page. The reusable <ShareDialog> lives in
 * ./share/ShareDialog.tsx (the viewer toolbar mounts it); its API client is ./share/shareClient.ts.
 */
import { createElement, lazy, Suspense } from 'react'
import { Inbox } from 'lucide-react'
import type { PluginNav, PluginRoute } from '../../lib/plugins'
import { registerLibrarySection, type LibrarySectionProps } from '../../lib/libraryClient'
import { translate } from '../../lib/i18n'

const shared = { Component: lazy(() => import('./share/SharedPage')) }
const SharedWithMe = lazy(() => import('./share/SharedWithMe'))

export const routes: PluginRoute[] = [
  { path: 's/:token', Component: lazy(() => import('./share/SharedViewer')), bare: true },
  { path: 'shared', ...shared },
  { path: 'tools/share', ...shared },
  { path: 'tools/shared-review', ...shared },
]

export const nav: PluginNav[] = [{ to: '/shared', get label() { return translate('common.shared') }, requiresAuth: false }]

function SharedWithMeSection(props: LibrarySectionProps) {
  return createElement(Suspense, { fallback: null }, createElement(SharedWithMe, props))
}

registerLibrarySection({ id: 'shared-with-me', get label() { return translate('share.plugin.sharedWithMe') }, icon: Inbox, Component: SharedWithMeSection, order: 20 })
