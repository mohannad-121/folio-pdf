/**
 * Installable-app plumbing shared by the capture pages and the update toast. Imported eagerly
 * (from pages/plugins/capture.tsx), so it stays tiny and dependency-free apart from zustand:
 *
 * - captures `beforeinstallprompt` as early as possible so an "Install app" button can use it;
 * - consumes the File Handling API's `launchQueue` (manifest `file_handlers` -> /view): opened PDFs
 *   go to the same IndexedDB inbox the service worker's share target uses, then /capture/received;
 * - reads / clears that inbox ("folio-inbox" / "items", see public/sw.js);
 * - hands photos from the inbox to the capture page in memory.
 */
import { create } from 'zustand'

// ---- install prompt -------------------------------------------------------------------------

interface BeforeInstallPromptEvent extends Event {
  prompt: () => Promise<void>
  userChoice: Promise<{ outcome: 'accepted' | 'dismissed' }>
}

interface InstallState {
  prompt: BeforeInstallPromptEvent | null
  installed: boolean
}

export const useInstall = create<InstallState>()(() => ({ prompt: null, installed: false }))

export function isStandalone(): boolean {
  if (typeof window === 'undefined') return false
  const nav = navigator as Navigator & { standalone?: boolean }
  return !!nav.standalone || window.matchMedia?.('(display-mode: standalone)').matches || window.matchMedia?.('(display-mode: window-controls-overlay)').matches
}

export function isElectron(): boolean {
  return typeof navigator !== 'undefined' && /Electron/i.test(navigator.userAgent)
}

export function isIos(): boolean {
  if (typeof navigator === 'undefined') return false
  return /iPad|iPhone|iPod/.test(navigator.userAgent) || (navigator.platform === 'MacIntel' && navigator.maxTouchPoints > 1)
}

/** Show the browser's install dialog. Resolves true when the user accepted. */
export async function promptInstall(): Promise<boolean> {
  const p = useInstall.getState().prompt
  if (!p) return false
  await p.prompt()
  const choice = await p.userChoice.catch(() => ({ outcome: 'dismissed' as const }))
  useInstall.setState({ prompt: null })
  return choice.outcome === 'accepted'
}

if (typeof window !== 'undefined' && !isElectron()) {
  window.addEventListener('beforeinstallprompt', (e) => {
    e.preventDefault() // we show our own button instead of the mini-infobar
    useInstall.setState({ prompt: e as BeforeInstallPromptEvent })
  })
  window.addEventListener('appinstalled', () => useInstall.setState({ prompt: null, installed: true }))
}

// ---- inbox (shared with public/sw.js) -------------------------------------------------------

export interface InboxItem {
  id: string
  batch: string
  kind: 'file' | 'link'
  name: string
  type?: string
  blob?: Blob
  url?: string
  text?: string
  at: number
}

const DB = 'folio-inbox'
const STORE = 'items'

function openInbox(): Promise<IDBDatabase> {
  return new Promise((resolve, reject) => {
    const req = indexedDB.open(DB, 1)
    req.onupgradeneeded = () => {
      if (!req.result.objectStoreNames.contains(STORE)) req.result.createObjectStore(STORE, { keyPath: 'id' })
    }
    req.onsuccess = () => resolve(req.result)
    req.onerror = () => reject(req.error)
  })
}

function tx<T>(mode: IDBTransactionMode, fn: (s: IDBObjectStore) => IDBRequest<T> | void): Promise<T | undefined> {
  return openInbox().then(
    (db) =>
      new Promise<T | undefined>((resolve, reject) => {
        const t = db.transaction(STORE, mode)
        const r = fn(t.objectStore(STORE))
        t.oncomplete = () => {
          db.close()
          resolve(r ? r.result : undefined)
        }
        t.onerror = () => {
          db.close()
          reject(t.error)
        }
      }),
  )
}

function randomId(): string {
  const a = new Uint8Array(16)
  crypto.getRandomValues(a)
  return Array.from(a, (b) => b.toString(16).padStart(2, '0')).join('')
}

/** Items of one share/launch batch (all batches when omitted), oldest first. Drops items > 1 day old. */
export async function readInbox(batch?: string | null): Promise<InboxItem[]> {
  const all = ((await tx<InboxItem[]>('readonly', (s) => s.getAll() as IDBRequest<InboxItem[]>)) ?? []).sort((a, b) => a.at - b.at)
  const stale = all.filter((x) => Date.now() - x.at > 86_400_000)
  if (stale.length) await removeFromInbox(stale.map((x) => x.id)).catch(() => undefined)
  return all.filter((x) => !stale.includes(x) && (!batch || x.batch === batch))
}

export async function removeFromInbox(ids: string[]): Promise<void> {
  await tx('readwrite', (s) => {
    for (const id of ids) s.delete(id)
  })
}

export async function addToInbox(files: File[]): Promise<string> {
  const batch = randomId()
  const now = Date.now()
  await tx('readwrite', (s) => {
    for (const f of files) s.put({ id: randomId(), batch, kind: 'file', name: f.name, type: f.type, blob: f, at: now } satisfies InboxItem)
  })
  return batch
}

// ---- in-memory hand-off of photos to the capture page ----------------------------------------

let handoff: File[] = []
export function setHandoff(files: File[]) {
  handoff = files
}
export function takeHandoff(): File[] {
  const f = handoff
  handoff = []
  return f
}

/** Client-side navigation without a router hook (React Router listens to popstate). */
export function softNavigate(path: string) {
  window.history.pushState({}, '', path)
  window.dispatchEvent(new PopStateEvent('popstate'))
}

// ---- File Handling API (manifest file_handlers) --------------------------------------------

interface LaunchParams {
  files?: { getFile: () => Promise<File> }[]
}

const launchQueue = typeof window !== 'undefined' ? (window as unknown as { launchQueue?: { setConsumer: (fn: (p: LaunchParams) => void) => void } }).launchQueue : undefined
if (launchQueue) {
  launchQueue.setConsumer((params) => {
    if (!params.files?.length) return
    void Promise.all(params.files.map((h) => h.getFile()))
      .then((files) => addToInbox(files.filter((f) => f.size > 0)))
      .then((batch) => softNavigate(`/capture/received?batch=${batch}&source=launch`))
      .catch(() => undefined)
  })
}
