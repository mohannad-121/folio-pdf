/**
 * Font family + Bold / Italic / Underline / Strike-through toggles (toolbar and properties panel).
 *
 * The family is chosen with the shared FontPicker: standard fonts, "My fonts" (downloaded
 * families, `gf-<id>`, embedded with the matching bold / italic file when saved) and the whole font
 * library (a family that is not downloaded yet is installed when picked). With `onDocFont` and
 * `documentFonts` it also offers "Document fonts": the fonts embedded in the page's PDF (reused for
 * the new text; a subset that lacks a character is completed from an installed copy of the same
 * family on the server) and the bundled Noto families. Bold / italic then style the base-14
 * fallback used when a character cannot be drawn with the chosen font. When the edited text uses a
 * font the PDF does not embed, the closest library family is suggested.
 */
import clsx from 'clsx'
import { Bold, Italic, Sparkles, Strikethrough, Underline } from 'lucide-react'
import { useEffect, useMemo, useState } from 'react'
import FontPicker, { type PickerDocFont } from '../../components/FontPicker'
import { toast } from '../../components/ui'
import { fontRef, libraryFontId, type FontSuggestion, type LibraryFont } from '../../lib/fonts'
import { fontError, suggestFont, useMyFonts } from '../../lib/fontsClient'
import { getBundledFonts } from '../api'
import { ensureSpans } from '../editing'
import { docFontKey, docFontOptions, fontParts, withFont, type DocFontOption, type TextStylePatch, type TextStyleValue } from '../fonts'
import { useViewer } from '../store'
import type { BundledFont, DocFontRef, FontFamilyName } from '../types'
import { useT } from '../../lib/i18n'

/** Closest font-library family for a page font the PDF does not embed (null when none / embedded). */
function useMissingFontSuggestion(page: number | undefined, xref: number | undefined, enabled: boolean): FontSuggestion | null {
  const pageFont = useViewer((s) => (page && xref ? s.textSpans[page]?.fonts?.find((f) => f.xref === xref) : undefined))
  const name = enabled && pageFont && !pageFont.embedded ? pageFont.name : null
  const [hit, setHit] = useState<{ name: string; s: FontSuggestion | null } | null>(null)
  useEffect(() => {
    if (!name) return
    let live = true
    void suggestFont(name).then((s) => live && setHit({ name, s }))
    return () => {
      live = false
    }
  }, [name])
  return name && hit?.name === name && hit.s?.match ? hit.s : null
}

/** Bundled fonts (loaded once per session). */
function useBundledFonts(enabled: boolean): BundledFont[] {
  const [fonts, setFonts] = useState<BundledFont[]>([])
  useEffect(() => {
    if (!enabled) return
    let live = true
    void getBundledFonts().then((f) => live && setFonts(f))
    return () => {
      live = false
    }
  }, [enabled])
  return fonts
}

/** "Document fonts" for a page: its embedded fonts plus the bundled families. */
export function useDocumentFonts(page: number | undefined, enabled = true): DocFontOption[] {
  const pageFonts = useViewer((s) => (page ? s.textSpans[page]?.fonts : undefined))
  const fileId = useViewer((s) => s.fileId)
  const loaded = useViewer((s) => (page ? !!s.textSpans[page] : true))
  const bundled = useBundledFonts(enabled)
  useEffect(() => {
    if (!enabled || !page || loaded || !fileId) return
    void ensureSpans(page).catch(() => undefined)
  }, [enabled, page, loaded, fileId])
  return useMemo(() => docFontOptions(pageFonts, bundled), [pageFonts, bundled])
}

export default function TextStyleControls({
  value,
  onChange,
  size = 'md',
  disabled,
  page,
  onDocFont,
  documentFonts = true,
}: {
  value: TextStyleValue
  onChange: (patch: TextStylePatch) => void
  size?: 'sm' | 'md'
  disabled?: boolean
  /** Page whose embedded fonts are offered (with `onDocFont`). */
  page?: number
  /** Called with a downloaded / document font, or null when a standard font is picked. Without it
   * the picker offers only the standard fonts. */
  onDocFont?: (ref: DocFontRef | null, label?: string) => void
  /** Offer "Document fonts" (fonts embedded in the page, bundled fonts). Off for text boxes, which
   * can only use standard and downloaded fonts. */
  documentFonts?: boolean
}) {
  const t = useT()
  const parts = fontParts(value.font)
  const withDocs = !!onDocFont && documentFonts
  const docFonts = useDocumentFonts(page, withDocs)
  const docKey = docFontKey(value)
  const known = docKey ? docFonts.find((o) => o.key === docKey) : undefined
  const myFonts = useMyFonts((s) => s.items)
  const install = useMyFonts((s) => s.install)
  const [installing, setInstalling] = useState(false)
  const libId = libraryFontId(value.fontfile)
  const library = myFonts ?? []
  const suggestion = useMissingFontSuggestion(page, value.font_xref ?? undefined, withDocs && !value.fontfile)
  const applyLibrary = (f: Pick<LibraryFont, 'id' | 'family' | 'font'>) => onDocFont?.({ fontfile: f.font }, f.family)
  const btn = (label: string, shortcut: string, on: boolean, icon: React.ReactNode, toggle: () => void, note?: string) => (
    <button
      type="button"
      aria-label={label}
      aria-pressed={on}
      disabled={disabled}
      title={`${label} (${shortcut})${note ? ` - ${note}` : ''}`}
      onClick={toggle}
      className={clsx(
        'grid h-7 w-7 shrink-0 place-items-center rounded-md border transition disabled:cursor-not-allowed disabled:opacity-40',
        on ? 'border-brand-500 bg-brand-50 text-brand-700 dark:bg-brand-900/40 dark:text-brand-200' : 'border-neutral-300 text-neutral-700 hover:bg-neutral-50 dark:border-neutral-600 dark:text-neutral-200 dark:hover:bg-neutral-800',
      )}
    >
      {icon}
    </button>
  )
  const pick = (v: string, info: { library?: LibraryFont; doc?: PickerDocFont }) => {
    if (info.library) {
      applyLibrary(info.library)
      return
    }
    if (info.doc) {
      const opt = docFonts.find((o) => o.key === info.doc?.key)
      if (!opt || !onDocFont) return
      onDocFont(opt.ref, opt.label)
      // keep the fallback face close to the document font's style
      if (opt.bold !== parts.bold || opt.italic !== parts.italic) onChange({ font: withFont(value.font, { bold: opt.bold, italic: opt.italic }) })
      return
    }
    if (docKey || libId) onDocFont?.(null)
    onChange({ font: withFont(value.font, { family: v as FontFamilyName }) })
  }
  const pickerValue = libId ? fontRef(libId) : (docKey ?? parts.family)
  const styleNote = docKey && !libId ? t('viewer.textStyleControls.stylesTheFallbackFont') : undefined
  return (
    <div className={clsx('flex min-w-0 items-center gap-1', size === 'md' && 'flex-wrap')}>
      <FontPicker
        value={onDocFont ? pickerValue : parts.family}
        onChange={pick}
        docFonts={withDocs ? docFonts.map((o) => ({ ...o, note: o.note === 'subset' ? t('viewer.textStyleControls.subset') : undefined })) : undefined}
        size={size}
        disabled={disabled}
        className={size === 'sm' ? 'w-40' : 'min-w-0 flex-1'}
        title={known?.note === 'subset' ? t('viewer.textStyleControls.subsetFontCharactersItLacks') : libId ? t('viewer.textStyleControls.downloadedFontEmbeddedInThe') : undefined}
      />
      <div className="flex shrink-0 items-center gap-0.5" role="group" aria-label={t('viewer.textStyleControls.textStyle')}>
        {btn(t('viewer.textStyleControls.bold'), 'Ctrl+B', parts.bold, <Bold size={14} />, () => onChange({ font: withFont(value.font, { bold: !parts.bold }) }), styleNote)}
        {btn(t('viewer.textStyleControls.italic'), 'Ctrl+I', parts.italic, <Italic size={14} />, () => onChange({ font: withFont(value.font, { italic: !parts.italic }) }), styleNote)}
        {btn(t('common.underline'), 'Ctrl+U', !!value.underline, <Underline size={14} />, () => onChange({ underline: !value.underline }), t('viewer.textStyleControls.drawnUnderTheText'))}
        {btn(t('viewer.textStyleControls.strikeThrough'), 'Ctrl+Shift+X', !!value.strike, <Strikethrough size={14} />, () => onChange({ strike: !value.strike }), t('viewer.textStyleControls.drawnThroughTheText'))}
      </div>
      {suggestion?.match && (
        <button
          type="button"
          disabled={disabled || installing}
          onClick={async () => {
            const m = suggestion.match
            if (!m) return
            const have = library.find((f) => f.id === m.id)
            if (have) return applyLibrary(have)
            setInstalling(true)
            try {
              applyLibrary(await install(m.id))
            } catch (e) {
              toast.error(t('cmp.fontPicker.couldNotDownload', { family: m.family }), fontError(e))
            } finally {
              setInstalling(false)
            }
          }}
          title={t('viewer.textStyleControls.familyIsNotEmbeddedIn', { family: suggestion.family || suggestion.name, family2: suggestion.match.family, reason: suggestion.reason })}
          className={clsx(
            'inline-flex shrink-0 items-center gap-1 rounded-md border border-amber-300 bg-amber-50 px-2 text-xs font-medium text-amber-800 transition hover:bg-amber-100 disabled:opacity-40 dark:border-amber-500/40 dark:bg-amber-500/15 dark:text-amber-200 dark:hover:bg-amber-500/25',
            'h-7 max-w-48 truncate',
          )}
        >
          <Sparkles size={13} aria-hidden />
          <span className="truncate">{t('viewer.textStyleControls.useFamily', { family: suggestion.match.family })}</span>
        </button>
      )}
    </div>
  )
}
