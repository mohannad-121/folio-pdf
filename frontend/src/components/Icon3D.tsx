/**
 * A flat icon tile: a rounded square softly tinted in the palette's colour with the glyph in that
 * colour. (Formerly a CSS-3D tile; flattened because the 3D layers made the home page lag. The
 * name and props are kept so every caller keeps working.) Styles live in index.css under ".i3d".
 */
import clsx from 'clsx'
import type { CSSProperties } from 'react'
import type { ToolCategory } from '../lib/tools'
import ToolIcon from './ToolIcon'

/** A colour family with 400/500/600/700 shades defined in index.css. */
export type Palette = `cat-${ToolCategory}` | 'brand'

interface Props {
  icon: string
  palette: Palette
  /** Tile size in px (the glyph scales with it). */
  size?: number
  /** Ignored (kept for API compatibility; the tiles no longer animate). */
  float?: boolean
  className?: string
}

export function paletteVars(palette: Palette): CSSProperties {
  return {
    '--c4': `var(--color-${palette}-400)`,
    '--c5': `var(--color-${palette}-500)`,
    '--c6': `var(--color-${palette}-600)`,
    '--c7': `var(--color-${palette}-700)`,
  } as CSSProperties
}

export default function Icon3D({ icon, palette, size = 52, className }: Props) {
  const glyph = Math.round(size * 0.5)
  return (
    <span className={clsx('i3d', className)} style={{ ...paletteVars(palette), '--size': `${size}px` } as CSSProperties} aria-hidden="true">
      <ToolIcon name={icon} size={glyph} strokeWidth={2} />
    </span>
  )
}
