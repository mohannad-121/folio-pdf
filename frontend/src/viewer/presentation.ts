/** Presentation mode helpers (pure functions + entering / leaving full screen). */
import { useShell } from './shell'

/** Pages to show, in display order, without pages marked for deletion. */
export function presentationPages(order: number[], deleted: Set<number>): number[] {
  const out = order.filter((p) => !deleted.has(p))
  return out.length ? out : order
}

/** Next position for a step, honouring loop; null = stay. */
export function stepPosition(pos: number, delta: number, count: number, loop: boolean): number | null {
  if (!count) return null
  if (!Number.isFinite(delta)) return delta > 0 ? count - 1 : 0
  const next = pos + delta
  if (next >= count) return loop ? 0 : null
  if (next < 0) return loop ? count - 1 : null
  return next
}

export async function enterPresentation(): Promise<void> {
  // Entering full screen must happen inside the user gesture, so request it here, on the root,
  // before React mounts the presentation layer (which then fills the full-screen document).
  try {
    if (!document.fullscreenElement && document.documentElement.requestFullscreen) await document.documentElement.requestFullscreen({ navigationUI: 'hide' })
  } catch {
    // Not allowed (iframe, no gesture): the presentation still covers the window.
  }
  useShell.getState().setPresenting(true)
}

export function exitPresentation(): void {
  useShell.getState().setPresenting(false)
  if (document.fullscreenElement) void document.exitFullscreen().catch(() => undefined)
}
