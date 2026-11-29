/**
 * Viewer keyboard shortcuts: the command registry, key-combo parsing/formatting and the user's
 * own bindings (localStorage). useKeyboardShortcuts dispatches through `commandForEvent`, the
 * shortcuts dialog edits the bindings, and toolbar tooltips show `shortcutLabel(id)`.
 *
 * Combo strings are canonical: modifiers in the order Ctrl, Alt, Shift, then the key, joined by
 * "+", e.g. "Ctrl+Shift+N", "Ctrl+Plus", "Shift+H", "F5". "Ctrl" means Ctrl or ⌘ (macOS).
 */
import { create } from 'zustand'
import type { MessageKey } from '../lib/i18n'
import { loadPref, savePref } from './prefs'

export type ShortcutGroup = 'file' | 'navigation' | 'view' | 'edit' | 'tools' | 'help'

export type CommandId =
  | 'save'
  | 'print'
  | 'download'
  | 'find'
  | 'find-replace'
  | 'go-to-page'
  | 'first-page'
  | 'last-page'
  | 'bookmark'
  | 'present'
  | 'full-screen'
  | 'rotate-cw'
  | 'rotate-ccw'
  | 'zoom-in'
  | 'zoom-out'
  | 'zoom-reset'
  | 'rulers'
  | 'grid'
  | 'sidebar'
  | 'undo'
  | 'redo'
  | 'tool-select'
  | 'tool-hand'
  | 'tool-highlight'
  | 'tool-draw'
  | 'tool-text'
  | 'tool-edit-text'
  | 'tool-note'
  | 'tool-comment'
  | 'tool-measure'
  | 'tool-image'
  | 'tool-link'
  | 'tool-redact'
  | 'tool-sign'
  | 'tool-stamp'
  | 'tool-forms'
  | 'tool-prepare'
  | 'tool-certify'
  | 'tool-organize'
  | 'shortcuts'
  | 'customize-toolbar'

export interface CommandDef {
  id: CommandId
  group: ShortcutGroup
  label: MessageKey
  defaults: string[]
  /** Also fires while typing in a text field (only for modifier combos). */
  inInputs?: boolean
}

export const COMMANDS: CommandDef[] = [
  { id: 'save', group: 'file', label: 'v.save', defaults: ['Ctrl+S'], inInputs: true },
  { id: 'print', group: 'file', label: 'v.print', defaults: ['Ctrl+P'], inInputs: true },
  { id: 'download', group: 'file', label: 'v.download', defaults: [] },
  { id: 'find', group: 'edit', label: 'v.find', defaults: ['Ctrl+F'], inInputs: true },
  { id: 'find-replace', group: 'edit', label: 'v.findReplace', defaults: ['Ctrl+Shift+F', 'Ctrl+H'], inInputs: true },
  { id: 'undo', group: 'edit', label: 'v.undo', defaults: ['Ctrl+Z'] },
  { id: 'redo', group: 'edit', label: 'v.redo', defaults: ['Ctrl+Y', 'Ctrl+Shift+Z'] },
  { id: 'go-to-page', group: 'navigation', label: 'v.goToPage', defaults: ['Ctrl+Shift+N'], inInputs: true },
  { id: 'first-page', group: 'navigation', label: 'v.firstPage', defaults: ['Ctrl+Shift+Home', 'Home'] },
  { id: 'last-page', group: 'navigation', label: 'v.lastPage', defaults: ['Ctrl+Shift+End', 'End'] },
  { id: 'bookmark', group: 'navigation', label: 'v.bookmark', defaults: ['Ctrl+D'], inInputs: true },
  { id: 'present', group: 'view', label: 'v.present', defaults: ['F5'], inInputs: true },
  { id: 'full-screen', group: 'view', label: 'v.fullScreen', defaults: ['Ctrl+L'], inInputs: true },
  { id: 'rotate-cw', group: 'view', label: 'v.rotateCw', defaults: ['Ctrl+Alt+R'], inInputs: true },
  { id: 'rotate-ccw', group: 'view', label: 'v.rotateCcw', defaults: ['Ctrl+Alt+Shift+R'], inInputs: true },
  { id: 'zoom-in', group: 'view', label: 'v.zoomIn', defaults: ['Ctrl+Plus', 'Ctrl+Shift+Plus', 'Plus', 'Shift+Plus'], inInputs: true },
  { id: 'zoom-out', group: 'view', label: 'v.zoomOut', defaults: ['Ctrl+Minus', 'Ctrl+Shift+Minus', 'Minus'], inInputs: true },
  { id: 'zoom-reset', group: 'view', label: 'v.zoomReset', defaults: ['Ctrl+0'], inInputs: true },
  { id: 'rulers', group: 'view', label: 'v.rulers', defaults: ['Ctrl+Alt+U'], inInputs: true },
  { id: 'grid', group: 'view', label: 'v.grid', defaults: ['Ctrl+Alt+G'], inInputs: true },
  { id: 'sidebar', group: 'view', label: 'v.sidebar', defaults: ['F4'] },
  { id: 'tool-select', group: 'tools', label: 'v.select', defaults: ['V'] },
  { id: 'tool-hand', group: 'tools', label: 'v.pan', defaults: ['H'] },
  { id: 'tool-highlight', group: 'tools', label: 'v.highlight', defaults: ['Shift+H'] },
  { id: 'tool-draw', group: 'tools', label: 'v.draw', defaults: ['D'] },
  { id: 'tool-text', group: 'tools', label: 'v.addText', defaults: ['T'] },
  { id: 'tool-edit-text', group: 'tools', label: 'v.editText', defaults: ['E'] },
  { id: 'tool-note', group: 'tools', label: 'v.note', defaults: ['N'] },
  { id: 'tool-comment', group: 'tools', label: 'v.commentTools', defaults: ['C'] },
  { id: 'tool-measure', group: 'tools', label: 'v.measure', defaults: ['M'] },
  { id: 'tool-image', group: 'tools', label: 'v.image', defaults: ['I'] },
  { id: 'tool-link', group: 'tools', label: 'v.link', defaults: ['L'] },
  { id: 'tool-redact', group: 'tools', label: 'v.redact', defaults: ['R'] },
  { id: 'tool-sign', group: 'tools', label: 'v.sign', defaults: ['S'] },
  { id: 'tool-stamp', group: 'tools', label: 'v.stamp', defaults: ['P'] },
  { id: 'tool-forms', group: 'tools', label: 'v.formsFill', defaults: ['F'] },
  { id: 'tool-prepare', group: 'tools', label: 'v.prepareForm', defaults: ['Shift+F'] },
  { id: 'tool-certify', group: 'tools', label: 'v.certify', defaults: ['Shift+S'] },
  { id: 'tool-organize', group: 'tools', label: 'v.organize', defaults: ['O'] },
  { id: 'shortcuts', group: 'help', label: 'v.shortcuts', defaults: ['Shift+/'] },
  { id: 'customize-toolbar', group: 'help', label: 'v.customize', defaults: [] },
]

export const COMMANDS_BY_ID = Object.fromEntries(COMMANDS.map((c) => [c.id, c])) as Record<CommandId, CommandDef>

/** Keys the viewer handles itself (not rebindable); listed in the dialog and used for conflicts. */
export const FIXED_SHORTCUTS: { group: ShortcutGroup | 'tabs' | 'text'; label: MessageKey; keys: string[] }[] = [
  { group: 'navigation', label: 'v.nextPage', keys: ['PageDown', 'ArrowDown', 'ArrowRight'] },
  { group: 'navigation', label: 'v.prevPage', keys: ['PageUp', 'ArrowUp', 'ArrowLeft'] },
  { group: 'edit', label: 'v.cancelTool', keys: ['Escape'] },
  { group: 'edit', label: 'v.deleteSelection', keys: ['Delete', 'Backspace'] },
  { group: 'text', label: 'sc.bold', keys: ['Ctrl+B'] },
  { group: 'text', label: 'sc.italic', keys: ['Ctrl+I'] },
  { group: 'text', label: 'sc.underlineText', keys: ['Ctrl+U'] },
  { group: 'text', label: 'sc.strikeText', keys: ['Ctrl+Shift+X'] },
  { group: 'tabs', label: 'sc.openFile', keys: ['Ctrl+O'] },
  { group: 'tabs', label: 'v.openUrl', keys: ['Ctrl+Shift+O'] },
  { group: 'tabs', label: 'sc.closeTab', keys: ['Alt+W', 'Ctrl+W'] },
  { group: 'tabs', label: 'sc.nextTab', keys: ['Alt+PageDown', 'Ctrl+Tab'] },
  { group: 'tabs', label: 'sc.prevTab', keys: ['Alt+PageUp', 'Ctrl+Shift+Tab'] },
  { group: 'help', label: 'sc.commandPalette', keys: ['Ctrl+K'] },
]

/** Combos browsers keep for themselves (the page never sees them, or only in the desktop app). */
export const BROWSER_RESERVED = new Set(['Ctrl+N', 'Ctrl+T', 'Ctrl+W', 'Ctrl+Shift+N', 'Ctrl+Shift+T', 'Ctrl+Shift+W', 'Ctrl+Tab', 'Ctrl+Shift+Tab', 'Alt+F4', 'Ctrl+Q'])

// ---- combos ---------------------------------------------------------------------------------

const MODIFIER_KEYS = new Set(['Control', 'Shift', 'Alt', 'Meta', 'AltGraph', 'CapsLock', 'OS', 'Fn'])

/** Characters named by what they mean, whichever physical key typed them ("=" is the unshifted "+"). */
const PUNCTUATION: Record<string, string> = { '+': 'Plus', '=': 'Plus', '-': 'Minus', _: 'Minus', '/': '/', '?': '/' }

/** The key part of a combo for a keyboard event, or null for a lone modifier. */
export function keyNameOf(e: Pick<KeyboardEvent, 'key' | 'code' | 'altKey'>): string | null {
  if (MODIFIER_KEYS.has(e.key)) return null
  const code = e.code || ''
  // Letters follow the layout (AZERTY's Z is "Z"), except with Alt where macOS types a symbol.
  if (/^[a-z]$/i.test(e.key) && !e.altKey) return e.key.toUpperCase()
  // Punctuation and digits follow the character typed too, so Ctrl+- zooms out on a German
  // keyboard (where "-" sits on the US "/" key) and on AZERTY (where it sits on "6").
  if (!e.altKey) {
    const p = PUNCTUATION[e.key]
    if (p) return p
    if (/^[0-9]$/.test(e.key)) return e.key
  }
  // Otherwise (Alt or Shift turned the key into another character) use the physical key.
  if (/^Key[A-Z]$/.test(code)) return code.slice(3)
  if (/^(Digit|Numpad)[0-9]$/.test(code)) return code.slice(-1)
  if (code === 'NumpadAdd') return 'Plus'
  if (code === 'NumpadSubtract') return 'Minus'
  if (code === 'NumpadDivide') return '/'
  if (e.altKey) {
    if (code === 'Equal') return 'Plus'
    if (code === 'Minus') return 'Minus'
    if (code === 'Slash') return '/'
    const p = PUNCTUATION[e.key]
    if (p) return p
  }
  if (e.key === ' ' || code === 'Space') return 'Space'
  if (e.key === 'Esc') return 'Escape'
  if (e.key === 'Del') return 'Delete'
  if (e.key.length === 1) return e.key.toUpperCase()
  return e.key
}

export function comboFromEvent(e: Pick<KeyboardEvent, 'key' | 'code' | 'altKey' | 'ctrlKey' | 'metaKey' | 'shiftKey'>): string | null {
  const key = keyNameOf(e)
  if (!key) return null
  const parts: string[] = []
  if (e.ctrlKey || e.metaKey) parts.push('Ctrl')
  if (e.altKey) parts.push('Alt')
  if (e.shiftKey) parts.push('Shift')
  parts.push(key)
  return parts.join('+')
}

/** Canonical form of a combo typed or imported by hand ("shift+ctrl+n" → "Ctrl+Shift+N"). */
export function normaliseCombo(raw: string): string | null {
  const parts = raw
    .split('+')
    .map((p) => p.trim())
    .filter(Boolean)
  if (raw.trim().endsWith('++')) parts.push('Plus')
  if (!parts.length) return null
  const mods = new Set<string>()
  let key: string | null = null
  for (const p of parts) {
    const l = p.toLowerCase()
    if (l === 'ctrl' || l === 'control' || l === 'cmd' || l === 'meta' || l === 'mod' || l === '⌘') mods.add('Ctrl')
    else if (l === 'alt' || l === 'option' || l === '⌥') mods.add('Alt')
    else if (l === 'shift' || l === '⇧') mods.add('Shift')
    else if (key) return null
    else key = l.length === 1 ? (l === '+' ? 'Plus' : l === '-' ? 'Minus' : l.toUpperCase()) : p.length > 1 ? p[0].toUpperCase() + p.slice(1) : p
  }
  if (!key) return null
  return [...['Ctrl', 'Alt', 'Shift'].filter((m) => mods.has(m)), key].join('+')
}

export function hasModifier(combo: string): boolean {
  return /^(Ctrl|Alt)\+/.test(combo)
}

const isMac = typeof navigator !== 'undefined' && /Mac|iPhone|iPad/.test(navigator.platform || navigator.userAgent)

const KEY_GLYPHS: Record<string, string> = { Plus: '+', Minus: '−', ArrowUp: '↑', ArrowDown: '↓', ArrowLeft: '←', ArrowRight: '→', Escape: 'Esc', Delete: 'Del', PageUp: 'PgUp', PageDown: 'PgDn' }

/** Display text: "Ctrl+Shift+N" (Windows/Linux) or "⌘⇧N" (macOS). */
export function formatCombo(combo: string): string {
  const parts = combo.split('+')
  const key = parts.pop() ?? ''
  const k = KEY_GLYPHS[key] ?? key
  if (isMac) {
    const m = parts.map((p) => (p === 'Ctrl' ? '⌘' : p === 'Alt' ? '⌥' : p === 'Shift' ? '⇧' : p)).join('')
    return m + k
  }
  return [...parts, k].join('+')
}

// ---- user bindings -----------------------------------------------------------------------------

const STORAGE_KEY = 'folio.viewer.shortcuts'

export type Bindings = Partial<Record<CommandId, string[]>>

function sanitise(raw: unknown): Bindings {
  const out: Bindings = {}
  if (!raw || typeof raw !== 'object' || Array.isArray(raw)) return out
  for (const [id, keys] of Object.entries(raw as Record<string, unknown>)) {
    if (!(id in COMMANDS_BY_ID) || !Array.isArray(keys)) continue
    const list = keys.map((k) => (typeof k === 'string' ? normaliseCombo(k) : null)).filter((k): k is string => !!k)
    out[id as CommandId] = Array.from(new Set(list)).slice(0, 4)
  }
  return out
}

interface ShortcutState {
  /** Only the commands the user changed; others use their defaults. */
  overrides: Bindings
  setKeys: (id: CommandId, keys: string[]) => void
  /** Bind `combo` to `id`, removing it from any other command first. */
  assign: (id: CommandId, combo: string, replaceIndex?: number) => void
  resetOne: (id: CommandId) => void
  resetAll: () => void
  importBindings: (raw: unknown) => boolean
}

export const useShortcuts = create<ShortcutState>()((set, get) => {
  const persist = (overrides: Bindings) => {
    set({ overrides })
    savePref(STORAGE_KEY, overrides)
  }
  return {
    overrides: sanitise(loadPref<unknown>(STORAGE_KEY, {})),
    setKeys: (id, keys) => {
      const next = { ...get().overrides }
      const def = COMMANDS_BY_ID[id].defaults
      if (keys.length === def.length && keys.every((k, i) => k === def[i])) delete next[id]
      else next[id] = keys
      persist(next)
    },
    assign: (id, combo, replaceIndex) => {
      const st = get()
      const next: Bindings = { ...st.overrides }
      // Take the combo away from whichever command had it.
      for (const c of COMMANDS) {
        if (c.id === id) continue
        const keys = effectiveKeys(c.id, next)
        if (keys.includes(combo)) next[c.id] = keys.filter((k) => k !== combo)
      }
      // Re-recording key `replaceIndex` swaps it in place; otherwise the combo is added.
      const mine = effectiveKeys(id, next).slice()
      if (replaceIndex !== undefined && replaceIndex < mine.length) mine.splice(replaceIndex, 1, combo)
      else mine.push(combo)
      next[id] = Array.from(new Set(mine)).slice(0, 4)
      // Drop entries that equal the defaults again.
      for (const c of COMMANDS) {
        const v = next[c.id]
        if (v && v.length === c.defaults.length && v.every((k, i) => k === c.defaults[i])) delete next[c.id]
      }
      persist(next)
    },
    resetOne: (id) => {
      const next = { ...get().overrides }
      delete next[id]
      persist(next)
    },
    resetAll: () => persist({}),
    importBindings: (raw) => {
      const data = raw as { format?: unknown; bindings?: unknown } | null
      if (!data || data.format !== 'folio-shortcuts' || typeof data.bindings !== 'object') return false
      persist(resolveDuplicates(sanitise(data.bindings)))
      return true
    },
  }
})

/**
 * Give every combo to one command only: an imported command keeps the keys it lists (first one in
 * COMMANDS order wins between two imported commands) and other commands lose them.
 */
export function resolveDuplicates(imported: Bindings): Bindings {
  const out: Bindings = {}
  const taken = new Set<string>()
  for (const c of COMMANDS) {
    const keys = imported[c.id]
    if (!keys) continue
    out[c.id] = keys.filter((k) => !taken.has(k))
    for (const k of out[c.id]!) taken.add(k)
  }
  for (const c of COMMANDS) {
    if (imported[c.id]) continue
    if (c.defaults.some((k) => taken.has(k))) out[c.id] = c.defaults.filter((k) => !taken.has(k))
  }
  return out
}

export function effectiveKeys(id: CommandId, overrides: Bindings = useShortcuts.getState().overrides): string[] {
  return overrides[id] ?? COMMANDS_BY_ID[id].defaults
}

/** combo → command for the current bindings. */
export function bindingMap(overrides: Bindings = useShortcuts.getState().overrides): Map<string, CommandId> {
  const m = new Map<string, CommandId>()
  for (const c of COMMANDS) for (const k of effectiveKeys(c.id, overrides)) if (!m.has(k)) m.set(k, c.id)
  return m
}

/** Which command (or fixed key) already uses `combo`, other than `except`. */
export function findConflict(combo: string, except?: CommandId): { kind: 'command'; id: CommandId; label: MessageKey } | { kind: 'fixed'; label: MessageKey } | null {
  for (const c of COMMANDS) {
    if (c.id !== except && effectiveKeys(c.id).includes(combo)) return { kind: 'command', id: c.id, label: c.label }
  }
  for (const f of FIXED_SHORTCUTS) if (f.keys.includes(combo)) return { kind: 'fixed', label: f.label }
  return null
}

export function exportBindings(): string {
  const { overrides } = useShortcuts.getState()
  const all: Bindings = {}
  for (const c of COMMANDS) all[c.id] = effectiveKeys(c.id, overrides)
  return JSON.stringify({ format: 'folio-shortcuts', version: 1, exported: new Date().toISOString(), bindings: all }, null, 2)
}

/** First key of a command, formatted for tooltips (undefined when unbound). */
export function useShortcutLabel(id: CommandId): string | undefined {
  const keys = useShortcuts((s) => s.overrides[id] ?? COMMANDS_BY_ID[id].defaults)
  return keys[0] ? formatCombo(keys[0]) : undefined
}

export function shortcutLabel(id: CommandId): string | undefined {
  const k = effectiveKeys(id)[0]
  return k ? formatCombo(k) : undefined
}
