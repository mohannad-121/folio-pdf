import clsx from 'clsx'
import { AlertTriangle, CheckCircle2, FileUp, Globe, Info, Lock, X, XCircle } from 'lucide-react'
import { useCallback, useEffect, useLayoutEffect, useMemo, useState } from 'react'
import { useDropzone } from 'react-dropzone'
import { useNavigate, useParams, useSearchParams } from 'react-router-dom'
import { downloadUrl, getPdfInfo, uploadFiles, ApiError } from '../lib/api'
import { handleGatingError } from '../lib/upgrade'
import { addFormFields, applyEdits, fetchPdfBytes, getAnnotations, getFormFields, getLinks, getImages, normaliseUrlInput } from './api'
import { documentFingerprint, fullScreenAsked, loadBookmarks, loadGuides, normaliseBookmarks, pageMapAfterSave, rememberFullScreenAsked, saveBookmarks, saveGuides } from './bookmarks'
import { BookmarkDialog } from './components/BookmarksPanel'
import CustomizeToolbarDialog from './components/CustomizeToolbarDialog'
import DocumentView from './components/DocumentView'
import EmbedDialog from './components/EmbedDialog'
import InfoDialog from './components/InfoDialog'
import OpenUrlDialog from './components/OpenUrlDialog'
import OrganizeGrid from './components/OrganizeGrid'
import PrintDialog from './components/PrintDialog'
import Presentation from './components/Presentation'
import PropertiesPanel from './components/PropertiesPanel'
import ReadAloud from './components/ReadAloud'
import RedactSearchDialog from './components/RedactSearchDialog'
import ReflowView from './components/ReflowView'
import Sidebar from './components/Sidebar'
import ShortcutsDialog from './components/ShortcutsDialog'
import SignatureDialog from './components/SignatureDialog'
import StatusBar from './components/StatusBar'
import TabStrip from './components/TabStrip'
import Toolbar from './components/Toolbar'
import WhatsNewDialog from './components/WhatsNewDialog'
import { btnCls, btnPrimaryCls, inputCls, Spinner } from './components/ui'
import { desktopBridge } from './desktop'
import { useClipboard } from './hooks/useClipboard'
import { runCommand, useKeyboardShortcuts, useTabShortcuts } from './hooks/useKeyboardShortcuts'
import { useOpenDocuments } from './hooks/useOpenDocuments'
import { useTabActions } from './hooks/useTabActions'
import { serializeOps } from './ops'
import { loadDocument, PasswordRequiredError } from './pdfjs'
import { enterPresentation } from './presentation'
import { tabTitleOf, useShell } from './shell'
import { docStore, useDirtyCount, useViewer } from './store'
import type { CommandId } from './shortcuts'
import type { Mode } from './types'
import { acquireWakeLock } from './wakeLock'
import './viewer.css'

/** Desktop menu commands that map onto viewer commands (see desktop/src/main.js). */
const MENU_COMMANDS = new Set<string>(['print', 'shortcuts', 'customize-toolbar', 'go-to-page', 'find', 'find-replace', 'full-screen', 'rotate-cw', 'rotate-ccw', 'first-page', 'last-page', 'zoom-in', 'zoom-out', 'zoom-reset'])
const menuActions = {
  save: () => undefined,
  download: () => undefined,
  print: () => useViewer.getState().setDialog('print'),
}

const TOOL_MODES: Record<string, Mode> = {
  edit: 'select',
  view: 'select',
  sign: 'sign',
  stamp: 'stamp',
  redact: 'redact',
  organize: 'organize',
  'fill-form': 'forms',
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
  const { fileId } = useParams()
  const [params, setParams] = useSearchParams()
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
  const { openFiles } = useOpenDocuments()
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
      bridge.onOpenFile(({ fileId: id }) => {
        if (id && /^[0-9a-f]{32}$/.test(id)) navigate(`/view/${id}`)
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
      void openFiles(files).catch(() => undefined)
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
        e.preventDefault()
        e.dataTransfer.dropEffect = 'copy'
        if (!dragOver) setDragOver(true)
      }}
      onDragLeave={(e) => {
        if (!e.currentTarget.contains(e.relatedTarget as Node | null)) setDragOver(false)
      }}
      onDrop={onDrop}
    >
      {tabs.length > 0 && <TabStrip />}
      <div className="min-h-0 flex-1">{showViewer ? <Viewer key={fileId} fileId={fileId} tool={activeTab.tool} /> : !fileId && !activeId ? <OpenDropzone /> : null}</div>
      <OpenUrlDialog />
      <Toasts />
      {dragOver && (
        <div className="pointer-events-none absolute inset-2 z-[80] grid place-items-center rounded-2xl border-2 border-dashed border-brand-500 bg-brand-50/80 text-sm font-medium text-brand-800 backdrop-blur-sm dark:bg-brand-950/70 dark:text-brand-100">
          <span className="flex items-center gap-2">
            <FileUp size={18} /> Drop to open in a new tab
          </span>
        </div>
      )}
    </div>
  )
}

function OpenDropzone() {
  const { openFiles, busy, progress } = useOpenDocuments()
  const [error, setError] = useState<string | null>(null)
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
  const { getRootProps, getInputProps, isDragActive, open } = useDropzone({ onDrop, accept: { 'application/pdf': ['.pdf'] }, multiple: true, noClick: true })
  return (
    <div {...getRootProps()} className={clsx('flex h-full flex-col items-center justify-center p-8 transition', isDragActive && 'bg-brand-50 dark:bg-brand-950/30')}>
      <input {...getInputProps({ id: 'v-open-input-empty' })} />
      <div className={clsx('flex w-full max-w-xl flex-col items-center gap-4 rounded-2xl border-2 border-dashed p-12 text-center', isDragActive ? 'border-brand-500' : 'border-neutral-300 dark:border-neutral-700')}>
        <span className="grid h-14 w-14 place-items-center rounded-full bg-brand-100 text-brand-700 dark:bg-brand-900/50 dark:text-brand-200">
          <FileUp size={26} />
        </span>
        <h1 className="text-xl font-semibold">Drop a PDF to open</h1>
        <p className="text-sm text-neutral-500">View, annotate, edit text, fill forms, sign, redact and organize pages, all in your browser. Open several files to work in tabs.</p>
        {busy ? (
          <div className="flex items-center gap-2 text-sm text-neutral-600 dark:text-neutral-300">
            <Spinner /> Uploading… {Math.round(progress * 100)}%
          </div>
        ) : (
          <div className="flex flex-wrap items-center justify-center gap-2">
            <button type="button" onClick={open} className={btnPrimaryCls}>
              Choose files
            </button>
            <button type="button" onClick={() => useShell.getState().setUrlDialog({ initial: '' })} className={btnCls}>
              <Globe size={15} /> Open from URL…
            </button>
          </div>
        )}
        {error && <p className="text-sm text-red-600">{error}</p>}
      </div>
    </div>
  )
}

function Viewer({ fileId, tool }: { fileId: string; tool: string | null }) {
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
  const dirty = useDirtyCount()
  const tabActions = useTabActions()
  const [needPassword, setNeedPassword] = useState<{ wrong: boolean } | null>(null)
  const [saving, setSaving] = useState(false)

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
        const msg = e instanceof ApiError && e.status === 404 ? 'File not found. It may have expired.' : (e as Error).message
        st().setLoading(false, msg)
        useShell.getState().setTabError(fileId, true)
      }
    },
    [fileId, tool],
  )

  useEffect(() => {
    // Switching back to a tab that is already loaded keeps its state; only new tabs load.
    const s = docStore(fileId)?.getState()
    if (!s || (s.fileId === fileId && s.doc)) return
    // Deferred so React finishes committing before the async load mutates state.
    const t = setTimeout(() => void load(), 0)
    return () => clearTimeout(t)
  }, [load, fileId])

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

  // The tab shows a dot while this document has unsaved changes.
  useEffect(() => {
    useShell.getState().setTabDirty(fileId, dirty > 0)
  }, [fileId, dirty])

  // Picking an editing tool leaves the text-only reflow view.
  useEffect(() => {
    if (mode !== 'select' && useShell.getState().reflow) useShell.getState().setReflow(false)
  }, [mode])

  // ---- actions -----------------------------------------------------------------
  const save = useCallback(async () => {
    const s = useViewer.getState()
    if (saving || !s.fileId) return
    if (!s.ops.length && !s.newFields.length) {
      s.notify('info', 'Nothing to save')
      return
    }
    const hasRedact = s.ops.some((p) => p.op.type === 'redact')
    if (hasRedact && !window.confirm('Redactions permanently remove the underlying content and cannot be undone after saving. Apply them now?')) return
    setSaving(true)
    try {
      let fid = s.fileId
      let warnings: string[] = []
      if (s.newFields.length) {
        const r = await addFormFields(fid, s.newFields)
        if (!r.outputs[0]) throw new Error('add-fields returned no output')
        fid = r.outputs[0].file_id
        warnings = warnings.concat(r.warnings ?? [])
      }
      if (s.ops.length) {
        const r = await applyEdits(fid, serializeOps(s.ops), s.flattenOnSave)
        if (!r.outputs[0]) throw new Error('apply returned no output')
        fid = r.outputs[0].file_id
        warnings = warnings.concat(r.warnings ?? [])
        const failed = r.data?.failed
        if (Array.isArray(failed) && failed.length) warnings.push(`${failed.length} operation(s) could not be applied`)
      }
      const oldId = s.fileId
      // Bookmarks and the current page follow their pages when the save deleted or moved some.
      const mapPage = pageMapAfterSave(serializeOps(s.ops), s.info?.page_count ?? 0)
      s.clearEdits()
      // The tab now shows the saved file (same position, same view, same bookmarks).
      useShell.getState().replaceTab(oldId, fid, mapPage)
      const next = docStore(fid)?.getState()
      for (const w of warnings) next?.notify('warning', w)
      next?.notify('success', 'Saved')
      // Only follow the saved file in the URL if the user is still on this tab.
      if (useShell.getState().activeId === fid) navigate(`/view/${fid}${window.location.search}`, { replace: true })
    } catch (e) {
      if (handleGatingError(e)) s.notify('info', 'Saving these edits needs a higher plan')
      else s.notify('error', `Save failed: ${(e as Error).message}`)
    } finally {
      setSaving(false)
    }
  }, [navigate, saving])

  const download = useCallback(() => {
    const a = document.createElement('a')
    a.href = downloadUrl(fileId)
    a.download = ''
    a.click()
  }, [fileId])

  // Ctrl+P, the toolbar and the desktop File > Print… menu all open the Print dialog.
  const print = useCallback(() => useViewer.getState().setDialog('print'), [])

  const actions = useMemo(
    () => ({
      save: () => void save(),
      download,
      print,
      saving,
    }),
    [save, download, print, saving],
  )
  useKeyboardShortcuts(ready && !presenting, actions)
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
  if (loadError) {
    return (
      <div className="flex h-full flex-col items-center justify-center gap-3 p-8 text-center">
        <XCircle className="text-red-500" size={32} />
        <p className="text-sm text-neutral-700 dark:text-neutral-300">{loadError}</p>
        <div className="flex gap-2">
          <button type="button" className={btnCls} onClick={() => void load()}>
            Try again
          </button>
          <button type="button" className={btnCls} onClick={() => tabActions.closeTab(fileId)}>
            Close tab
          </button>
        </div>
      </div>
    )
  }
  if (loading || !ready) {
    return (
      <div className="flex h-full items-center justify-center gap-3 text-sm text-neutral-500">
        <Spinner /> Loading document…
      </div>
    )
  }

  const center = reflow ? <ReflowView /> : mode === 'organize' ? <OrganizeGrid /> : <DocumentView />
  const sideOk = mode !== 'organize' && !reflow
  return (
    <div className="flex h-full flex-col bg-neutral-100 dark:bg-neutral-900">
      <Toolbar actions={actions} />
      {dialog === 'readaloud' && <ReadAloud onClose={() => useViewer.getState().setDialog(null)} />}
      {dirty > 0 && <UnsavedBanner count={dirty} onSave={() => void save()} saving={saving} />}
      <div className="relative flex min-h-0 flex-1">
        {sidebarOpen && sideOk && <Sidebar />}
        {/* Pages keep left-to-right geometry even when the interface is right-to-left. */}
        <div className="relative min-w-0 flex-1" dir="ltr">
          {center}
        </div>
        {propsOpen && sideOk && <PropertiesPanel />}
      </div>
      <StatusBar />
      <input id="v-image-input" type="file" accept="image/png,image/jpeg,image/webp,image/gif" className="hidden" onChange={(e) => void onImagePicked(e.target.files?.[0]).then(() => (e.target.value = ''))} />
      {dialog === 'signature' && <SignatureDialog onClose={() => useViewer.getState().setDialog(null)} />}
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
      {presenting && <Presentation />}
    </div>
  )
}

function UnsavedBanner({ count, onSave, saving }: { count: number; onSave: () => void; saving: boolean }) {
  return (
    <div className="flex h-8 items-center gap-3 border-b border-amber-200 bg-amber-50 px-3 text-xs text-amber-900 dark:border-amber-900/60 dark:bg-amber-950/40 dark:text-amber-200">
      <AlertTriangle size={14} />
      <span>
        {count} unsaved change{count === 1 ? '' : 's'}
      </span>
      <button type="button" onClick={onSave} disabled={saving} className="rounded bg-amber-600 px-2 py-0.5 font-medium text-white hover:bg-amber-700 disabled:opacity-50">
        {saving ? 'Saving…' : 'Save now'}
      </button>
      <button
        type="button"
        onClick={() => {
          if (window.confirm('Discard all pending changes?')) useViewer.getState().clearEdits()
        }}
        className="rounded px-2 py-0.5 hover:bg-amber-100 dark:hover:bg-amber-900/40"
      >
        Discard
      </button>
    </div>
  )
}

function PasswordPrompt({ wrong, onSubmit }: { wrong: boolean; onSubmit: (pw: string) => void }) {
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
          <Lock size={18} className="text-brand-600" /> This PDF is password protected
        </div>
        <input type="password" autoFocus value={pw} onChange={(e) => setPw(e.target.value)} placeholder="Password" className={inputCls} />
        {wrong && <p className="text-xs text-red-600">Incorrect password. Try again.</p>}
        <button type="submit" className={btnPrimaryCls} disabled={!pw}>
          Open
        </button>
      </form>
    </div>
  )
}

function Toasts() {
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
          <button type="button" aria-label="Dismiss" onClick={() => dismiss(t.id)} className="text-neutral-400 hover:text-neutral-700 dark:hover:text-white">
            <X size={13} />
          </button>
        </div>
      ))}
    </div>
  )
}
