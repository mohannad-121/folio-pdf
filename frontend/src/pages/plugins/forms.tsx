/**
 * Form distribution plugin: the owner's "Distributed forms" tracker (/forms, also
 * /tools/form-distribution for the catalog card) and the public fill page (/f/:token, bare).
 */
import { lazy } from 'react'
import type { PluginNav, PluginRoute } from '../../lib/plugins'
import { translate } from '../../lib/i18n'

const tracker = { Component: lazy(() => import('./forms/DistributionsPage')) }

export const routes: PluginRoute[] = [
  { path: 'forms', ...tracker },
  { path: 'tools/form-distribution', ...tracker },
  { path: 'f/:token', Component: lazy(() => import('./forms/FillPage')), bare: true },
]

export const nav: PluginNav[] = [{ to: '/forms', get label() { return translate('common.forms') }, requiresAuth: false }]
