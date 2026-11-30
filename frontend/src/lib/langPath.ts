/**
 * Language-prefixed URLs. English pages live at the root (`/tools/merge`); every other interface
 * language has its own prefix (`/ar/tools/merge`, `/es/pricing`, ...), which is what search engines
 * index per language (see seo/SPEC.md). main.tsx mounts the router with the prefix as `basename`,
 * so every in-app `<Link to="/x">` keeps the current language prefix automatically.
 *
 * Pure helpers only (no React, no stores): imported by i18n, the router root and the SEO module.
 */

export const PREFIXED_LANGS = ['ar', 'es', 'fr', 'de', 'pt'] as const
export type PrefixedLang = (typeof PREFIXED_LANGS)[number]

const PREFIXES = new Set<string>(PREFIXED_LANGS)

/** `/ar/tools/merge` -> `{ lang: 'ar', rest: '/tools/merge' }`; `/tools/merge` -> `{ lang: null, rest }`. */
export function splitLangPath(pathname: string): { lang: PrefixedLang | null; rest: string } {
  const m = /^\/([a-z]{2})(?=\/|$)(.*)$/.exec(pathname)
  if (m && PREFIXES.has(m[1])) return { lang: m[1] as PrefixedLang, rest: m[2] || '/' }
  return { lang: null, rest: pathname || '/' }
}

/** The URL of app path `path` (unprefixed, starting with '/') in `lang`; English has no prefix. */
export function withLang(lang: string | null | undefined, path: string): string {
  if (!lang || lang === 'en' || !PREFIXES.has(lang)) return path
  return path === '/' ? `/${lang}` : `/${lang}${path}`
}

/** The language prefix in the current address bar, if any. */
export function urlLang(): PrefixedLang | null {
  return typeof location === 'undefined' ? null : splitLangPath(location.pathname).lang
}

export type PublicRoute =
  | { kind: 'home' }
  | { kind: 'pricing' }
  | { kind: 'tools' }
  | { kind: 'tool'; id: string }
  | { kind: 'category'; id: string }

/** Matches the indexable route shapes (existence of the tool/category is checked by the caller). */
export function matchPublicRoute(path: string): PublicRoute | null {
  const p = path.length > 1 ? path.replace(/\/+$/, '') : path
  if (p === '/' || p === '') return { kind: 'home' }
  if (p === '/pricing') return { kind: 'pricing' }
  if (p === '/tools') return { kind: 'tools' }
  let m = /^\/tools\/([^/]+)$/.exec(p)
  if (m) return { kind: 'tool', id: decodeURIComponent(m[1]) }
  m = /^\/category\/([^/]+)$/.exec(p)
  if (m) return { kind: 'category', id: decodeURIComponent(m[1]) }
  return null
}

/**
 * Move the address bar to the same page in `lang` (adds, swaps or drops the prefix) and let the
 * router follow. A no-op when already there, and on unprefixed private app pages (the library,
 * the viewer, ...), which are not language-addressed.
 */
export function navigateToLang(lang: string): void {
  const { lang: current, rest } = splitLangPath(location.pathname)
  if (!current && !matchPublicRoute(rest)) return
  const target = withLang(lang, rest)
  if (target === location.pathname) return
  const st = (window.history.state ?? {}) as { idx?: number }
  window.history.pushState({ usr: null, idx: (st.idx ?? 0) + 1, key: Math.random().toString(36).slice(2, 10) }, '', target + location.search + location.hash)
  // The router (and main.tsx's basename) listen for popstate; pushState does not fire it.
  window.dispatchEvent(new PopStateEvent('popstate', { state: window.history.state }))
}
