/**
 * Never lose edits: autosaved drafts of open documents.
 *
 * Every open document (tab) is watched. While it has unsaved changes (pending edits or new form
 * fields, the same rule as the tab dot) its state is written, debounced, to IndexedDB as a draft
 * (lib/drafts): the edit list and undo history, new fields, measurements, page and zoom, plus the
 * base PDF bytes and the images the edits place, so the draft survives the server's upload store
 * expiring the file ids. Saving (or discarding / closing the tab after confirming) leaves the
 * document clean and its draft is deleted.
 *
 * Restoring re-uploads the base bytes when the file id expired, re-uploads images, opens a tab,
 * and applies the state once the document has loaded.
 */
import { ApiError, downloadUrl, getFile, uploadFiles } from '../lib/api'
import { changeCountOf, DRAFT_MAX_BYTES, draftMatchesDocument, imageIdsOf, isDirty, newDraftId, planEviction, remapImageIds, serializeDraft, sortDrafts, stateSignature, summaryOf, type DraftImage, type DraftOp, type DraftRecord } from '../lib/drafts/core'
import { baseKey, deleteDraft, getBlob, getDraft, imageKey, listDrafts, pruneBlobs, putBlob, putDraft } from '../lib/drafts/db'
import { announceDrafts, d, useDrafts } from '../lib/drafts/store'
import { desktopBridge } from './desktop'
import { hasSaveHandler, requestSaveAsync } from './docSwap'
import { useShell } from './shell'
import { docStore, type DocStore, type ViewerState } from './store'
import type { Measurement, NewFormField, PendingOp } from './types'
import { translate } from '../lib/i18n'

const DEBOUNCE_MS = 1200

interface Track {
  store: DocStore
  draftId: string | null
  createdAt: number | null
  timer: ReturnType<typeof setTimeout> | null
  lastSig: string
  /** File id whose bytes are stored as the draft's base (null: not stored yet). */
  baseFor: string | null
  hasBase: boolean
  baseSize: number
  images: Map<string, DraftImage>
  /** Bumps when the draft is dropped, so a write in flight does not bring it back. */
  gen: number
  chain: Promise<void>
  unsub: () => void
}

const tracks = new Map<DocStore, Track>()
/** Draft deletions in flight (awaited before the desktop window may close). */
const discarding = new Set<Promise<void>>()
/** Drafts waiting for their document to load: file id -> record and image id map. */
const pending = new Map<string, { rec: DraftRecord; map: Record<string, string> }>()
/** Documents where the user chose "Start fresh" (no restore prompt again for that tab). */
const dismissed = new WeakSet<DocStore>()
const dismissListeners = new Set<() => void>()
let started = false
let navigateTo: ((path: string) => void) | null = null

/** The app registers its router navigation (used by the desktop close prompt). */
export function setDraftNavigator(fn: ((path: string) => void) | null): void {
  navigateTo = fn
}

function cryptoRandom(): number {
  try {
    const a = new Uint32Array(1)
    crypto.getRandomValues(a)
    return a[0] / 2 ** 32
  } catch {
    return Math.random()
  }
}

function tabOf(fileId: string | null) {
  return fileId ? useShell.getState().tabs.find((t) => t.fileId === fileId) : undefined
}

function nameOf(s: ViewerState): string {
  return tabOf(s.fileId)?.title || s.info?.file.name.replace(/\.pdf$/i, '') || translate('common.document')
}

// ---- tracking ---------------------------------------------------------------------------------

function attach(store: DocStore): Track {
  const tr: Track = { store, draftId: null, createdAt: null, timer: null, lastSig: '', baseFor: null, hasBase: false, baseSize: 0, images: new Map(), gen: 0, chain: Promise.resolve(), unsub: () => undefined }
  tr.unsub = store.subscribe((s, prev) => {
    if (s.ops === prev.ops && s.newFields === prev.newFields && s.measurements === prev.measurements && s.currentPage === prev.currentPage && s.zoom === prev.zoom && s.fitMode === prev.fitMode && s.doc === prev.doc && s.fileId === prev.fileId && s.loading === prev.loading) return
    applyPending(tr)
    if (!s.doc || !s.fileId) return
    if (!isDirty(s)) {
      if (tr.draftId) drop(tr)
    } else if (s.ops !== prev.ops || s.newFields !== prev.newFields || s.measurements !== prev.measurements || s.currentPage !== prev.currentPage || s.zoom !== prev.zoom || s.fitMode !== prev.fitMode) {
      schedule(tr)
    }
    if (isDirty(s) !== isDirty(prev)) reportUnsaved()
  })
  tracks.set(store, tr)
  applyPending(tr)
  return tr
}

function detach(tr: Track) {
  tr.unsub()
  if (tr.timer) clearTimeout(tr.timer)
  tr.timer = null
  tracks.delete(tr.store)
  // The tab was closed (its store was released: closeTab only does that after the user confirmed
  // discarding the changes) or re-keyed by a save: the draft is no longer wanted.
  if (tr.draftId && !tr.store.getState().fileId) {
    drop(tr)
    return
  }
  if (tr.draftId) useDrafts.getState().setAttached(tr.draftId, null)
}

/** Follow the tab strip: watch every open document's store. */
function sync() {
  const live = new Set<DocStore>()
  for (const t of useShell.getState().tabs) {
    const s = docStore(t.fileId)
    if (!s) continue
    live.add(s)
    const tr = tracks.get(s) ?? attach(s)
    if (tr.draftId) useDrafts.getState().setAttached(tr.draftId, t.fileId)
  }
  for (const tr of [...tracks.values()]) if (!live.has(tr.store)) detach(tr)
  reportUnsaved()
}

function schedule(tr: Track) {
  if (tr.timer) clearTimeout(tr.timer)
  tr.timer = setTimeout(() => {
    tr.timer = null
    void queueSave(tr)
  }, DEBOUNCE_MS)
}

function queueSave(tr: Track): Promise<void> {
  tr.chain = tr.chain.then(() => saveNow(tr)).catch(() => undefined)
  return tr.chain
}

/** The document is clean again (saved, undone, discarded): forget its draft. */
function drop(tr: Track) {
  if (tr.timer) clearTimeout(tr.timer)
  tr.timer = null
  const id = tr.draftId
  tr.gen++
  tr.draftId = null
  tr.createdAt = null
  tr.lastSig = ''
  tr.baseFor = null
  tr.hasBase = false
  tr.images = new Map()
  if (id) {
    const p = useDrafts.getState().discard(id).catch(() => undefined)
    discarding.add(p)
    void p.finally(() => discarding.delete(p))
  }
}

/** Wait for every draft deletion started so far. */
export async function settleDiscards(): Promise<void> {
  while (discarding.size) await Promise.all([...discarding])
}

let lastUnsaved = -1
function reportUnsaved() {
  const n = dirtyFileIds().length
  if (n === lastUnsaved) return
  lastUnsaved = n
  try {
    desktopBridge()?.drafts?.setUnsaved(n)
  } catch {
    // older desktop builds
  }
}

async function baseBytes(s: ViewerState): Promise<Uint8Array | null> {
  try {
    if (s.doc) return await s.doc.getData()
  } catch {
    // fall back to the server copy
  }
  try {
    const res = await fetch(downloadUrl(s.fileId!, true), { credentials: 'include' })
    return res.ok ? new Uint8Array(await res.arrayBuffer()) : null
  } catch {
    return null
  }
}

async function fetchBlob(fileId: string): Promise<Blob | null> {
  try {
    const res = await fetch(downloadUrl(fileId, true), { credentials: 'include' })
    return res.ok ? await res.blob() : null
  } catch {
    return null
  }
}

function toArrayBuffer(bytes: Uint8Array): ArrayBuffer {
  const out = new ArrayBuffer(bytes.byteLength)
  new Uint8Array(out).set(bytes)
  return out
}

async function saveNow(tr: Track): Promise<void> {
  const s = tr.store.getState()
  if (!s.doc || !s.fileId || !isDirty(s)) return
  const fileId = s.fileId
  const name = nameOf(s)
  const ops = s.ops as unknown as DraftOp[]
  const past = s.past as unknown as DraftOp[][]
  const sig = stateSignature({ ops, newFields: s.newFields as unknown as Record<string, unknown>[], measurements: s.measurements as unknown as Record<string, unknown>[], currentPage: s.currentPage, zoom: s.zoom, fitMode: s.fitMode }, name)
  if (tr.draftId && sig === tr.lastSig && tr.baseFor === fileId) return
  const id = tr.draftId ?? newDraftId(cryptoRandom)
  if (!tr.draftId) {
    tr.draftId = id
    tr.createdAt = Date.now()
  }
  useDrafts.getState().setAttached(id, fileId)
  const gen = tr.gen

  if (tr.baseFor !== fileId) {
    const bytes = await baseBytes(s)
    if (gen !== tr.gen) return
    tr.hasBase = false
    tr.baseSize = bytes?.byteLength ?? s.info?.file.size ?? 0
    if (bytes && bytes.byteLength <= DRAFT_MAX_BYTES) tr.hasBase = await putBlob(baseKey(id), new Blob([toArrayBuffer(bytes)], { type: 'application/pdf' }))
    tr.baseFor = fileId
  }
  const imageIds = imageIdsOf(ops, past)
  for (const fid of imageIds) {
    if (tr.images.has(fid)) continue
    const blob = await fetchBlob(fid)
    if (gen !== tr.gen) return
    if (!blob) continue
    await putBlob(imageKey(id, fid), blob)
    tr.images.set(fid, { fileId: fid, name: `image-${fid.slice(0, 8)}`, type: blob.type || 'application/octet-stream', size: blob.size })
  }
  const images = imageIds.map((fid) => tr.images.get(fid)).filter((x): x is DraftImage => !!x)
  if (images.length !== tr.images.size) {
    for (const fid of [...tr.images.keys()]) if (!imageIds.includes(fid)) tr.images.delete(fid)
    void pruneBlobs(id, [baseKey(id), ...images.map((i) => imageKey(id, i.fileId))])
  }
  if (gen !== tr.gen) return
  const rec = serializeDraft({
    id,
    name,
    baseFileId: fileId,
    fingerprint: s.fingerprint,
    pageCount: s.info?.page_count ?? 0,
    hasBase: tr.hasBase,
    baseSize: tr.baseSize,
    size: (tr.hasBase ? tr.baseSize : 0) + images.reduce((n, i) => n + i.size, 0),
    images,
    createdAt: tr.createdAt ?? undefined,
    ops,
    past,
    newFields: s.newFields,
    measurements: s.measurements,
    currentPage: s.currentPage,
    zoom: s.zoom,
    fitMode: s.fitMode,
  })
  await putDraft(rec)
  if (gen !== tr.gen) {
    // Saved or discarded while this write was running.
    await deleteDraft(id)
    return
  }
  tr.lastSig = sig
  const st = useDrafts.getState()
  const summary = summaryOf(rec)
  useDrafts.setState({ drafts: sortDrafts([summary, ...st.drafts.filter((x) => x.id !== id)]), loaded: true })
  // Keep within the size / age budget (never evicting drafts of open documents).
  const evict = planEviction(useDrafts.getState().drafts, { keep: new Set(Object.keys(useDrafts.getState().attached)) })
  for (const e of evict) await useDrafts.getState().discard(e)
  announceDrafts()
}

// ---- restore ----------------------------------------------------------------------------------

function applyPending(tr: Track) {
  const s = tr.store.getState()
  if (!s.fileId || !s.doc || !s.info || s.loading) return
  const p = pending.get(s.fileId)
  if (!p) return
  pending.delete(s.fileId)
  applyRecord(tr, p.rec, p.map)
}

function applyRecord(tr: Track, rec: DraftRecord, map: Record<string, string>) {
  const s = tr.store.getState()
  const st = rec.state
  const pages = s.info?.page_count ?? rec.pageCount
  const currentPage = Math.min(Math.max(1, pages), Math.max(1, st.currentPage))
  // The draft's id stays with this document: further edits update the same draft.
  if (tr.timer) clearTimeout(tr.timer)
  tr.gen++
  tr.draftId = rec.id
  tr.createdAt = rec.createdAt
  tr.baseFor = s.fileId
  tr.hasBase = rec.hasBase
  tr.baseSize = rec.baseSize
  tr.images = new Map(rec.images.filter((i) => !map[i.fileId]).map((i) => [i.fileId, i]))
  tr.lastSig = ''
  if (s.fileId) useDrafts.getState().setAttached(rec.id, s.fileId)
  tr.store.setState({
    ops: remapImageIds(st.ops, map) as unknown as PendingOp[],
    past: st.past.map((step) => remapImageIds(step, map) as unknown as PendingOp[]),
    future: [],
    newFields: st.newFields as unknown as NewFormField[],
    measurements: st.measurements as unknown as Measurement[],
    selection: null,
    editingOpId: null,
    currentPage,
  })
  tr.store.getState().setZoom(st.zoom, st.fitMode)
  setTimeout(() => tr.store.getState().scrollToPage(currentPage), 60)
  const n = changeCountOf(st)
  tr.store.getState().notify('success', d('drafts.restored', 'Draft restored: {n} unsaved change(s). Save to keep them in the PDF.', { n }))
  reportUnsaved()
}

async function fileAlive(fileId: string): Promise<boolean> {
  try {
    await getFile(fileId)
    return true
  } catch (e) {
    if (e instanceof ApiError && (e.status === 404 || e.status === 410)) return false
    throw e
  }
}

/** Upload again the draft's images whose file ids expired: old id -> new id. */
async function reuploadImages(rec: DraftRecord): Promise<Record<string, string>> {
  const map: Record<string, string> = {}
  for (const img of rec.images) {
    if (await fileAlive(img.fileId).catch(() => true)) continue
    const blob = await getBlob(imageKey(rec.id, img.fileId))
    if (!blob) continue
    const ext = (img.type.split('/')[1] || 'png').replace(/[^a-z0-9]/gi, '').slice(0, 5) || 'png'
    const [out] = await uploadFiles([new File([blob], `${img.name}.${ext}`, { type: img.type })])
    if (out) map[img.fileId] = out.file_id
  }
  return map
}

async function uploadBase(rec: DraftRecord): Promise<string> {
  const blob = rec.hasBase ? await getBlob(baseKey(rec.id)) : null
  if (!blob) throw new Error(d('drafts.baseGone', 'The original file of this draft is no longer available.'))
  const safe = rec.name.replace(/[\\/:*?"<>|]+/g, '_').slice(0, 120) || 'document'
  const [out] = await uploadFiles([new File([blob], `${safe}.pdf`, { type: 'application/pdf' })])
  if (!out) throw new Error(translate('common.uploadFailed'))
  return out.file_id
}

function queueRestore(fileId: string, rec: DraftRecord, map: Record<string, string>) {
  pending.set(fileId, { rec, map })
  sync()
  const s = docStore(fileId)
  const tr = s ? tracks.get(s) : undefined
  if (tr) applyPending(tr)
}

function trackOfDraft(id: string): Track | undefined {
  for (const tr of tracks.values()) if (tr.draftId === id) return tr
  return undefined
}

/**
 * Open a draft: its tab when it is open, else restore it (re-uploading the base file if it
 * expired) into a clean tab of the same document or a new tab. Resolves with the file id to show.
 */
export async function openDraft(id: string): Promise<string> {
  // Coming from Home after a reload: bring back the session's tabs before adding one.
  useShell.getState().restoreTabs()
  startDraftAutosave()
  const live = trackOfDraft(id)
  if (live?.store.getState().fileId) return live.store.getState().fileId!
  const rec = await getDraft(id)
  if (!rec) {
    void useDrafts.getState().refresh()
    throw new Error(d('drafts.missing', 'This draft no longer exists.'))
  }
  // A clean tab showing the same document: restore into it.
  const shell = useShell.getState()
  let busyTab = false
  for (const t of shell.tabs) {
    const st = docStore(t.fileId)?.getState()
    const same = t.fileId === rec.baseFileId || (!!st?.fingerprint && draftMatchesDocument(rec, { fileId: t.fileId, fingerprint: st.fingerprint, size: st.info?.file.size }))
    if (!same) continue
    // A tab left from the last session whose file expired on the server cannot load: skip it.
    if (!st?.doc && !(await fileAlive(t.fileId).catch(() => true))) continue
    if (st && isDirty(st)) {
      busyTab = busyTab || t.fileId === rec.baseFileId
      continue
    }
    const map = await reuploadImages(rec)
    queueRestore(t.fileId, rec, map)
    return t.fileId
  }
  let fid = rec.baseFileId
  if (busyTab || !(await fileAlive(fid))) fid = await uploadBase(rec)
  const map = await reuploadImages(rec)
  useShell.getState().openTab(fid, { title: rec.name, activate: false })
  queueRestore(fid, rec, map)
  return fid
}

/** Restore a draft into the document that is open in `fileId` (the restore prompt). */
export async function restoreInto(fileId: string, id: string): Promise<void> {
  const rec = await getDraft(id)
  if (!rec) throw new Error(d('drafts.missing', 'This draft no longer exists.'))
  const map = await reuploadImages(rec)
  queueRestore(fileId, rec, map)
}

/** A draft of the document open in this store that could be restored (prompt), or null. */
export function restoreCandidateFor(store: DocStore | undefined): string | null {
  if (!store || dismissed.has(store)) return null
  const s = store.getState()
  if (!s.fileId || !s.doc || s.loading || isDirty(s) || pending.has(s.fileId)) return null
  const tr = tracks.get(store)
  if (tr?.draftId) return null
  const { drafts, attached } = useDrafts.getState()
  const match = drafts.find((x) => !attached[x.id] && draftMatchesDocument(x, { fileId: s.fileId, fingerprint: s.fingerprint, size: s.info?.file.size }))
  return match?.id ?? null
}

export function dismissCandidate(store: DocStore): void {
  dismissed.add(store)
  for (const l of dismissListeners) l()
}

export function subscribeDismissed(l: () => void): () => void {
  dismissListeners.add(l)
  return () => dismissListeners.delete(l)
}

// ---- leaving, closing -------------------------------------------------------------------------

/** File ids of open documents with unsaved changes. */
export function dirtyFileIds(): string[] {
  const out: string[] = []
  for (const tr of tracks.values()) {
    const s = tr.store.getState()
    if (s.fileId && isDirty(s)) out.push(s.fileId)
  }
  return out
}

/** Write every pending draft now (leaving the viewer, closing the window). */
export async function flushDrafts(): Promise<void> {
  const jobs: Promise<void>[] = []
  for (const tr of tracks.values()) {
    const s = tr.store.getState()
    if (!s.fileId || !isDirty(s)) continue
    if (tr.timer) {
      clearTimeout(tr.timer)
      tr.timer = null
    }
    jobs.push(queueSave(tr))
  }
  await Promise.all(jobs)
  await settleDiscards()
}

/** The user navigated away from the viewer: keep the work as drafts and offer the way back. */
export async function leaveViewer(): Promise<void> {
  const dirty = dirtyFileIds()
  if (!dirty.length) return
  await flushDrafts()
  const activeId = useShell.getState().activeId
  const fileId = activeId && dirty.includes(activeId) ? activeId : dirty[0]
  const tab = tabOf(fileId)
  useDrafts.getState().showToast({ count: dirty.length, fileId, name: tab?.title ?? 'Document' })
}

/**
 * Discard a draft (callers confirm first). When it belongs to an open document its unsaved
 * edits are discarded too, otherwise autosave would write it again.
 */
export async function discardDraft(id: string): Promise<void> {
  const tr = trackOfDraft(id)
  if (tr) {
    tr.store.getState().clearEdits()
    drop(tr)
  }
  await useDrafts.getState().discard(id)
}

/** Forget the drafts of every document with unsaved changes (desktop: Discard on close). */
export async function discardDirtyDrafts(): Promise<void> {
  for (const tr of tracks.values()) {
    const s = tr.store.getState()
    if (!s.fileId || !isDirty(s)) continue
    const id = tr.draftId
    tr.gen++
    if (tr.timer) clearTimeout(tr.timer)
    tr.timer = null
    tr.draftId = null
    if (id) await useDrafts.getState().discard(id)
  }
}

async function onCloseRequest(choice: 'save' | 'draft' | 'discard') {
  const bridge = desktopBridge()?.drafts
  try {
    if (choice === 'discard') {
      await discardDirtyDrafts()
      bridge?.closeReady(true)
      return
    }
    if (choice === 'save') {
      const activeId = useShell.getState().activeId
      const st = activeId ? docStore(activeId)?.getState() : undefined
      if (st && isDirty(st)) {
        // Not on the viewer (Home, a tool page...): show the document so its Save can run.
        if (!hasSaveHandler() && activeId && navigateTo) {
          navigateTo(`/view/${activeId}`)
          for (let i = 0; i < 100 && !hasSaveHandler(); i++) await new Promise((r) => setTimeout(r, 100))
        }
        const saved = await requestSaveAsync()
        if (!saved) {
          // Save failed or was cancelled: keep the window open (the viewer shows why).
          await flushDrafts()
          bridge?.closeReady(false)
          return
        }
      }
    }
    // The other documents (or all of them for "Keep as draft") stay as drafts.
    await flushDrafts()
    bridge?.closeReady(true)
  } catch {
    bridge?.closeReady(choice !== 'save')
  }
}

/** Start watching open documents (idempotent). */
export function startDraftAutosave(): void {
  if (started) return
  started = true
  useShell.subscribe((s, prev) => {
    if (s.tabs !== prev.tabs) sync()
  })
  sync()
  void useDrafts.getState().refresh()
  const bridge = desktopBridge()?.drafts
  if (bridge) {
    try {
      bridge.onCloseRequest(({ choice }) => void onCloseRequest(choice))
    } catch {
      // older desktop builds
    }
  }
}

/** Drafts stored for documents that are not open (for diagnostics and tests). */
export async function orphanDrafts(): Promise<DraftRecord[]> {
  const rows = await listDrafts()
  const attached = useDrafts.getState().attached
  return rows.filter((r) => !attached[r.id])
}
