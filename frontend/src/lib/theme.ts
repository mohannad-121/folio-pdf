/**
 * Theme (light / dark / system) + per-category accent helpers.
 *
 * The resolved theme is written to <html data-theme="light|dark">; Tailwind's
 * `dark:` variant follows that attribute (see @custom-variant in index.css).
 * index.html contains an inline copy of `resolve()` so the first paint is right.
 */
import { useEffect } from 'react'
import { create } from 'zustand'
import type { ToolCategory } from './tools'
import { translate } from './i18n'

export type ThemePref = 'light' | 'dark' | 'system'
export type ResolvedTheme = 'light' | 'dark'

const STORAGE_KEY = 'folio.theme'

function readPref(): ThemePref {
  try {
    const v = localStorage.getItem(STORAGE_KEY)
    return v === 'light' || v === 'dark' || v === 'system' ? v : 'system'
  } catch {
    return 'system'
  }
}

function systemPrefersDark(): boolean {
  return typeof window !== 'undefined' && window.matchMedia?.('(prefers-color-scheme: dark)').matches
}

export function resolveTheme(pref: ThemePref): ResolvedTheme {
  return pref === 'system' ? (systemPrefersDark() ? 'dark' : 'light') : pref
}

let unfreeze = 0

/**
 * Write the theme to <html>. Switching swaps every colour token at once; without care, each of the
 * hundreds of elements with a `transition` (cards, buttons, fields) would animate its colours, and
 * the browser re-paints the whole page for every frame of that. `theme-switching` (index.css) turns
 * transitions off for the frame the attribute changes in, so the switch is a single instant repaint.
 */
function apply(resolved: ResolvedTheme) {
  const root = document.documentElement
  if (root.getAttribute('data-theme') !== resolved) {
    root.classList.add('theme-switching')
    cancelAnimationFrame(unfreeze)
    // Two frames: the first paints the new colours with transitions off, the second re-enables them.
    unfreeze = requestAnimationFrame(() => {
      unfreeze = requestAnimationFrame(() => root.classList.remove('theme-switching'))
    })
    root.setAttribute('data-theme', resolved)
  }
  root.style.colorScheme = resolved
  const meta = document.querySelector<HTMLMetaElement>('meta[name="theme-color"]:not([media])')
  const color = resolved === 'dark' ? '#0a0a0f' : '#fafafa'
  if (meta) meta.content = color
  else {
    const m = document.createElement('meta')
    m.name = 'theme-color'
    m.content = color
    document.head.appendChild(m)
  }
}

interface ThemeState {
  pref: ThemePref
  resolved: ResolvedTheme
  setPref: (p: ThemePref) => void
  /** Cycle light → dark → system → light. */
  cycle: () => void
}

export const useTheme = create<ThemeState>()((set, get) => {
  const pref = readPref()
  return {
    pref,
    resolved: resolveTheme(pref),
    setPref: (p) => {
      try {
        localStorage.setItem(STORAGE_KEY, p)
      } catch {
        /* private mode */
      }
      const resolved = resolveTheme(p)
      apply(resolved)
      set({ pref: p, resolved })
    },
    cycle: () => {
      const order: ThemePref[] = ['light', 'dark', 'system']
      get().setPref(order[(order.indexOf(get().pref) + 1) % order.length])
    },
  }
})

/** Mount once (Layout): applies the theme and tracks OS changes while in "system". */
export function useThemeEffect() {
  const pref = useTheme((s) => s.pref)
  useEffect(() => {
    apply(resolveTheme(pref))
    if (pref !== 'system') return
    const mq = window.matchMedia('(prefers-color-scheme: dark)')
    const onChange = () => {
      const resolved = resolveTheme('system')
      apply(resolved)
      useTheme.setState({ resolved })
    }
    mq.addEventListener('change', onChange)
    return () => mq.removeEventListener('change', onChange)
  }, [pref])
}

// ---------------------------------------------------------------------------
// Category accents
// ---------------------------------------------------------------------------

export interface Accent {
  /** Category id (also the token suffix: --color-cat-<id>-500). */
  id: ToolCategory
  /** Human hue name, for copy ("violet"). */
  hue: string
  /** CSS value for the 500 shade, e.g. `var(--color-cat-organize-500)`. Use as `--accent`. */
  cssVar: string
  /** Inline style setting `--accent`, spread onto an element so `shadow-glow`, `field:focus`, etc. pick it up. */
  style: Record<string, string>
  /** Gradient tile for icons: text-white on a 500→600 diagonal. */
  tile: string
  /** Softer tint tile (icon colored, bg tinted). */
  tint: string
  /** Text color (600 light / 400 dark). */
  text: string
  /** Solid bg (500). */
  bg: string
  /** Border / ring colors. */
  ring: string
  border: string
  /** Gradient classes for CTA buttons (from/to only). */
  gradient: string
  /** Chip: tinted pill with colored text. */
  chip: string
}

const HUES: Record<ToolCategory, string> = {
  organize: 'violet',
  edit: 'orange',
  'convert-from': 'emerald',
  'convert-to': 'sky',
  optimize: 'rose',
  security: 'red',
  'forms-sign': 'teal',
  review: 'fuchsia',
  production: 'amber',
  collaborate: 'cyan',
  automate: 'indigo',
}

/** Editorial copy for category section headers (eyebrow + one-line blurb). */
export const CATEGORY_META: Record<ToolCategory, { eyebrow: string; blurb: string; icon: string }> = {
  organize: { get eyebrow() { return translate('lib.theme.pagesStructure') }, get blurb() { return translate('lib.theme.mergeSplitReorderAndReshape') }, icon: 'LayoutGrid' },
  edit: { get eyebrow() { return translate('lib.theme.contentMarks') }, get blurb() { return translate('lib.theme.changeTextAddWatermarksPage') }, icon: 'PenTool' },
  'convert-from': { get eyebrow() { return translate('lib.theme.pdfAnything') }, get blurb() { return translate('lib.theme.turnPdfsIntoEditableOffice') }, icon: 'FileOutput' },
  'convert-to': { get eyebrow() { return translate('lib.theme.anythingPdf') }, get blurb() { return translate('lib.theme.bringWordExcelPowerpointImages') }, icon: 'FileInput' },
  optimize: { get eyebrow() { return translate('lib.theme.smallerSmarter') }, get blurb() { return translate('lib.theme.compressOcrRepairAndFlatten') }, icon: 'Gauge' },
  security: { get eyebrow() { return translate('lib.theme.lockItDown') }, get blurb() { return translate('lib.theme.addPasswordsAndPermissionsBlack') }, icon: 'ShieldCheck' },
  'forms-sign': { get eyebrow() { return translate('lib.theme.formsSignatures') }, get blurb() { return translate('lib.theme.signStampAndFillForms') }, icon: 'PenLine' },
  review: { get eyebrow() { return translate('lib.theme.inspectCompare') }, get blurb() { return translate('lib.theme.diffVersionsAuditAccessibilityInspect') }, icon: 'GitCompare' },
  production: { get eyebrow() { return translate('lib.theme.prepressPrint') }, get blurb() { return translate('lib.theme.preflightPageBoxesPrinterMarks') }, icon: 'Printer' },
  collaborate: { get eyebrow() { return translate('lib.theme.shareSignTogether') }, get blurb() { return translate('lib.theme.shareLinksCollectCommentsRequest') }, icon: 'Users' },
  automate: { get eyebrow() { return translate('lib.theme.automateUnderstand') }, get blurb() { return translate('lib.theme.savedActionsBatchRecipesThe') }, icon: 'Sparkles' },
}

const cache = new Map<ToolCategory, Accent>()

export function categoryAccent(cat: ToolCategory): Accent {
  let a = cache.get(cat)
  if (a) return a
  const c = `cat-${cat}`
  a = {
    id: cat,
    hue: HUES[cat],
    cssVar: `var(--color-${c}-500)`,
    style: { '--accent': `var(--color-${c}-500)` },
    tile: `bg-linear-to-br from-${c}-500 to-${c}-700 text-white shadow-[inset_0_1px_0_rgb(255_255_255/0.25)]`,
    tint: `bg-${c}-100 text-${c}-700 dark:bg-${c}-500/15 dark:text-${c}-400`,
    text: `text-${c}-600 dark:text-${c}-400`,
    bg: `bg-${c}-500`,
    ring: `ring-${c}-500`,
    border: `border-${c}-500`,
    gradient: `from-${c}-500 to-${c}-700`,
    chip: `bg-${c}-100 text-${c}-700 dark:bg-${c}-500/15 dark:text-${c}-400`,
  }
  cache.set(cat, a)
  return a
}

/*
 * Tailwind scans source files for class names, so every category class bundle
 * above must appear literally somewhere. This string keeps them discoverable.
 */
export const _CATEGORY_CLASS_SAFELIST = [
  'from-cat-organize-500 to-cat-organize-700 bg-cat-organize-100 text-cat-organize-700 dark:bg-cat-organize-500/15 dark:text-cat-organize-400 text-cat-organize-600 bg-cat-organize-500 ring-cat-organize-500 border-cat-organize-500',
  'from-cat-edit-500 to-cat-edit-700 bg-cat-edit-100 text-cat-edit-700 dark:bg-cat-edit-500/15 dark:text-cat-edit-400 text-cat-edit-600 bg-cat-edit-500 ring-cat-edit-500 border-cat-edit-500',
  'from-cat-convert-from-500 to-cat-convert-from-700 bg-cat-convert-from-100 text-cat-convert-from-700 dark:bg-cat-convert-from-500/15 dark:text-cat-convert-from-400 text-cat-convert-from-600 bg-cat-convert-from-500 ring-cat-convert-from-500 border-cat-convert-from-500',
  'from-cat-convert-to-500 to-cat-convert-to-700 bg-cat-convert-to-100 text-cat-convert-to-700 dark:bg-cat-convert-to-500/15 dark:text-cat-convert-to-400 text-cat-convert-to-600 bg-cat-convert-to-500 ring-cat-convert-to-500 border-cat-convert-to-500',
  'from-cat-optimize-500 to-cat-optimize-700 bg-cat-optimize-100 text-cat-optimize-700 dark:bg-cat-optimize-500/15 dark:text-cat-optimize-400 text-cat-optimize-600 bg-cat-optimize-500 ring-cat-optimize-500 border-cat-optimize-500',
  'from-cat-security-500 to-cat-security-700 bg-cat-security-100 text-cat-security-700 dark:bg-cat-security-500/15 dark:text-cat-security-400 text-cat-security-600 bg-cat-security-500 ring-cat-security-500 border-cat-security-500',
  'from-cat-forms-sign-500 to-cat-forms-sign-700 bg-cat-forms-sign-100 text-cat-forms-sign-700 dark:bg-cat-forms-sign-500/15 dark:text-cat-forms-sign-400 text-cat-forms-sign-600 bg-cat-forms-sign-500 ring-cat-forms-sign-500 border-cat-forms-sign-500',
  'from-cat-review-500 to-cat-review-700 bg-cat-review-100 text-cat-review-700 dark:bg-cat-review-500/15 dark:text-cat-review-400 text-cat-review-600 bg-cat-review-500 ring-cat-review-500 border-cat-review-500',
  'from-cat-production-500 to-cat-production-700 bg-cat-production-100 text-cat-production-700 dark:bg-cat-production-500/15 dark:text-cat-production-400 text-cat-production-600 bg-cat-production-500 ring-cat-production-500 border-cat-production-500',
  'from-cat-collaborate-500 to-cat-collaborate-700 bg-cat-collaborate-100 text-cat-collaborate-700 dark:bg-cat-collaborate-500/15 dark:text-cat-collaborate-400 text-cat-collaborate-600 bg-cat-collaborate-500 ring-cat-collaborate-500 border-cat-collaborate-500',
  'from-cat-automate-500 to-cat-automate-700 bg-cat-automate-100 text-cat-automate-700 dark:bg-cat-automate-500/15 dark:text-cat-automate-400 text-cat-automate-600 bg-cat-automate-500 ring-cat-automate-500 border-cat-automate-500',
].join(' ')
