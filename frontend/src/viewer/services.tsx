/**
 * The viewer's service UIs (pages/plugins/<module>/ components, lazily mounted): the Share dialog,
 * cloud Open / Save dialogs, "Open from library", the desktop "Save to Library" bridge and the
 * resizable AI Assistant dock. The actions they call are in serviceActions.ts.
 */
import { lazy, useCallback, useEffect, useRef, useState, type KeyboardEvent, type PointerEvent } from 'react'
import { useNavigate } from 'react-router-dom'
import { X } from 'lucide-react'
import { create } from 'zustand'
import { getJson } from '../lib/api'
import { translate, useT } from '../lib/i18n'
import ServiceBoundary from '../components/services/ServiceBoundary'
import { LazyCloudPicker, LazyShareDialog } from '../components/services/lazy'
import { hasOptional, loadOptional } from '../components/services/optional'
import LibraryPicker from '../components/services/LibraryPicker'
import { openStoredInTabs } from './serviceActions'
import { desktopBridge } from './desktop'
import { useShell } from './shell'
import { useViewer } from './store'
import { Spinner } from './components/ui'

// The AI plugin is optional: without it the dock shows "unavailable" instead of breaking the build.
const AssistantBody = lazy(async () => {
  const [ai, ui, body] = await Promise.all([loadOptional('ai'), loadOptional('aiUi'), import('./AssistantBody')])
  const Body = body.default
  function AiAssistantBody({ fileId }: { fileId: string }) {
    return <Body fileId={fileId} ai={ai} ui={ui} />
  }
  return { default: AiAssistantBody }
})

// ---- "Ask AI" from the page (selection menu) --------------------------------------------------------

/** A question waiting for the assistant panel: AssistantBody passes it as the panel's ask-on-ready prop. */
export const useAssistantAsk = create<{ question: string | null; nonce: number }>()(() => ({ question: null, nonce: 0 }))

/** Open the assistant dock and ask `question` as soon as it is ready. */
export function askAssistant(question: string): void {
  useAssistantAsk.setState((s) => ({ question, nonce: s.nonce + 1 }))
  useShell.getState().setAssistant({ open: true })
}

let aiStatus: Promise<boolean> | null = null
const useAiFlag = create<{ enabled: boolean | null }>()(() => ({ enabled: null }))

/** True when the AI plugin is in this build and the server has AI switched on (cached per session). */
export function useAiEnabled(): boolean {
  const enabled = useAiFlag((s) => s.enabled)
  useEffect(() => {
    if (enabled !== null) return
    if (!hasOptional('ai')) {
      useAiFlag.setState({ enabled: false })
      return
    }
    aiStatus ??= getJson<{ enabled?: boolean }>('/api/ai/status')
      .then((s) => !!s.enabled)
      .catch(() => {
        aiStatus = null // retried next time (network error, signed out)
        return false
      })
    void aiStatus.then((on) => useAiFlag.setState({ enabled: on }))
  }, [enabled])
  return !!enabled
}

/** Dialogs and listeners for the services; mounted once by the viewer. */
export function ViewerServicesHost({ onSaveToLibrary, onOpenFromLibrary }: { onSaveToLibrary?: () => void; onOpenFromLibrary?: () => void }) {
  const dialog = useViewer((s) => s.dialog)
  const fileId = useViewer((s) => s.fileId)
  const activeTab = useShell((s) => s.tabs.find((t) => t.fileId === s.activeId))
  const navigate = useNavigate()
  const close = () => useViewer.getState().setDialog(null)
  const failed = () => {
    close()
    useViewer.getState().notify('error', translate('svc.unavailable'))
  }

  // The AI assistant's "share" suggestion asks for the share dialog.
  useEffect(() => {
    const onShare = () => useViewer.getState().setDialog('share')
    window.addEventListener('folio:open-share', onShare)
    return () => window.removeEventListener('folio:open-share', onShare)
  }, [])

  // Desktop: File > Save to Library / Open from Library… (the picker opens here, in a new tab,
  // instead of leaving the viewer; the header bridge skips both while the viewer is mounted).
  const saveRef = useRef(onSaveToLibrary)
  const openRef = useRef(onOpenFromLibrary)
  useEffect(() => {
    saveRef.current = onSaveToLibrary
    openRef.current = onOpenFromLibrary
  }, [onSaveToLibrary, onOpenFromLibrary])
  useEffect(() => {
    const bridge = desktopBridge()
    if (!bridge?.onLibrary) return
    return bridge.onLibrary(({ action }) => {
      if (action === 'save') saveRef.current?.()
      else if (action === 'open') openRef.current?.()
    })
  }, [])

  const title = activeTab?.title
  const name = title && title !== 'Loading…' ? title : undefined
  const docId = activeTab?.library && activeTab.librarySynced === fileId ? activeTab.library : undefined
  return (
    <>
      {dialog === 'share' && fileId && (
        <ServiceBoundary failed={null} onError={failed}>
          <LazyShareDialog open docId={docId} fileId={docId ? undefined : fileId} name={name} onClose={close} />
        </ServiceBoundary>
      )}
      {dialog === 'cloud-save' && fileId && (
        <ServiceBoundary failed={null} onError={failed}>
          <LazyCloudPicker open mode="save" fileId={fileId} defaultName={name ? `${name.replace(/\.pdf$/i, '')}.pdf` : undefined} onClose={close} onSaved={close} />
        </ServiceBoundary>
      )}
      {dialog === 'cloud-open' && (
        <ServiceBoundary failed={null} onError={failed}>
          <LazyCloudPicker
            open
            mode="open"
            multiple
            onClose={close}
            onPicked={(files) => {
              close()
              openStoredInTabs(navigate, files)
            }}
          />
        </ServiceBoundary>
      )}
    </>
  )
}

/** "Open from library…" on the empty viewer page and in the toolbar's Cloud menu. */
export function LibraryOpenDialog({ open, onClose }: { open: boolean; onClose: () => void }) {
  const navigate = useNavigate()
  return <LibraryPicker open={open} onClose={onClose} multiple pdfOnly onPicked={(files, docs) => openStoredInTabs(navigate, files, docs)} />
}

const MIN_W = 300
const MAX_W = 720

/** Resizable right-hand AI Assistant panel (drag or arrow keys on the edge; Esc closes). */
export function AssistantDock() {
  const t = useT()
  const width = useShell((s) => s.assistant.width)
  const fileId = useViewer((s) => s.fileId)
  const drag = useRef<{ x: number; w: number } | null>(null)
  const [dragging, setDragging] = useState(false)
  const close = useCallback(() => useShell.getState().setAssistant({ open: false }), [])

  const onDown = (e: PointerEvent<HTMLDivElement>) => {
    drag.current = { x: e.clientX, w: width }
    e.currentTarget.setPointerCapture(e.pointerId)
    setDragging(true)
  }
  const onMove = (e: PointerEvent<HTMLDivElement>) => {
    if (!drag.current) return
    // The panel sits at the inline end: moving toward the start widens it (mirrored in RTL).
    const rtl = document.documentElement.dir === 'rtl'
    const dx = (e.clientX - drag.current.x) * (rtl ? 1 : -1)
    useShell.getState().setAssistant({ width: drag.current.w + dx })
  }
  const onUp = () => {
    drag.current = null
    setDragging(false)
  }
  const onKey = (e: KeyboardEvent<HTMLDivElement>) => {
    const step = e.shiftKey ? 64 : 16
    const rtl = document.documentElement.dir === 'rtl'
    if (e.key === 'ArrowLeft' || e.key === 'ArrowRight') {
      e.preventDefault()
      const grow = (e.key === 'ArrowLeft') !== rtl
      useShell.getState().setAssistant({ width: width + (grow ? step : -step) })
    } else if (e.key === 'Home' || e.key === 'End') {
      e.preventDefault()
      useShell.getState().setAssistant({ width: e.key === 'Home' ? MIN_W : MAX_W })
    }
  }

  if (!fileId) return null
  return (
    <aside
      aria-label={t('svc.assistant')}
      onKeyDown={(e) => {
        if (e.key === 'Escape' && !(e.target as HTMLElement).closest('textarea,input,select')) {
          e.stopPropagation()
          close()
        }
      }}
      style={{ '--v-ai-w': `${width}px` } as React.CSSProperties}
      className="v-ai-dock absolute inset-y-0 end-0 z-30 flex w-full flex-col border-s border-neutral-200 bg-white shadow-xl sm:w-[min(var(--v-ai-w),100%)] md:relative md:z-auto md:w-[var(--v-ai-w)] md:shrink-0 md:shadow-none dark:border-neutral-800 dark:bg-neutral-950"
    >
      <div
        role="separator"
        aria-orientation="vertical"
        aria-label={t('svc.assistantResize')}
        aria-valuemin={MIN_W}
        aria-valuemax={MAX_W}
        aria-valuenow={width}
        tabIndex={0}
        onPointerDown={onDown}
        onPointerMove={onMove}
        onPointerUp={onUp}
        onPointerCancel={onUp}
        onKeyDown={onKey}
        className={`absolute inset-y-0 -start-1 z-10 hidden w-2 cursor-col-resize touch-none focus-visible:outline-none md:block ${dragging ? 'bg-brand-500/40' : 'hover:bg-brand-500/25 focus-visible:bg-brand-500/40'}`}
      />
      <div className="flex h-10 shrink-0 items-center gap-2 border-b border-neutral-200 px-3 dark:border-neutral-800">
        <span className="flex-1 truncate text-sm font-semibold">{t('svc.assistant')}</span>
        <button type="button" onClick={close} aria-label={t('common.close')} className="grid size-7 place-items-center rounded-md text-neutral-500 hover:bg-neutral-100 hover:text-neutral-900 dark:hover:bg-neutral-800 dark:hover:text-white">
          <X size={15} />
        </button>
      </div>
      <div className="min-h-0 flex-1 overflow-hidden">
        <ServiceBoundary
          fallback={
            <div className="flex h-full items-center justify-center gap-2 text-sm text-neutral-500">
              <Spinner /> {t('svc.loading')}
            </div>
          }
        >
          <AssistantBody key={fileId} fileId={fileId} />
        </ServiceBoundary>
      </div>
    </aside>
  )
}

