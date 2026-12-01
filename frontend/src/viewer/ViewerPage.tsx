import clsx from 'clsx'
import { AlertTriangle, CheckCircle2, CloudDownload, Combine, FileUp, Globe, Info, Library, Lock, X, XCircle } from 'lucide-react'
import { lazy, Suspense, useCallback, useEffect, useLayoutEffect, useMemo, useState, useSyncExternalStore } from 'react'
import { useDropzone } from 'react-dropzone'
import { Link, useLocation, useNavigate, useParams, useSearchParams } from 'react-router-dom'
import { downloadUrl, getPdfInfo, runTool, uploadFiles, ApiError } from '../lib/api'
import { isDirty } from '../lib/drafts/core'
import { d } from '../lib/drafts/store'
import { useT } from '../lib/i18n'
import { handleGatingError } from '../lib/upgrade'
import TrialBanner from '../components/TrialBanner'
import { addFormFields, applyEdits, fetchPdfBytes, getAnnotations, getFormFields, getLinks, getImages, normaliseUrlInput } from './api'
import { documentFingerprint, fullScreenAsked, loadBookmarks, loadGuides, normaliseBookmarks, pageMapAfterSave, rememberFullScreenAsked, saveBookmarks, saveGuides } from './bookmarks'
import { BookmarkDialog } from './components/BookmarksPanel'
import CustomizeToolbarDialog from './components/CustomizeToolbarDialog'
import DocumentView from './components/DocumentView'
import EmbedDialog from './components/EmbedDialog'
import InfoDialog from './components/InfoDialog'
import { CalibrateDialog } from './components/MeasurementsPanel'
import OpenUrlDialog from './components/OpenUrlDialog'
import OrganizeGrid from './components/OrganizeGrid'
import PrintDialog from './components/PrintDialog'
import Presentation from './components/Presentation'
import PropertiesPanel from './components/PropertiesPanel'
import { checkDocumentSecurity, PolicyBlockedScreen, protectedSource, ProtectedViewBanner, ReadOnlyBanner, type DocumentSecurity } from './components/ProtectedViewBanner'
import ReadAloud from './components/ReadAloud'
import RedactSearchDialog from './components/RedactSearchDialog'
import RecentPlacePanel from './components/RecentPlacePanel'
import ReflowView from './components/ReflowView'
import Sidebar from './components/Sidebar'
import ShortcutsDialog from './components/ShortcutsDialog'
import { ExternalLinkPromptHost } from './components/TrustManagerDialog'
import SignatureDialog from './components/SignatureDialog'
import { CertSignDialog } from './components/CertSign'
import { loadFieldDetails, newFieldsForSave, validAction } from './formDesign'
import StatusBar from './components/StatusBar'
import TabStrip from './components/TabStrip'
import Toolbar from './components/Toolbar'
import TooltipHost from './components/TooltipHost'
import RightRail from './workspace/RightRail'
import ToolsPanel from './workspace/ToolsPanel'
import WorkspaceHeader from './workspace/WorkspaceHeader'
import WhatsNewDialog from './components/WhatsNewDialog'
import { btnCls, btnPrimaryCls, inputCls, Spinner } from './components/ui'
import { applyDeepLink, deepLinkVersion, parseDeepLink, queueDeepLink, stripDeepLink, subscribeDeepLinks, takeDeepLink } from './deepLink'
import { desktopBridge } from './desktop'
import { adoptSavedDocument, currentIdOf, ensureOnServer, revivedIds, setDocNavigator, setSaveHandler, viewKeyOf } from './docSwap'
import { useAuth } from '../lib/auth'
import { useTrial, type TrialStatus } from '../lib/trial'
import { useClipboard } from './hooks/useClipboard'
import { runCommand, useKeyboardShortcuts, useTabShortcuts } from './hooks/useKeyboardShortcuts'
import { useOpenDocuments } from './hooks/useOpenDocuments'
import { useTabActions } from './hooks/useTabActions'
import { markSavedMeasurements } from './measureActions'
import { serializeOps } from './ops'
import { loadDocument, PasswordRequiredError } from './pdfjs'
import { enterPresentation } from './presentation'
import { tabTitleOf, useShell } from './shell'
import { docStore, useDirtyCount, useViewer } from './store'
import type { CommandId } from './shortcuts'
import type { Mode } from './types'
import { acquireWakeLock } from './wakeLock'
import { AssistantDock, LibraryOpenDialog, ViewerServicesHost } from './services'
import { requestSignatures, saveDocumentToLibrary, saveLibraryVersion } from './serviceActions'
import { autoLibraryOn, autoSaveFile } from '../lib/autoLibrary'
import './viewer.css'

const TrustManagerDialog = lazy(() => import('./components/TrustManagerDialog'))
const PortfolioView = lazy(() => import('./components/PortfolioView'))

/**
 * True when the open document is a PDF Portfolio. Only documents with attachments load the
 * portfolio module to check for /Collection, so ordinary PDFs never fetch that chunk.
 */
function usePortfolioDoc(): boolean {
  const doc = useViewer((s) => s.doc)
  const [state, setState] = useState<{ doc: unknown; yes: boolean }>({ doc: null, yes: false })
  useEffect(() => {
    if (!doc) return
    let alive = true
    void (async () => {
      try {
        const atts = await doc.getAttachments()
        const count = atts ? (atts instanceof Map ? atts.size : Object.keys(atts as object).length) : 0
        const yes = count > 0 && (await (await import('./components/PortfolioView')).isPortfolio(doc))
        if (alive) setState({ doc, yes })
      } catch {
        if (alive) setState({ doc, yes: false })
      }
    })()
    return () => {
      alive = false
    }
  }, [doc])
  return !!doc && state.doc === doc && state.yes
}

/**
 * Protected View / security policy verdicts per file id. Kept outside React so switching tabs
 * (which remounts the viewer) does not ask the server again; dismissals last for the session.
 */
const securityByFile = new Map<string, DocumentSecurity>()
const pvDismissed = new Set<string>()

/** Desktop menu commands that map onto viewer commands (see desktop/src/main.js). */
const MENU_COMMANDS = new Set<string>(['print', 'shortcuts', 'customize-toolbar', 'go-to-page', 'find', 'find-replace', 'full-screen', 'rotate-cw', 'rotate-ccw', 'first-page', 'last-page', 'zoom-in', 'zoom-out', 'zoom-reset'])
const menuActions = {
  save: () => undefined,
  download: () => undefined,
  print: () => useViewer.getState().setDialog('print'),
}

/** Saved edits that change the page list or page geometry (the view scrolls back to the current page). */
const PAGE_LAYOUT_OPS = new Set<string>(['delete_page', 'insert_blank_page', 'move_page', 'reorder_pages', 'rotate_page', 'crop_page'])

const TOOL_MODES: Record<string, Mode> = {
  edit: 'select',
  view: 'select',
  sign: 'sign',
  stamp: 'stamp',
  redact: 'redact',
  organize: 'organize',
  'fill-form': 'forms',
  'create-form': 'prepare',
}

/** URL text dragged in from a browser address bar or link (not arbitrary selected text). */
function droppedUrl(dt: Pick<DataTransfer, 'getData'>): string | null {
  const list = dt.getData('text/uri-list')
  const first = list
    .split(/\r?\n/)
    .map((l) => l.trim())
    .find((l) => l && !l.startsWith('#'))
  const plain = dt.getData('text/plain').trim()
  const raw = first || (/^(https?|folio):\/\/\S+$/i.test(plain) ? plain : '')
  return raw ? normaliseUrlInput(raw) : null
}

function carriesDocument(dt: DataTransfer | null): boolean {
  if (!dt) return false
  const types = Array.from(dt.types)
  return types.includes('Files') || types.includes('text/uri-list')
}

let tabsRestored = false
/** Rebuild the tab strip from sessionStorage the first time the viewer renders after a reload. */
function restoreTabsOnce() {
  if (tabsRestored) return
  tabsRestored = true
  useShell.getState().restoreTabs()
}

/**
 * /view and /view/:fileId. Every opened document gets a tab (kept in sessionStorage, so a reload
 * restores them); the route follows the active tab.
 */
export default function ViewerPage() {
  const tr = useT()
  const { fileId: routeId } = useParams()
  // The document the route names, or the version its tab has moved to since (Save, server changes):
  // the URL catches up a moment later, and the viewer must not unmount meanwhile.
  const fileId = routeId ? currentIdOf(routeId) : routeId
  const [params, setParams] = useSearchParams()
  const location = useLocation()
  const navigate = useNavigate()
  const tool = params.get('tool')
  const urlParam = params.get('url')
  restoreTabsOnce()
  const tabs = useShell((s) => s.tabs)
  const activeId = useShell((s) => s.activeId)
  const activeTab = tabs.find((t) => t.fileId === activeId)
  const wakeLock = useShell((s) => s.comfort.wakeLock)
  const anyDirty = useShell((s) => s.tabs.some((t) => t.dirty))
  const [dragOver, setDragOver] = useState(false)
  const { openFiles, combineFiles } = useOpenDocuments()
  // While two or more files are dragged in: which half of the window the pointer is over.
  const [dragMany, setDragMany] = useState(false)
  const [combineSide, setCombineSide] = useState(false)
  const tabActions = useTabActions()

  // Tab shortcuts work in every state of the viewer (loading, load error, empty page).
  const tabKeys = useMemo(
    () => ({
      stepTab: tabActions.stepTab,
      closeTab: () => {
        const id = useShell.getState().activeId
        if (id) tabActions.closeTab(id)
      },
      openFile: () => (document.getElementById('v-open-input') ?? document.getElementById('v-open-input-empty'))?.click(),
      openUrl: () => useShell.getState().setUrlDialog({ initial: '' }),
    }),
    [tabActions],
  )
  useTabShortcuts(true, tabKeys)

  // The route decides the active tab: /view/<id> opens (or focuses) that document's tab.
  useLayoutEffect(() => {
    if (fileId) {
      useShell.getState().openTab(fileId, tool ? { tool } : {})
      return
    }
    const a = useShell.getState().activeId
    if (a) navigate(`/view/${a}`, { replace: true })
  }, [fileId, tool, navigate])

  // Deep links (?page=&highlight=&library= and Acrobat's #page=&zoom=&search=&view=&pagemode=):
  // remembered for the document, then taken out of the URL so a reload does not jump again.
  useLayoutEffect(() => {
    if (!fileId) return
    const link = parseDeepLink(params, location.hash)
    if (!link) return
    queueDeepLink(fileId, link)
    // Opened from the library: Save adds a version to that document from now on.
    if (link.library) useShell.getState().setTabLibrary(fileId, link.library, true)
    const rest = stripDeepLink(params) ?? params
    const qs = rest.toString()
    navigate(`/view/${fileId}${qs ? `?${qs}` : ''}`, { replace: true })
  }, [fileId, params, location.hash, navigate])

  // Server-side changes (comments, layers…) move the tab to a new file id: follow it in the URL.
  useEffect(() => {
    setDocNavigator((id) => navigate(`/view/${id}${window.location.search}`, { replace: true }))
    return () => setDocNavigator(null)
  }, [navigate])

  // ?url=… (and folio:// links forwarded by the desktop app): confirm, then open.
  useEffect(() => {
    if (!urlParam) return
    const u = normaliseUrlInput(urlParam)
    if (u) useShell.getState().setUrlDialog({ initial: u })
    const next = new URLSearchParams(params)
    next.delete('url')
    setParams(next, { replace: true })
  }, [urlParam, params, setParams])

  // Desktop: files opened from the OS and folio:// links / File > Open from URL.
  useEffect(() => {
    const bridge = desktopBridge()
    if (!bridge) return
    const offs: (() => void)[] = []
    offs.push(
      bridge.onOpenFile(({ fileId: id, path }) => {
        if (!id || !/^[0-9a-f]{32}$/.test(id)) return
        // Protected View looks at where on disk the file was (Downloads, mail temp folders...).
        useShell.getState().setProvenance(id, { source: 'desktop', path: typeof path === 'string' ? path : undefined })
        navigate(`/view/${id}`)
      }),
    )
    if (bridge.onOpenUrl) offs.push(bridge.onOpenUrl(({ url }) => useShell.getState().setUrlDialog({ initial: (url && normaliseUrlInput(url)) || '' })))
    // Application menu: Close tab (Ctrl+W), F11 / Presentation mode, next / previous tab.
    if (bridge.onCommand) {
      offs.push(
        bridge.onCommand(({ cmd }) => {
          if (cmd === 'close-tab') tabKeys.closeTab()
          else if (cmd === 'next-tab' || cmd === 'prev-tab') tabKeys.stepTab(cmd === 'next-tab' ? 1 : -1)
          else if (cmd === 'present' && useViewer.getState().doc && !useShell.getState().presenting) void enterPresentation()
          else if (useViewer.getState().doc && !useShell.getState().presenting && MENU_COMMANDS.has(cmd)) runCommand(cmd as CommandId, menuActions)
        }),
      )
    }
    // View > Presentation (older preloads send it as a command instead).
    if (bridge.onPresent) {
      offs.push(
        bridge.onPresent(() => {
          if (useViewer.getState().doc && !useShell.getState().presenting) void enterPresentation()
        }),
      )
    }
    return () => offs.forEach((off) => off())
  }, [navigate, tabKeys])

  // Keep the screen awake while reading (preference).
  useEffect(() => {
    if (!wakeLock) return
    let handle: { release: () => void } | null = null
    let cancelled = false
    void acquireWakeLock().then((h) => {
      if (cancelled) h.release()
      else {
        handle = h
        if (h.method === 'unsupported') useViewer.getState().notify('warning', 'This browser cannot keep the screen awake')
      }
    })
    return () => {
      cancelled = true
      handle?.release()
    }
  }, [wakeLock])

  // Unsaved changes in any tab: warn before leaving the page.
  useEffect(() => {
    if (!anyDirty) return
    const onBefore = (e: BeforeUnloadEvent) => e.preventDefault()
    window.addEventListener('beforeunload', onBefore)
    return () => window.removeEventListener('beforeunload', onBefore)
  }, [anyDirty])

  const onDrop = (e: React.DragEvent) => {
    setDragOver(false)
    if (!carriesDocument(e.dataTransfer)) return
    const files = Array.from(e.dataTransfer.files)
    // The empty page's dropzone already took these files (it marks the drop as handled).
    if (e.defaultPrevented && files.length) return
    e.preventDefault()
    if (files.length) {
      const combine = files.length >= 2 && combineSide
      setDragMany(false)
      void (combine ? combineFiles(files) : openFiles(files)).catch(() => undefined)
      return
    }
    const url = droppedUrl(e.dataTransfer)
    if (url) useShell.getState().setUrlDialog({ initial: url })
  }

  const showViewer = !!fileId && activeId === fileId && !!activeTab
  return (
    <div
      className="relative flex h-full flex-col"
      onDragOver={(e) => {
        if (!carriesDocument(e.dataTransfer)) return
        // Panels with their own drop target (Attachments) take the files themselves.
        if ((e.target as HTMLElement | null)?.closest?.('[data-own-drop]')) {
          if (dragOver) setDragOver(false)
          return
        }
        e.preventDefault()
        e.dataTransfer.dropEffect = 'copy'
        if (!dragOver) setDragOver(true)
        const many = Array.from(e.dataTransfer.items).filter((it) => it.kind === 'file').length >= 2
        if (many !== dragMany) setDragMany(many)
        const rect = e.currentTarget.getBoundingClientRect()
        const rtl = document.documentElement.dir === 'rtl'
        const pastMiddle = e.clientX > rect.left + rect.width / 2
        const side = rtl ? !pastMiddle : pastMiddle
        if (side !== combineSide) setCombineSide(side)
      }}
      onDragLeave={(e) => {
        if (!e.currentTarget.contains(e.relatedTarget as Node | null)) {
          setDragOver(false)
          setDragMany(false)
        }
      }}
      onDrop={onDrop}
    >
      {tabs.length > 0 && <TabStrip />}
      <div className="min-h-0 flex-1">{showViewer ? <Viewer key={viewKeyOf(fileId)} fileId={fileId} tool={activeTab.tool} /> : !fileId && !activeId ? <OpenDropzone /> : null}</div>
      <OpenUrlDialog />
      <ExternalLinkPromptHost />
      <TrustManagerHost />
      <Toasts />
      <TooltipHost />
      {dragOver && !dragMany && (
        <div className="pointer-events-none absolute inset-2 z-[80] grid place-items-center rounded-2xl border-2 border-dashed border-brand-500 bg-brand-50/80 text-sm font-medium text-brand-800 backdrop-blur-sm dark:bg-brand-950/70 dark:text-brand-100">
          <span className="flex items-center gap-2">
            <FileUp size={18} /> {tr('viewer.viewerPage.dropToOpenInA')}
          </span>
        </div>
      )}
      {dragOver && dragMany && (
        <div className="pointer-events-none absolute inset-2 z-[80] grid grid-cols-2 gap-2 text-sm font-medium">
          {[false, true].map((combine) => (
            <div
              key={String(combine)}
              className={clsx(
                'grid place-items-center rounded-2xl border-2 border-dashed backdrop-blur-sm transition',
                combineSide === combine
                  ? 'border-brand-500 bg-brand-100/90 text-brand-900 dark:bg-brand-900/80 dark:text-white'
                  : 'border-neutral-300 bg-white/70 text-neutral-500 dark:border-neutral-700 dark:bg-neutral-900/70 dark:text-neutral-400',
              )}
            >
              <span className="flex flex-col items-center gap-2 px-4 text-center">
                {combine ? <Combine size={28} /> : <FileUp size={28} />}
                <span className="text-base">{combine ? d('combine.drop', 'Combine into one PDF') : d('combine.openEach', 'Open each in its own tab')}</span>
                {combine && <span className="text-xs font-normal opacity-80">{d('combine.order', 'Pages follow the order the files were dragged in')}</span>}
              </span>
            </div>
          ))}
        </div>
      )}
    </div>
  )
}

function OpenDropzone() {
  const { openFiles, busy, progress } = useOpenDocuments()
  const t = useT()
  const [error, setError] = useState<string | null>(null)
  const [pick, setPick] = useState<'library' | null>(null)
  const onDrop = useCallback(
    async (files: File[]) => {
      if (!files.length) return
      setError(null)
      try {
        await openFiles(files)
      } catch (e) {
        setError((e as Error).message)
      }
    },
    [openFiles],
  )
  const { getRootProps, getInputProps, isDragActive, open } = useDropzone({ onDrop, accept: { 'application/pdf': ['.pdf'] }, multiple: true, noClick: true, noDrag: true })
  return (
    <div {...getRootProps()} className={clsx('flex h-full flex-col items-center justify-center p-8 transition', isDragActive && 'bg-brand-50 dark:bg-brand-950/30')}>
      <input {...getInputProps({ id: 'v-open-input-empty' })} />
      <div className={clsx('flex w-full max-w-xl flex-col items-center gap-4 rounded-2xl border-2 border-dashed p-12 text-center', isDragActive ? 'border-brand-500' : 'border-neutral-300 dark:border-neutral-700')}>
        <span className="grid h-14 w-14 place-items-center rounded-full bg-brand-100 text-brand-700 dark:bg-brand-900/50 dark:text-brand-200">
          <FileUp size={26} />
        </span>
        <h1 className="text-xl font-semibold">{t('viewer.viewerPage.dropAPdfToOpen')}</h1>
        <p className="text-sm text-neutral-500">{t('viewer.viewerPage.viewAnnotateEditTextFill')}</p>
        {busy ? (
          <div className="flex items-center gap-2 text-sm text-neutral-600 dark:text-neutral-300">
            <Spinner /> {t('viewer.viewerPage.uploadingRound', { round: Math.round(progress * 100) })}
          </div>
        ) : (
          <div className="flex flex-wrap items-center justify-center gap-2">
            <button type="button" onClick={open} className={btnPrimaryCls}>
              {t('viewer.viewerPage.chooseFiles')}
            </button>
            <button type="button" onClick={() => useShell.getState().setUrlDialog({ initial: '' })} className={btnCls}>
              <Globe size={15} /> {t('viewer.viewerPage.openFromUrl')}
            </button>
            <button type="button" onClick={() => setPick('library')} className={btnCls}>
              <Library size={15} /> {t('svc.openFromLibrary')}
            </button>
            <button type="button" onClick={() => useViewer.getState().setDialog('cloud-open')} className={btnCls}>
              <CloudDownload size={15} /> {t('svc.openFromCloud')}
            </button>
          </div>
        )}
        {error && <p className="text-sm text-red-600">{error}</p>}
      </div>
      <LibraryOpenDialog open={pick === 'library'} onClose={() => setPick(null)} />
      <ViewerServicesHost onOpenFromLibrary={() => setPick('library')} />
    </div>
  )
}

function Viewer({ fileId, tool }: { fileId: string; tool: string | null }) {
  const tr = useT()
  const navigate = useNavigate()
  const loading = useViewer((s) => s.loading)
  const loadError = useViewer((s) => s.loadError)
  const ready = useViewer((s) => s.fileId === fileId && !!s.doc)
  const mode = useViewer((s) => s.mode)
  const sidebarOpen = useViewer((s) => s.sidebarOpen)
  const propsOpen = useViewer((s) => s.propsOpen)
  const dialog = useViewer((s) => s.dialog)
  const presenting = useShell((s) => s.presenting)
  const reflow = useShell((s) => s.reflow)
  const portfolio = usePortfolioDoc()
  const assistantOpen = useShell((s) => s.assistant.open)
  const dirty = useDirtyCount()
  const [libraryPick, setLibraryPick] = useState(false)
  const tabActions = useTabActions()
  const [needPassword, setNeedPassword] = useState<{ wrong: boolean } | null>(null)
  const [saving, setSaving] = useState(false)
  const [security, setSecurity] = useState<DocumentSecurity | null>(() => securityByFile.get(fileId) ?? null)
  const [checking, setChecking] = useState(false)

  // ---- load --------------------------------------------------------------------
  // Everything async writes to *this document's* store (captured up front), never to whichever
  // tab happens to be active when a request comes back.
  const load = useCallback(
    async (password?: string) => {
      const store = docStore(fileId)
      if (!store) return
      const st = () => store.getState()
      /** The tab was closed (or re-keyed by a save) while we were waiting. */
      const gone = () => docStore(fileId) !== store
      const shell = useShell.getState()
      st().setLoading(true)
      shell.setTabError(fileId, false)
      try {
        const info = await getPdfInfo(fileId, password)
        if (gone()) return
        if (info.encrypted && info.page_count === 0) {
          st().setLoading(false)
          setNeedPassword({ wrong: !!password })
          return
        }
        useShell.getState().setTabTitle(fileId, tabTitleOf(info))
        // AM PDF Editor-managed security policy (expiry, revocation, named readers) and Protected View data.
        const sec = await checkDocumentSecurity(fileId, password)
        if (gone()) return
        securityByFile.set(fileId, sec)
        setSecurity(sec)
        if (policyBlocks(sec)) {
          st().setLoading(false)
          return
        }
        const bytes = await fetchPdfBytes(fileId)
        if (gone()) return
        // Fingerprint before pdf.js takes (and detaches) the buffer.
        const fpPromise = documentFingerprint(bytes, info.page_count).catch(() => null)
        let doc
        try {
          doc = await loadDocument(bytes, password)
        } catch (e) {
          if (e instanceof PasswordRequiredError) {
            if (gone()) return
            st().setLoading(false)
            setNeedPassword({ wrong: !!password })
            return
          }
          throw e
        }
        const [fingerprint, pageLabels, pageMode] = await Promise.all([fpPromise, doc.getPageLabels().catch(() => null), doc.getPageMode().catch(() => null)])
        if (gone()) {
          // Closed while pdf.js was parsing: release the document instead of leaking it.
          void doc.loadingTask.destroy().catch(() => undefined)
          return
        }
        const s = st()
        // Bookmarks and guides: stored ones for this file, else those carried over from the
        // version before saving (a saved file has a new fingerprint), which are then stored under it.
        let bookmarks = fingerprint ? loadBookmarks(fingerprint, info.page_count) : []
        if (!bookmarks.length && s.bookmarks.length) {
          bookmarks = normaliseBookmarks(s.bookmarks, info.page_count)
          if (fingerprint) saveBookmarks(fingerprint, bookmarks)
        }
        let guides = fingerprint ? loadGuides(fingerprint) : []
        if (!guides.length && s.guides.length) {
          guides = s.guides
          if (fingerprint) saveGuides(fingerprint, guides)
        }
        const labels = pageLabels && pageLabels.length === info.page_count && pageLabels.some((l, i) => l !== String(i + 1)) ? pageLabels : null
        s.openDocument({ fileId, info, doc, password, pageLabels: labels, pageMode, fingerprint, bookmarks, guides })
        // Desktop: File > Recent files (the app skips files it opened from disk itself).
        void desktopBridge()?.addRecent?.({ title: tabTitleOf(info), fileId }).catch(() => undefined)
        setNeedPassword(null)
        const initial = tool ? TOOL_MODES[tool] : undefined
        if (initial) st().setMode(initial)
        else if (st().mode === 'organize') st().setMode('select')
        if (initial === 'forms') st().setSidebar(true, 'forms')
        // /PageMode /FullScreen: offer it once per document (not again after a reload or a save).
        if (pageMode === 'FullScreen' && !st().fullScreenAsked && !(fingerprint && fullScreenAsked(fingerprint)) && !useShell.getState().presenting) {
          st().setFullScreenAsked(true)
          if (fingerprint) rememberFullScreenAsked(fingerprint)
          st().notify('info', 'This document wants to open full screen.', { label: 'Enter', onClick: () => void enterPresentation() })
        }
        // Secondary data (non-blocking)
        getAnnotations(fileId).then((a) => st().setAnnotations(a)).catch(() => undefined)
        getLinks(fileId).then((l) => st().setLinks(l)).catch(() => undefined)
        if (info.has_forms || initial === 'forms') {
          getFormFields(fileId)
            .then((r) => st().setFields(r.fields))
            .catch(() => undefined)
        }
      } catch (e) {
        if (gone()) return
        const msg = e instanceof ApiError && e.status === 404 ? tr('viewer.viewerPage.fileNotFoundItMay') : (e as Error).message
        st().setLoading(false, msg)
        useShell.getState().setTabError(fileId, true)
      }
    },
    [fileId, tool, tr],
  )

  useEffect(() => {
    // Switching back to a tab that is already loaded keeps its state; only new tabs load.
    const s = docStore(fileId)?.getState()
    if (!s || (s.fileId === fileId && s.doc)) return
    // Deferred so React finishes committing before the async load mutates state.
    const t = setTimeout(() => void load(), 0)
    return () => clearTimeout(t)
  }, [load, fileId])

  // A deep link waiting for this document: apply it once the pages are there. `linkVersion` bumps
  // whenever a link is queued, so a link into a tab that is already open and loaded applies too.
  const linkVersion = useSyncExternalStore(subscribeDeepLinks, deepLinkVersion)
  useEffect(() => {
    if (!ready) return
    const store = docStore(fileId)
    if (!store) return
    const link = takeDeepLink(fileId)
    if (link) void applyDeepLink(store, link)
  }, [ready, fileId, linkVersion])

  // Images for visible pages when needed (edit-text / image mode).
  const currentPage = useViewer((s) => s.currentPage)
  useEffect(() => {
    if (!ready || (mode !== 'edit-text' && mode !== 'image')) return
    const store = docStore(fileId)
    if (!store) return
    const s = store.getState()
    const pages = [currentPage - 1, currentPage, currentPage + 1].filter((p) => p >= 1 && p <= (s.info?.page_count ?? 0))
    for (const p of pages) {
      if (s.images[p]) continue
      // Written to this document's store even if another tab is active by the time it returns.
      getImages(fileId, p)
        .then((imgs) => store.getState().setImages(p, imgs))
        .catch(() => store.getState().setImages(p, []))
    }
  }, [ready, mode, currentPage, fileId])

  // Form field details (formats, tab order, export values...) for filling, designing and signing.
  const hasForms = useViewer((s) => s.info?.has_forms ?? false)
  const loadedFor = useViewer((s) => s.fileId)
  useEffect(() => {
    if (!ready || (!hasForms && mode !== 'prepare' && mode !== 'certify')) return
    const store = docStore(fileId)
    if (store && store.getState().fileId === loadedFor) void loadFieldDetails(store)
  }, [ready, hasForms, mode, fileId, loadedFor])

  // The hosted server forgets files when it restarts (a deploy, or waking from sleep). Check when
  // the document is shown and when the window comes back, and re-upload the open copy if needed,
  // so text editing, previews and Save keep working.
  useEffect(() => {
    if (!ready) return
    let last = 0
    const check = () => {
      if (document.visibilityState !== 'visible' || Date.now() - last < 30_000) return
      last = Date.now()
      void ensureOnServer(fileId).catch(() => undefined)
    }
    check()
    document.addEventListener('visibilitychange', check)
    window.addEventListener('focus', check)
    return () => {
      document.removeEventListener('visibilitychange', check)
      window.removeEventListener('focus', check)
    }
  }, [ready, fileId])

  // The tab shows a dot while this document has unsaved changes.
  useEffect(() => {
    useShell.getState().setTabDirty(fileId, dirty > 0)
  }, [fileId, dirty])

  // Picking an editing tool leaves the text-only reflow view.
  useEffect(() => {
    if (mode !== 'select' && useShell.getState().reflow) useShell.getState().setReflow(false)
  }, [mode])

  // ---- free trial (hosted website, signed out) ------------------------------------
  // One PDF per device: another document opens read-only with the sign-up window, instead of
  // letting the visitor edit it and only refusing at Save.
  const me = useAuth((st) => st.me)
  const signedOut = !!me && !me.user && !!me.billing_enabled
  // Judged on a status fetched after this file id was opened (a save switches to a new id).
  const [trialCheck, setTrialCheck] = useState<{ fileId: string; status: TrialStatus | null } | null>(null)
  useEffect(() => {
    if (!signedOut || !ready) return
    let live = true
    void useTrial
      .getState()
      .refresh()
      .then((st) => {
        if (live) setTrialCheck({ fileId, status: st })
      })
    return () => {
      live = false
    }
  }, [signedOut, ready, fileId])
  const trialStatus = trialCheck?.fileId === fileId ? trialCheck.status : null
  const trialLocked = signedOut && ready && trialBlocks(trialStatus, fileId)
  useEffect(() => {
    if (!trialLocked || !trialStatus) return
    useTrial.getState().openGate({ code: trialStatus.state === 'used' ? 'trial_used' : 'trial_other_document', retryAfter: trialStatus.retry_after ?? null })
  }, [trialLocked, trialStatus])

  // ---- actions -----------------------------------------------------------------
  const readOnly = !!security?.gate?.read_only || trialLocked
  const save = useCallback(async (): Promise<string | null> => {
    const s = useViewer.getState()
    if (saving || !s.fileId) return null
    if (trialLocked) {
      const st = useTrial.getState().status
      useTrial.getState().openGate({ code: st?.state === 'used' ? 'trial_used' : 'trial_other_document', retryAfter: st?.retry_after ?? null })
      return null
    }
    if (readOnly) {
      s.notify('info', 'This document is read-only under its security policy')
      return null
    }
    if (!s.ops.length && !s.newFields.length) {
      s.notify('info', 'Nothing to save')
      return null
    }
    const hasRedact = s.ops.some((p) => p.op.type === 'redact')
    if (hasRedact && !window.confirm(tr('viewer.viewerPage.redactionsPermanentlyRemoveTheUnderlying'))) return null
    setSaving(true)
    try {
      // The server may have lost the file (a restart): upload the open copy again first.
      const baseId = await ensureOnServer(s.fileId)
      let fid = baseId
      let warnings: string[] = []
      if (s.newFields.length) {
        const r = await addFormFields(fid, s.newFields)
        if (!r.outputs[0]) throw new Error(tr('viewer.viewerPage.addFieldsReturnedNoOutput'))
        fid = r.outputs[0].file_id
        warnings = warnings.concat(r.warnings ?? [])
      }
      // New fields from the form designer: created by the forms endpoints, then the other edits.
      const { standard, pro, followUps } = newFieldsForSave(s.ops)
      if (standard.length) {
        const r = await runTool('/api/forms/add-fields', { file_id: fid, password: s.password ?? null, fields: standard })
        if (!r.outputs[0]) throw new Error(tr('viewer.viewerPage.addFieldsReturnedNoOutput'))
        fid = r.outputs[0].file_id
        warnings = warnings.concat(r.warnings ?? [])
      }
      if (pro.length) {
        const r = await runTool('/api/forms-pro/add-fields', { file_id: fid, password: s.password ?? null, fields: pro })
        if (!r.outputs[0]) throw new Error(tr('viewer.viewerPage.addFieldsReturnedNoOutput'))
        fid = r.outputs[0].file_id
        warnings = warnings.concat(r.warnings ?? [])
      }
      const editOps = [
        ...serializeOps(s.ops).map((op) => (op.type === 'update_field' && op.action ? { ...op, action: validAction(op.action) } : op)),
        ...followUps,
      ]
      if (editOps.length || (s.flattenOnSave && (standard.length || pro.length))) {
        const r = await applyEdits(fid, editOps, s.flattenOnSave)
        if (!r.outputs[0]) throw new Error(tr('viewer.viewerPage.applyReturnedNoOutput'))
        fid = r.outputs[0].file_id
        warnings = warnings.concat(r.warnings ?? [])
        const failed = r.data?.failed
        if (Array.isArray(failed) && failed.length) warnings.push(tr('viewer.viewerPage.lengthOperationSCouldNot', { length: failed.length }))
      }
      const oldId = baseId
      const store = docStore(oldId)
      // Bookmarks and the current page follow their pages when the save deleted or moved some.
      const savedOps = serializeOps(s.ops)
      const mapPage = pageMapAfterSave(savedOps, s.info?.page_count ?? 0)
      markSavedMeasurements(store, s.ops.map((p) => p.id))
      const rescroll = savedOps.some((op) => PAGE_LAYOUT_OPS.has(op.type))
      let swapped = false
      if (store) {
        // The saved file replaces the document in place: no reload, same scroll, zoom, panels and tool.
        try {
          await adoptSavedDocument(store, oldId, fid, { savedOpIds: new Set(s.ops.map((p) => p.id)), savedFields: s.newFields, mapPage, rescroll })
          swapped = true
        } catch {
          swapped = false
        }
      }
      if (!swapped) {
        // Could not load the saved file here: reopen the tab on it (shows the loading state).
        s.clearEdits()
        useShell.getState().replaceTab(oldId, fid, mapPage)
        if (useShell.getState().activeId === fid) navigate(`/view/${fid}${window.location.search}`, { replace: true })
      }
      const next = docStore(fid)?.getState()
      for (const w of warnings) next?.notify('warning', w)
      // A document from the library gets a new version ("Saved to Library vN"), else "Saved".
      // Not in the Library yet and signed in: the saved document goes into the Library now
      // (pop-up + bell entry); later saves of this tab become new versions.
      const tab = useShell.getState().tabs.find((tb) => tb.fileId === fid)
      if (!tab?.library) {
        const title = tab?.title && tab.title !== 'Loading…' ? tab.title : 'Document'
        const doc = autoLibraryOn() ? await autoSaveFile({ file_id: fid, name: /\.pdf$/i.test(title) ? title : `${title}.pdf` }, 'save') : null
        if (doc) useShell.getState().setTabLibrary(fid, doc.id, true)
        else next?.notify('success', 'Saved')
      } else if (!(await saveLibraryVersion(fid))) next?.notify('success', 'Saved')
      return fid
    } catch (e) {
      if (handleGatingError(e)) s.notify('info', 'Saving these edits needs a higher plan')
      else s.notify('error', `Save failed: ${(e as Error).message}`)
      return null
    } finally {
      setSaving(false)
    }
  }, [navigate, saving, readOnly, trialLocked, tr])

  // Read-only under a security policy: editing tools snap back to selecting.
  useEffect(() => {
    if (!readOnly || !ready || mode === 'select') return
    const s = useViewer.getState()
    s.setMode('select')
    if (trialLocked) {
      const st = useTrial.getState().status
      useTrial.getState().openGate({ code: st?.state === 'used' ? 'trial_used' : 'trial_other_document', retryAfter: st?.retry_after ?? null })
    } else s.notify('info', 'Editing is turned off: this document is read-only under its security policy')
  }, [readOnly, ready, mode, trialLocked])

  const download = useCallback(() => {
    // Download fetches the file as last saved: unsaved edits stay in the draft until Save.
    if (isDirty(useViewer.getState())) useViewer.getState().notify('info', d('drafts.downloadNote', 'Downloaded the last saved version. Your unsaved edits are kept as a draft: Save to include them in the PDF.'))
    const a = document.createElement('a')
    a.href = downloadUrl(fileId)
    a.download = ''
    a.click()
  }, [fileId])

  // Ctrl+P, the toolbar and the desktop File > Print… menu all open the Print dialog.
  const print = useCallback(() => useViewer.getState().setDialog('print'), [])

  const saveToLib = useCallback(() => void saveDocumentToLibrary(save), [save])
  const actions = useMemo(
    () => ({
      save: () => void save(),
      download,
      print,
      saving,
      saveToLibrary: saveToLib,
      share: () => useViewer.getState().setDialog('share'),
      requestSignatures: () => void requestSignatures(navigate),
      toggleAssistant: () => useShell.getState().setAssistant({ open: !useShell.getState().assistant.open }),
      openFromCloud: () => useViewer.getState().setDialog('cloud-open'),
      saveToCloud: () => useViewer.getState().setDialog('cloud-save'),
      openFromLibrary: () => setLibraryPick(true),
    }),
    [save, download, print, saving, saveToLib, navigate],
  )
  useKeyboardShortcuts(ready && !presenting, actions)
  // Panels that save a new version offer "Save" when there are pending edits.
  useEffect(() => {
    setSaveHandler(save)
    return () => setSaveHandler(null)
  }, [save])
  useClipboard(ready && !presenting && !reflow)

  // Image insertion upload (hidden input shared by toolbar + overlay).
  const onImagePicked = async (file: File | undefined) => {
    if (!file) return
    const s = useViewer.getState()
    try {
      const [out] = await uploadFiles([file])
      const aspect = await new Promise<number>((resolve) => {
        const img = new Image()
        img.onload = () => resolve(img.naturalWidth / Math.max(1, img.naturalHeight))
        img.onerror = () => resolve(4 / 3)
        img.src = URL.createObjectURL(file)
      })
      s.setPendingImage({ fileId: out.file_id, aspect })
      s.setMode('image')
      s.notify('info', 'Click or drag on the page to place the image')
    } catch (e) {
      s.notify('error', `Upload failed: ${(e as Error).message}`)
    }
  }

  // ---- render ------------------------------------------------------------------
  if (needPassword) return <PasswordPrompt wrong={needPassword.wrong} onSubmit={(pw) => void load(pw)} />
  if (security && policyBlocks(security) && security.gate) {
    return (
      <PolicyBlockedScreen
        gate={security.gate}
        retrying={checking}
        onClose={() => tabActions.closeTab(fileId)}
        onRetry={() => {
          setChecking(true)
          securityByFile.delete(fileId)
          void load().finally(() => setChecking(false))
        }}
      />
    )
  }
  if (loadError) {
    return (
      <div className="flex h-full flex-col items-center justify-center gap-3 p-8 text-center">
        <XCircle className="text-red-500" size={32} />
        <p className="text-sm text-neutral-700 dark:text-neutral-300">{loadError}</p>
        <div className="flex gap-2">
          <button type="button" className={btnCls} onClick={() => void load()}>
            {tr('common.tryAgain')}
          </button>
          <button type="button" className={btnCls} onClick={() => tabActions.closeTab(fileId)}>
            {tr('viewer.viewerPage.closeTab')}
          </button>
        </div>
      </div>
    )
  }
  if (loading || !ready) {
    return (
      <div className="flex h-full items-center justify-center gap-3 text-sm text-neutral-500">
        <Spinner /> {tr('viewer.viewerPage.loadingDocument')}
      </div>
    )
  }

  const center = reflow ? (
    <ReflowView />
  ) : mode === 'organize' ? (
    <OrganizeGrid />
  ) : portfolio ? (
    <Suspense fallback={<DocumentView />}>
      <PortfolioView cover={<DocumentView />} />
    </Suspense>
  ) : (
    <DocumentView />
  )
  const sideOk = mode !== 'organize' && !reflow
  return (
    <div className="flex h-full flex-col bg-neutral-100 dark:bg-neutral-900">
      {!presenting && <WorkspaceHeader />}
      <Toolbar actions={actions} />
      {dialog === 'readaloud' && <ReadAloud onClose={() => useViewer.getState().setDialog(null)} />}
      <SecurityBanners fileId={fileId} security={security} />
      {!presenting && <TrialBanner className="mx-3 my-2" locked={trialLocked} />}
      <div className="relative flex min-h-0 flex-1">
        {/* Left: the tools panel (open whenever a document is open). The quick-tool strip that used
            to sit beside it duplicated the toolbar, so the page gets that width instead. */}
        {!presenting && <ToolsPanel />}
        {/* Sign / Stamp tools: recent signatures or stamps to drag onto a page (renders nothing otherwise). */}
        {!presenting && <RecentPlacePanel />}
        {/* Pages keep left-to-right geometry even when the interface is right-to-left. */}
        <div className="relative min-w-0 flex-1" dir="ltr">
          {center}
          <OriginChip />
        </div>
        {/* Right: document panels (comments, bookmarks, pages...), properties and the rail that toggles them. */}
        {sidebarOpen && sideOk && <Sidebar />}
        {propsOpen && sideOk && <PropertiesPanel />}
        {assistantOpen && !presenting && <AssistantDock />}
        {!presenting && <RightRail />}
      </div>
      <StatusBar />
      <input id="v-image-input" type="file" accept="image/png,image/jpeg,image/webp,image/gif" className="hidden" onChange={(e) => void onImagePicked(e.target.files?.[0]).then(() => (e.target.value = ''))} />
      {dialog === 'signature' && (
        <SignatureDialog
          onClose={() => {
            useViewer.getState().setDialog(null)
            useViewer.getState().setDesign({ signTarget: null })
          }}
        />
      )}
      {dialog === 'cert-sign' && (
        <CertSignDialog
          onClose={() => {
            useViewer.getState().setDialog(null)
            useViewer.getState().setDesign({ certTarget: null })
          }}
        />
      )}
      {dialog === 'info' && <InfoDialog onClose={() => useViewer.getState().setDialog(null)} />}
      {dialog === 'redact-search' && <RedactSearchDialog onClose={() => useViewer.getState().setDialog(null)} />}
      {dialog === 'bookmark' && <BookmarkDialog onClose={() => useViewer.getState().setDialog(null)} />}
      {dialog === 'print' && (
        <PrintDialog
          onClose={() => useViewer.getState().setDialog(null)}
          saving={saving}
          onSave={() => {
            // Saving replaces the tab's document (and its store); reopen Print on the saved file.
            const before = useViewer.getState().fileId
            void save().then(() => {
              const s = useViewer.getState()
              if (s.fileId && s.fileId !== before && !s.ops.length) s.setDialog('print')
            })
          }}
        />
      )}
      {dialog === 'shortcuts' && <ShortcutsDialog onClose={() => useViewer.getState().setDialog(null)} />}
      {dialog === 'customize-toolbar' && <CustomizeToolbarDialog onClose={() => useViewer.getState().setDialog(null)} />}
      {dialog === 'whats-new' && <WhatsNewDialog onClose={() => useViewer.getState().setDialog(null)} />}
      {dialog === 'embed' && <EmbedDialog onClose={() => useViewer.getState().setDialog(null)} />}
      {dialog === 'calibrate' && <CalibrateDialog onClose={() => useViewer.getState().setDialog(null)} />}
      {presenting && <Presentation />}
      <ViewerServicesHost onSaveToLibrary={saveToLib} onOpenFromLibrary={() => setLibraryPick(true)} />
      <LibraryOpenDialog open={libraryPick} onClose={() => setLibraryPick(false)} />
    </div>
  )
}

/** The policy verdict keeps the document closed (an expired document may still open read-only). */
function policyBlocks(sec: DocumentSecurity | null): boolean {
  const g = sec?.gate
  if (!g || g.state === 'ok') return false
  return !(g.state === 'expired' && g.read_only)
}

/** Opens the Trust Manager: Ctrl+Alt+T, or `window.dispatchEvent(new Event('folio:trust-manager'))`
 * from any menu (the desktop shell and the toolbar's preferences use the event). */
const TRUST_MANAGER_EVENT = 'folio:trust-manager'

/** Viewer preferences > Trust Manager (opened through the shell store). */
function TrustManagerHost() {
  const open = useShell((s) => s.trustManagerOpen)
  useEffect(() => {
    const show = () => useShell.getState().setTrustManagerOpen(true)
    const onKey = (e: KeyboardEvent) => {
      if ((e.ctrlKey || e.metaKey) && e.altKey && !e.shiftKey && e.key.toLowerCase() === 't') {
        e.preventDefault()
        show()
      }
    }
    window.addEventListener(TRUST_MANAGER_EVENT, show)
    window.addEventListener('keydown', onKey)
    return () => {
      window.removeEventListener(TRUST_MANAGER_EVENT, show)
      window.removeEventListener('keydown', onKey)
    }
  }, [])
  if (!open) return null
  return (
    <Suspense fallback={null}>
      <TrustManagerDialog onClose={() => useShell.getState().setTrustManagerOpen(false)} />
    </Suspense>
  )
}

/** Protected View (documents from the internet, attachments, share links) and read-only notices. */
function SecurityBanners({ fileId, security }: { fileId: string; security: DocumentSecurity | null }) {
  const prefs = useShell((s) => s.security)
  const provenance = useShell((s) => s.provenance[fileId])
  const library = useShell((s) => !!s.tabs.find((t) => t.fileId === fileId)?.library)
  const fromLibrary = useViewer((s) => !!s.origin?.library)
  const fingerprint = useViewer((s) => s.fingerprint)
  const [, bump] = useState(0)
  const active = security?.active ?? null
  const source = active ? protectedSource({ provenance, serverOrigin: active.origin, library: library || fromLibrary, fingerprint, prefs }) : null
  const showPv = !!active && !!source && active.has_active_content && !pvDismissed.has(fileId)
  return (
    <>
      {security?.gate?.read_only && <ReadOnlyBanner gate={security.gate} />}
      {showPv && active && source && (
        <ProtectedViewBanner
          fileId={fileId}
          source={source}
          active={active}
          onSettings={() => useShell.getState().setTrustManagerOpen(true)}
          onDismiss={() => {
            pvDismissed.add(fileId)
            bump((n) => n + 1)
          }}
          onTrust={() => {
            const shell = useShell.getState()
            if (fingerprint && !shell.security.trustedDocs.includes(fingerprint)) shell.setSecurity({ trustedDocs: [...shell.security.trustedDocs, fingerprint] })
            pvDismissed.add(fileId)
            bump((n) => n + 1)
            useViewer.getState().notify('success', 'This document is trusted from now on')
          }}
        />
      )}
    </>
  )
}

/** "Opened from your library" (deep link `library=`), with the way back. */
function OriginChip() {
  const t = useT()
  const origin = useViewer((s) => s.origin)
  if (!origin?.library) return null
  return (
    <div className="v-fade-in absolute end-4 top-3 z-20 flex items-center gap-1 rounded-full border border-neutral-200 bg-white/95 py-0.5 pe-1 ps-2.5 text-xs shadow-md backdrop-blur dark:border-neutral-700 dark:bg-neutral-900/95" dir="auto">
      <Library size={13} className="text-brand-600 dark:text-brand-300" />
      <span className="text-neutral-600 dark:text-neutral-300">{t('dl.fromLibrary')}</span>
      <Link to="/library" className="rounded-full px-2 py-0.5 font-medium text-brand-700 hover:bg-brand-50 dark:text-brand-300 dark:hover:bg-brand-900/40">
        {t('dl.backToLibrary')}
      </Link>
      <button type="button" aria-label={t('common.dismiss')} onClick={() => useViewer.getState().setOrigin(null)} className="grid size-5 place-items-center rounded-full text-neutral-400 hover:bg-neutral-100 hover:text-neutral-700 dark:hover:bg-neutral-800 dark:hover:text-white">
        <X size={12} />
      </button>
    </div>
  )
}

function PasswordPrompt({ wrong, onSubmit }: { wrong: boolean; onSubmit: (pw: string) => void }) {
  const tr = useT()
  const [pw, setPw] = useState('')
  return (
    <div className="flex h-full items-center justify-center p-8">
      <form
        onSubmit={(e) => {
          e.preventDefault()
          onSubmit(pw)
        }}
        className="flex w-full max-w-sm flex-col gap-3 rounded-xl border border-neutral-200 bg-white p-6 shadow-lg dark:border-neutral-700 dark:bg-neutral-900"
      >
        <div className="flex items-center gap-2 font-semibold">
          <Lock size={18} className="text-brand-600" /> {tr('viewer.viewerPage.thisPdfIsPasswordProtected')}
        </div>
        <input type="password" autoFocus aria-label={tr('common.password')} value={pw} onChange={(e) => setPw(e.target.value)} placeholder={tr('common.password')} className={inputCls} />
        {wrong && <p className="text-xs text-red-600">{tr('viewer.viewerPage.incorrectPasswordTryAgain')}</p>}
        <button type="submit" className={btnPrimaryCls} disabled={!pw}>
          {tr('common.open')}
        </button>
      </form>
    </div>
  )
}

function Toasts() {
  const tr = useT()
  const toasts = useViewer((s) => s.toasts)
  const dismiss = useViewer((s) => s.dismissToast)
  if (!toasts.length) return null
  const icon = { info: <Info size={15} />, success: <CheckCircle2 size={15} className="text-emerald-500" />, warning: <AlertTriangle size={15} className="text-amber-500" />, error: <XCircle size={15} className="text-red-500" /> }
  return (
    <div className="pointer-events-none fixed bottom-12 right-4 z-[60] flex w-80 max-w-[calc(100vw-2rem)] flex-col gap-2" role="status" aria-live="polite">
      {toasts.map((t) => (
        <div key={t.id} className="v-fade-in pointer-events-auto flex items-start gap-2 rounded-lg border border-neutral-200 bg-white/95 p-3 text-xs shadow-lg backdrop-blur dark:border-neutral-700 dark:bg-neutral-900/95">
          <span className="mt-0.5 shrink-0">{icon[t.kind]}</span>
          <span className="flex-1 break-words">{t.text}</span>
          {t.action && (
            <button
              type="button"
              onClick={() => {
                dismiss(t.id)
                t.action?.onClick()
              }}
              className="-my-0.5 shrink-0 rounded bg-brand-600 px-2 py-0.5 font-medium text-white hover:bg-brand-700"
            >
              {t.action.label}
            </button>
          )}
          <button type="button" aria-label={tr('common.dismiss')} onClick={() => dismiss(t.id)} className="text-neutral-400 hover:text-neutral-700 dark:hover:text-white">
            <X size={13} />
          </button>
        </div>
      ))}
    </div>
  )
}

/** The free trial does not cover this document: it is used up, or running on another PDF. */
function trialBlocks(st: TrialStatus | null, fileId: string): boolean {
  if (!st?.enabled) return false
  if (st.state === 'used') return true
  if (st.state !== 'active') return false
  if (revivedIds.has(fileId)) return false // our own re-upload of the open (trial) document
  return !(st.file_ids ?? []).includes(fileId) && st.root_file_id !== fileId
}
