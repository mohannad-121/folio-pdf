/** Tooltip placement (pure, shared by the tooltip host and its tests). */
export type TipSide = 'bottom' | 'top' | 'right' | 'left'

/** Where to put a `w`×`h` tip next to `r`, flipped when there is no room and kept on screen. */
export function placeTip(r: { left: number; top: number; right: number; bottom: number; width: number; height: number }, w: number, h: number, side: TipSide, vw: number, vh: number, gap = 8): { left: number; top: number; side: TipSide } {
  let s = side
  if (s === 'bottom' && r.bottom + gap + h > vh && r.top - gap - h >= 0) s = 'top'
  else if (s === 'top' && r.top - gap - h < 0) s = 'bottom'
  else if (s === 'right' && r.right + gap + w > vw && r.left - gap - w >= 0) s = 'left'
  else if (s === 'left' && r.left - gap - w < 0) s = 'right'
  let left: number
  let top: number
  if (s === 'bottom' || s === 'top') {
    left = r.left + r.width / 2 - w / 2
    top = s === 'bottom' ? r.bottom + gap : r.top - gap - h
  } else {
    top = r.top + r.height / 2 - h / 2
    left = s === 'right' ? r.right + gap : r.left - gap - w
  }
  left = Math.max(6, Math.min(left, vw - w - 6))
  top = Math.max(6, Math.min(top, vh - h - 6))
  return { left, top, side: s }
}
