/**
 * PDF Optimizer page (Acrobat's PDF Optimizer dialog as a page). The `pdf-optimizer` tool card lands
 * here by claiming its /tools/<id> route (static routes outrank tools/:toolId); /optimizer is a short
 * link. Tool metadata lives in lib/tools/optimizer.ts; the backend is app/tools/optimizer.py.
 */
import { lazy } from 'react'
import type { PluginRoute } from '../../lib/plugins'

export const routes: PluginRoute[] = [
  { path: 'optimizer', Component: lazy(() => import('./optimizer/OptimizerPage')) },
  { path: 'tools/pdf-optimizer', Component: lazy(() => import('./optimizer/OptimizerPage')) },
]
