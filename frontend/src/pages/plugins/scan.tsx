/**
 * Scan plugin pages. Enhance Scans (live before/after preview), Add Scanned Pages (a target PDF
 * plus any number of scans) and Correct Recognized Text (click-to-edit OCR words on the page
 * image) need more than the generic options form, so they
 * claim their /tools/<id> routes: React Router ranks these static paths above `tools/:toolId`.
 * Tool metadata lives in lib/tools/scan.ts; the backend is app/tools/scan.py.
 */
import { lazy } from 'react'
import type { PluginRoute } from '../../lib/plugins'

export const routes: PluginRoute[] = [
  { path: 'tools/enhance-scan', Component: lazy(() => import('./scan/EnhancePage')) },
  { path: 'tools/fix-ocr-text', Component: lazy(() => import('./scan/OcrFixPage')) },
  { path: 'tools/append-scan', Component: lazy(() => import('./scan/AppendPage')) },
]
