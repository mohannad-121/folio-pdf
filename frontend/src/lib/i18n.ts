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
 * Dictionaries live in lib/locales/<code>.ts. English ships in the entry chunk; every other
 * dictionary is a separate chunk fetched when that language is selected (`ready` is false until
 * it arrives, and App renders nothing meanwhile so the first paint is already translated).
 * English is the source of truth: every other dictionary is partial and any missing key falls
 * back to English, so strings can be wrapped incrementally. Tool names and descriptions in lib/tools.ts (and the plugin catalogs) are
 * deliberately left in English: they are product vocabulary that search, docs and the API share.
 *
 * <LanguageProvider> (mounted once in Layout) writes `lang` and `dir` on <html>; Arabic switches
 * the whole page to right-to-left and the layout mirrors through Tailwind's logical utilities
 * (ms-/me-/ps-/pe-/start-/end-).
 *
 * A language prefix in the URL (`/ar/tools/merge`, see lib/langPath) wins over the stored
 * preference for as long as the address carries it, without overwriting that preference.
 */
import { createElement, Fragment, useEffect, type ReactNode } from 'react'
import { create } from 'zustand'
import { en, type MessageKey } from './locales/en'
import { urlLang } from './langPath'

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

const CODES = new Set<string>(LANGUAGES.map((l) => l.code))
const LOADERS: Record<Exclude<Lang, 'en'>, () => Promise<Dictionary>> = {
  ar: () => import('./locales/ar').then((m) => m.ar),
  es: () => import('./locales/es').then((m) => m.es),
  fr: () => import('./locales/fr').then((m) => m.fr),
  de: () => import('./locales/de').then((m) => m.de),
  pt: () => import('./locales/pt').then((m) => m.pt),
}
const DICTS: Partial<Record<Lang, Dictionary>> = { en }
const STORAGE_KEY = 'folio.lang'

/** Best match for the browser's preferred languages (`navigator.languages`), else English. */
export function detectLanguage(langs?: readonly string[]): Lang {
  const list = langs ?? (typeof navigator !== 'undefined' ? (navigator.languages?.length ? navigator.languages : [navigator.language]) : [])
  for (const l of list) {
    const base = String(l || '').toLowerCase().split(/[-_]/)[0]
    if (CODES.has(base)) return base as Lang
  }
  return 'en'
}

function readPref(): LangPref {
  try {
    const v = localStorage.getItem(STORAGE_KEY)
    return v === 'auto' || (v && CODES.has(v)) ? (v as LangPref) : 'auto'
  } catch {
    return 'auto'
  }
}

function resolve(pref: LangPref): Lang {
  return pref === 'auto' ? detectLanguage() : pref
}

interface LangState {
  pref: LangPref
  /** Language forced by the URL prefix (`/ar/...`), else null. */
  urlLang: Lang | null
  lang: Lang
  /** False while the current language's dictionary chunk is still loading. */
  ready: boolean
  setPref: (p: LangPref) => void
  /** Called by the router root whenever the URL's language prefix changes. */
  setUrlLang: (l: Lang | null) => void
}

/** The language to show: the URL prefix if any, else the preference. */
function effective(s: Pick<LangState, 'pref' | 'urlLang'>): Lang {
  return s.urlLang ?? resolve(s.pref)
}

const pending = new Map<Lang, Promise<void>>()

/** Fetch a dictionary chunk once; on failure the language keeps falling back to English. */
function loadDict(lang: Lang): Promise<void> {
  if (DICTS[lang]) return Promise.resolve()
  let p = pending.get(lang)
  if (!p) {
    p = LOADERS[lang as Exclude<Lang, 'en'>]()
      .then((d) => {
        DICTS[lang] = d
      })
      .catch(() => {
        pending.delete(lang)
      })
    pending.set(lang, p)
  }
  return p
}

/** Switch to `lang`, waiting for its dictionary so the UI never flashes half-translated. */
function activate(lang: Lang, extra: Partial<LangState> = {}) {
  if (DICTS[lang]) {
    useLang.setState({ ...extra, lang, ready: true })
    return
  }
  useLang.setState({ ...extra, ready: useLang.getState().lang === lang ? false : useLang.getState().ready })
  // loadDict never rejects: a failed chunk (offline, no cache) still flips `ready` and the UI
  // shows English rather than staying blank.
  void loadDict(lang).then(() => {
    // A later choice wins over a slow chunk.
    if (effective(useLang.getState()) === lang) useLang.setState({ lang, ready: true })
  })
}

export const useLang = create<LangState>()(() => {
  const pref = readPref()
  const fromUrl = urlLang()
  const lang = fromUrl ?? resolve(pref)
  return {
    pref,
    urlLang: fromUrl,
    lang,
    ready: !!DICTS[lang],
    setPref: (p) => {
      try {
        localStorage.setItem(STORAGE_KEY, p)
      } catch {
        /* storage unavailable: the choice lasts for this page only */
      }
      activate(effective({ pref: p, urlLang: useLang.getState().urlLang }), { pref: p })
    },
    setUrlLang: (l) => {
      if (l === useLang.getState().urlLang) return
      activate(effective({ pref: useLang.getState().pref, urlLang: l }), { urlLang: l })
    },
  }
})
if (!useLang.getState().ready) activate(useLang.getState().lang)

/** Warm a language's dictionary (e.g. on hover in the language menu). */
export function preloadLanguage(lang: Lang): void {
  void loadDict(lang)
}

export type Vars = Record<string, string | number>

function format(s: string, vars?: Vars): string {
  if (!vars) return s
  return s.replace(/\{(\w+)\}/g, (m, k: string) => (k in vars ? String(vars[k]) : m))
}

/** Translate `key` in `lang` (English fallback; an unknown key is returned as is). */
export function translateIn(lang: Lang, key: MessageKey, vars?: Vars): string {
  const s = DICTS[lang]?.[key] ?? en[key] ?? key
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
    const onChange = () => activate(effective(useLang.getState()))
    window.addEventListener('languagechange', onChange)
    return () => window.removeEventListener('languagechange', onChange)
  }, [pref])
  return createElement(Fragment, null, children)
}

/** True for keys the dictionaries define (for keys built at runtime, e.g. `cat.${id}`). */
export function hasMessage(key: string): key is MessageKey {
  return key in en
}
