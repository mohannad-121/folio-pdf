import type { CSSProperties } from 'react'
import type { BundledFont, DocFontRef, FontFamilyName, FontName, PageFont, TextSpan } from './types'
import { translate } from '../lib/i18n'
import { libraryFontId, previewFamily } from '../lib/fonts'
import { ensureLibraryFaces } from '../lib/fontsClient'

/** Base-14 variants per family: [regular, bold, italic, bold-italic] (PyMuPDF short names). */
const VARIANTS: Record<FontFamilyName, [FontName, FontName, FontName, FontName]> = {
  helv: ['helv', 'hebo', 'heit', 'hebi'],
  tiro: ['tiro', 'tibo', 'tiit', 'tibi'],
  cour: ['cour', 'cobo', 'coit', 'cobi'],
}

/** Font families offered in the pickers (bold / italic are separate toggles). */
export const FONT_OPTIONS: { v: FontFamilyName; label: string }[] = [
  { v: 'helv', label: 'Helvetica' },
  { v: 'tiro', label: 'Times' },
  { v: 'cour', label: 'Courier' },
]

export interface FontParts {
  family: FontFamilyName
  bold: boolean
  italic: boolean
}

/** Split a base-14 short name into family + style (unknown names count as Helvetica). */
export function fontParts(font: FontName | string | undefined): FontParts {
  for (const fam of Object.keys(VARIANTS) as FontFamilyName[]) {
    const i = VARIANTS[fam].indexOf(font as FontName)
    if (i >= 0) return { family: fam, bold: i === 1 || i === 3, italic: i === 2 || i === 3 }
  }
  return { family: 'helv', bold: false, italic: false }
}

/** The base-14 short name for a family and style, e.g. `styledFont('tiro', true, false) === 'tibo'`. */
export function styledFont(family: FontFamilyName, bold: boolean, italic: boolean): FontName {
  return VARIANTS[family][(bold ? 1 : 0) + (italic ? 2 : 0)]
}

/** `font` with some of family / bold / italic changed. */
export function withFont(font: FontName | undefined, patch: Partial<FontParts>): FontName {
  const p = { ...fontParts(font), ...patch }
  return styledFont(p.family, p.bold, p.italic)
}

/** CSS font-family approximating a PDF base-14 family. */
export function fontFamily(font: FontName | string | undefined): string {
  switch (fontParts(font).family) {
    case 'tiro':
      return '"Times New Roman", Times, serif'
    case 'cour':
      return '"Courier New", Courier, monospace'
    default:
      return 'Helvetica, Arial, sans-serif'
  }
}

/** CSS for previewing text set in a base-14 font, with optional underline / strike-through. */
export function fontCss(font: FontName | string | undefined, deco?: { underline?: boolean; strike?: boolean }): CSSProperties {
  const p = fontParts(font)
  const lines = [deco?.underline && 'underline', deco?.strike && 'line-through'].filter(Boolean).join(' ')
  return {
    fontFamily: fontFamily(font),
    fontWeight: p.bold ? 700 : 400,
    fontStyle: p.italic ? 'italic' : 'normal',
    textDecorationLine: lines || undefined,
  }
}

/** Bold / italic of an extracted span: PDF font flags (bold 16, italic 2) or the font's name. */
export function spanStyle(span: Pick<TextSpan, 'font' | 'bold' | 'italic' | 'flags'>): { bold: boolean; italic: boolean } {
  const name = span.font.toLowerCase()
  const flags = span.flags ?? 0
  return {
    bold: span.bold || (flags & 16) !== 0 || /bold|black|heavy|semibold|demi/.test(name),
    italic: span.italic || (flags & 2) !== 0 || /italic|oblique|slanted/.test(name),
  }
}

/** Best-effort mapping from an extracted span's font to a base-14 name, keeping bold / italic. */
export function guessFont(span: TextSpan | undefined): FontName {
  if (!span) return 'helv'
  const f = span.font.toLowerCase()
  const { bold, italic } = spanStyle(span)
  let family: FontFamilyName = 'helv'
  const flags = span.flags ?? 0
  if (f.includes('cour') || f.includes('mono') || f.includes('consol') || (flags & 8) !== 0) family = 'cour'
  else if (/times|serif|georgia|garamond|roman|minion|cambria|book|palatino/.test(f.replace('sans-serif', '').replace('sansserif', '')) && !/sans/.test(f)) family = 'tiro'
  else if ((flags & 4) !== 0 && !/sans|arial|helvet|verdana|calibri|segoe/.test(f)) family = 'tiro'
  return styledFont(family, bold, italic)
}

export interface TextStyleValue extends DocFontRef {
  font: FontName
  underline?: boolean
  strike?: boolean
}

export interface TextStylePatch {
  font?: FontName
  underline?: boolean
  strike?: boolean
}

/** Keyboard style toggles for a text op / the text tool: Ctrl+B, Ctrl+I, Ctrl+U, Ctrl+Shift+X. */
export function styleShortcut(e: KeyboardEvent, value: TextStyleValue): TextStylePatch | null {
  const mod = e.ctrlKey || e.metaKey
  if (!mod || e.altKey) return null
  const k = e.key.toLowerCase()
  const parts = fontParts(value.font)
  if (!e.shiftKey && k === 'b') return { font: withFont(value.font, { bold: !parts.bold }) }
  if (!e.shiftKey && k === 'i') return { font: withFont(value.font, { italic: !parts.italic }) }
  if (!e.shiftKey && k === 'u') return { underline: !value.underline }
  if (e.shiftKey && k === 'x') return { strike: !value.strike }
  return null
}

let measureCtx: CanvasRenderingContext2D | null | undefined

/** Approximate advance width (PDF points) of `text` set in a base-14 font at `size`. */
export function measureText(text: string, font: FontName | string | undefined, size: number): number {
  if (!text) return 0
  if (measureCtx === undefined) {
    try {
      measureCtx = typeof document === 'undefined' ? null : document.createElement('canvas').getContext('2d')
    } catch {
      measureCtx = null
    }
  }
  if (!measureCtx) return text.length * size * 0.55
  const p = fontParts(font)
  measureCtx.font = `${p.italic ? 'italic ' : ''}${p.bold ? 700 : 400} ${size}px ${fontFamily(font)}`
  return measureCtx.measureText(text).width
}

/** `fontCss` for a text op, using its downloaded family (`fontfile: gf-<id>`) when it has one. */
export function opFontCss(op: { font?: FontName | string; fontfile?: string; underline?: boolean; strike?: boolean }): CSSProperties {
  const css = fontCss(op.font, op)
  const lib = libraryFontId(op.fontfile)
  if (!lib) return css
  ensureLibraryFaces(lib)
  return { ...css, fontFamily: `"${previewFamily(lib)}", ${css.fontFamily}` }
}

// ---- "Document fonts": fonts embedded in the PDF and bundled fonts ------------------------------

/** One entry of the "Document fonts" group of the font pickers. */
export interface DocFontOption {
  /** Select value: `x:<xref>` (embedded) or `b:<id>` (bundled). */
  key: string
  label: string
  ref: DocFontRef
  family: string
  bold: boolean
  italic: boolean
  /** Shown as a hint: subset fonts may lack characters (an installed copy or a standard font fills in). */
  note?: string
}

/** Select value of a document font reference, or null for a base-14 font. */
export function docFontKey(ref: DocFontRef | undefined | null): string | null {
  if (ref?.fontfile) return `b:${ref.fontfile}`
  if (ref?.font_xref) return `x:${ref.font_xref}`
  return null
}

/** The "Document fonts" of a page (embedded, reusable) followed by the bundled families. */
export function docFontOptions(pageFonts: PageFont[] | undefined, bundled: BundledFont[]): DocFontOption[] {
  const out: DocFontOption[] = []
  const seen = new Set<string>()
  for (const f of pageFonts ?? []) {
    if (!f.embedded) continue
    const label = `${f.family || f.name}${f.bold ? translate('viewer.fonts.bold') : ''}${f.italic ? translate('viewer.fonts.italic') : ''}`
    if (seen.has(label)) continue
    seen.add(label)
    out.push({ key: `x:${f.xref}`, label, ref: { font_xref: f.xref }, family: f.family || f.name, bold: !!f.bold, italic: !!f.italic, note: f.subset ? 'subset' : undefined })
  }
  for (const b of bundled) {
    const label = `${b.family}${b.bold ? translate('viewer.fonts.bold') : ''}${b.italic ? translate('viewer.fonts.italic') : ''}`
    out.push({ key: `b:${b.id}`, label, ref: { fontfile: b.id }, family: b.family, bold: b.bold, italic: b.italic })
  }
  return out
}

/** CSS previewing a document font (the browser uses an installed copy of the family when it has one). */
export function docFontCss(opt: Pick<DocFontOption, 'family' | 'bold' | 'italic'>, fallback: FontName | string | undefined): CSSProperties {
  const fam = opt.family.replace(/["\\]/g, '')
  return { fontFamily: `"${fam}", ${fontFamily(fallback)}`, fontWeight: opt.bold ? 700 : 400, fontStyle: opt.italic ? 'italic' : 'normal' }
}
