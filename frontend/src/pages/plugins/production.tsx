/**
 * Print production plugin pages. Output Preview composites the separation plates on a canvas
 * (plate toggles, ink readout, rich-black and total-ink warnings, colour-space object filters,
 * trim/bleed overlays), Flattener Preview highlights what transparency flattening will touch and
 * applies a preset, and Trap Presets manages the stored presets next to the assign form. They need
 * more than the generic options form, so they claim their /tools/<id> routes (React Router ranks
 * these static paths above `tools/:toolId`). Tool metadata lives in lib/tools/production.ts; the
 * backend is app/tools/production.py.
 */
import { lazy } from 'react'
import type { PluginRoute } from '../../lib/plugins'

export const routes: PluginRoute[] = [
  { path: 'tools/output-preview', Component: lazy(() => import('./production/OutputPreviewPage')) },
  { path: 'tools/trap-presets', Component: lazy(() => import('./production/TrapPresetsPage')) },
  { path: 'tools/flattener-preview', Component: lazy(() => import('./production/FlattenerPreviewPage')) },
]
