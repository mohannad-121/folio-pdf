/**
 * Draft model and pure helpers (no browser APIs, no imports): (de)serialising a draft, deciding
 * which drafts to evict, dirty detection and re-mapping uploaded image ids. Kept pure so the
 * self-test (drafts.selftest.ts) can run them under Node.
 *
 * A draft is the unsaved state of one open document: the edit list and form fields that would
 * be written on Save, plus where the user was (page, zoom). Its base PDF bytes and the images the
 * edits place are stored next to it (see db.ts) so a draft survives the server's upload store
 * expiring the file ids.
 */

export const DRAFT_VERSION = 1
/** Total bytes kept for drafts (base PDFs + images) before the oldest are evicted. */
export const DRAFT_MAX_BYTES = 300 * 1024 * 1024
/** Drafts untouched for longer than this are dropped. */
export const DRAFT_MAX_AGE_MS = 30 * 24 * 60 * 60 * 1000
/** Undo steps kept in a draft (the edit list itself is always kept whole). */
export const DRAFT_UNDO_STEPS = 20

export type FitMode = 'width' | 'page' | null

/** One pending edit as the viewer keeps it ({ id, op }); `op` is an EditOp (validated loosely). */
export interface DraftOp {
  id: string
  op: { type: string; [k: string]: unknown }
}

export interface DraftState {
  ops: DraftOp[]
  /** Undo history (newest last), at most DRAFT_UNDO_STEPS entries. */
  past: DraftOp[][]
  newFields: Record<string, unknown>[]
  measurements: Record<string, unknown>[]
  currentPage: number
  zoom: number
  fitMode: FitMode
}

/** An image an edit places (`image_file_id`), stored with the draft. */
export interface DraftImage {
  fileId: string
  name: string
  type: string
  size: number
}

export interface DraftRecord {
  id: string
  version: number
  /** Document name shown in the UI (the tab title). */
  name: string
  /** The file id the edits were made against (may have expired on the server). */
  baseFileId: string
  /** Browser-side identity of the base document (see viewer/bookmarks.ts documentFingerprint). */
  fingerprint: string | null
  pageCount: number
  /** Number of unsaved changes (edits + new form fields). */
  changes: number
  /** The base PDF bytes are stored with the draft. */
  hasBase: boolean
  /** Size of the base PDF in bytes (0 when unknown). */
  baseSize: number
  /** Bytes stored with the draft (base PDF + images). */
  size: number
  images: DraftImage[]
  createdAt: number
  updatedAt: number
  state: DraftState
}

/** Summary row for lists (the record without its edit state). */
export type DraftSummary = Omit<DraftRecord, 'state'>

const HEX32 = /^[0-9a-f]{32}$/
const DRAFT_ID = /^d_[A-Za-z0-9_-]{8,64}$/

export function isFileId(v: unknown): v is string {
  return typeof v === 'string' && HEX32.test(v)
}

export function isDraftId(v: unknown): v is string {
  return typeof v === 'string' && DRAFT_ID.test(v)
}

/** A new draft id (`d_` + random url-safe characters). */
export function newDraftId(random: () => number = Math.random): string {
  const abc = 'ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789'
  let s = ''
  for (let i = 0; i < 22; i++) s += abc[Math.floor(random() * abc.length) % abc.length]
  return `d_${s}`
}

/** The number of unsaved changes of a viewer state (same rule as the tab dot and the Save button). */
export function changeCountOf(s: { ops: readonly unknown[]; newFields: readonly unknown[] }): number {
  return (s.ops?.length ?? 0) + (s.newFields?.length ?? 0)
}

export function isDirty(s: { ops: readonly unknown[]; newFields: readonly unknown[] }): boolean {
  return changeCountOf(s) > 0
}

function isOp(x: unknown): x is DraftOp {
  if (!x || typeof x !== 'object') return false
  const o = x as Record<string, unknown>
  if (typeof o.id !== 'string' || !o.op || typeof o.op !== 'object') return false
  return typeof (o.op as Record<string, unknown>).type === 'string'
}

function opList(x: unknown): DraftOp[] | null {
  if (!Array.isArray(x)) return null
  return x.every(isOp) ? (x as DraftOp[]) : null
}

function objList(x: unknown): Record<string, unknown>[] {
  return Array.isArray(x) ? x.filter((v): v is Record<string, unknown> => !!v && typeof v === 'object' && !Array.isArray(v)) : []
}

function num(x: unknown, fallback: number, min: number, max: number): number {
  return typeof x === 'number' && Number.isFinite(x) ? Math.min(max, Math.max(min, x)) : fallback
}

/** JSON-safe deep copy (drops functions, undefined and class instances' prototypes). */
function plain<T>(x: T): T {
  return JSON.parse(JSON.stringify(x)) as T
}

export interface DraftInput {
  id: string
  name: string
  baseFileId: string
  fingerprint: string | null
  pageCount: number
  hasBase: boolean
  baseSize: number
  size: number
  images: DraftImage[]
  createdAt?: number
  now?: number
  ops: readonly DraftOp[]
  past?: readonly (readonly DraftOp[])[]
  newFields?: readonly unknown[]
  measurements?: readonly unknown[]
  currentPage: number
  zoom: number
  fitMode: FitMode
}

/** Build the stored record from the live viewer state (deep-copied, JSON-safe). */
export function serializeDraft(input: DraftInput): DraftRecord {
  const now = input.now ?? Date.now()
  const state: DraftState = plain({
    ops: input.ops.map((p) => ({ id: p.id, op: p.op })),
    past: (input.past ?? []).slice(-DRAFT_UNDO_STEPS).map((step) => step.map((p) => ({ id: p.id, op: p.op }))),
    newFields: (input.newFields ?? []) as Record<string, unknown>[],
    measurements: (input.measurements ?? []) as Record<string, unknown>[],
    currentPage: Math.max(1, Math.round(input.currentPage) || 1),
    zoom: num(input.zoom, 1, 0.1, 8),
    fitMode: input.fitMode === 'width' || input.fitMode === 'page' ? input.fitMode : null,
  })
  return {
    id: input.id,
    version: DRAFT_VERSION,
    name: (input.name || 'Document').slice(0, 300),
    baseFileId: input.baseFileId,
    fingerprint: input.fingerprint,
    pageCount: Math.max(0, Math.round(input.pageCount) || 0),
    changes: state.ops.length + state.newFields.length,
    hasBase: input.hasBase,
    baseSize: Math.max(0, input.baseSize),
    size: Math.max(0, input.size),
    images: input.images.map((i) => ({ ...i })),
    createdAt: input.createdAt ?? now,
    updatedAt: now,
    state,
  }
}

/** Validate a stored record (anything read back from IndexedDB). Returns null when unusable. */
export function parseDraft(raw: unknown): DraftRecord | null {
  if (!raw || typeof raw !== 'object') return null
  const r = raw as Record<string, unknown>
  if (r.version !== DRAFT_VERSION || !isDraftId(r.id) || !isFileId(r.baseFileId)) return null
  const st = r.state as Record<string, unknown> | undefined
  if (!st || typeof st !== 'object') return null
  const ops = opList(st.ops)
  if (!ops) return null
  const past = Array.isArray(st.past) ? st.past.map(opList).filter((x): x is DraftOp[] => !!x) : []
  const images = Array.isArray(r.images)
    ? (r.images as unknown[]).filter((i): i is DraftImage => !!i && typeof i === 'object' && isFileId((i as DraftImage).fileId)).map((i) => ({ fileId: i.fileId, name: String(i.name ?? 'image'), type: String(i.type ?? 'application/octet-stream'), size: num(i.size, 0, 0, Number.MAX_SAFE_INTEGER) }))
    : []
  const newFields = objList(st.newFields)
  const updatedAt = num(r.updatedAt, 0, 0, Number.MAX_SAFE_INTEGER)
  return {
    id: r.id,
    version: DRAFT_VERSION,
    name: typeof r.name === 'string' && r.name ? r.name : 'Document',
    baseFileId: r.baseFileId,
    fingerprint: typeof r.fingerprint === 'string' ? r.fingerprint : null,
    pageCount: num(r.pageCount, 0, 0, 1e6),
    changes: ops.length + newFields.length,
    hasBase: r.hasBase === true,
    baseSize: num(r.baseSize, 0, 0, Number.MAX_SAFE_INTEGER),
    size: num(r.size, 0, 0, Number.MAX_SAFE_INTEGER),
    images,
    createdAt: num(r.createdAt, updatedAt, 0, Number.MAX_SAFE_INTEGER),
    updatedAt,
    state: {
      ops,
      past: past.slice(-DRAFT_UNDO_STEPS),
      newFields,
      measurements: objList(st.measurements),
      currentPage: Math.round(num(st.currentPage, 1, 1, 1e6)),
      zoom: num(st.zoom, 1, 0.1, 8),
      fitMode: st.fitMode === 'width' || st.fitMode === 'page' ? st.fitMode : null,
    },
  }
}

export function summaryOf(r: DraftRecord): DraftSummary {
  const { state: _state, ...rest } = r
  void _state
  return rest
}

export interface EvictionPolicy {
  maxBytes?: number
  maxAgeMs?: number
  now?: number
  /** Drafts that must not be evicted (the one being written, drafts of open documents). */
  keep?: ReadonlySet<string>
}

/**
 * Which drafts to delete: every draft older than `maxAgeMs`, then the least recently updated
 * ones until the total size fits in `maxBytes`. Drafts in `keep` are never chosen.
 */
export function planEviction(drafts: readonly Pick<DraftSummary, 'id' | 'size' | 'updatedAt'>[], policy: EvictionPolicy = {}): string[] {
  const maxBytes = policy.maxBytes ?? DRAFT_MAX_BYTES
  const maxAge = policy.maxAgeMs ?? DRAFT_MAX_AGE_MS
  const now = policy.now ?? Date.now()
  const keep = policy.keep ?? new Set<string>()
  const out: string[] = []
  const alive: Pick<DraftSummary, 'id' | 'size' | 'updatedAt'>[] = []
  for (const d of drafts) {
    if (!keep.has(d.id) && now - d.updatedAt > maxAge) out.push(d.id)
    else alive.push(d)
  }
  let total = alive.reduce((n, d) => n + Math.max(0, d.size), 0)
  const oldestFirst = alive.filter((d) => !keep.has(d.id)).sort((a, b) => a.updatedAt - b.updatedAt)
  for (const d of oldestFirst) {
    if (total <= maxBytes) break
    out.push(d.id)
    total -= Math.max(0, d.size)
  }
  return out
}

/** The most recently edited draft of the document `fingerprint`, skipping ids in `exclude`. */
export function findDraftFor<T extends Pick<DraftSummary, 'id' | 'fingerprint' | 'updatedAt'>>(drafts: readonly T[], fingerprint: string | null | undefined, exclude: ReadonlySet<string> = new Set()): T | null {
  if (!fingerprint) return null
  let best: T | null = null
  for (const d of drafts) {
    if (d.fingerprint !== fingerprint || exclude.has(d.id)) continue
    if (!best || d.updatedAt > best.updatedAt) best = d
  }
  return best
}

/** Distinct uploaded image ids the edits place (image, signature and replace_image ops). */
export function imageIdsOf(ops: readonly DraftOp[], past: readonly (readonly DraftOp[])[] = []): string[] {
  const out = new Set<string>()
  const visit = (list: readonly DraftOp[]) => {
    for (const p of list) {
      const id = p.op.image_file_id
      if (isFileId(id)) out.add(id)
    }
  }
  visit(ops)
  for (const step of past) visit(step)
  return [...out]
}

/** Replace `image_file_id`s after the images were uploaded again (old id -> new id). */
export function remapImageIds(ops: DraftOp[], map: Readonly<Record<string, string>>): DraftOp[] {
  if (!Object.keys(map).length) return ops
  return ops.map((p) => {
    const id = p.op.image_file_id
    return typeof id === 'string' && map[id] ? { id: p.id, op: { ...p.op, image_file_id: map[id] } } : p
  })
}

/** Cheap change signature, so unchanged state is not written again. */
export function stateSignature(s: Pick<DraftState, 'ops' | 'newFields' | 'measurements' | 'currentPage' | 'zoom' | 'fitMode'>, name = ''): string {
  return JSON.stringify([name, s.ops, s.newFields, s.measurements, s.currentPage, Math.round(s.zoom * 1000), s.fitMode])
}

/** Newest first. */
export function sortDrafts<T extends Pick<DraftSummary, 'updatedAt'>>(drafts: readonly T[]): T[] {
  return drafts.slice().sort((a, b) => b.updatedAt - a.updatedAt)
}

/**
 * Whether a draft belongs to an opened document: the same server file, or the same bytes opened
 * again (same fingerprint and, when both are known, the same size).
 */
export function draftMatchesDocument(d: Pick<DraftSummary, 'baseFileId' | 'fingerprint' | 'baseSize'>, doc: { fileId: string | null; fingerprint: string | null; size?: number | null }): boolean {
  if (doc.fileId && d.baseFileId === doc.fileId) return true
  if (!doc.fingerprint || d.fingerprint !== doc.fingerprint) return false
  return !d.baseSize || !doc.size || d.baseSize === doc.size
}
