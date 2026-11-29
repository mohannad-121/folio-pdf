/**
 * Font family + Bold / Italic / Underline / Strike-through toggles (toolbar and properties panel).
 *
 * With `onDocFont` the family picker also offers "Document fonts": the fonts embedded in the page's
 * PDF (reused for the new text; a subset that lacks a character is completed from an installed copy of
 * the same family on the server) and the bundled Noto families. Bold / italic then style the base-14
 * fallback used when a character cannot be drawn with the chosen font.
 *
 * "My fonts" lists the families the user downloaded from the font library (`gf-<id>`, embedded with
 * the matching bold / italic file when saved); "Get more fonts…" opens the library browser. When the
 * edited text uses a font the PDF does not embed, the closest library family is suggested.
 */
import clsx from 'clsx'
import { Bold, Italic, Sparkles, Strikethrough, Underline } from 'lucide-react'
import { Suspense, lazy, useEffect, useMemo, useState } from 'react'
import { libraryFontId, type FontSuggestion, type LibraryFont } from '../../lib/fonts'
import { suggestFont, useMyFonts } from '../../lib/fontsClient'
import { getBundledFonts } from '../api'
import { ensureSpans } from '../editing'
import { FONT_OPTIONS, docFontKey, docFontOptions, fontParts, withFont, type DocFontOption, type TextStylePatch, type TextStyleValue } from '../fonts'
import { useViewer } from '../store'
import type { BundledFont, DocFontRef, FontFamilyName } from '../types'
import { inputCls } from './ui'
import { useT } from '../../lib/i18n'

const FontBrowserDialog = lazy(() => import('../../pages/plugins/fonts/FontBrowserDialog'))
const MORE_FONTS = '__more_fonts__'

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
}: {
  value: TextStyleValue
  onChange: (patch: TextStylePatch) => void
  size?: 'sm' | 'md'
  disabled?: boolean
  /** Page whose embedded fonts are offered (with `onDocFont`). */
  page?: number
  /** Called with a document font, or null when a standard font is picked. Enables "Document fonts". */
  onDocFont?: (ref: DocFontRef | null, label?: string) => void
}) {
  const t = useT()
  const parts = fontParts(value.font)
  const docFonts = useDocumentFonts(page, !!onDocFont)
  const docKey = docFontKey(value)
  const known = docKey ? docFonts.find((o) => o.key === docKey) : undefined
  const myFonts = useMyFonts((s) => s.items)
  const loadMyFonts = useMyFonts((s) => s.load)
  const withLibrary = !!onDocFont
  useEffect(() => {
    if (withLibrary) void loadMyFonts()
  }, [withLibrary, loadMyFonts])
  const [browser, setBrowser] = useState<{ query?: string } | null>(null)
  const libId = libraryFontId(value.fontfile)
  const library = myFonts ?? []
  const libKnown = libId ? library.find((f) => f.id === libId) : undefined
  const suggestion = useMissingFontSuggestion(page, value.font_xref ?? undefined, withLibrary && !value.fontfile)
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
        'grid shrink-0 place-items-center rounded-md border transition disabled:cursor-not-allowed disabled:opacity-40',
        size === 'sm' ? 'h-7 w-7' : 'h-7 w-8',
        on ? 'border-brand-500 bg-brand-50 text-brand-700 dark:bg-brand-900/40 dark:text-brand-200' : 'border-neutral-300 text-neutral-700 hover:bg-neutral-50 dark:border-neutral-600 dark:text-neutral-200 dark:hover:bg-neutral-800',
      )}
    >
      {icon}
    </button>
  )
  const pick = (v: string) => {
    if (v === MORE_FONTS) {
      setBrowser({})
      return
    }
    const lib = v.startsWith('b:') ? libraryFontId(v.slice(2)) : null
    if (lib) {
      const f = library.find((x) => x.id === lib)
      if (f) applyLibrary(f)
      return
    }
    if (v.startsWith('x:') || v.startsWith('b:')) {
      const opt = docFonts.find((o) => o.key === v)
      if (!opt || !onDocFont) return
      onDocFont(opt.ref, opt.label)
      // keep the fallback face close to the document font's style
      if (opt.bold !== parts.bold || opt.italic !== parts.italic) onChange({ font: withFont(value.font, { bold: opt.bold, italic: opt.italic }) })
      return
    }
    if (docKey) onDocFont?.(null)
    onChange({ font: withFont(value.font, { family: v as FontFamilyName }) })
  }
  const embedded = docFonts.filter((o) => o.key.startsWith('x:'))
  const bundled = docFonts.filter((o) => o.key.startsWith('b:'))
  return (
    <div className={clsx('flex items-center gap-1', size === 'md' && 'flex-wrap')}>
      <select
        aria-label={t('common.font')}
        value={docKey ?? parts.family}
        disabled={disabled}
        onChange={(e) => pick(e.target.value)}
        title={
          known?.note === 'subset'
            ? t('viewer.textStyleControls.subsetFontCharactersItLacks')
            : libId
              ? t('viewer.textStyleControls.downloadedFontEmbeddedInThe')
              : undefined
        }
        className={clsx(inputCls, size === 'sm' ? 'h-7 w-32 max-w-32 shrink-0 py-0 text-xs' : 'w-auto min-w-0 flex-1')}
      >
        <optgroup label={t('viewer.textStyleControls.standardFonts')}>
          {FONT_OPTIONS.map((f) => (
            <option key={f.v} value={f.v}>
              {f.label}
            </option>
          ))}
        </optgroup>
        {onDocFont && (library.length > 0 || libId) && (
          <optgroup label={t('common.myFonts')}>
            {library.map((f) => (
              <option key={f.id} value={`b:${f.font}`}>
                {f.family}
              </option>
            ))}
            {libId && !libKnown && <option value={docKey ?? ''}>{value.fontfile}</option>}
          </optgroup>
        )}
        {onDocFont && (
          <optgroup label={t('viewer.textStyleControls.fontLibrary')}>
            <option value={MORE_FONTS}>{t('viewer.textStyleControls.getMoreFonts')}</option>
          </optgroup>
        )}
        {onDocFont && (embedded.length > 0 || bundled.length > 0 || (docKey && !known && !libId)) && (
          <optgroup label={t('viewer.textStyleControls.documentFonts')}>
            {embedded.map((o) => (
              <option key={o.key} value={o.key}>
                {o.label}
                {o.note === 'subset' ? ' (subset)' : ''}
              </option>
            ))}
            {bundled.map((o) => (
              <option key={o.key} value={o.key}>
                {o.label}
              </option>
            ))}
            {docKey && !known && !libId && <option value={docKey}>{t('viewer.textStyleControls.documentFont')}</option>}
          </optgroup>
        )}
      </select>
      <div className="flex items-center gap-0.5" role="group" aria-label={t('viewer.textStyleControls.textStyle')}>
        {btn(t('viewer.textStyleControls.bold'), 'Ctrl+B', parts.bold, <Bold size={14} />, () => onChange({ font: withFont(value.font, { bold: !parts.bold }) }), docKey && !libId ? 'styles the fallback font' : undefined)}
        {btn(t('viewer.textStyleControls.italic'), 'Ctrl+I', parts.italic, <Italic size={14} />, () => onChange({ font: withFont(value.font, { italic: !parts.italic }) }), docKey && !libId ? 'styles the fallback font' : undefined)}
        {btn(t('common.underline'), 'Ctrl+U', !!value.underline, <Underline size={14} />, () => onChange({ underline: !value.underline }), 'drawn as a line under the text when saved')}
        {btn(t('viewer.textStyleControls.strikeThrough'), 'Ctrl+Shift+X', !!value.strike, <Strikethrough size={14} />, () => onChange({ strike: !value.strike }), 'drawn as a line through the text when saved')}
      </div>
      {suggestion?.match && (
        <button
          type="button"
          disabled={disabled}
          onClick={() => {
            const m = suggestion.match
            if (!m) return
            const mine = library.find((f) => f.id === m.id)
            if (mine) applyLibrary(mine)
            else setBrowser({ query: m.family })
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
      {browser && (
        <Suspense fallback={null}>
          <FontBrowserDialog
            open
            initialQuery={browser.query}
            onClose={() => setBrowser(null)}
            onSelect={(f) => applyLibrary(f)}
          />
        </Suspense>
      )}
    </div>
  )
}
