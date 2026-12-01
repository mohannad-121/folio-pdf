/**
 * "Signatures & stamps" column at the left of the pages while the Sign or Stamp tool is active:
 * the saved signatures and the recently used stamps as thumbnails, in one place. Drag one onto a
 * page to place it there (pointer events, so mouse, pen and touch all work), or click it to arm it
 * for click-to-place; choosing a stamp while signing (or the reverse) switches the tool. Each
 * section can upload a file the user already has (button, or drop an image from the computer):
 * see uploadMarks.ts. Placement goes through the page overlay's own click code (placeDrop.ts).
 */
import clsx from 'clsx'
import { ChevronsLeft, History, Loader2, Plus, Upload, X } from 'lucide-react'
import { useEffect, useRef, useState, type ReactNode } from 'react'
import { createPortal } from 'react-dom'
import { downloadUrl } from '../../lib/api'
import { useT } from '../../lib/i18n'
import type { StampPick } from '../designTypes'
import { useLocalSignatures } from '../hooks/useLocalSignatures'
import { pageAt, placeOnPage } from '../placeDrop'
import { forgetStamp, useRecentStamps } from '../recentStamps'
import { useViewer } from '../store'
import type { SavedSignature } from '../types'
import { useNarrow } from '../workspace/store'
import { Thumb } from './StampLibrary'
import { ensureLocalStampFile, ensureSignatureFile, isImageFile, isPdfFile, localPick, uploadSignatureFile, uploadStampFile } from '../uploadMarks'
import { isLocalStampId, removeLocalStamp, useLocalStamps } from '../localStamps'

const COLLAPSED_KEY = 'folio.viewer.recentPanel.collapsed'

function loadCollapsed(fallback: boolean): boolean {
  try {
    const v = localStorage.getItem(COLLAPSED_KEY)
    return v == null ? fallback : v === '1'
  } catch {
    return fallback
  }
}

function saveCollapsed(v: boolean) {
  try {
    localStorage.setItem(COLLAPSED_KEY, v ? '1' : '0')
  } catch {
    // blocked storage: the choice lasts for this view only
  }
}

function armSignature(sig: SavedSignature) {
  const s = useViewer.getState()
  s.setActiveSignature(sig)
  if (s.signPlacement === 'date') s.setSignPlacement('signature')
  if (s.mode !== 'sign') s.setMode('sign')
  // Re-upload the image if the server lost it (temporary files); updates the active signature.
  void ensureSignatureFile(sig).catch(() => undefined)
}

function armStamp(pick: StampPick) {
  const s = useViewer.getState()
  s.setStampPick(pick)
  if (s.mode !== 'stamp') s.setMode('stamp')
  if (pick.local) void ensureLocalStampFile(pick).catch(() => undefined)
}

export default function RecentPlacePanel() {
  const t = useT()
  const mode = useViewer((s) => s.mode)
  const narrow = useNarrow()
  const [collapsed, setCollapsed] = useState(() => loadCollapsed(narrow))
  const toggle = (v: boolean) => {
    setCollapsed(v)
    saveCollapsed(v)
  }
  if (mode !== 'sign' && mode !== 'stamp') return null

  if (collapsed) {
    return (
      <div className="flex h-full w-10 shrink-0 flex-col items-center border-e border-neutral-200 bg-white py-2 dark:border-neutral-800 dark:bg-neutral-950">
        <button type="button" onClick={() => toggle(false)} aria-label={t('rp.expand')} data-tip={t('rp.expand')} className="v-tip grid size-8 place-items-center rounded-md text-neutral-500 hover:bg-neutral-100 hover:text-neutral-900 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand-500 dark:hover:bg-neutral-800 dark:hover:text-white">
          <History size={16} />
        </button>
      </div>
    )
  }

  return (
    <aside aria-label={t('rp.titleBoth')} className="flex h-full w-48 shrink-0 flex-col border-e border-neutral-200 bg-white dark:border-neutral-800 dark:bg-neutral-950">
      <div className="flex items-center gap-1 border-b border-neutral-200 px-3 py-2 dark:border-neutral-800">
        <h2 className="min-w-0 flex-1 truncate text-xs font-semibold uppercase tracking-wide text-neutral-500 dark:text-neutral-400">{t('rp.titleBoth')}</h2>
        <button type="button" onClick={() => toggle(true)} aria-label={t('rp.collapse')} data-tip={t('rp.collapse')} data-tip-side="bottom" className="v-tip grid size-6 shrink-0 place-items-center rounded-md text-neutral-500 hover:bg-neutral-100 hover:text-neutral-900 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand-500 dark:hover:bg-neutral-800 dark:hover:text-white">
          <ChevronsLeft size={15} className="rtl:rotate-180" />
        </button>
      </div>
      <div className="min-h-0 flex-1 space-y-4 overflow-y-auto p-2">
        {/* The current tool's section comes first. */}
        {mode === 'sign' ? (
          <>
            <SignatureList />
            <StampList />
          </>
        ) : (
          <>
            <StampList />
            <SignatureList />
          </>
        )}
        <p className="px-0.5 text-[11px] leading-snug text-neutral-400">{t('rp.hint')}</p>
      </div>
    </aside>
  )
}

function SignatureList() {
  const t = useT()
  const { signatures, remove } = useLocalSignatures()
  const active = useViewer((s) => (s.mode !== 'sign' || s.signPlacement === 'date' ? null : s.activeSignature?.id))
  return (
    <Section
      title={t('rp.sigSection')}
      lead={
        <button type="button" onClick={() => useViewer.getState().setDialog('signature')} className={addBtn}>
          <Plus size={14} /> {t('rp.newSignature')}
        </button>
      }
      accept="image/png,image/jpeg,image/webp,image/gif,image/bmp" acceptFile={isImageFile} upload={uploadSignatureFile} uploadLabel={t('rp.uploadSignature')} done={t('rp.signatureAdded')}>
      {signatures.length === 0 ? (
        <p className="px-1 py-2 text-center text-[11px] leading-relaxed text-neutral-400">{t('rp.noSignatures')}</p>
      ) : (
        <ul className="flex flex-col gap-1.5">
          {signatures.map((sig) => (
            <li key={sig.id}>
              <DragItem
                label={sig.label}
                active={active === sig.id}
                onArm={() => armSignature(sig)}
                removeLabel={t('rp.removeSignature')}
                onRemove={() => remove(sig.id)}
                ghost={<img src={sig.preview || downloadUrl(sig.file_id, true)} alt="" className="h-full w-full object-contain" draggable={false} />}
              >
                <img src={sig.preview || downloadUrl(sig.file_id, true)} alt={sig.label} className="h-12 w-full object-contain" draggable={false} />
              </DragItem>
            </li>
          ))}
        </ul>
      )}
    </Section>
  )
}

function StampList() {
  const t = useT()
  const recent = useRecentStamps()
  const locals = useLocalStamps()
  // Stamps kept in this browser always show (first); then the recent library stamps.
  const stamps = [...locals.map(localPick), ...recent.filter((p) => !isLocalStampId(p.id))]
  const active = useViewer((s) => (s.mode === 'stamp' ? s.stampPick?.id : null))
  return (
    <Section title={t('rp.stampSection')} accept="image/png,image/jpeg,image/webp,image/gif,image/bmp,application/pdf,.pdf" acceptFile={(f) => isImageFile(f) || isPdfFile(f)} upload={uploadStampFile} uploadLabel={t('rp.uploadStamp')} done={t('rp.stampAdded')}>
      {!stamps.length ? (
        <p className="px-1 py-2 text-center text-[11px] leading-relaxed text-neutral-400">{t('rp.noStamps')}</p>
      ) : (
        <ul className="flex flex-col gap-1.5">
          {stamps.map((p) => (
            <li key={p.id}>
              <DragItem
                label={p.label}
                active={active === p.id}
                onArm={() => armStamp(p)}
                removeLabel={p.local ? t('rp.deleteStamp') : t('rp.remove')}
                onRemove={() => {
                  forgetStamp(p.id)
                  if (p.local) removeLocalStamp(p.id)
                }}
                ghost={p.local ? <img src={p.local.preview} alt="" className="h-full w-full object-contain" draggable={false} /> : <Thumb id={p.id} alt="" className="h-full w-full" />}
              >
                {p.local ? <img src={p.local.preview} alt={p.label} className="h-10 w-full object-contain" draggable={false} /> : <Thumb id={p.id} alt={p.label} className="h-10 w-full" />}
                <span className="mt-0.5 block w-full truncate text-center text-[10px] text-neutral-500">{p.label}</span>
              </DragItem>
            </li>
          ))}
        </ul>
      )}
    </Section>
  )
}

const addBtn =
  'inline-flex h-8 w-full items-center justify-center gap-1 rounded-md border border-dashed border-neutral-300 text-xs font-medium text-neutral-700 hover:border-brand-400 hover:bg-brand-50/60 hover:text-brand-700 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand-500 disabled:opacity-60 dark:border-neutral-700 dark:text-neutral-200 dark:hover:bg-brand-950/30 dark:hover:text-brand-200'

/**
 * One section of the panel with an Upload button and a drop area for files from the computer
 * (`data-own-drop` keeps the viewer from opening dropped files as documents).
 */
function Section({ title, lead, accept, acceptFile, upload, uploadLabel, done, children }: { title: string; lead?: ReactNode; accept: string; acceptFile: (f: File) => boolean; upload: (f: File) => Promise<unknown>; uploadLabel: string; done: string; children: ReactNode }) {
  const t = useT()
  const input = useRef<HTMLInputElement>(null)
  const [busy, setBusy] = useState(false)
  const [over, setOver] = useState(false)
  const run = async (file: File | undefined) => {
    if (!file || busy) return
    const notify = useViewer.getState().notify
    if (!acceptFile(file)) {
      notify('error', t('rp.wrongFile'))
      return
    }
    setBusy(true)
    try {
      await upload(file)
      notify('success', done)
    } catch (e) {
      notify('error', `${t('rp.uploadFailed')} ${(e as Error).message ?? ''}`.trim())
    } finally {
      setBusy(false)
    }
  }
  const hasFiles = (e: React.DragEvent) => Array.from(e.dataTransfer.types).includes('Files')
  return (
    <section
      data-own-drop
      aria-label={title}
      onDragOver={(e) => {
        if (!hasFiles(e)) return
        e.preventDefault()
        e.dataTransfer.dropEffect = 'copy'
        if (!over) setOver(true)
      }}
      onDragLeave={(e) => {
        if (!e.currentTarget.contains(e.relatedTarget as Node | null)) setOver(false)
      }}
      onDrop={(e) => {
        if (!hasFiles(e)) return
        e.preventDefault()
        setOver(false)
        void run(e.dataTransfer.files[0])
      }}
      className={clsx('flex flex-col gap-1.5 rounded-lg p-1 transition', over && 'bg-brand-50 ring-2 ring-brand-400 dark:bg-brand-950/40')}
    >
      <h3 className="px-0.5 text-[11px] font-semibold text-neutral-700 dark:text-neutral-200">{title}</h3>
      {lead}
      <input ref={input} type="file" accept={accept} className="hidden" onChange={(e) => void run(e.target.files?.[0]).finally(() => (e.target.value = ''))} />
      <button type="button" disabled={busy} onClick={() => input.current?.click()} className={addBtn}>
        {busy ? <Loader2 size={14} className="animate-spin" /> : <Upload size={14} />} {busy ? t('rp.uploading') : uploadLabel}
      </button>
      {over ? <p className="rounded-md border-2 border-dashed border-brand-400 px-1 py-4 text-center text-[11px] font-medium text-brand-700 dark:text-brand-200">{t('rp.dropHere')}</p> : children}
    </section>
  )
}

const DRAG_THRESHOLD = 5

/** A thumbnail that arms its item on click and places it where it is dropped on a page. */
function DragItem({ label, active, onArm, onRemove, removeLabel, ghost, children }: { label: string; active: boolean; onArm: () => void; onRemove: () => void; removeLabel: string; ghost: ReactNode; children: ReactNode }) {
  const t = useT()
  const start = useRef<{ x: number; y: number; id: number } | null>(null)
  const target = useRef<HTMLElement | null>(null)
  const justDragged = useRef(false)
  const [drag, setDrag] = useState<{ x: number; y: number; over: boolean } | null>(null)

  const setTarget = (page: HTMLElement | null) => {
    if (target.current === page) return
    target.current?.classList.remove('v-drop-target')
    page?.classList.add('v-drop-target')
    target.current = page
  }
  const end = () => {
    start.current = null
    setTarget(null)
    setDrag(null)
  }

  // Escape cancels a drag in progress.
  const dragging = drag != null
  useEffect(() => {
    if (!dragging) return
    const onKey = (e: KeyboardEvent) => {
      if (e.key !== 'Escape') return
      e.preventDefault()
      justDragged.current = true
      start.current = null
      target.current?.classList.remove('v-drop-target')
      target.current = null
      setDrag(null)
    }
    window.addEventListener('keydown', onKey, true)
    return () => window.removeEventListener('keydown', onKey, true)
  }, [dragging])
  useEffect(() => () => target.current?.classList.remove('v-drop-target'), [])

  return (
    <div className="group relative">
      <button
        type="button"
        title={label}
        aria-label={t('rp.dragItem', { label })}
        aria-pressed={active}
        onClick={() => {
          if (justDragged.current) {
            justDragged.current = false
            return
          }
          onArm()
        }}
        onPointerDown={(e) => {
          if (e.button !== 0) return
          justDragged.current = false
          start.current = { x: e.clientX, y: e.clientY, id: e.pointerId }
          e.currentTarget.setPointerCapture(e.pointerId)
        }}
        onPointerMove={(e) => {
          const s = start.current
          if (!s || s.id !== e.pointerId) return
          if (!drag && Math.hypot(e.clientX - s.x, e.clientY - s.y) < DRAG_THRESHOLD) return
          e.preventDefault()
          const page = pageAt(e.clientX, e.clientY)
          setTarget(page)
          setDrag({ x: e.clientX, y: e.clientY, over: !!page })
        }}
        onPointerUp={(e) => {
          const s = start.current
          if (!s || s.id !== e.pointerId) return
          if (drag) {
            justDragged.current = true
            const page = pageAt(e.clientX, e.clientY)
            end()
            if (page) {
              onArm()
              placeOnPage(page, { clientX: e.clientX, clientY: e.clientY, free: e.altKey })
            }
          } else start.current = null
        }}
        onPointerCancel={end}
        className={clsx(
          'block w-full cursor-grab touch-none select-none rounded-md border bg-white p-1.5 active:cursor-grabbing focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand-500 dark:bg-neutral-100',
          active ? 'border-brand-500 ring-2 ring-brand-500/30' : 'border-neutral-200 hover:border-brand-400 dark:border-neutral-700',
          drag && 'opacity-50',
        )}
      >
        {children}
      </button>
      <button
        type="button"
        aria-label={removeLabel}
        data-tip={removeLabel}
        onClick={onRemove}
        className="v-tip absolute end-1 top-1 grid size-5 place-items-center rounded bg-white/90 text-neutral-400 opacity-0 shadow-sm hover:text-red-600 focus-visible:opacity-100 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand-500 group-hover:opacity-100 [@media(hover:none)]:opacity-100 dark:bg-neutral-200/90 dark:text-neutral-500"
      >
        <X size={12} />
      </button>
      {drag &&
        createPortal(
          <div aria-hidden className={clsx('pointer-events-none fixed z-[100] h-12 w-32 -translate-x-1/2 -translate-y-1/2 rounded-md bg-white/80 p-1 shadow-lg ring-1 transition-opacity motion-reduce:transition-none', drag.over ? 'opacity-90 ring-brand-500' : 'opacity-60 ring-neutral-300')} style={{ left: drag.x, top: drag.y }}>
            {ghost}
          </div>,
          document.body,
        )}
    </div>
  )
}
