/**
 * App-wide PWA surface. Mount once (in Layout): `<UpdateToast />`.
 *
 * - "Update available": a new service worker is waiting; Reload posts SKIP_WAITING and reloads
 *   once the new worker takes control.
 * - An "Offline" pill while the browser reports no connection.
 * - A one-time, dismissible "Install AM PDF Editor" card when the browser offers installation (and an
 *   "Add to Home Screen" hint on iOS Safari, which has no install prompt).
 */
import { useEffect, useRef, useState } from 'react'
import { useLocation } from 'react-router-dom'
import { MonitorDown, RefreshCw, Smartphone, WifiOff, X } from 'lucide-react'
import { Button } from '../../../components/ui'
import { isElectron, isIos, isStandalone, promptInstall, useInstall } from './pwa'
import { useT } from '../../../lib/i18n'

const DISMISS_KEY = 'folio.pwa.install-dismissed'

function readDismissed(): boolean {
  try {
    const v = localStorage.getItem(DISMISS_KEY)
    return !!v && Date.now() - Number(v) < 30 * 86_400_000
  } catch {
    return false
  }
}

function writeDismissed() {
  try {
    localStorage.setItem(DISMISS_KEY, String(Date.now()))
  } catch {
    /* private mode */
  }
}

function useServiceWorkerUpdate() {
  const [waiting, setWaiting] = useState<ServiceWorker | null>(null)
  const reloading = useRef(false)

  useEffect(() => {
    if (!('serviceWorker' in navigator) || isElectron()) return
    let reg: ServiceWorkerRegistration | null = null
    let timer: number | undefined

    const track = (r: ServiceWorkerRegistration) => {
      if (reg === r) return
      reg = r
      if (r.waiting && navigator.serviceWorker.controller) setWaiting(r.waiting)
      r.addEventListener('updatefound', () => {
        const sw = r.installing
        if (!sw) return
        sw.addEventListener('statechange', () => {
          // "installed" with an existing controller = an update (not the first install)
          if (sw.state === 'installed' && navigator.serviceWorker.controller) setWaiting(sw)
        })
      })
      // Check for updates every 30 minutes and whenever the app comes back to the foreground.
      timer = window.setInterval(() => void r.update().catch(() => undefined), 30 * 60_000)
    }

    const fromWindow = (window as unknown as { __folioSW?: ServiceWorkerRegistration }).__folioSW
    if (fromWindow) track(fromWindow)
    else void navigator.serviceWorker.getRegistration().then((r) => r && track(r))
    const onRegistered = (e: Event) => track((e as CustomEvent<ServiceWorkerRegistration>).detail)
    const onVisible = () => {
      if (document.visibilityState === 'visible') void reg?.update().catch(() => undefined)
    }
    const onControllerChange = () => {
      if (!reloading.current) return
      window.location.reload()
    }
    window.addEventListener('folio:sw-registered', onRegistered)
    document.addEventListener('visibilitychange', onVisible)
    navigator.serviceWorker.addEventListener('controllerchange', onControllerChange)
    return () => {
      window.removeEventListener('folio:sw-registered', onRegistered)
      document.removeEventListener('visibilitychange', onVisible)
      navigator.serviceWorker.removeEventListener('controllerchange', onControllerChange)
      if (timer) window.clearInterval(timer)
    }
  }, [])

  const apply = () => {
    if (!waiting) return
    reloading.current = true
    waiting.postMessage({ type: 'SKIP_WAITING' })
    // Fallback if controllerchange never fires (e.g. the worker was already activated elsewhere).
    window.setTimeout(() => window.location.reload(), 3000)
  }
  return { waiting, apply, dismiss: () => setWaiting(null) }
}

function useOnline() {
  const [online, setOnline] = useState(() => (typeof navigator === 'undefined' ? true : navigator.onLine))
  useEffect(() => {
    const on = () => setOnline(true)
    const off = () => setOnline(false)
    window.addEventListener('online', on)
    window.addEventListener('offline', off)
    return () => {
      window.removeEventListener('online', on)
      window.removeEventListener('offline', off)
    }
  }, [])
  return online
}

const card =
  'pointer-events-auto flex w-full max-w-md items-start gap-3 rounded-2xl border border-border bg-surface p-4 text-fg shadow-xl'

/** Compact install button for headers / menus; renders nothing when installation is not offered. */
export function InstallButton({ className }: { className?: string }) {
  const tr = useT()
  const prompt = useInstall((s) => s.prompt)
  if (!prompt || isStandalone()) return null
  return (
    <Button size="sm" variant="secondary" className={className} leftIcon={<MonitorDown aria-hidden="true" />} onClick={() => void promptInstall()}>
      {tr('capture.updateToast.installApp')}
    </Button>
  )
}

export default function UpdateToast() {
  const tr = useT()
  const { waiting, apply, dismiss } = useServiceWorkerUpdate()
  const online = useOnline()
  const prompt = useInstall((s) => s.prompt)
  const [installDismissed, setInstallDismissed] = useState(readDismissed)
  const [iosHint, setIosHint] = useState(false)

  useEffect(() => {
    // iOS Safari never fires beforeinstallprompt: offer the manual hint on small screens instead.
    if (isIos() && !isStandalone() && !readDismissed() && window.matchMedia('(max-width: 768px)').matches) {
      const t = window.setTimeout(() => setIosHint(true), 20_000)
      return () => window.clearTimeout(t)
    }
  }, [])

  // Never while a document is open: the card would cover the viewer's tools panel.
  const inViewer = useLocation().pathname.startsWith('/view')
  const showInstall = !inViewer && !waiting && !installDismissed && !isStandalone() && !isElectron() && (!!prompt || iosHint)
  const closeInstall = () => {
    writeDismissed()
    setInstallDismissed(true)
  }

  return (
    <div
      className="above-tabbar pointer-events-none fixed inset-x-0 bottom-0 z-[105] flex flex-col items-center gap-2 px-4 pb-[max(1rem,env(safe-area-inset-bottom))] sm:items-start sm:pl-[max(1rem,env(safe-area-inset-left))]"
      aria-live="polite"
    >
      {!online && (
        <div role="status" className="pointer-events-auto inline-flex items-center gap-2 rounded-full border border-border bg-surface px-3 py-1.5 text-sm text-fg shadow-lg">
          <WifiOff className="size-4 text-amber-600 dark:text-amber-400" aria-hidden="true" />
          {tr('capture.updateToast.youAreOfflineToolsNeed')}
        </div>
      )}
      {waiting && (
        <div role="alert" className={card}>
          <RefreshCw className="mt-0.5 size-5 shrink-0 text-brand-600 dark:text-brand-300" aria-hidden="true" />
          <div className="min-w-0 flex-1">
            <p className="font-semibold">{tr('capture.updateToast.updateAvailable')}</p>
            <p className="text-sm text-muted">{tr('capture.updateToast.aNewVersionOfFolio')}</p>
            <div className="mt-3 flex gap-2">
              <Button size="sm" onClick={apply}>
                {tr('common.reload')}
              </Button>
              <Button size="sm" variant="ghost" onClick={dismiss}>
                {tr('capture.updateToast.later')}
              </Button>
            </div>
          </div>
        </div>
      )}
      {showInstall && (
        <div role="dialog" aria-label={tr('capture.updateToast.installFolio')} className={card}>
          <Smartphone className="mt-0.5 size-5 shrink-0 text-brand-600 dark:text-brand-300" aria-hidden="true" />
          <div className="min-w-0 flex-1">
            <p className="font-semibold">{tr('capture.updateToast.installFolio')}</p>
            {prompt ? (
              <p className="text-sm text-muted">{tr('capture.updateToast.openPdfsAndScanDocuments')}</p>
            ) : (
              <p className="text-sm text-muted">
                {tr('capture.updateToast.tapTheShareButtonIn')} <span className="font-medium text-fg">{tr('capture.updateToast.addToHomeScreen')}</span>.
              </p>
            )}
            {prompt && (
              <div className="mt-3 flex gap-2">
                <Button
                  size="sm"
                  leftIcon={<MonitorDown aria-hidden="true" />}
                  onClick={() => {
                    void promptInstall().then((ok) => ok || closeInstall())
                  }}
                >
                  {tr('capture.updateToast.install')}
                </Button>
                <Button size="sm" variant="ghost" onClick={closeInstall}>
                  {tr('capture.updateToast.notNow')}
                </Button>
              </div>
            )}
          </div>
          <button
            type="button"
            onClick={closeInstall}
            className="-m-1 rounded-lg p-1 text-muted hover:bg-surface-2 hover:text-fg focus-visible:outline-2 focus-visible:outline-brand-500"
            aria-label={tr('common.dismiss')}
          >
            <X className="size-4" aria-hidden="true" />
          </button>
        </div>
      )}
    </div>
  )
}
