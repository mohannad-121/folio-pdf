/**
 * Teams plugin: the admin console (/teams), the invitation accept page (/teams/join/:token) and the
 * SSO sign-in page (/sso). /tools/team-admin lets the catalog card land on the console.
 */
import { lazy } from 'react'
import type { PluginNav, PluginRoute } from '../../lib/plugins'
import { translate } from '../../lib/i18n'

const console_ = { Component: lazy(() => import('./teams/TeamsPage')) }

export const routes: PluginRoute[] = [
  { path: 'teams', ...console_ },
  { path: 'tools/team-admin', ...console_ },
  { path: 'teams/join/:token', Component: lazy(() => import('./teams/JoinPage')) },
  { path: 'sso', Component: lazy(() => import('./teams/SsoPage')) },
]

export const nav: PluginNav[] = [{ to: '/teams', get label() { return translate('teams.plugin.team') }, requiresAuth: true }]
