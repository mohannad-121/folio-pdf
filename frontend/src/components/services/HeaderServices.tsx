/**
 * Header service widgets: the "Install app" control (shown while the browser offers installation;
 * an icon button in the header and a full row in the mobile menu), and the bridge for the desktop
 * app's File > Open from Library… / Save to Library menu items.
 */
import { useEffect } from 'react'
import { useLocation, useNavigate } from 'react-router-dom'
import { MonitorDown } from 'lucide-react'
import { create } from 'zustand'
import { useT } from '../../lib/i18n'
import { desktopBridge } from '../../viewer/desktop'
import { toast, Tooltip } from '../ui'
import { pwa } from './optional'

const PWA = pwa()
// Without the capture plugin there is no install plumbing: an inert store keeps the hooks valid.
const useInstall = PWA?.useInstall ?? create<{ prompt: unknown; installed: boolean }>()(() => ({ prompt: null, installed: false }))

/** Whether the browser currently offers to install the app. */
function useCanInstall(): boolean {
  const prompt = useInstall((s) => s.prompt)
  const installed = useInstall((s) => s.installed)
  return !!PWA && !!prompt && !installed && !PWA.isStandalone() && !PWA.isElectron()
}

function install(t: ReturnType<typeof useT>) {
  void PWA?.promptInstall().then((ok) => ok && toast.success(t('svc.installed')))
}

export function InstallAppButton() {
  const t = useT()
  if (!useCanInstall()) return null
  return (
    <Tooltip label={t('svc.installApp')} side="bottom">
      <button type="button" onClick={() => install(t)} className="grid size-9 place-items-center rounded-lg text-muted transition hover:bg-surface-2 hover:text-fg" aria-label={t('svc.installApp')}>
        <MonitorDown size={18} aria-hidden="true" />
      </button>
    </Tooltip>
  )
}

/** Full-width "Install app" row for the mobile menu. */
export function InstallAppMenuItem({ onDone }: { onDone?: () => void }) {
  const t = useT()
  if (!useCanInstall()) return null
  return (
    <button
      type="button"
      onClick={() => {
        onDone?.()
        install(t)
      }}
      className="flex w-full items-center gap-2 rounded-lg px-3 py-2 text-sm font-medium text-muted hover:bg-surface-2 hover:text-fg"
    >
      <MonitorDown size={16} aria-hidden="true" /> {t('svc.installApp')}
    </button>
  )
}

/** The viewer (any /view route) handles both desktop library commands itself. */
const isViewerPath = (pathname: string) => /^\/view(\/|$)/.test(pathname)

/**
 * Desktop File menu outside the viewer: "Open from Library…" goes to the library; "Save to
 * Library" explains that a document has to be open. Inside the viewer, viewer/services.tsx opens
 * the library picker in a new tab and saves the open document.
 */
export function DesktopLibraryBridge() {
  const navigate = useNavigate()
  const { pathname } = useLocation()
  const t = useT()
  useEffect(() => {
    const bridge = desktopBridge()
    if (!bridge?.onLibrary) return
    return bridge.onLibrary(({ action }) => {
      const inViewer = isViewerPath(pathname)
      if (action === 'open' && !inViewer) navigate('/library')
      else if (action === 'save' && !/^\/view\/[0-9a-f]{32}/.test(pathname)) toast.info(t('svc.desktopSaveHint'))
    })
  }, [navigate, pathname, t])
  return null
}
