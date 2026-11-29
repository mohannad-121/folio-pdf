/**
 * Fonts plugin: the downloadable font library page (/fonts). Also claims /tools/fonts so the
 * catalog card opens this page (a static segment outranks the dynamic tools/:toolId route).
 */
import { lazy } from 'react'
import type { PluginNav, PluginRoute } from '../../lib/plugins'
import { translate } from '../../lib/i18n'

const page = { Component: lazy(() => import('./fonts/FontsPage')) }

export const routes: PluginRoute[] = [
  { path: 'fonts', ...page },
  { path: 'tools/fonts', ...page },
]

export const nav: PluginNav[] = [{ to: '/fonts', get label() { return translate('common.fonts') }, requiresAuth: false }]
