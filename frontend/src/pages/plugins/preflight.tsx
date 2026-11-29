/**
 * Preflight plugin pages. Saved custom preflight profiles need a builder (pick checks, set
 * severities and limits), which the generic options form cannot express, so the
 * `preflight-profiles` tool claims its /tools/<id> route. Tool metadata lives in
 * lib/tools/preflight.ts; the backend is app/tools/preflight.py.
 */
import { lazy } from 'react'
import type { PluginRoute } from '../../lib/plugins'

export const routes: PluginRoute[] = [{ path: 'tools/preflight-profiles', Component: lazy(() => import('./preflight/ProfilesPage')) }]
