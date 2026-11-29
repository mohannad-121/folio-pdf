/**
 * Mobile & installable app plugin (Acrobat mobile / Adobe Scan parity).
 *
 * - /capture, /tools/camera-scan, /tools/business-card: full-screen camera scanner (bare routes).
 * - /capture/received: landing page for files shared into, or opened with, the installed app.
 * Backend: app/tools/capture.py. PWA assets: public/manifest.webmanifest, public/sw.js.
 * Importing ./capture/pwa here (eagerly, it is tiny) captures `beforeinstallprompt` and the File
 * Handling API's launchQueue as early as possible.
 */
import { lazy } from 'react'
import type { PluginNav, PluginRoute } from '../../lib/plugins'
import './capture/pwa'
import { translate } from '../../lib/i18n'

const CapturePage = lazy(() => import('./capture/CapturePage'))

export const routes: PluginRoute[] = [
  { path: 'capture', Component: CapturePage, bare: true },
  { path: 'tools/camera-scan', Component: CapturePage, bare: true },
  { path: 'tools/business-card', Component: CapturePage, bare: true },
  { path: 'capture/received', Component: lazy(() => import('./capture/ReceivedPage')) },
]

export const nav: PluginNav[] = [{ to: '/capture', get label() { return translate('capture.plugin.scan') }, requiresAuth: false }]
