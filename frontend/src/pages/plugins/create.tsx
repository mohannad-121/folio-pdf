/**
 * Create feature pages. Blank PDF, Clipboard to PDF and PDF Templates need no upload, so they
 * replace the generic tool form: React Router ranks these static `tools/<id>` paths above the
 * catalog's dynamic `tools/:toolId` route. Tool metadata lives in lib/tools/create.ts.
 */
import { lazy } from 'react'
import type { PluginRoute } from '../../lib/plugins'

export const routes: PluginRoute[] = [
  { path: 'tools/blank-pdf', Component: lazy(() => import('./create/BlankPdfPage')) },
  { path: 'tools/clipboard-to-pdf', Component: lazy(() => import('./create/ClipboardPage')) },
  { path: 'tools/pdf-templates', Component: lazy(() => import('./create/TemplatesPage')) },
]
