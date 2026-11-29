/**
 * Font library types and helpers (see backend app/tools/fonts.py).
 *
 * A downloaded family is addressed in edit ops as `gf-<family id>` (in `fontfile`, or in `font`
 * with an optional `--b` / `--i` / `--bi` style suffix). The base-14 `font` still carries bold /
 * italic, and the server embeds the matching style file of the family.
 */
import { translate } from './i18n'

export type FontCategory = 'sans-serif' | 'serif' | 'display' | 'handwriting' | 'monospace'
export type FontStyleKey = 'regular' | 'bold' | 'italic' | 'bolditalic'

/** One family as the API returns it (GET /api/fonts, /installed, install). */
export interface LibraryFont {
  id: string
  family: string
  category: FontCategory
  subsets: string[]
  scripts: string[]
  weights: number[]
  italic: boolean
  variable: boolean
  license: string
  rank: number
  noto: boolean
  /** Approximate download size in bytes (0 = unknown). */
  size: number
  /** Styles the family provides once downloaded. */
  styles: FontStyleKey[]
  /** Styles already in the server's shared cache. */
  cached: FontStyleKey[]
  /** In the caller's "My fonts". */
  installed: boolean
  /** Name to put in edit ops (`gf-<id>`). */
  font: string
  /** WOFF2 for previews before the family is downloaded. */
  preview_url: string
  downloaded?: boolean
  installed_at?: string
}

export interface FontPage {
  total: number
  offset: number
  limit: number
  items: LibraryFont[]
}

export interface FontMeta {
  total: number
  generated?: string
  categories: { id: FontCategory; count: number }[]
  scripts: { id: string; count: number }[]
  offline: boolean
}

export interface FontSuggestion {
  name: string
  family: string
  bold: boolean
  italic: boolean
  reason: string
  match: LibraryFont | null
}

export interface PopularPackResult {
  installed: string[]
  failed: Record<string, string>
  items: LibraryFont[]
  /** Families in the whole pack, families handled so far, and the next part (null when done). */
  total?: number
  done?: number
  next?: number | null
  /** Set when the hourly download limit stopped the pack before the end. */
  limited?: string
}

/** Progress of a popular-pack download (families handled so far out of the pack size). */
export interface PackProgress {
  done: number
  total: number
}

export const FONT_PREFIX = 'gf-'

export const CATEGORY_NAMES: Record<FontCategory, string> = {
  get 'sans-serif'() { return translate('lib.fonts.sansSerif') },
  get serif() { return translate('common.serif') },
  get display() { return translate('lib.fonts.display') },
  get handwriting() { return translate('lib.fonts.handwriting') },
  get monospace() { return translate('lib.fonts.monospace') },
}

const SCRIPT_NAMES: Record<string, string> = {
  get latin() { return translate('lib.fonts.latin') },
  get arabic() { return translate('lib.fonts.arabic') },
  get cyrillic() { return translate('lib.fonts.cyrillic') },
  get greek() { return translate('lib.fonts.greek') },
  get hebrew() { return translate('lib.fonts.hebrew') },
  get devanagari() { return translate('lib.fonts.devanagari') },
  get cjk() { return translate('lib.fonts.chineseJapaneseKorean') },
  get 'chinese-simplified'() { return translate('lib.fonts.chineseSimplified') },
  get 'chinese-traditional'() { return translate('lib.fonts.chineseTraditional') },
  get 'chinese-hongkong'() { return translate('lib.fonts.chineseHongKong') },
  get japanese() { return translate('lib.fonts.japanese') },
  get korean() { return translate('lib.fonts.korean') },
  get thai() { return translate('lib.fonts.thai') },
  get vietnamese() { return translate('lib.fonts.vietnamese') },
  get bengali() { return translate('lib.fonts.bengali') },
  get tamil() { return translate('lib.fonts.tamil') },
  get telugu() { return translate('lib.fonts.telugu') },
  get kannada() { return translate('lib.fonts.kannada') },
  get malayalam() { return translate('lib.fonts.malayalam') },
  get gujarati() { return translate('lib.fonts.gujarati') },
  get gurmukhi() { return translate('lib.fonts.gurmukhi') },
  get oriya() { return translate('lib.fonts.odia') },
  get sinhala() { return translate('lib.fonts.sinhala') },
  get khmer() { return translate('lib.fonts.khmer') },
  get lao() { return translate('lib.fonts.lao') },
  get myanmar() { return translate('lib.fonts.myanmar') },
  get ethiopic() { return translate('lib.fonts.ethiopic') },
  get armenian() { return translate('lib.fonts.armenian') },
  get georgian() { return translate('lib.fonts.georgian') },
  get tibetan() { return translate('lib.fonts.tibetan') },
  get math() { return translate('lib.fonts.math') },
  get symbols() { return translate('lib.fonts.symbols') },
}

/** Human name of a script / subset id ("cyrillic-ext" -> "Cyrillic Extended"). */
export function scriptName(id: string): string {
  if (SCRIPT_NAMES[id]) return SCRIPT_NAMES[id]
  const ext = id.endsWith('-ext')
  const base = ext ? id.slice(0, -4) : id
  const name = SCRIPT_NAMES[base] ?? base.replace(/-/g, ' ').replace(/\b\w/g, (c) => c.toUpperCase())
  return ext ? translate('lib.fonts.nameExtended', { name }) : name
}

/** Scripts shown first in the filter. */
export const MAIN_SCRIPTS = ['latin', 'arabic', 'cyrillic', 'greek', 'hebrew', 'devanagari', 'cjk', 'thai', 'vietnamese']

const SAMPLES: Record<string, string> = {
  arabic: 'مرحبا بالعالم — أبجد هوز حطي كلمن',
  hebrew: 'שלום עולם — אבגד הוז',
  cyrillic: 'Съешь же ещё этих мягких булок',
  greek: 'Θέλει αρετή και τόλμη η ελευθερία',
  devanagari: 'नमस्ते दुनिया — ऋषियों को सताने वाले',
  cjk: '你好，世界 こんにちは 안녕하세요',
  'chinese-simplified': '你好，世界 永远的朋友',
  'chinese-traditional': '你好，世界 永遠的朋友',
  japanese: 'こんにちは世界 いろはにほへと',
  korean: '안녕하세요 세계 다람쥐 헌 쳇바퀴',
  thai: 'สวัสดีชาวโลก',
  vietnamese: 'Xin chào thế giới',
  bengali: 'হ্যালো বিশ্ব',
  tamil: 'வணக்கம் உலகம்',
  ethiopic: 'ሰላም ልዑል',
  armenian: 'Բարեւ աշխարհ',
  georgian: 'გამარჯობა მსოფლიო',
}

export const DEFAULT_SAMPLE = 'The quick brown fox jumps over the lazy dog'

/** Preview sentence for a family: its non-Latin script when it has one (or the filtered script). */
export function sampleFor(font: Pick<LibraryFont, 'scripts'>, script?: string): string {
  if (script && SAMPLES[script]) return SAMPLES[script]
  const own = font.scripts.find((s) => s !== 'latin' && SAMPLES[s])
  if (own && !font.scripts.includes('latin')) return SAMPLES[own]
  return DEFAULT_SAMPLE
}

export function isLibraryFont(name: string | null | undefined): boolean {
  return !!name && name.startsWith(FONT_PREFIX)
}

/** Family id of a `gf-<id>[--b|--i|--bi]` name, or null. */
export function libraryFontId(name: string | null | undefined): string | null {
  if (!isLibraryFont(name)) return null
  const m = /^gf-([a-z0-9][a-z0-9-]*?)(?:--(?:b|i|bi))?$/.exec(name as string)
  return m ? m[1] : null
}

export function fontRef(id: string): string {
  return `${FONT_PREFIX}${id}`
}

/** CSS family name used for previews of a library family (kept apart from system fonts). */
export function previewFamily(id: string): string {
  return `folio-lib-${id}`
}

export function formatFontSize(bytes: number): string {
  if (!bytes) return ''
  if (bytes < 1024 * 1024) return `${Math.max(1, Math.round(bytes / 1024))} KB`
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`
}
