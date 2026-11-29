/**
 * App-wide draft list (summaries only: the edit state and bytes stay in IndexedDB) for the
 * header menu, the Home card and the restore prompts, plus the "Saved as draft" toast.
 *
 * The viewer side (viewer/drafts.ts) writes drafts and reports which ones belong to documents
 * that are open right now (`attached`). Other browser tabs hear about changes through a
 * BroadcastChannel and refresh.
 */
import { create } from 'zustand'
import { translate, type MessageKey } from '../i18n'
import { deleteDraft, listDrafts } from './db'
import { planEviction, sortDrafts, summaryOf, type DraftSummary } from './core'

export interface LeaveToast {
  /** Bumps per toast so a repeated leave shows again. */
  nonce: number
  /** Documents with unsaved changes. */
  count: number
  /** Tab to return to. */
  fileId: string
  name: string
}

interface DraftsStore {
  drafts: DraftSummary[]
  loaded: boolean
  /** draft id -> file id of the open tab it belongs to. */
  attached: Record<string, string>
  toast: LeaveToast | null
  refresh: () => Promise<void>
  /** Delete a draft (no confirmation here: callers confirm). */
  discard: (id: string) => Promise<void>
  setAttached: (draftId: string, fileId: string | null) => void
  showToast: (t: Omit<LeaveToast, 'nonce'>) => void
  hideToast: () => void
}

let channel: BroadcastChannel | null = null
function bc(): BroadcastChannel | null {
  if (channel) return channel
  try {
    if (typeof BroadcastChannel === 'undefined') return null
    channel = new BroadcastChannel('folio-drafts')
    channel.onmessage = () => void useDrafts.getState().refresh()
  } catch {
    channel = null
  }
  return channel
}

/** Tell other browser tabs that drafts changed. */
export function announceDrafts(): void {
  try {
    bc()?.postMessage('changed')
  } catch {
    // closed channel
  }
}

let toastSeq = 0

export const useDrafts = create<DraftsStore>()((set, get) => ({
  drafts: [],
  loaded: false,
  attached: {},
  toast: null,
  refresh: async () => {
    bc()
    let rows = await listDrafts().catch(() => [])
    // Age / size limits also apply to drafts nobody has touched since the last visit.
    const keep = new Set(Object.keys(get().attached))
    const evict = planEviction(rows, { keep })
    if (evict.length) {
      await Promise.all(evict.map((id) => deleteDraft(id)))
      rows = rows.filter((r) => !evict.includes(r.id))
    }
    set({ drafts: sortDrafts(rows.map(summaryOf)), loaded: true })
  },
  discard: async (id) => {
    await deleteDraft(id)
    const attached = { ...get().attached }
    delete attached[id]
    set({ drafts: get().drafts.filter((d) => d.id !== id), attached })
    announceDrafts()
  },
  setAttached: (draftId, fileId) => {
    const cur = get().attached
    if ((cur[draftId] ?? null) === fileId) return
    const attached = { ...cur }
    if (fileId) attached[draftId] = fileId
    else delete attached[draftId]
    set({ attached })
  },
  showToast: (t) => set({ toast: { ...t, nonce: ++toastSeq } }),
  hideToast: () => set({ toast: null }),
}))

/** `d(key, english, vars)`: translated when the locale has `key`, else the English text. */
export function d(key: string, english: string, vars?: Record<string, string | number>): string {
  const v = translate(key as MessageKey, vars)
  if (v !== key) return v
  return vars ? english.replace(/\{(\w+)\}/g, (m, k: string) => (k in vars ? String(vars[k]) : m)) : english
}
