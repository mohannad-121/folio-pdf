/**
 * Digital IDs and trusted identities. Managing the ID store (create, import, default, export,
 * change password, delete) and the trust store (import, trust settings, export, delete) needs a
 * real page, so it claims the /tools/digital-ids and /tools/trust-store routes (static paths outrank
 * `tools/:toolId`). Tool metadata: lib/tools/certificates.ts; backend: app/tools/certificates.py.
 */
import { lazy } from 'react'
import type { PluginRoute } from '../../lib/plugins'

const page = () => import('./certificates/CertificatesPage')

export const routes: PluginRoute[] = [
  { path: 'tools/digital-ids', Component: lazy(page) },
  { path: 'tools/trust-store', Component: lazy(page) },
  { path: 'certificates', Component: lazy(page) },
]
