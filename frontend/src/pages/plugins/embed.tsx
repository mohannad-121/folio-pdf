/**
 * Embed SDK routes (bare, for <iframe>s): share links and library documents. Uploaded files keep
 * the core /embed/:fileId route; the static segments here outrank it. The viewer, the options and
 * the postMessage protocol live in viewer/embed/ (EmbedPage.tsx, protocol.ts); public/embed.js is
 * the host-page helper.
 */
import { lazy } from 'react'
import type { PluginRoute } from '../../lib/plugins'

const page = () => import('../../viewer/embed/EmbedPage')

export const routes: PluginRoute[] = [
  { path: 'embed/share/:token', Component: lazy(() => page().then((m) => ({ default: m.EmbedShareRoute }))), bare: true },
  { path: 'embed/library/:docId', Component: lazy(() => page().then((m) => ({ default: m.EmbedLibraryRoute }))), bare: true },
]
