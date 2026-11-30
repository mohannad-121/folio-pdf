/**
 * Plans in the desktop app.
 *
 * The desktop app runs a local engine that takes its plan from the user's AM PDF Editor account:
 * `/api/auth/me` carries a `desktop` block there (absent on the website and on self-hosted
 * servers). Checkout, the billing portal and team management cannot run inside the local
 * 127.0.0.1 origin, so they open the website in the system browser; when the window regains focus
 * (or the user clicks "Refresh plan") the engine asks the hosted server again.
 */
import { sendJson } from './api'
import { useAuth, type Me } from './auth'
import { desktopBridge } from '../viewer/desktop'
import { toast } from '../components/ui/Toaster'
import { translate } from './i18n'

export interface DesktopPlanStatus {
  /** The website (pricing, checkout, account). */
  web_url: string
  /** A signed plan for the signed-in account is in use. */
  verified: boolean
  checked_at: string | null
  /** The signed plan stays valid offline until then. */
  expires_at: string | null
  last_error: 'offline' | 'rejected' | 'invalid' | null
  /** The app ships the key that verifies plans. */
  configured: boolean
}

/** The desktop plan block, or null on the website / self-hosted servers. */
export function desktopPlan(me: Me | null = useAuth.getState().me): DesktopPlanStatus | null {
  return me?.desktop ?? null
}

export function useDesktopPlan(): DesktopPlanStatus | null {
  return useAuth((s) => s.me?.desktop ?? null)
}

/** Absolute URL on the website for `path` (e.g. `/pricing?plan=pro`). */
export function hostedUrl(path: string, me: Me | null = useAuth.getState().me): string | null {
  const base = desktopPlan(me)?.web_url
  if (!base) return null
  return `${base.replace(/\/+$/, '')}${path.startsWith('/') ? path : `/${path}`}`
}

/** Open `path` on the website in the system browser. Returns false when not in the desktop app. */
export function openHosted(path: string): boolean {
  const url = hostedUrl(path)
  if (!url) return false
  const bridge = desktopBridge()
  if (bridge) void bridge.openExternal(url)
  else window.open(url, '_blank', 'noopener')
  toast.info(translate('desktopPlan.openedInBrowser'), translate('desktopPlan.openedInBrowserHint'))
  return true
}

let lastRefresh = 0

/** Ask the engine to re-check the plan with the hosted server now. */
export async function refreshDesktopPlan({ quiet = false } = {}): Promise<Me | null> {
  if (!desktopPlan()) return null
  if (!useAuth.getState().me?.user) {
    return useAuth.getState().refresh()
  }
  lastRefresh = Date.now()
  try {
    const me = await sendJson<Me>('POST', '/api/auth/entitlement/refresh')
    useAuth.getState().setMe(me)
    if (!quiet) {
      if (me.desktop?.last_error) toast.error(translate('desktopPlan.refreshFailed'), planProblem(me) ?? undefined)
      else toast.success(translate('desktopPlan.refreshed'))
    }
    return me
  } catch (e) {
    if (!quiet) toast.error(translate('desktopPlan.refreshFailed'), e instanceof Error ? e.message : String(e))
    return null
  }
}

/** Window focus (e.g. back from checkout in the browser): re-check, at most every 15 seconds. */
export function refreshDesktopPlanOnFocus(): void {
  if (!desktopPlan() || Date.now() - lastRefresh < 15_000) return
  void refreshDesktopPlan({ quiet: true })
}

/** Sign-out: drop the engine's cached plan for this account (best effort, needs the session). */
export async function forgetDesktopPlan(): Promise<void> {
  if (!desktopPlan() || !useAuth.getState().me?.user) return
  await sendJson('DELETE', '/api/auth/entitlement').catch(() => undefined)
}

/** A short explanation when the plan could not be checked, else null. */
export function planProblem(me: Me | null): string | null {
  const d = me?.desktop
  if (!d || !me?.user || !d.last_error) return null
  if (d.last_error === 'rejected') return translate('desktopPlan.rejected')
  if (d.verified && d.expires_at) return translate('desktopPlan.offline', { date: new Date(d.expires_at).toLocaleDateString() })
  return translate('desktopPlan.offlineNoPlan')
}
