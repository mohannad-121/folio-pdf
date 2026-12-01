/**
 * App-wide part of "never lose edits" (mounted once in Layout):
 *  - starts draft autosave as soon as the viewer is used;
 *  - leaving the viewer with unsaved changes keeps them as drafts and shows
 *    "Saved as draft · Continue editing";
 *  - closing or reloading the page writes drafts first and asks the browser to confirm
 *    (the desktop app asks natively instead, see desktop/src/main.js);
 *  - the "unsaved draft of this file" prompt in the viewer, and on desktop a restore prompt at
 *    launch.
 */
import { lazy, Suspense, useEffect, useRef, useState } from 'react'
import { useLocation, useNavigate } from 'react-router-dom'
import { AnimatePresence, motion, useReducedMotion } from 'motion/react'
import { FilePen, X } from 'lucide-react'
import { useLang } from '../../lib/i18n'
import { useDrafts } from '../../lib/drafts/store'
import { desktopBridge } from '../../viewer/desktop'
import { relativeTime } from '../services/relativeTime'
import { Button, Dialog } from '../ui'
import { useD, useDraftActions } from './useDraftActions'

type ViewerDrafts = typeof import('../../viewer/drafts')
let api: ViewerDrafts | null = null
const loadApi = () =>
  import('../../viewer/drafts').then((m) => {
    api = m
    return m
  })

const RestorePrompt = lazy(() => import('./RestorePrompt'))
const LAUNCH_KEY = 'folio.drafts.launchPrompted'

export default function DraftsHost() {
  const { pathname } = useLocation()
  const isViewer = pathname === '/view' || pathname.startsWith('/view/')
  const prev = useRef(pathname)
  const navigate = useNavigate()

  useEffect(() => {
    void useDrafts.getState().refresh()
  }, [])

  // Autosave runs from the first time the viewer is opened (the module comes with the viewer).
  const navRef = useRef(navigate)
  useEffect(() => {
    navRef.current = navigate
  }, [navigate])
  useEffect(() => {
    if (!isViewer) return
    void loadApi().then((m) => {
      m.startDraftAutosave()
      m.setDraftNavigator((p) => navRef.current(p))
    })
  }, [isViewer])

  // Left the viewer through the header, a link, Home...: keep the work and offer the way back.
  useEffect(() => {
    const was = prev.current
    prev.current = pathname
    const wasViewer = was === '/view' || was.startsWith('/view/')
    if (wasViewer && !isViewer && api) void api.leaveViewer()
    if (isViewer) useDrafts.getState().hideToast()
  }, [pathname, isViewer])

  // Closing / reloading the page: write drafts now; the browser asks before dropping the page.
  useEffect(() => {
    const flush = () => void api?.flushDrafts()
    const onBefore = (e: BeforeUnloadEvent) => {
      if (!api) return
      flush()
      // The desktop app shows its own Save / Keep as draft / Discard dialog.
      if (api.dirtyFileIds().length && !desktopBridge()) e.preventDefault()
    }
    const onVisibility = () => {
      if (document.visibilityState === 'hidden') flush()
    }
    window.addEventListener('beforeunload', onBefore)
    window.addEventListener('pagehide', flush)
    document.addEventListener('visibilitychange', onVisibility)
    return () => {
      window.removeEventListener('beforeunload', onBefore)
      window.removeEventListener('pagehide', flush)
      document.removeEventListener('visibilitychange', onVisibility)
    }
  }, [])

  return (
    <>
      <DraftToast />
      {isViewer && (
        <Suspense fallback={null}>
          <RestorePrompt />
        </Suspense>
      )}
      {!isViewer && desktopBridge() && <LaunchRestore />}
    </>
  )
}

/** "Saved as draft · Continue editing", after leaving the viewer with unsaved changes. */
function DraftToast() {
  const d = useD()
  const toast = useDrafts((s) => s.toast)
  const hide = useDrafts((s) => s.hideToast)
  const navigate = useNavigate()
  const reduce = useReducedMotion()

  useEffect(() => {
    if (!toast) return
    const t = window.setTimeout(hide, 20000)
    return () => window.clearTimeout(t)
  }, [toast, hide])

  return (
    <div className="above-tabbar pointer-events-none fixed inset-x-0 bottom-0 z-[105] flex justify-center p-4 sm:justify-start" aria-live="polite">
      <AnimatePresence>
        {toast && (
          <motion.div
            key={toast.nonce}
            role="status"
            initial={reduce ? false : { opacity: 0, y: 16 }}
            animate={{ opacity: 1, y: 0 }}
            exit={reduce ? { opacity: 0 } : { opacity: 0, y: 16 }}
            transition={{ duration: 0.18 }}
            className="pointer-events-auto flex w-full max-w-md items-start gap-3 rounded-xl border border-amber-300/70 bg-surface/95 p-3 shadow-lift backdrop-blur-md dark:border-amber-700/60"
          >
            <span className="grid size-9 shrink-0 place-items-center rounded-lg bg-amber-100 text-amber-700 dark:bg-amber-900/50 dark:text-amber-200">
              <FilePen size={18} aria-hidden="true" />
            </span>
            <div className="min-w-0 flex-1 text-sm">
              <div className="font-semibold text-fg">{d('drafts.savedAsDraft', 'Saved as draft')}</div>
              <div className="mt-0.5 text-xs text-muted wrap-break-word">
                {toast.count > 1
                  ? d('drafts.savedMany', '“{name}” and {more} other document(s) have unsaved changes. They are kept on this device.', { name: toast.name, more: toast.count - 1 })
                  : d('drafts.savedOne', '“{name}” has unsaved changes. They are kept on this device.', { name: toast.name })}
              </div>
              <div className="mt-2 flex flex-wrap gap-2">
                <Button
                  size="xs"
                  autoFocus
                  onClick={() => {
                    hide()
                    navigate(`/view/${toast.fileId}`)
                  }}
                >
                  {d('drafts.continue', 'Continue editing')}
                </Button>
                <Button size="xs" variant="ghost" onClick={hide}>
                  {d('drafts.later', 'Later')}
                </Button>
              </div>
            </div>
            <button type="button" onClick={hide} className="rounded-md p-1 text-muted-2 transition hover:bg-surface-2 hover:text-fg" aria-label={d('drafts.dismiss', 'Dismiss')}>
              <X size={14} />
            </button>
          </motion.div>
        )}
      </AnimatePresence>
    </div>
  )
}

/** Desktop: on the first page after launching, offer the drafts left by the last session. */
function LaunchRestore() {
  const d = useD()
  const lang = useLang((s) => s.lang)
  const loaded = useDrafts((s) => s.loaded)
  const drafts = useDrafts((s) => s.drafts)
  const attached = useDrafts((s) => s.attached)
  const { open, busy } = useDraftActions()
  // Asked once per app session (the decision is taken on the first mount).
  const [firstLaunch] = useState(() => {
    try {
      const asked = sessionStorage.getItem(LAUNCH_KEY) === '1'
      sessionStorage.setItem(LAUNCH_KEY, '1')
      return !asked
    } catch {
      return true
    }
  })
  const [closed, setClosed] = useState(false)
  const show = firstLaunch && loaded && !closed && !Object.keys(attached).length
  const setShow = (v: boolean) => setClosed(!v)

  const list = drafts.slice(0, 5)
  return (
    <Dialog open={show && list.length > 0} onClose={() => setShow(false)} size="sm" title={d('drafts.launchTitle', 'Restore unsaved work?')} description={d('drafts.launchDesc', 'AM PDF Editor kept these documents as drafts when it was last closed.')}>
      <ul className="space-y-2">
        {list.map((x) => (
          <li key={x.id} className="flex items-center gap-3 rounded-lg border border-border p-2.5">
            <span className="grid size-8 shrink-0 place-items-center rounded-lg bg-amber-100 text-amber-700 dark:bg-amber-900/50 dark:text-amber-200">
              <FilePen size={15} aria-hidden="true" />
            </span>
            <span className="min-w-0 flex-1">
              <span className="block truncate text-sm font-medium text-fg">{x.name}</span>
              <span className="block truncate text-xs text-muted">{d('drafts.meta', 'Edited {when} · {n} change(s)', { when: relativeTime(new Date(x.updatedAt).toISOString(), lang), n: x.changes })}</span>
            </span>
            <Button
              size="xs"
              loading={busy === x.id}
              onClick={() => {
                setShow(false)
                void open(x.id)
              }}
            >
              {d('drafts.restore', 'Restore')}
            </Button>
          </li>
        ))}
      </ul>
      {drafts.length > list.length && (
        <p className="mt-3 text-xs text-muted">
          {d('drafts.launchMore', 'And {n} more. Find every draft under Continue editing in the header.', { n: drafts.length - list.length })}
        </p>
      )}
      <div className="mt-4 flex justify-end">
        <Button variant="secondary" size="sm" onClick={() => setShow(false)}>
          {d('drafts.later', 'Later')}
        </Button>
      </div>
    </Dialog>
  )
}
