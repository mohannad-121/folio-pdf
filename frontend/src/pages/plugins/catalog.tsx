/**
 * Catalog plugin: the "Search library" page (full-text indexes across many PDFs).
 * Also claims /tools/catalog-search so the home card opens this page instead of a generic form
 * (a static segment outranks the dynamic tools/:toolId route).
 */
import { lazy } from 'react'
import type { PluginNav, PluginRoute } from '../../lib/plugins'
import { translate } from '../../lib/i18n'

const page = { Component: lazy(() => import('./catalog/CatalogPage')) }

export const routes: PluginRoute[] = [
  { path: 'catalog', ...page },
  { path: 'tools/catalog-search', ...page },
]

export const nav: PluginNav[] = [{ to: '/catalog', get label() { return translate('catalog.plugin.searchLibrary') }, requiresAuth: false }]
