/**
 * Action Wizard plugin: /actions, plus /tools/run-action so the catalog card lands on the builder
 * instead of the generic tool form. The page itself is lazy-loaded (one chunk for both routes).
 */
import { lazy } from 'react'
import type { PluginNav, PluginRoute } from '../../lib/plugins'
import { translate } from '../../lib/i18n'

const page = () => import('./actions/ActionsPage')

export const routes: PluginRoute[] = [
  { path: 'actions', Component: lazy(page) },
  { path: 'tools/run-action', Component: lazy(page) },
]

export const nav: PluginNav[] = [{ to: '/actions', get label() { return translate('common.actions') } }]
