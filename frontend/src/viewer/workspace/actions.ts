/** What a tools-panel row does when clicked (modes, panels, existing viewer panels, routes). */
import type { NavigateFunction } from 'react-router-dom'
import { TOOLS_BY_ID } from '../../lib/tools'
import { hasUnsavedEdits, requestSignatures } from '../serviceActions'
import { useViewer } from '../store'
import type { Mode } from '../types'
import { worksOnOpenDocument, type WsTool } from './catalog'
import { useWorkspace } from './store'
import { w } from './text'

/** Narrow windows: the drawer gets out of the way once a viewer mode is picked. */
function closeDrawerIfNarrow() {
  if (typeof window !== 'undefined' && window.matchMedia?.('(max-width: 767px)').matches) useWorkspace.getState().setDrawerOpen(false)
}

export function runRow(row: WsTool, navigate: NavigateFunction): void {
  const v = useViewer.getState()
  const ws = useWorkspace.getState()
  const a = row.action
  switch (a.kind) {
    case 'mode':
      if (a.markup) v.setMarkupType(a.markup)
      v.setMode(a.mode)
      if (a.sidebar) v.setSidebar(true, a.sidebar)
      closeDrawerIfNarrow()
      return
    case 'sidebar':
      v.setSidebar(true, a.tab)
      if (a.mode) v.setMode(a.mode)
      closeDrawerIfNarrow()
      return
    case 'esign':
      void requestSignatures(navigate)
      return
    case 'panel':
      ws.openTool(row.id)
      return
    case 'doc': {
      const tools = a.tools.map((id) => TOOLS_BY_ID[id]).filter(Boolean)
      // Tools that need other inputs (images, Office files, several documents) live on their page.
      if (leavesDocument(row)) {
        if (!tools[0]) return
        if (hasUnsavedEdits(v) && !window.confirm(w('ws.leaveDirty', '“{name}” opens its own page and leaves this document. Your unsaved edits stay in this tab only until it is closed. Continue?', { name: tools[0].name }))) return
        navigate(`/tools/${tools[0].id}`)
        return
      }
      ws.openTool(row.id)
    }
  }
}

/** The row opens a separate tool page instead of acting on the open document. */
export function leavesDocument(row: WsTool): boolean {
  const a = row.action
  if (a.kind !== 'doc') return false
  const tools = a.tools.map((id) => TOOLS_BY_ID[id]).filter(Boolean)
  return !tools.length || !tools.some(worksOnOpenDocument) || tools.every((t) => t.opensViewer)
}

/** The row is the active viewer mode (highlighted in the list and the rail). */
export function rowActive(row: WsTool, mode: Mode, viewId: string | null): boolean {
  if (viewId && viewId === row.id) return true
  const a = row.action
  if (a.kind === 'mode') return a.mode === mode && mode !== 'select'
  return false
}
