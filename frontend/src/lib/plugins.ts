/**
 * Page plugins. A feature adds full pages (not tool forms) by creating
 * `pages/plugins/<feature>.tsx` that exports:
 *
 *   export const routes: PluginRoute[]   // mounted inside the main Layout
 *   export const nav?: PluginNav[]       // optional primary-nav entries
 *
 * Keep the module itself light: lazy-load heavy page components with React.lazy inside it.
 */
import type { ComponentType } from 'react'

export interface PluginRoute {
  /** Route path relative to the site root, e.g. 'share/:token' or 'library'. */
  path: string
  Component: ComponentType
  /** Render outside the main Layout (no header/footer), e.g. public embed pages. */
  bare?: boolean
}

export interface PluginNav {
  to: string
  label: string
  /** Only show when the user is signed in. */
  requiresAuth?: boolean
}

const MODULES = import.meta.glob<{ routes?: PluginRoute[]; nav?: PluginNav[] }>('../pages/plugins/*.tsx', { eager: true })

export const PLUGIN_ROUTES: PluginRoute[] = Object.values(MODULES).flatMap((m) => m.routes ?? [])
export const PLUGIN_NAV: PluginNav[] = Object.values(MODULES).flatMap((m) => m.nav ?? [])
