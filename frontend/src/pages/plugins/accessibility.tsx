/**
 * Accessibility plugin: the "Prepare for accessibility" workspace (tags tree, reading order, alt
 * text, tables, artifacts and a PDF/UA checker) on top of app/tools/accessibility_fix.py.
 * It also claims /tools/<id> for the catalog tools whose generic forms cannot express the job
 * (tag tree editing, per-image alt text, table cells); each opens the matching panel.
 * Open a file directly with ?file_id=<id>.
 */
import { lazy } from 'react'
import type { PluginRoute } from '../../lib/plugins'

const page = { Component: lazy(() => import('./accessibility/A11yWorkspace')) }

export const routes: PluginRoute[] = [
  { path: 'accessibility', ...page },
  { path: 'tools/accessibility-workspace', ...page },
  { path: 'tools/a11y-tags', ...page },
  { path: 'tools/a11y-tags-edit', ...page },
  { path: 'tools/a11y-figures', ...page },
  { path: 'tools/a11y-alt-text', ...page },
  { path: 'tools/a11y-table-headers', ...page },
  { path: 'tools/a11y-table-spans', ...page },
]
