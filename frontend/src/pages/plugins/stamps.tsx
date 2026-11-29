/**
 * Stamp library page. Stamp PDF needs a visual picker and click-to-place, so it claims its
 * /tools/stamp-library route (static paths outrank `tools/:toolId`). The page also manages the
 * identity, custom stamps and categories. Tool metadata: lib/tools/stamps.ts; backend: app/tools/stamps.py.
 */
import { lazy } from 'react'
import type { PluginRoute } from '../../lib/plugins'

export const routes: PluginRoute[] = [{ path: 'tools/stamp-library', Component: lazy(() => import('./stamps/StampLibraryPage')) }]
