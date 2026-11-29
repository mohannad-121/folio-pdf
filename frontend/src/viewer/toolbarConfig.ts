/**
 * Customizable viewer toolbar: which items show, in which order, and presets. Hidden items move
 * to the toolbar's "More" menu. Remembered per user in localStorage.
 */
import { create } from 'zustand'
import type { MessageKey } from '../lib/i18n'
import { loadPref, savePref } from './prefs'

export type ToolbarItemId =
  | 'sidebar'
  | 'select'
  | 'hand'
  | 'markup'
  | 'draw'
  | 'eraser'
  | 'shapes'
  | 'text'
  | 'edit-text'
  | 'note'
  | 'comment'
  | 'measure'
  | 'image'
  | 'link'
  | 'redact'
  | 'sign'
  | 'stamp'
  | 'forms'
  | 'prepare'
  | 'certify'
  | 'organize'
  | 'spacer'
  | 'present'
  | 'reflow'
  | 'bookmark'
  | 'view'
  | 'undo'
  | 'redo'
  | 'search'
  | 'readaloud'
  | 'info'
  | 'open-url'
  | 'print'
  | 'download'
  | 'props'
  | 'ai'
  | 'share'
  | 'library'
  | 'cloud'

/** Adjacent visible items of different groups get a divider between them. */
export type ToolbarGroup = 'panels' | 'navigate' | 'annotate' | 'protect' | 'layout' | 'view' | 'history' | 'document' | 'services'

export interface ToolbarItemMeta {
  id: ToolbarItemId
  label: MessageKey
  group: ToolbarGroup
}

export const TOOLBAR_ITEMS: ToolbarItemMeta[] = [
  { id: 'sidebar', label: 'v.sidebar', group: 'panels' },
  { id: 'select', label: 'v.select', group: 'navigate' },
  { id: 'hand', label: 'v.pan', group: 'navigate' },
  { id: 'markup', label: 'v.markup', group: 'annotate' },
  { id: 'draw', label: 'v.draw', group: 'annotate' },
  { id: 'eraser', label: 'v.eraser', group: 'annotate' },
  { id: 'shapes', label: 'v.shapes', group: 'annotate' },
  { id: 'text', label: 'v.addText', group: 'annotate' },
  { id: 'edit-text', label: 'v.editText', group: 'annotate' },
  { id: 'note', label: 'v.note', group: 'annotate' },
  { id: 'comment', label: 'v.commentTools', group: 'annotate' },
  { id: 'measure', label: 'v.measure', group: 'annotate' },
  { id: 'image', label: 'v.image', group: 'annotate' },
  { id: 'link', label: 'v.link', group: 'annotate' },
  { id: 'redact', label: 'v.redact', group: 'protect' },
  { id: 'sign', label: 'v.sign', group: 'protect' },
  { id: 'stamp', label: 'v.stamp', group: 'protect' },
  { id: 'forms', label: 'v.formsFill', group: 'protect' },
  { id: 'prepare', label: 'v.prepareForm', group: 'protect' },
  { id: 'certify', label: 'v.certify', group: 'protect' },
  { id: 'organize', label: 'v.organize', group: 'protect' },
  { id: 'spacer', label: 'v.spacer', group: 'layout' },
  { id: 'present', label: 'v.present', group: 'view' },
  { id: 'reflow', label: 'v.reflow', group: 'view' },
  { id: 'bookmark', label: 'v.bookmark', group: 'view' },
  { id: 'view', label: 'v.viewOptions', group: 'view' },
  { id: 'undo', label: 'v.undo', group: 'history' },
  { id: 'redo', label: 'v.redo', group: 'history' },
  { id: 'search', label: 'v.search', group: 'document' },
  { id: 'readaloud', label: 'v.readAloud', group: 'document' },
  { id: 'info', label: 'v.info', group: 'document' },
  { id: 'open-url', label: 'v.openUrl', group: 'document' },
  { id: 'print', label: 'v.print', group: 'document' },
  { id: 'download', label: 'v.download', group: 'document' },
  { id: 'props', label: 'v.props', group: 'document' },
  { id: 'ai', label: 'svc.assistant', group: 'services' },
  { id: 'share', label: 'svc.tbShare', group: 'services' },
  { id: 'library', label: 'svc.tbLibrary', group: 'services' },
  { id: 'cloud', label: 'svc.tbCloud', group: 'services' },
]

export const TOOLBAR_META = Object.fromEntries(TOOLBAR_ITEMS.map((m) => [m.id, m])) as Record<ToolbarItemId, ToolbarItemMeta>
export const DEFAULT_ORDER: ToolbarItemId[] = TOOLBAR_ITEMS.map((m) => m.id)

export type PresetId = 'default' | 'reading' | 'review' | 'edit' | 'forms' | 'minimal'

/** Each preset lists what stays on the toolbar; everything else goes to "More". */
export const PRESETS: { id: PresetId; label: MessageKey; visible: ToolbarItemId[] }[] = [
  { id: 'default', label: 'cust.preset.default', visible: DEFAULT_ORDER },
  { id: 'reading', label: 'cust.preset.reading', visible: ['sidebar', 'select', 'hand', 'spacer', 'present', 'reflow', 'bookmark', 'view', 'search', 'readaloud', 'print', 'props', 'ai'] },
  { id: 'review', label: 'cust.preset.review', visible: ['sidebar', 'select', 'hand', 'markup', 'draw', 'shapes', 'text', 'note', 'comment', 'measure', 'stamp', 'spacer', 'bookmark', 'view', 'undo', 'redo', 'search', 'print', 'download', 'props', 'ai', 'share'] },
  { id: 'edit', label: 'cust.preset.edit', visible: ['sidebar', 'select', 'hand', 'text', 'edit-text', 'image', 'link', 'redact', 'organize', 'spacer', 'view', 'undo', 'redo', 'search', 'download', 'props', 'ai', 'library'] },
  { id: 'forms', label: 'cust.preset.forms', visible: ['sidebar', 'select', 'hand', 'text', 'sign', 'stamp', 'forms', 'prepare', 'certify', 'spacer', 'view', 'undo', 'redo', 'print', 'download', 'props', 'share'] },
  { id: 'minimal', label: 'cust.preset.minimal', visible: ['select', 'hand', 'spacer', 'search', 'print'] },
]

export interface ToolbarConfig {
  order: ToolbarItemId[]
  hidden: ToolbarItemId[]
}

const STORAGE_KEY = 'folio.viewer.toolbar'

/** Keep known ids only; add items introduced after the config was saved at their default spot. */
export function normaliseConfig(raw: unknown): ToolbarConfig {
  const r = (raw && typeof raw === 'object' ? raw : {}) as { order?: unknown; hidden?: unknown }
  const known = new Set<string>(DEFAULT_ORDER)
  const order = (Array.isArray(r.order) ? r.order : []).filter((x, i, a): x is ToolbarItemId => typeof x === 'string' && known.has(x) && a.indexOf(x) === i)
  for (const id of DEFAULT_ORDER) {
    if (order.includes(id)) continue
    const di = DEFAULT_ORDER.indexOf(id)
    const prev = DEFAULT_ORDER.slice(0, di).reverse().find((p) => order.includes(p))
    order.splice(prev ? order.indexOf(prev) + 1 : 0, 0, id)
  }
  const hidden = (Array.isArray(r.hidden) ? r.hidden : []).filter((x, i, a): x is ToolbarItemId => typeof x === 'string' && known.has(x) && a.indexOf(x) === i)
  return { order, hidden }
}

export function presetConfig(id: PresetId): ToolbarConfig {
  const p = PRESETS.find((x) => x.id === id) ?? PRESETS[0]
  return { order: DEFAULT_ORDER.slice(), hidden: DEFAULT_ORDER.filter((x) => !p.visible.includes(x)) }
}

/** The preset the config matches exactly (order and visibility), if any. */
export function matchingPreset(c: ToolbarConfig): PresetId | null {
  if (c.order.some((id, i) => id !== DEFAULT_ORDER[i])) return null
  const hidden = new Set(c.hidden)
  for (const p of PRESETS) {
    const ph = DEFAULT_ORDER.filter((x) => !p.visible.includes(x))
    if (ph.length === hidden.size && ph.every((x) => hidden.has(x))) return p.id
  }
  return null
}

interface ToolbarState extends ToolbarConfig {
  setOrder: (order: ToolbarItemId[]) => void
  setVisible: (id: ToolbarItemId, visible: boolean) => void
  applyPreset: (id: PresetId) => void
  reset: () => void
}

export const useToolbarConfig = create<ToolbarState>()((set, get) => {
  const persist = (c: ToolbarConfig) => {
    set(c)
    savePref(STORAGE_KEY, c)
  }
  return {
    ...normaliseConfig(loadPref<unknown>(STORAGE_KEY, null)),
    setOrder: (order) => persist(normaliseConfig({ order, hidden: get().hidden })),
    setVisible: (id, visible) => {
      const hidden = get().hidden.filter((x) => x !== id)
      if (!visible) hidden.push(id)
      persist({ order: get().order, hidden })
    },
    applyPreset: (id) => persist(presetConfig(id)),
    reset: () => persist(presetConfig('default')),
  }
})
