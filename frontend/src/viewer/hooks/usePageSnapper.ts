import { useMemo } from 'react'
import { useShell } from '../shell'
import { gridStepPt, makeSnapper, NO_SNAP, type Snapper } from '../snap'
import { useViewer } from '../store'

/** Snapper for a page from the grid / guide preferences (CSS px of the displayed page). */
export function usePageSnapper(scale: number): Snapper {
  const view = useShell((s) => s.view)
  const guides = useViewer((s) => s.guides)
  return useMemo(() => {
    const grid = view.grid && view.snapGrid
    const snapGuides = view.showGuides && view.snapGuides
    if (!grid && !(snapGuides && guides.length)) return NO_SNAP
    return makeSnapper({ grid, gridStepPt: gridStepPt(view), snapGuides, guides, scale })
  }, [view, guides, scale])
}
