/**
 * Tiny internationalisation layer for the app chrome (header, home, tool page shell, viewer
 * toolbar and dialogs).
 *
 *   const t = useT()            // re-renders when the language changes
 *   t('home.toolsCount', { count: 12 })
 *   t.dir                       // 'ltr' | 'rtl'
 *
 * Outside React, `translate()` reads the current language without subscribing.
 *
 * Dictionaries live in lib/locales/<code>.ts. English is the source of truth: every other
 * dictionary is partial and any missing key falls back to English, so strings can be wrapped
 * incrementally. Tool names and descriptions in lib/tools.ts (and the plugin catalogs) are
 * deliberately left in English: they are product vocabulary that search, docs and the API share.
 *
 * <LanguageProvider> (mounted once in Layout) writes `lang` and `dir` on <html>; Arabic switches
 * the whole page to right-to-left and the layout mirrors through Tailwind's logical utilities
 * (ms-/me-/ps-/pe-/start-/end-).
 */
import { createElement, Fragment, useEffect, type ReactNode } from 'react'
import { create } from 'zustand'
import { en, type MessageKey } from './locales/en'
import { ar } from './locales/ar'
import { de } from './locales/de'
import { es } from './locales/es'
import { fr } from './locales/fr'
import { pt } from './locales/pt'

export type { MessageKey }
export type Lang = 'en' | 'ar' | 'es' | 'fr' | 'de' | 'pt'
export type LangPref = Lang | 'auto'
export type Dictionary = Partial<Record<MessageKey, string>>

export const LANGUAGES: { code: Lang; name: string; english: string; dir: 'ltr' | 'rtl' }[] = [
  { code: 'en', name: 'English', english: 'English', dir: 'ltr' },
  { code: 'ar', name: 'العربية', english: 'Arabic', dir: 'rtl' },
  { code: 'es', name: 'Español', english: 'Spanish', dir: 'ltr' },
  { code: 'fr', name: 'Français', english: 'French', dir: 'ltr' },
  { code: 'de', name: 'Deutsch', english: 'German', dir: 'ltr' },
  { code: 'pt', name: 'Português', english: 'Portuguese', dir: 'ltr' },
]

const DICTS: Record<Lang, Dictionary> = { en, ar, es, fr, de, pt }
const STORAGE_KEY = 'folio.lang'

/** Best match for the browser's preferred languages (`navigator.languages`), else English. */
export function detectLanguage(langs?: readonly string[]): Lang {
  const list = langs ?? (typeof navigator !== 'undefined' ? (navigator.languages?.length ? navigator.languages : [navigator.language]) : [])
  for (const l of list) {
    const base = String(l || '').toLowerCase().split(/[-_]/)[0]
    if (base in DICTS) return base as Lang
  }
  return 'en'
}

function readPref(): LangPref {
  try {
    const v = localStorage.getItem(STORAGE_KEY)
    return v === 'auto' || (v && v in DICTS) ? (v as LangPref) : 'auto'
  } catch {
    return 'auto'
  }
}

function resolve(pref: LangPref): Lang {
  return pref === 'auto' ? detectLanguage() : pref
}

interface LangState {
  pref: LangPref
  lang: Lang
  setPref: (p: LangPref) => void
}

export const useLang = create<LangState>()((set) => {
  const pref = readPref()
  return {
    pref,
    lang: resolve(pref),
    setPref: (p) => {
      try {
        localStorage.setItem(STORAGE_KEY, p)
      } catch {
        /* storage unavailable: the choice lasts for this page only */
      }
      set({ pref: p, lang: resolve(p) })
    },
  }
})

export type Vars = Record<string, string | number>

function format(s: string, vars?: Vars): string {
  if (!vars) return s
  return s.replace(/\{(\w+)\}/g, (m, k: string) => (k in vars ? String(vars[k]) : m))
}

/** Translate `key` in `lang` (English fallback; an unknown key is returned as is). */
export function translateIn(lang: Lang, key: MessageKey, vars?: Vars): string {
  const s = DICTS[lang][key] ?? en[key] ?? key
  return format(s, vars)
}

/** Translate with the current language, without subscribing (event handlers, stores). */
export function translate(key: MessageKey, vars?: Vars): string {
  return translateIn(useLang.getState().lang, key, vars)
}

export function dirOf(lang: Lang): 'ltr' | 'rtl' {
  return LANGUAGES.find((l) => l.code === lang)?.dir ?? 'ltr'
}

export interface TFunction {
  (key: MessageKey, vars?: Vars): string
  lang: Lang
  dir: 'ltr' | 'rtl'
}

const tCache = new Map<Lang, TFunction>()

function tFor(lang: Lang): TFunction {
  let fn = tCache.get(lang)
  if (!fn) {
    const f = ((key: MessageKey, vars?: Vars) => translateIn(lang, key, vars)) as TFunction
    f.lang = lang
    f.dir = dirOf(lang)
    fn = f
    tCache.set(lang, fn)
  }
  return fn
}

/** The translate function for the current language (stable per language). */
export function useT(): TFunction {
  return tFor(useLang((s) => s.lang))
}

/** Alias kept short for call sites: `const { t } = useI18n()`. */
export function useI18n() {
  const t = useT()
  return { t, lang: t.lang, dir: t.dir, setPref: useLang.getState().setPref }
}

/**
 * Applies the language to <html lang dir> and follows browser language changes while on "auto".
 * Mount once near the root; renders its children unchanged.
 */
export function LanguageProvider({ children }: { children?: ReactNode }) {
  const lang = useLang((s) => s.lang)
  const pref = useLang((s) => s.pref)
  useEffect(() => {
    const root = document.documentElement
    root.lang = lang
    root.dir = dirOf(lang)
  }, [lang])
  useEffect(() => {
    if (pref !== 'auto') return
    const onChange = () => useLang.setState({ lang: detectLanguage() })
    window.addEventListener('languagechange', onChange)
    return () => window.removeEventListener('languagechange', onChange)
  }, [pref])
  return createElement(Fragment, null, children)
}

/** True for keys the dictionaries define (for keys built at runtime, e.g. `cat.${id}`). */
export function hasMessage(key: string): key is MessageKey {
  return key in en
}
