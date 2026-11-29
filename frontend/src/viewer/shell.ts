/**
 * Viewer shell: the tab strip (open documents) and per-user workspace preferences that apply to
 * every tab — rulers/grid/guides, reading comfort, presentation and reflow settings.
 *
 * Tabs survive a reload through sessionStorage (the files still exist on the server for the TTL);
 * preferences live in localStorage.
 */
import { create } from 'zustand'
import { loadPref, loadSecurityPrefs, loadSession, savePref, saveSession, SECURITY_KEY, type SecurityPrefs } from './prefs'
import { DEFAULT_REFLOW_PREFS, type ReflowPrefs } from './reflow'
import { activateDoc, destroyDocStore, docStore, ensureDocStore, rekeyDocStore, renameDocStore } from './store'
import type { Unit } from './types'
import { translate } from '../lib/i18n'

export interface TabInfo {
  fileId: string
  title: string
  tool: string | null
  dirty: boolean
  error: boolean
  /** Library document this tab belongs to (opened with ?library=, or saved to the library). */
  library?: string | null
  /** The file id whose bytes are the library document's current version (nothing to save). */
  librarySynced?: string | null
}

export interface ViewPrefs {
  rulers: boolean
  grid: boolean
  /** Grid spacing in `unit`. */
  gridSpacing: number
  gridSubdiv: number
  gridColor: string
  snapGrid: boolean
  showGuides: boolean
  snapGuides: boolean
  lockGuides: boolean
  unit: Unit
}

export type Tint = 'none' | 'night' | 'sepia'

export interface ComfortPrefs {
  tint: Tint
  /** Night mode: keep pictures in their original colours. */
  keepImages: boolean
  wakeLock: boolean
}

export interface PresentationPrefs {
  /** Seconds between slides; 0 = manual. */
  autoAdvance: number
  loop: boolean
  transition: 'fade' | 'slide' | 'none'
}

const TABS_KEY = 'folio.viewer.tabs'
const VIEW_KEY = 'folio.viewer.view'
const COMFORT_KEY = 'folio.viewer.comfort'
const PRESENTATION_KEY = 'folio.viewer.presentation'
const REFLOW_KEY = 'folio.viewer.reflow'
const ASSISTANT_WIDTH_KEY = 'folio.viewer.assistant-width'

export const DEFAULT_VIEW_PREFS: ViewPrefs = {
  rulers: false,
  grid: false,
  gridSpacing: 10,
  gridSubdiv: 2,
  gridColor: '#3b82f6',
  snapGrid: true,
  showGuides: true,
  snapGuides: true,
  lockGuides: false,
  unit: 'mm',
}
export const DEFAULT_COMFORT: ComfortPrefs = { tint: 'none', keepImages: true, wakeLock: false }
export const DEFAULT_PRESENTATION: PresentationPrefs = { autoAdvance: 0, loop: false, transition: 'fade' }

interface SavedTabs {
  tabs: { fileId: string; title: string; tool: string | null; library?: string | null; librarySynced?: string | null }[]
  activeId: string | null
}

export interface ShellState {
  tabs: TabInfo[]
  activeId: string | null
  presenting: boolean
  reflow: boolean
  view: ViewPrefs
  comfort: ComfortPrefs
  presentation: PresentationPrefs
  reflowPrefs: ReflowPrefs
  /** "Open from URL…" dialog (null = closed), with an optional pre-filled URL. */
  urlDialog: { initial: string } | null

  /** Open (or focus) a document tab. */
  openTab: (fileId: string, opts?: { tool?: string | null; title?: string; activate?: boolean }) => void
  activateTab: (fileId: string | null) => void
  /** Close a tab; returns the file id that should be shown next (or null when none are left). */
  closeTab: (fileId: string) => string | null
  moveTab: (from: number, to: number) => void
  /**
   * After saving (or reorganising): the tab now shows `newId` (same position, same view).
   * `mapPage` moves bookmarks and the current page when pages were deleted or reordered.
   */
  replaceTab: (oldId: string, newId: string, mapPage?: (page: number) => number | null) => void
  /**
   * A server-side change (comments, layers…) gave the document a new file id without moving pages:
   * the tab keeps its store and state (see renameDocStore) and only follows the new id.
   */
  renameTab: (oldId: string, newId: string) => void
  setTabTitle: (fileId: string, title: string) => void
  setTabDirty: (fileId: string, dirty: boolean) => void
  setTabError: (fileId: string, error: boolean) => void
  /** Tie a tab to a library document (Save creates a new library version from then on). */
  setTabLibrary: (fileId: string, docId: string | null, synced?: boolean) => void
  /** The AI Assistant side panel (shared by every tab). */
  assistant: { open: boolean; width: number }
  setAssistant: (patch: Partial<{ open: boolean; width: number }>) => void
  /** Rebuild tabs from sessionStorage (first mount after a reload). Returns the active id. */
  restoreTabs: () => string | null
  /** Neighbouring tab id in strip order (wraps). */
  neighbourTab: (delta: number) => string | null

  setPresenting: (b: boolean) => void
  setReflow: (b: boolean) => void
  setView: (patch: Partial<ViewPrefs>) => void
  setComfort: (patch: Partial<ComfortPrefs>) => void
  setPresentationPrefs: (patch: Partial<PresentationPrefs>) => void
  setReflowPrefs: (patch: Partial<ReflowPrefs>) => void
  setUrlDialog: (d: { initial: string } | null) => void
  /** Security and trust preferences (attachments, web sites, folders, document JavaScript). */
  security: SecurityPrefs
  setSecurity: (patch: Partial<SecurityPrefs>) => void
  /** Viewer preferences > Trust Manager. */
  trustManagerOpen: boolean
  setTrustManagerOpen: (open: boolean) => void
  /** Where each open file came from (Protected View): kept for the session only. */
  provenance: Record<string, FileProvenance>
  setProvenance: (fileId: string, p: FileProvenance) => void
}

/** How a document reached the viewer; desktop files carry their disk path. */
export interface FileProvenance {
  source: 'internet' | 'attachment' | 'share' | 'library' | 'local' | 'desktop'
  path?: string
}

const PROVENANCE_KEY = 'folio.viewer.provenance'

function persistTabs(tabs: TabInfo[], activeId: string | null) {
  const data: SavedTabs = { tabs: tabs.map((t) => ({ fileId: t.fileId, title: t.title, tool: t.tool, library: t.library ?? null, librarySynced: t.librarySynced ?? null })), activeId }
  saveSession(TABS_KEY, data)
}

export const useShell = create<ShellState>()((set, get) => ({
  tabs: [],
  activeId: null,
  presenting: false,
  reflow: false,
  view: loadPref(VIEW_KEY, DEFAULT_VIEW_PREFS),
  comfort: loadPref(COMFORT_KEY, DEFAULT_COMFORT),
  presentation: loadPref(PRESENTATION_KEY, DEFAULT_PRESENTATION),
  reflowPrefs: loadPref(REFLOW_KEY, DEFAULT_REFLOW_PREFS),
  urlDialog: null,
  security: loadSecurityPrefs(),
  trustManagerOpen: false,
  provenance: loadSession<Record<string, FileProvenance>>(PROVENANCE_KEY, {}),
  assistant: { open: false, width: loadPref(ASSISTANT_WIDTH_KEY, 380) },

  openTab: (fileId, opts = {}) => {
    const { tabs } = get()
    const existing = tabs.find((t) => t.fileId === fileId)
    let next = tabs
    if (!existing) {
      ensureDocStore(fileId)
      next = [...tabs, { fileId, title: opts.title ?? translate('common.loading2'), tool: opts.tool ?? null, dirty: false, error: false }]
    } else if (opts.tool !== undefined && opts.tool !== existing.tool) {
      next = tabs.map((t) => (t.fileId === fileId ? { ...t, tool: opts.tool ?? null } : t))
    }
    const activate = opts.activate ?? true
    const activeId = activate ? fileId : get().activeId
    if (activate) activateDoc(fileId)
    set({ tabs: next, activeId })
    persistTabs(next, activeId)
  },
  activateTab: (fileId) => {
    if (fileId && !get().tabs.some((t) => t.fileId === fileId)) return get().openTab(fileId)
    activateDoc(fileId)
    set({ activeId: fileId })
    persistTabs(get().tabs, fileId)
  },
  closeTab: (fileId) => {
    const { tabs, activeId } = get()
    const i = tabs.findIndex((t) => t.fileId === fileId)
    if (i < 0) return activeId
    const next = tabs.filter((t) => t.fileId !== fileId)
    let nextActive = activeId
    if (activeId === fileId) nextActive = next[Math.min(i, next.length - 1)]?.fileId ?? null
    destroyDocStore(fileId)
    if (nextActive) activateDoc(nextActive)
    set({ tabs: next, activeId: nextActive })
    persistTabs(next, nextActive)
    return nextActive
  },
  moveTab: (from, to) => {
    const tabs = get().tabs.slice()
    if (from === to || from < 0 || to < 0 || from >= tabs.length || to >= tabs.length) return
    const [t] = tabs.splice(from, 1)
    tabs.splice(to, 0, t)
    set({ tabs })
    persistTabs(tabs, get().activeId)
  },
  replaceTab: (oldId, newId, mapPage) => {
    // The tab may have been closed while the save was running.
    if (oldId === newId || !get().tabs.some((t) => t.fileId === oldId)) return
    rekeyDocStore(oldId, newId, mapPage)
    const prov = get().provenance[oldId]
    if (prov) get().setProvenance(newId, prov)
    const tabs = get().tabs.map((t) => (t.fileId === oldId ? { ...t, fileId: newId, dirty: false, error: false } : t))
    const activeId = get().activeId === oldId ? newId : get().activeId
    set({ tabs, activeId })
    persistTabs(tabs, activeId)
  },
  renameTab: (oldId, newId) => {
    if (oldId === newId || !get().tabs.some((t) => t.fileId === oldId)) return
    renameDocStore(oldId, newId)
    const prov = get().provenance[oldId]
    if (prov) get().setProvenance(newId, prov)
    const tabs = get().tabs.map((t) => (t.fileId === oldId ? { ...t, fileId: newId, error: false } : t))
    const activeId = get().activeId === oldId ? newId : get().activeId
    set({ tabs, activeId })
    persistTabs(tabs, activeId)
  },
  setTabTitle: (fileId, title) => {
    const tabs = get().tabs.map((t) => (t.fileId === fileId && t.title !== title ? { ...t, title } : t))
    set({ tabs })
    persistTabs(tabs, get().activeId)
  },
  setTabDirty: (fileId, dirty) => {
    if (get().tabs.some((t) => t.fileId === fileId && t.dirty !== dirty)) set({ tabs: get().tabs.map((t) => (t.fileId === fileId ? { ...t, dirty } : t)) })
  },
  setTabLibrary: (fileId, docId, synced = false) => {
    const librarySynced = docId && synced ? fileId : null
    if (!get().tabs.some((t) => t.fileId === fileId && ((t.library ?? null) !== docId || (t.librarySynced ?? null) !== librarySynced))) return
    const tabs = get().tabs.map((t) => (t.fileId === fileId ? { ...t, library: docId, librarySynced } : t))
    set({ tabs })
    persistTabs(tabs, get().activeId)
  },
  setAssistant: (patch) => {
    const assistant = { ...get().assistant, ...patch }
    assistant.width = Math.round(Math.min(720, Math.max(300, assistant.width)))
    set({ assistant })
    if (patch.width !== undefined) savePref(ASSISTANT_WIDTH_KEY, assistant.width)
  },
  setTabError: (fileId, error) => {
    if (get().tabs.some((t) => t.fileId === fileId && t.error !== error)) set({ tabs: get().tabs.map((t) => (t.fileId === fileId ? { ...t, error } : t)) })
  },
  restoreTabs: () => {
    if (get().tabs.length) return get().activeId
    const saved = loadSession<SavedTabs | null>(TABS_KEY, null)
    if (!saved || !Array.isArray(saved.tabs) || !saved.tabs.length) return null
    const tabs: TabInfo[] = []
    for (const t of saved.tabs) {
      if (!t || typeof t.fileId !== 'string' || !/^[0-9a-f]{32}$/.test(t.fileId) || tabs.some((x) => x.fileId === t.fileId)) continue
      ensureDocStore(t.fileId)
      tabs.push({ fileId: t.fileId, title: typeof t.title === 'string' ? t.title : translate('common.document'), tool: typeof t.tool === 'string' ? t.tool : null, dirty: false, error: false, library: typeof t.library === 'string' ? t.library : null, librarySynced: typeof t.librarySynced === 'string' ? t.librarySynced : null })
    }
    const activeId = tabs.some((t) => t.fileId === saved.activeId) ? saved.activeId : (tabs[0]?.fileId ?? null)
    set({ tabs, activeId })
    if (activeId) activateDoc(activeId)
    return activeId
  },
  neighbourTab: (delta) => {
    const { tabs, activeId } = get()
    if (tabs.length < 2) return null
    const i = Math.max(0, tabs.findIndex((t) => t.fileId === activeId))
    return tabs[(((i + delta) % tabs.length) + tabs.length) % tabs.length].fileId
  },

  setPresenting: (presenting) => set({ presenting }),
  setReflow: (reflow) => set({ reflow }),
  setView: (patch) => {
    const view = { ...get().view, ...patch }
    set({ view })
    savePref(VIEW_KEY, view)
  },
  setComfort: (patch) => {
    const comfort = { ...get().comfort, ...patch }
    set({ comfort })
    savePref(COMFORT_KEY, comfort)
  },
  setPresentationPrefs: (patch) => {
    const presentation = { ...get().presentation, ...patch }
    set({ presentation })
    savePref(PRESENTATION_KEY, presentation)
  },
  setReflowPrefs: (patch) => {
    const reflowPrefs = { ...get().reflowPrefs, ...patch }
    set({ reflowPrefs })
    savePref(REFLOW_KEY, reflowPrefs)
  },
  setUrlDialog: (urlDialog) => set({ urlDialog }),
  setSecurity: (patch) => {
    const security = { ...get().security, ...patch }
    set({ security })
    savePref(SECURITY_KEY, security)
  },
  setTrustManagerOpen: (trustManagerOpen) => set({ trustManagerOpen }),
  setProvenance: (fileId, p) => {
    if (!/^[0-9a-f]{32}$/.test(fileId)) return
    const entries = Object.entries({ ...get().provenance, [fileId]: p }).slice(-200)
    const provenance = Object.fromEntries(entries)
    set({ provenance })
    saveSession(PROVENANCE_KEY, provenance)
  },
}))

/** Title for a tab from the loaded document info. */
export function tabTitleOf(info: { metadata: Record<string, string | null>; file: { name: string } }): string {
  const t = (info.metadata.title ?? '').trim()
  return t || info.file.name.replace(/\.pdf$/i, '')
}

export { docStore }
