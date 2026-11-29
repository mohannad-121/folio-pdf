import { createContext, useContext } from 'react'
import type { BBox, PageDims, ReadingOrder, TagsReport } from './a11yApi'
import { useT } from '../../../lib/i18n'

export type PanelTab = 'checker' | 'tags' | 'order' | 'figures' | 'tables' | 'artifacts'

export interface Highlight {
  page: number
  bbox: BBox
  label?: string
}

export interface WorkspaceApi {
  fileId: string
  fileName: string
  pageCount: number
  dims: PageDims[]
  page: number
  setPage: (p: number) => void
  tags: TagsReport | null
  tagsError: string | null
  /** Reading-order units of the current page (null while loading). */
  order: ReadingOrder | null
  orderError: string | null
  /** Increments after every successful change; panels re-fetch on it. */
  version: number
  busy: boolean
  /** Run a mutating a11y endpoint; on success the returned file becomes the current one (undoable). */
  apply: (path: string, body: Record<string, unknown>, label: string) => Promise<boolean>
  selectedId: string | null
  select: (id: string | null) => void
  /** Move the selection to the id a structural edit predicts for the same tag (keeps its fingerprint). */
  reselect: (id: string | null) => void
  setTab: (t: PanelTab) => void
  /** Extra boxes to draw (e.g. a hovered figure or table cell). */
  setHighlight: (h: Highlight | null) => void
  /** Artifact region drawing. */
  drawMode: boolean
  setDrawMode: (on: boolean) => void
  regions: { page: number; rect: BBox }[]
  setRegions: (r: { page: number; rect: BBox }[]) => void
  /** Unsaved reading order of the current page (element ids) from the Order panel, or null. */
  draftOrder: string[] | null
  setDraftOrder: (ids: string[] | null) => void
}

export const WorkspaceContext = createContext<WorkspaceApi | null>(null)

export function useWorkspace(): WorkspaceApi {
  const t = useT()
  const ws = useContext(WorkspaceContext)
  if (!ws) throw new Error(t('accessibility.context.useworkspaceOutsideTheAccessibilityWorkspace'))
  return ws
}
