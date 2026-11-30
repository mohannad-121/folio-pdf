import { useEffect } from 'react'
import { desktopBridge } from '../desktop'
import { pathEditOf, upsertPathEdit } from '../components/PathEditLayer'
import { openFindReplace } from '../editing'
import { styleShortcut } from '../fonts'
import { enterPresentation } from '../presentation'
import { useShell } from '../shell'
import { bindingMap, comboFromEvent, COMMANDS_BY_ID, hasModifier, useShortcuts, type CommandId } from '../shortcuts'
import { useViewer } from '../store'
import type { Mode, ViewRotation } from '../types'

export interface ShortcutActions {
  save: () => void
  download: () => void
  print: () => void
}

export interface TabShortcutActions {
  /** Switch to the tab `delta` positions away (wraps). */
  stepTab: (delta: number) => void
  /** Close the active tab (asks first when it has unsaved changes). */
  closeTab: () => void
  /** Pick local files to open in new tabs. */
  openFile: () => void
  /** Show "Open from URL…". */
  openUrl: () => void
}

/**
 * Keys owned by the desktop app's menu (see desktop/src/main.js): there the menu item runs the
 * command, so the page must not handle the key as well. In a browser the page handles them.
 */
function menuOwns(key: 'close-tab' | 'f11' | 'open'): boolean {
  const bridge = desktopBridge()
  if (!bridge) return false
  if (key === 'f11') return bridge.platform !== 'darwin'
  return true
}

/**
 * Tab-strip shortcuts. Active whenever the viewer is mounted (also while a tab is loading or shows
 * a load error), unlike the document shortcuts below.
 *
 * Browsers reserve Ctrl+Tab and Ctrl+W (and Chrome Ctrl+PageUp/PageDown) for their own tabs, so
 * Alt+PageUp / Alt+PageDown and Alt+W work everywhere; the Ctrl forms work in the desktop app.
 */
export function useTabShortcuts(enabled: boolean, actions: TabShortcutActions) {
  useEffect(() => {
    if (!enabled) return
    const onKey = (e: KeyboardEvent) => {
      if (e.defaultPrevented || useShell.getState().presenting) return
      if (useViewer.getState().dialog || modalOpen()) return
      const mod = e.ctrlKey || e.metaKey
      const key = e.key.toLowerCase()
      const paging = e.key === 'PageDown' || e.key === 'PageUp'
      if ((e.ctrlKey && !e.altKey && (e.key === 'Tab' || paging)) || (e.altKey && !mod && paging)) {
        e.preventDefault()
        actions.stepTab(e.key === 'PageUp' || (e.key === 'Tab' && e.shiftKey) ? -1 : 1)
        return
      }
      // Alt+W uses the physical key: on macOS Option+W types a character instead of "w".
      const altW = e.altKey && !mod && !e.shiftKey && e.code === 'KeyW'
      if (altW || (mod && !e.shiftKey && !e.altKey && (key === 'w' || e.key === 'F4') && !menuOwns('close-tab'))) {
        e.preventDefault()
        actions.closeTab()
        return
      }
      if (mod && !e.altKey && key === 'o' && !menuOwns('open')) {
        e.preventDefault()
        if (e.shiftKey) actions.openUrl()
        else actions.openFile()
      }
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [enabled, actions])
}

/** A modal (ui.tsx Dialog or similar) is on screen: it owns the keyboard, including Escape. */
function modalOpen(): boolean {
  return !!document.querySelector('[role="dialog"][aria-modal="true"], [role="alertdialog"][aria-modal="true"]')
}

function isEditableTarget(t: EventTarget | null): boolean {
  if (!(t instanceof HTMLElement)) return false
  const tag = t.tagName
  return tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT' || t.isContentEditable
}

const MODE_COMMANDS: Partial<Record<CommandId, Mode>> = {
  'tool-select': 'select',
  'tool-hand': 'hand',
  'tool-draw': 'draw',
  'tool-text': 'text',
  'tool-edit-text': 'edit-text',
  'tool-note': 'note',
  'tool-comment': 'comment',
  'tool-measure': 'measure',
  'tool-image': 'image',
  'tool-link': 'link',
  'tool-redact': 'redact',
  'tool-sign': 'sign',
  'tool-stamp': 'stamp',
  'tool-forms': 'forms',
  'tool-prepare': 'prepare',
  'tool-certify': 'certify',
  'tool-organize': 'organize',
}

/** Focus the page-number box in the status bar (Go to page). */
export function focusPageInput() {
  const el = document.querySelector<HTMLInputElement>('[data-page-input]')
  el?.focus()
  el?.select()
}

/** Browser full screen for the whole viewer (toolbars stay; F5 is the one-page presentation). */
export function toggleFullScreen() {
  try {
    if (document.fullscreenElement) void document.exitFullscreen()
    else void document.documentElement.requestFullscreen?.()
  } catch {
    // not allowed here (e.g. an iframe without allowfullscreen)
  }
}

/** Run a viewer command (keyboard, toolbar overflow, desktop menu). */
export function runCommand(id: CommandId, actions: ShortcutActions): void {
  const s = useViewer.getState()
  const sh = useShell.getState()
  const mode = MODE_COMMANDS[id]
  if (mode) {
    s.setMode(mode)
    return
  }
  switch (id) {
    case 'save':
      return actions.save()
    case 'print':
      return actions.print()
    case 'download':
      return actions.download()
    case 'find':
      s.setReplaceOpen(false)
      s.setSidebar(true, 'search')
      requestAnimationFrame(() => document.querySelector<HTMLInputElement>('[data-search-input]')?.focus())
      return
    case 'find-replace':
      return openFindReplace()
    case 'go-to-page':
      return focusPageInput()
    case 'first-page':
      return s.stepPage(-Infinity)
    case 'last-page':
      return s.stepPage(Infinity)
    case 'bookmark':
      return s.setDialog('bookmark')
    case 'present':
      return void enterPresentation()
    case 'full-screen':
      return toggleFullScreen()
    case 'rotate-cw':
    case 'rotate-ccw': {
      const d = id === 'rotate-cw' ? 90 : -90
      return s.setViewRotation(((s.viewRotation + d + 360) % 360) as ViewRotation)
    }
    case 'zoom-in':
      return s.setZoom(s.zoom * 1.2)
    case 'zoom-out':
      return s.setZoom(s.zoom / 1.2)
    case 'zoom-reset':
      return s.setZoom(1, 'width')
    case 'rulers':
      return sh.setView({ rulers: !sh.view.rulers })
    case 'grid':
      return sh.setView({ grid: !sh.view.grid })
    case 'sidebar':
      // The Pages panel (the other document panels have their own rail buttons).
      return s.sidebarOpen && s.sidebarTab === 'thumbnails' ? s.setSidebar(false) : s.setSidebar(true, 'thumbnails')
    case 'undo':
      return s.undo()
    case 'redo':
      return s.redo()
    case 'tool-highlight':
      s.setMarkupType('highlight')
      return s.setMode('markup')
    case 'shortcuts':
      return s.setDialog('shortcuts')
    case 'customize-toolbar':
      return s.setDialog('customize-toolbar')
  }
}

export function useKeyboardShortcuts(enabled: boolean, actions: ShortcutActions) {
  const overrides = useShortcuts((st) => st.overrides)
  useEffect(() => {
    if (!enabled) return
    const map = bindingMap(overrides)
    const onKey = (e: KeyboardEvent) => {
      if (e.defaultPrevented) return
      const s = useViewer.getState()
      const mod = e.ctrlKey || e.metaKey
      // Alt+PageUp / Alt+PageDown switch tabs (useTabShortcuts), not pages.
      if (e.altKey && (e.key === 'PageUp' || e.key === 'PageDown')) return
      const editable = isEditableTarget(e.target)
      // While a dialog is open no viewer command runs (Ctrl+P typed in a dialog's field must not
      // swap dialogs, Ctrl+Z must not undo behind it). Dialogs close themselves on Escape; a
      // dialog without its own modal markup is closed here.
      if (s.dialog || modalOpen()) {
        if (e.key === 'Escape' && s.dialog && !modalOpen()) s.setDialog(null)
        return
      }

      // F11 presents (on Windows/Linux desktop it comes through the application menu instead).
      if (e.key === 'F11' && !menuOwns('f11')) {
        e.preventDefault()
        void enterPresentation()
        return
      }

      // Ctrl+B / Ctrl+I / Ctrl+U / Ctrl+Shift+X: style of the selected text object, or of the text tool.
      if (mod && !editable) {
        const sel = s.selection?.kind === 'op' ? s.ops.find((p) => p.id === (s.selection as { id: string }).id) : undefined
        const op = sel?.op
        if (op && (op.type === 'text' || op.type === 'freetext' || op.type === 'replace_text')) {
          const patch = styleShortcut(e, { font: op.font ?? 'helv', underline: op.underline, strike: op.strike })
          if (patch) {
            e.preventDefault()
            const next = { ...patch } as Record<string, unknown>
            if (op.type === 'replace_text' && patch.font) next.font_xref = undefined
            s.updateOp(sel.id, next)
            return
          }
        } else if (s.mode === 'text') {
          const patch = styleShortcut(e, s.style)
          if (patch) {
            e.preventDefault()
            s.setStyle(patch)
            return
          }
        }
      }

      // Rebindable commands (see shortcuts.ts and the Keyboard shortcuts dialog).
      const combo = comboFromEvent(e)
      const id = combo ? map.get(combo) : undefined
      if (combo && id) {
        const def = COMMANDS_BY_ID[id]
        const withMod = hasModifier(combo)
        const allowed = editable ? !!def.inInputs && withMod : true
        if (allowed) {
          e.preventDefault()
          runCommand(id, actions)
          return
        }
      }

      if (editable) return

      if (e.key === 'Escape') {
        if (s.selection || s.editingOpId) s.select(null)
        else if (useShell.getState().reflow) useShell.getState().setReflow(false)
        else s.setMode('select')
        s.setEditingOpId(null)
        return
      }
      if ((e.key === 'Delete' || e.key === 'Backspace') && s.selection?.kind === 'op') {
        e.preventDefault()
        s.removeOp(s.selection.id)
        return
      }
      if ((e.key === 'Delete' || e.key === 'Backspace') && s.selection?.kind === 'path') {
        // Edit Object: a selected vector path is deleted on save (its box handles the key itself
        // while focused; this covers a selection made without focusing the box).
        const { page, seqno } = s.selection
        const cached = s.paths[page]
        const bbox = pathEditOf(s.ops, page, seqno)?.op.bbox ?? (cached && cached.fileId === s.fileId ? cached.items.find((x) => x.seqno === seqno)?.bbox : undefined)
        if (bbox) {
          e.preventDefault()
          upsertPathEdit(page, seqno, bbox, { delete: true })
        }
        return
      }
      if (mod || e.altKey) return

      switch (e.key) {
        case 'ArrowDown':
        case 'ArrowRight':
        case 'PageDown':
          if (e.key === 'PageDown' || s.layout === 'single') {
            e.preventDefault()
            s.stepPage(1)
          }
          return
        case 'ArrowUp':
        case 'ArrowLeft':
        case 'PageUp':
          if (e.key === 'PageUp' || s.layout === 'single') {
            e.preventDefault()
            s.stepPage(-1)
          }
          return
      }
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [enabled, actions, overrides])
}
