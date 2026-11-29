/**
 * Compare plugin: the visual "Compare Files" workspace (side-by-side, overlay and swipe views with
 * change overlays) on top of /api/comparison. Also claims /tools/compare-pro so the catalog card
 * lands here instead of the generic tool form (a static segment outranks tools/:toolId).
 */
import { lazy } from 'react'
import type { PluginNav, PluginRoute } from '../../lib/plugins'

const page = { Component: lazy(() => import('./compare/ComparePage')) }

export const routes: PluginRoute[] = [
  { path: 'compare', ...page },
  { path: 'tools/compare-pro', ...page },
]

export const nav: PluginNav[] = []
