/**
 * Font picker for tool options (watermark, page numbers, header & footer...): the three standard
 * PDF fonts plus every family in the user's "My fonts" (sent as `gf-<id>`, which the server embeds).
 * A link opens the font library (/fonts) to download more.
 */
import { useEffect } from 'react'
import { Link } from 'react-router-dom'
import { useMyFonts } from '../lib/fontsClient'
import { previewFamily } from '../lib/fonts'
import { translate, useT } from '../lib/i18n'

const STANDARD_FONTS: { value: string; label: string; css: string }[] = [
  { value: 'helv', get label() { return translate('cmp.fontSelect.helveticaStandard') }, css: 'Helvetica, Arial, sans-serif' },
  { value: 'tiro', get label() { return translate('cmp.fontSelect.timesStandard') }, css: '"Times New Roman", Times, serif' },
  { value: 'cour', get label() { return translate('cmp.fontSelect.courierStandard') }, css: '"Courier New", Courier, monospace' },
]

export default function FontSelect({
  id,
  value,
  onChange,
  className,
  compact = false,
}: {
  id?: string
  value: string
  onChange: (v: string) => void
  className?: string
  /** Smaller help text (the viewer's tool panel). */
  compact?: boolean
}) {
  const t = useT()
  const items = useMyFonts((s) => s.items)
  const loading = useMyFonts((s) => s.loading)
  const load = useMyFonts((s) => s.load)
  useEffect(() => {
    void load()
  }, [load])
  const mine = items ?? []
  const current = value || 'helv'
  const known = STANDARD_FONTS.some((f) => f.value === current) || mine.some((f) => f.font === current)
  const std = STANDARD_FONTS.find((f) => f.value === current)
  const lib = mine.find((f) => f.font === current)
  const family = std ? std.css : lib ? `"${previewFamily(lib.id)}", sans-serif` : undefined
  return (
    <div>
      <select id={id} value={current} onChange={(e) => onChange(e.target.value)} className={className} style={family ? { fontFamily: family } : undefined}>
        <optgroup label={t('cmp.fontSelect.standardFonts')}>
          {STANDARD_FONTS.map((f) => (
            <option key={f.value} value={f.value}>
              {f.label}
            </option>
          ))}
        </optgroup>
        {mine.length > 0 && (
          <optgroup label={t('common.myFonts')}>
            {mine.map((f) => (
              <option key={f.id} value={f.font}>
                {f.family}
              </option>
            ))}
          </optgroup>
        )}
        {!known && <option value={current}>{current}</option>}
      </select>
      <p className={compact ? 'mt-1 text-[11px] leading-snug text-neutral-500 dark:text-neutral-400' : 'mt-1.5 text-xs text-muted'}>
        {loading && !items ? t('cmp.fontSelect.loadingYourFonts') : mine.length ? t('cmp.fontSelect.lengthDownloadedFontValue', { length: mine.length, value: mine.length === 1 ? '' : 's' }) : t('cmp.fontSelect.needAnotherFont')}
        {/* In the viewer the library opens in a new tab, so the open document is not left. */}
        <Link to="/fonts" target={compact ? '_blank' : undefined} rel={compact ? 'noopener' : undefined} className="font-medium text-brand-600 underline-offset-2 hover:underline dark:text-brand-400">
          {mine.length ? t('cmp.fontSelect.getMoreFonts') : t('cmp.fontSelect.browseTheFontLibrary')}
        </Link>
      </p>
    </div>
  )
}
