/**
 * Security policies and redaction codes (backend: app/tools/policies.py).
 * Management needs real pages, so this claims the policy / code-set routes and the tool cards
 * whose generic option form is inadequate (static paths outrank `tools/:toolId`):
 *   apply-security-policy (pick a saved policy), encryption-report (report viewer),
 *   redaction-codes (search + per-hit codes + preview workspace).
 */
import { lazy } from 'react'
import type { PluginNav, PluginRoute } from '../../lib/plugins'

const policies = { Component: lazy(() => import('./policies/SecurityPoliciesPage')) }
const redaction = { Component: lazy(() => import('./policies/RedactionPage')) }

export const routes: PluginRoute[] = [
  { path: 'security-policies', ...policies },
  { path: 'tools/security-policies', ...policies },
  { path: 'tools/apply-security-policy', ...policies },
  { path: 'tools/encryption-report', ...policies },
  { path: 'redaction-codes', ...redaction },
  { path: 'tools/redaction-codes', ...redaction },
  { path: 'tools/redaction-code-sets', ...redaction },
]

export const nav: PluginNav[] = []
