/**
 * Draft storage: IndexedDB ("folio-drafts": `drafts` records + `blobs` for base PDFs and images),
 * with an in-memory fallback when IndexedDB is unavailable (private windows, blocked storage,
 * tests). Every access is guarded: storage failing never breaks editing, drafts just stop
 * surviving a reload.
 */
import { isDraftId, parseDraft, type DraftRecord } from './core'
import { translate } from '../i18n'

const DB_NAME = 'folio-drafts'
const DB_VERSION = 1
const DRAFTS = 'drafts'
const BLOBS = 'blobs'

const memDrafts = new Map<string, DraftRecord>()
const memBlobs = new Map<string, Blob>()

let dbPromise: Promise<IDBDatabase | null> | null = null

function openDb(): Promise<IDBDatabase | null> {
  if (dbPromise) return dbPromise
  dbPromise = new Promise<IDBDatabase | null>((resolve) => {
    try {
      if (typeof indexedDB === 'undefined') return resolve(null)
      const req = indexedDB.open(DB_NAME, DB_VERSION)
      req.onupgradeneeded = () => {
        const db = req.result
        if (!db.objectStoreNames.contains(DRAFTS)) db.createObjectStore(DRAFTS, { keyPath: 'id' })
        if (!db.objectStoreNames.contains(BLOBS)) db.createObjectStore(BLOBS)
      }
      req.onsuccess = () => {
        const db = req.result
        // Another tab upgrading the schema: let it, and reopen next time.
        db.onversionchange = () => {
          db.close()
          dbPromise = null
        }
        resolve(db)
      }
      req.onerror = () => resolve(null)
      req.onblocked = () => resolve(null)
    } catch {
      resolve(null)
    }
  })
  return dbPromise
}

function done(tx: IDBTransaction): Promise<void> {
  return new Promise((resolve, reject) => {
    tx.oncomplete = () => resolve()
    tx.onerror = () => reject(tx.error ?? new Error(translate('lib.drafts.db.indexeddbError')))
    tx.onabort = () => reject(tx.error ?? new Error(translate('lib.drafts.db.indexeddbTransactionAborted')))
  })
}

function request<T>(req: IDBRequest<T>): Promise<T> {
  return new Promise((resolve, reject) => {
    req.onsuccess = () => resolve(req.result)
    req.onerror = () => reject(req.error ?? new Error(translate('lib.drafts.db.indexeddbError')))
  })
}

/** Keys of a draft's blobs: `<id>:base`, `<id>:img:<fileId>`. */
export function baseKey(id: string): string {
  return `${id}:base`
}
export function imageKey(id: string, fileId: string): string {
  return `${id}:img:${fileId}`
}

function blobRange(id: string): IDBKeyRange {
  return IDBKeyRange.bound(`${id}:`, `${id}:￿`)
}

/** Every stored draft (validated; unreadable records are skipped). */
export async function listDrafts(): Promise<DraftRecord[]> {
  const db = await openDb()
  if (!db) return [...memDrafts.values()]
  try {
    const tx = db.transaction(DRAFTS, 'readonly')
    const rows = await request(tx.objectStore(DRAFTS).getAll())
    return rows.map(parseDraft).filter((d): d is DraftRecord => !!d)
  } catch {
    return [...memDrafts.values()]
  }
}

export async function getDraft(id: string): Promise<DraftRecord | null> {
  if (!isDraftId(id)) return null
  const db = await openDb()
  if (!db) return memDrafts.get(id) ?? null
  try {
    const tx = db.transaction(DRAFTS, 'readonly')
    return parseDraft(await request(tx.objectStore(DRAFTS).get(id)))
  } catch {
    return memDrafts.get(id) ?? null
  }
}

export async function putDraft(rec: DraftRecord): Promise<void> {
  if (!isDraftId(rec.id)) return
  const db = await openDb()
  if (db) {
    try {
      const tx = db.transaction(DRAFTS, 'readwrite')
      tx.objectStore(DRAFTS).put(rec)
      await done(tx)
      return
    } catch {
      // quota exceeded / storage gone: keep it for this session at least
    }
  }
  memDrafts.set(rec.id, rec)
}

export async function putBlob(key: string, blob: Blob): Promise<boolean> {
  const db = await openDb()
  if (db) {
    try {
      const tx = db.transaction(BLOBS, 'readwrite')
      tx.objectStore(BLOBS).put(blob, key)
      await done(tx)
      return true
    } catch {
      // fall through to memory
    }
  }
  memBlobs.set(key, blob)
  return true
}

export async function getBlob(key: string): Promise<Blob | null> {
  const mem = memBlobs.get(key)
  if (mem) return mem
  const db = await openDb()
  if (!db) return null
  try {
    const tx = db.transaction(BLOBS, 'readonly')
    const v = await request(tx.objectStore(BLOBS).get(key))
    return v instanceof Blob ? v : null
  } catch {
    return null
  }
}

/** Remove a draft and all of its blobs. */
export async function deleteDraft(id: string): Promise<void> {
  memDrafts.delete(id)
  for (const k of [...memBlobs.keys()]) if (k.startsWith(`${id}:`)) memBlobs.delete(k)
  if (!isDraftId(id)) return
  const db = await openDb()
  if (!db) return
  try {
    const tx = db.transaction([DRAFTS, BLOBS], 'readwrite')
    tx.objectStore(DRAFTS).delete(id)
    tx.objectStore(BLOBS).delete(blobRange(id))
    await done(tx)
  } catch {
    // nothing else to do
  }
}

/** Drop blobs of a draft that its record no longer references (images removed from the edits). */
export async function pruneBlobs(id: string, keepKeys: readonly string[]): Promise<void> {
  const keep = new Set(keepKeys)
  for (const k of [...memBlobs.keys()]) if (k.startsWith(`${id}:`) && !keep.has(k)) memBlobs.delete(k)
  const db = await openDb()
  if (!db) return
  try {
    const tx = db.transaction(BLOBS, 'readwrite')
    const store = tx.objectStore(BLOBS)
    const keys = await request(store.getAllKeys(blobRange(id)))
    for (const k of keys) if (typeof k === 'string' && !keep.has(k)) store.delete(k)
    await done(tx)
  } catch {
    // stale blobs are removed with the draft
  }
}
