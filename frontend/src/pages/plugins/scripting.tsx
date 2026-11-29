/**
 * Scripting plugin: the JavaScript editor page. Also claims /tools/javascript-editor so its
 * catalog card opens this page, and /tools/javascript for the viewer's "Edit JavaScript" link.
 */
import { lazy } from 'react'
import type { PluginRoute } from '../../lib/plugins'

const page = { Component: lazy(() => import('./scripting/ScriptEditorPage')) }

export const routes: PluginRoute[] = [
  { path: 'scripting', ...page },
  { path: 'tools/javascript', ...page },
  { path: 'tools/javascript-editor', ...page },
]
