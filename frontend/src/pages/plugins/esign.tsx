/**
 * E-sign plugin (Acrobat Sign): agreements dashboard, composer, agreement detail, templates,
 * workflows, branding, bulk send and web forms inside the Layout, plus the public recipient pages /sign/:token and
 * /form/:token (bare). Also claims the /tools/esign-* cards. Everything heavy is lazy-loaded.
 */
import { lazy } from 'react'
import type { PluginNav, PluginRoute } from '../../lib/plugins'
import { translate } from '../../lib/i18n'

const Dashboard = lazy(() => import('./esign/Dashboard'))
const Composer = lazy(() => import('./esign/Composer'))
const TemplateComposer = lazy(() => import('./esign/TemplateComposer'))
const Detail = lazy(() => import('./esign/AgreementDetail'))
const Templates = lazy(() => import('./esign/Templates'))
const Bulk = lazy(() => import('./esign/Bulk'))
const WebForms = lazy(() => import('./esign/WebForms'))
const Workflows = lazy(() => import('./esign/Workflows'))
const Branding = lazy(() => import('./esign/BrandingPanel'))
const SignPage = lazy(() => import('./esign/SignPage'))
const FormPage = lazy(() => import('./esign/FormPage'))

export const routes: PluginRoute[] = [
  { path: 'esign', Component: Dashboard },
  { path: 'esign/new', Component: Composer },
  { path: 'esign/templates', Component: Templates },
  { path: 'esign/templates/new', Component: TemplateComposer },
  { path: 'esign/templates/:templateId/edit', Component: TemplateComposer },
  { path: 'esign/bulk', Component: Bulk },
  { path: 'esign/webforms', Component: WebForms },
  { path: 'esign/workflows', Component: Workflows },
  { path: 'esign/branding', Component: Branding },
  { path: 'esign/:id/edit', Component: Composer },
  { path: 'esign/:id', Component: Detail },
  { path: 'tools/esign-send', Component: Composer },
  { path: 'tools/esign-templates', Component: Templates },
  { path: 'tools/esign-bulk', Component: Bulk },
  { path: 'tools/esign-webforms', Component: WebForms },
  { path: 'sign/:token', Component: SignPage, bare: true },
  { path: 'form/:token', Component: FormPage, bare: true },
]

export const nav: PluginNav[] = [{ to: '/esign', get label() { return translate('common.signRequests') }, requiresAuth: true }]
