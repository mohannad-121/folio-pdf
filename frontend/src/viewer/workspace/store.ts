/**
 * Workspace layout state shared by every tab: the left tools panel (open / collapsed to an icon
 * rail, width, which view it shows), the header's mode tab and pinned tools. Layout preferences
 * are remembered in localStorage (prefs.ts wraps every access in try/catch).
 */
import { useSyncExternalStore } from 'react'
import { create } from 'zustand'
import { loadPref, savePref } from '../prefs'
import { normalisePins, togglePin, type WsGroup } from './catalog'

/** What the left panel shows. */
export type PanelView = { kind: 'list' } | { kind: 'more' } | { kind: 'tool'; id: string }

export const PANEL_MIN = 232
export const PANEL_MAX = 420
export const PANEL_DEFAULT = 280

interface Persisted {
  collapsed: boolean
  width: number
  pins: string[]
}

const KEY = 'folio.viewer.workspace'

export function clampWidth(w: unknown): number {
  const n = typeof w === 'number' && Number.isFinite(w) ? w : PANEL_DEFAULT
  return Math.round(Math.min(PANEL_MAX, Math.max(PANEL_MIN, n)))
}

function load(): Persisted {
  const raw = loadPref<Partial<Persisted>>(KEY, {})
  return { collapsed: raw.collapsed === true, width: clampWidth(raw.width), pins: normalisePins(raw.pins) }
}

interface WorkspaceState extends Persisted {
  group: WsGroup
  view: PanelView
  /** Narrow windows: the panel is an overlay drawer, open or not. */
  drawerOpen: boolean
  setGroup: (g: WsGroup) => void
  setView: (v: PanelView) => void
  openTool: (id: string) => void
  setCollapsed: (b: boolean) => void
  setWidth: (w: number) => void
  togglePin: (id: string) => void
  setDrawerOpen: (b: boolean) => void
}

export const useWorkspace = create<WorkspaceState>()((set, get) => {
  const persist = () => {
    const { collapsed, width, pins } = get()
    savePref(KEY, { collapsed, width, pins })
  }
  return {
    ...load(),
    group: 'all',
    view: { kind: 'list' },
    drawerOpen: false,
    setGroup: (group) => {
      // A mode tab shows its tools: expand the panel (on narrow windows, open the drawer).
      set({ group, view: group === 'convert' ? { kind: 'tool', id: 'convert' } : { kind: 'list' }, collapsed: false, drawerOpen: true })
      persist()
    },
    setView: (view) => set({ view }),
    openTool: (id) => {
      set({ view: { kind: 'tool', id }, collapsed: false, drawerOpen: true })
      persist()
    },
    setCollapsed: (collapsed) => {
      set({ collapsed })
      persist()
    },
    setWidth: (w) => {
      set({ width: clampWidth(w) })
      persist()
    },
    togglePin: (id) => {
      set({ pins: togglePin(get().pins, id) })
      persist()
    },
    setDrawerOpen: (drawerOpen) => set({ drawerOpen }),
  }
})

/** Narrow windows (phones, small desktop windows): the tools panel becomes an overlay drawer. */
const NARROW = '(max-width: 767px)'
function subscribeNarrow(cb: () => void) {
  const mq = window.matchMedia?.(NARROW)
  mq?.addEventListener('change', cb)
  return () => mq?.removeEventListener('change', cb)
}
const narrowNow = () => !!window.matchMedia?.(NARROW).matches
export function useNarrow(): boolean {
  return useSyncExternalStore(subscribeNarrow, narrowNow, () => false)
}
