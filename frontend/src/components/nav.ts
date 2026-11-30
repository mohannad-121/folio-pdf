/**
 * Primary navigation model. The header keeps a short primary row (Tools, Library, Sign
 * requests, AI Assistant, Pricing) and groups everything else under "More"; the mobile menu
 * mirrors both groups. Entries come from the plugins' `nav` exports (lib/plugins.ts), so a
 * feature that is not installed simply drops out; labels are translated here by route.
 */
import { PLUGIN_NAV } from '../lib/plugins'
import type { MessageKey, TFunction } from '../lib/i18n'

export interface NavEntry {
  to: string
  label: string
}

/** Plugin routes promoted to the primary row, in order. */
const PRIMARY = ['/library', '/esign', '/assistant']
/** Plugin routes in the "More" menu, in order (unknown plugin entries follow them). */
const MORE = ['/actions', '/catalog', '/connectors', '/shared', '/teams', '/capture']

const LABELS: Record<string, MessageKey> = {
  '/library': 'nav.library',
  '/esign': 'nav.signRequests',
  '/assistant': 'nav.assistant',
  '/actions': 'nav.actions',
  '/catalog': 'nav.catalog',
  '/connectors': 'nav.cloud',
  '/shared': 'nav.shared',
  '/teams': 'nav.team',
  '/capture': 'nav.scan',
  '/developers': 'nav.developers',
}

export function buildNav(t: TFunction, opts: { signedIn: boolean; billing: boolean }): { primary: NavEntry[]; more: NavEntry[] } {
  const avail = PLUGIN_NAV.filter((n) => !n.requiresAuth || opts.signedIn)
  const label = (to: string, fallback: string) => (LABELS[to] ? t(LABELS[to]) : fallback)
  const pick = (to: string) => {
    const n = avail.find((x) => x.to === to)
    return n ? { to: n.to, label: label(n.to, n.label) } : null
  }
  const primary: NavEntry[] = [{ to: '/tools', label: t('nav.tools') }, ...PRIMARY.map(pick).filter((n): n is NavEntry => !!n)]
  if (opts.billing) primary.push({ to: '/pricing', label: t('nav.pricing') })
  const known = new Set([...PRIMARY, ...MORE])
  const more: NavEntry[] = [
    ...MORE.map(pick).filter((n): n is NavEntry => !!n),
    ...avail.filter((n) => !known.has(n.to)).map((n) => ({ to: n.to, label: label(n.to, n.label) })),
    { to: '/developers', label: t('nav.developers') },
  ]
  return { primary, more }
}

/** Is `pathname` inside the section `to` points at? */
export function isActivePath(pathname: string, to: string): boolean {
  if (to === '/') return pathname === '/'
  // The catalog filtered by category (/category/:id) is the Tools page too.
  if (to === '/tools' && pathname.startsWith('/category/')) return true
  return pathname === to || pathname.startsWith(`${to}/`)
}
