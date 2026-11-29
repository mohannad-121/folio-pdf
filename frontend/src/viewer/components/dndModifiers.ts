import type { Modifier } from '@dnd-kit/core'

/** Keep a dragged item on its row (tab strip). Same as @dnd-kit/modifiers, without the extra dependency. */
export const restrictToHorizontalAxis: Modifier = ({ transform }) => ({ ...transform, y: 0 })

/** Keep a dragged item in its column (bookmark list). */
export const restrictToVerticalAxis: Modifier = ({ transform }) => ({ ...transform, x: 0 })
