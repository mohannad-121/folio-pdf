/**
 * Server-side document changes from the viewer panels (comments, layers, attachments, page
 * labels, destinations, links...). Each call produces a new file id. Unlike Save, the pages do not
 * move, so the tab keeps its store (view, scroll, panels): the store is re-keyed in place
 * (renameDocStore / useShell.renameTab), the route follows, and the pdf.js document is reloaded in
 * the background and swapped in without a loading screen.
 *
 * Changes are queued per document so a burst of actions (reply, then resolve...) each run against
 * the newest version. They are refused while there are unsaved pending edits: those edits were
 * made against the current version, and the user should save (or discard) them first.
 */
import { ApiError, getFile, getPdfInfo, uploadFiles, type ToolResult } from '../lib/api'
import { translate, type MessageKey } from '../lib/i18n'
import { handleGatingError } from '../lib/upgrade'
import { fetchPdfBytes, getAnnotations, getFormFields, getLinks } from './api'
import { documentFingerprint, saveBookmarks, saveGuides } from './bookmarks'
import type { PDFDocumentProxy } from 'pdfjs-dist'
import { loadDocument } from './pdfjs'
import { useShell } from './shell'
import { dirtyCountOf, docStore, useViewer, type AdoptSavedParams, type DocStore } from './store'

/** Stable React key for a tab whose file id changed through a server-side change. */
const viewKeys = new Map<string, string>()
export function viewKeyOf(fileId: string): string {
  return viewKeys.get(fileId) ?? fileId
}

/**
 * Previous file id -> the id its tab moved to (saves and server-side changes). The router applies
 * the new URL in a transition, so for a moment the route still names the old id while the tab
 * already has the new one: the viewer follows the tab instead of unmounting (which would reset the
 * scroll position and the panels).
 */
const movedTo = new Map<string, string>()
export function currentIdOf(fileId: string): string {
  let id = fileId
  for (let i = 0; i < 100 && movedTo.has(id); i++) id = movedTo.get(id)!
  return id
}

function rekeyView(oldId: string, newId: string): void {
  viewKeys.set(newId, viewKeyOf(oldId))
  viewKeys.delete(oldId)
  movedTo.set(oldId, newId)
}

let navigateTo: ((fileId: string) => void) | null = null
/** ViewerPage registers how to follow a new file id in the URL. */
export function setDocNavigator(fn: ((fileId: string) => void) | null): void {
  navigateTo = fn
}

let saveHandler: (() => unknown) | null = null
/** The viewer registers its Save action so "save first" prompts can offer it. */
export function setSaveHandler(fn: (() => unknown) | null): void {
  saveHandler = fn
}

/** Run the viewer's Save (panels that need a saved document offer it). */
export function requestSave(): void {
  void saveHandler?.()
}

/** A viewer is mounted and can save the active document. */
export function hasSaveHandler(): boolean {
  return !!saveHandler
}

/**
 * Run the viewer's Save and wait for it: the saved file id, or null when nothing was saved
 * (no viewer, nothing to save, cancelled or failed).
 */
export async function requestSaveAsync(): Promise<string | null> {
  if (!saveHandler) return null
  try {
    const r = await saveHandler()
    return typeof r === 'string' ? r : null
  } catch {
    return null
  }
}

const queues = new WeakMap<DocStore, Promise<unknown>>()

/**
 * Object renumbering across server changes. Some saves (layers: qpdf / garbage collection)
 * renumber objects and report `data.xref_map` (old -> new, only the ones that moved). A panel
 * that captured an xref from version A and runs its request against a newer version B (because
 * the request was queued behind another change) translates it with `translateXref`.
 */
interface Remap {
  from: string
  to: string
  map: Record<string, number>
}
const remaps = new WeakMap<DocStore, Remap[]>()

function xrefMapOf(r: ToolResult): Record<string, number> {
  const raw = (r.data as Record<string, unknown> | undefined)?.xref_map
  if (!raw || typeof raw !== 'object') return {}
  const out: Record<string, number> = {}
  for (const [k, v] of Object.entries(raw as Record<string, unknown>)) if (typeof v === 'number') out[k] = v
  return out
}

/** `xref` as numbered in version `from`, translated to version `to` of the same document. */
export function translateXref(store: DocStore, xref: number, from: string | null | undefined, to: string): number {
  if (!from || from === to) return xref
  const chain = remaps.get(store) ?? []
  let i = chain.findIndex((m) => m.from === from)
  if (i < 0) return xref
  let x = xref
  for (; i < chain.length; i++) {
    x = chain[i].map[String(x)] ?? x
    if (chain[i].to === to) break
  }
  return x
}

export interface ServerChangeOptions {
  /** Busy label (also shown while queued). */
  label: MessageKey
  /** Page content changed (layers flattened, art imported...): drop text / image caches. */
  contentChanged?: boolean
  /** Applied right away; undone with `rollback` if the call fails. */
  optimistic?: () => void
  rollback?: () => void
  /** Success toast. */
  success?: string | ((r: ToolResult) => string)
  /** Run even with unsaved edits (reads that do not produce a new version). */
  allowDirty?: boolean
}

/** True (and prompts) when the active document has unsaved edits. */
export function blockedByPendingEdits(store: DocStore = activeStore()): boolean {
  const s = store.getState()
  if (dirtyCountOf(s) === 0) return false
  s.notify('warning', translate('srv.saveFirst'), saveHandler ? { label: translate('v.save'), onClick: () => saveHandler?.() } : undefined)
  return true
}

function activeStore(): DocStore {
  const id = useViewer.getState().fileId
  const s = id ? docStore(id) : undefined
  if (!s) throw new Error(translate('viewer.docSwap.noDocumentIsOpen'))
  return s
}

/**
 * Run `call(fileId, password)` against the active document's newest version and switch the tab
 * to the version it returns. Resolves with the tool result (null when refused or failed).
 */
export function runServerChange(call: (fileId: string, password: string | undefined) => Promise<ToolResult>, opts: ServerChangeOptions): Promise<ToolResult | null> {
  let store: DocStore
  try {
    store = activeStore()
  } catch {
    return Promise.resolve(null)
  }
  if (!opts.allowDirty && blockedByPendingEdits(store)) return Promise.resolve(null)
  opts.optimistic?.()
  const prev = queues.get(store) ?? Promise.resolve()
  const job = prev
    .catch(() => undefined)
    .then(async () => {
      const st = store.getState()
      const oldId = st.fileId
      if (!oldId || docStore(oldId) !== store) return null
      st.setServerBusy(translate(opts.label))
      try {
        const r = await call(oldId, st.password)
        const newId = r.outputs?.[0]?.file_id
        if (newId && newId !== oldId && r.outputs[0].content_type === 'application/pdf') {
          const map = xrefMapOf(r)
          const chain = remaps.get(store) ?? []
          chain.push({ from: oldId, to: newId, map })
          remaps.set(store, chain.slice(-50))
          await swapDocument(store, oldId, newId, !!opts.contentChanged, map)
        }
        for (const w of r.warnings ?? []) store.getState().notify('warning', w)
        const msg = typeof opts.success === 'function' ? opts.success(r) : opts.success
        if (msg) store.getState().notify('success', msg)
        return r
      } catch (e) {
        opts.rollback?.()
        if (!handleGatingError(e)) store.getState().notify('error', errorText(e))
        else store.getState().notify('info', translate('srv.needsPlan'))
        return null
      } finally {
        store.getState().setServerBusy(null)
      }
    })
  queues.set(store, job)
  return job
}

export function errorText(e: unknown): string {
  if (e instanceof ApiError) return e.message
  return (e as Error)?.message || String(e)
}

/**
 * Point the open tab at `newId` and reload its pdf.js document in place. Everything else in the
 * store (scroll, zoom, panels, measurements, bookmarks) stays.
 */
async function swapDocument(store: DocStore, oldId: string, newId: string, contentChanged: boolean, xrefMap: Record<string, number>): Promise<void> {
  rekeyView(oldId, newId)
  const wasActive = useShell.getState().activeId === oldId
  useShell.getState().renameTab(oldId, newId)
  // Pending edits made while the request ran were made against the same pages: keep them, but the
  // undo history before this change no longer applies to the new version.
  store.setState({ past: [], future: [] })
  if (wasActive) navigateTo?.(newId)
  const st = store.getState()
  const password = st.password
  const gone = () => docStore(newId) !== store
  try {
    const [info, bytes] = await Promise.all([getPdfInfo(newId, password), fetchPdfBytes(newId)])
    if (gone()) return
    const fingerprint = await documentFingerprint(bytes, info.page_count).catch(() => null)
    const doc = await loadDocument(bytes, password)
    if (gone()) {
      void doc.loadingTask.destroy().catch(() => undefined)
      return
    }
    const labels = await doc.getPageLabels().catch(() => null)
    const layerVisibility = await carryLayerVisibility(doc, store.getState().layerVisibility, xrefMap)
    const cur = store.getState()
    const old = cur.doc
    const pageLabels = labels && labels.length === info.page_count && labels.some((l, i) => l !== String(i + 1)) ? labels : null
    store.setState({
      doc,
      info,
      pageLabels,
      fingerprint: fingerprint ?? cur.fingerprint,
      layerVisibility,
      ...(contentChanged ? { textSpans: {}, images: {}, drawings: {} } : {}),
    })
    if (fingerprint) {
      if (cur.bookmarks.length) saveBookmarks(fingerprint, cur.bookmarks)
      if (cur.guides.length) saveGuides(fingerprint, cur.guides)
      cur.setMeasureScale(cur.measureScale)
    }
    useShell.getState().setTabTitle(newId, useShell.getState().tabs.find((t) => t.fileId === newId)?.title ?? info.file.name)
    // Pages re-render with the new document first; release the old one afterwards.
    if (old && old !== doc) setTimeout(() => void old.loadingTask.destroy().catch(() => undefined), 1500)
    getAnnotations(newId)
      .then((a) => !gone() && store.getState().setAnnotations(a))
      .catch(() => undefined)
    getLinks(newId)
      .then((l) => !gone() && store.getState().setLinks(l))
      .catch(() => undefined)
    if (info.has_forms) {
      getFormFields(newId)
        .then((r) => !gone() && store.getState().setFields(r.fields))
        .catch(() => undefined)
    }
  } catch (e) {
    if (!gone()) store.getState().notify('error', translate('srv.reloadFailed', { error: errorText(e) }))
  }
}

/**
 * Save produced `newId` (the open document with the pending edits applied). Load it first, then
 * point the tab at it and swap it into the *same* store: no remount, no loading screen, the
 * scroll position, zoom, open panels and the current tool stay. Rejects (with the tab still on
 * `oldId`) when the saved file cannot be loaded; the caller then falls back to reopening it.
 */
export async function adoptSavedDocument(
  store: DocStore,
  oldId: string,
  newId: string,
  opts: Pick<AdoptSavedParams, 'savedOpIds' | 'savedFields' | 'mapPage' | 'rescroll'>,
): Promise<void> {
  const password = store.getState().password
  const [info, bytes] = await Promise.all([getPdfInfo(newId, password), fetchPdfBytes(newId)])
  const fingerprint = await documentFingerprint(bytes, info.page_count).catch(() => null)
  const doc = await loadDocument(bytes, password)
  const labels = await doc.getPageLabels().catch(() => null)
  if (docStore(oldId) !== store) {
    // The tab was closed while saving.
    void doc.loadingTask.destroy().catch(() => undefined)
    return
  }
  rekeyView(oldId, newId)
  const wasActive = useShell.getState().activeId === oldId
  useShell.getState().renameTab(oldId, newId)
  const pageLabels = labels && labels.length === info.page_count && labels.some((l, i) => l !== String(i + 1)) ? labels : null
  store.getState().adoptSaved({ info, doc, pageLabels, fingerprint, ...opts })
  if (wasActive) navigateTo?.(newId)
  const cur = store.getState()
  if (fingerprint) {
    if (cur.bookmarks.length) saveBookmarks(fingerprint, cur.bookmarks)
    if (cur.guides.length) saveGuides(fingerprint, cur.guides)
    cur.setMeasureScale(cur.measureScale)
  }
  const gone = () => docStore(newId) !== store
  getAnnotations(newId)
    .then((a) => !gone() && store.getState().setAnnotations(a))
    .catch(() => undefined)
  getLinks(newId)
    .then((l) => !gone() && store.getState().setLinks(l))
    .catch(() => undefined)
  if (info.has_forms) {
    getFormFields(newId)
      .then((r) => !gone() && store.getState().setFields(r.fields))
      .catch(() => undefined)
  }
}

/**
 * Keep the user's view-only layer toggles across a new version: renumbered layers follow
 * `xrefMap`, and toggles for layers that no longer exist are dropped.
 */
async function carryLayerVisibility(doc: PDFDocumentProxy, vis: Record<string, boolean>, xrefMap: Record<string, number>): Promise<Record<string, boolean>> {
  const keys = Object.keys(vis)
  if (!keys.length) return vis
  let cfg: Awaited<ReturnType<PDFDocumentProxy['getOptionalContentConfig']>>
  try {
    cfg = await doc.getOptionalContentConfig()
  } catch {
    return {}
  }
  const out: Record<string, boolean> = {}
  for (const k of keys) {
    const m = /^(\d+)R$/.exec(k)
    const id = m && xrefMap[m[1]] !== undefined ? `${xrefMap[m[1]]}R` : k
    if (cfg.getGroup(id)) out[id] = vis[k]
  }
  return out
}

/** Open a tool output (an extracted attachment, a summary...) in a new browser tab, or download it. */
export function openOutput(url: string, download: boolean, name?: string): void {
  const a = document.createElement('a')
  a.href = url
  if (download) a.download = name ?? ''
  else {
    a.target = '_blank'
    a.rel = 'noopener'
  }
  document.body.appendChild(a)
  a.click()
  a.remove()
}

/**
 * The hosted server keeps files on a disk that a restart (a deploy, or waking from sleep) wipes.
 * The open document is still here in pdf.js, so when the server no longer knows `fileId`, upload
 * that copy again and point the tab at the new id. Pending edits stay: they were made against the
 * same bytes. Returns the id to use (the same one when nothing was lost). The free trial recognises
 * the copy by its content, so it stays the same trial document.
 */
const reviving = new Map<string, Promise<string>>()
/** Ids uploaded by ensureOnServer: copies of an open document, not new documents (free trial). */
export const revivedIds = new Set<string>()
export function ensureOnServer(fileId: string): Promise<string> {
  const running = reviving.get(fileId)
  if (running) return running
  const p = (async () => {
    try {
      await getFile(fileId)
      return fileId
    } catch (e) {
      if (!(e instanceof ApiError) || e.status !== 404) return fileId
    }
    const store = docStore(fileId)
    const doc = store?.getState().doc
    if (!store || !doc) return fileId
    const bytes = await doc.getData()
    const title = useShell.getState().tabs.find((t) => t.fileId === fileId)?.title || 'document'
    const name = /\.pdf$/i.test(title) ? title : `${title}.pdf`
    const [out] = await uploadFiles([new File([new Uint8Array(bytes)], name, { type: 'application/pdf' })])
    if (!out || docStore(fileId) !== store) return fileId
    const newId = out.file_id
    revivedIds.add(newId)
    rekeyView(fileId, newId)
    const wasActive = useShell.getState().activeId === fileId
    useShell.getState().renameTab(fileId, newId)
    if (wasActive) navigateTo?.(newId)
    return newId
  })().finally(() => reviving.delete(fileId))
  reviving.set(fileId, p)
  return p
}
