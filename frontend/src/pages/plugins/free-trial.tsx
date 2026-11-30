/**
 * /free-trial: the hosted website's one-PDF free trial for signed-out visitors (backend/app/trial.py)
 * and the privacy note on how it is limited (#device-identifier). A refused download link lands
 * here with ?state=used.
 */
import { lazy } from 'react'
import type { PluginRoute } from '../../lib/plugins'

export const routes: PluginRoute[] = [{ path: 'free-trial', Component: lazy(() => import('./free-trial/FreeTrialPage')) }]
