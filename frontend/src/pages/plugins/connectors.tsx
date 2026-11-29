/**
 * Cloud storage connectors plugin: the /connectors page (Google Drive, Dropbox, OneDrive/SharePoint,
 * Box) and the landing pages for the "Import from Cloud" / "Save to Cloud" tool cards.
 * The reusable picker dialog lives in ./connectors/CloudPicker (lazy-load it where it is mounted).
 */
import { lazy } from 'react'
import type { PluginNav, PluginRoute } from '../../lib/plugins'
import { translate } from '../../lib/i18n'

const page = { Component: lazy(() => import('./connectors/ConnectorsPage')) }

export const routes: PluginRoute[] = [
  { path: 'connectors', ...page },
  { path: 'tools/cloud-import', ...page },
  { path: 'tools/cloud-export', ...page },
]

export const nav: PluginNav[] = [{ to: '/connectors', get label() { return translate('connectors.plugin.cloudStorage') }, requiresAuth: false }]
