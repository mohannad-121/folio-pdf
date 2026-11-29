/**
 * Font picker for tool options (watermark, page numbers, header & footer, Bates...): the shared
 * FontPicker with the standard PDF fonts, "My fonts" and the whole font library (a family that is
 * not downloaded yet is installed when picked). Values: `helv` / `tiro` / `cour` or `gf-<id>`,
 * which the server embeds.
 */
import FontPicker from './FontPicker'

export default function FontSelect({
  id,
  value,
  onChange,
  compact = false,
}: {
  id?: string
  value: string
  onChange: (v: string) => void
  /** Kept for callers; the picker has its own look. */
  className?: string
  /** Smaller trigger (the viewer's tool panel). */
  compact?: boolean
}) {
  return <FontPicker id={id} value={value || 'helv'} onChange={(v) => onChange(v)} size={compact ? 'sm' : 'md'} className="w-full" />
}
