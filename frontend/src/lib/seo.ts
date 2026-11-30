/**
 * Runtime <head> management for client-side navigation.
 *
 * Every public page (/, /pricing, /tools, /tools/:id, /category/:id, each also under /ar /es /fr /de /pt)
 * is prerendered at build time with its full head (scripts/prerender.mjs), so the first load is
 * already right and this module leaves it alone. After an in-app navigation it updates the title,
 * meta description, canonical, hreflang alternates, og:title/og:description/og:url and robots.
 *
 * Titles and descriptions come from the small per-language map the prerender writes to
 * /seo/meta.<lang>.json (fetched lazily, once per language); until it arrives, or in dev where it
 * does not exist, they are derived from the tool catalog. Private app routes get `noindex`.
 */
import { useEffect } from 'react'
import { useLocation } from 'react-router-dom'
import { CATEGORY_LABELS, CATEGORY_ORDER, TOOLS_BY_ID, type ToolCategory } from './tools'
import { matchPublicRoute, PREFIXED_LANGS, withLang } from './langPath'
import { useLang } from './i18n'

const BRAND = 'AM PDF Editor'
/** Site origin: SITE_URL at build time, else the prerendered canonical's origin, else this origin. */
const ORIGIN = ((import.meta.env.VITE_SITE_URL as string | undefined) || prerenderedOrigin() || (typeof location !== 'undefined' ? location.origin : '')).replace(/\/+$/, '')

function prerenderedOrigin(): string {
  try {
    const href = typeof document !== 'undefined' ? document.querySelector<HTMLLinkElement>('link[rel="canonical"]')?.href : undefined
    return href ? new URL(href).origin : ''
  } catch {
    return ''
  }
}
const LANGS = ['en', ...PREFIXED_LANGS] as const

type MetaMap = Record<string, [title: string, description: string]>
const maps = new Map<string, MetaMap | null>()
const loading = new Map<string, Promise<MetaMap | null>>()

function loadMap(lang: string): Promise<MetaMap | null> {
  if (maps.has(lang)) return Promise.resolve(maps.get(lang) ?? null)
  let p = loading.get(lang)
  if (!p) {
    p = fetch(`/seo/meta.${lang}.json`)
      .then((r) => (r.ok && (r.headers.get('content-type') ?? '').includes('json') ? (r.json() as Promise<MetaMap>) : null))
      .catch(() => null)
      .then((m) => {
        maps.set(lang, m)
        return m
      })
    loading.set(lang, p)
  }
  return p
}

function setMeta(attr: 'name' | 'property', key: string, value: string | null) {
  let el = document.head.querySelector<HTMLMetaElement>(`meta[${attr}="${key}"]`)
  if (value === null) {
    el?.remove()
    return
  }
  if (!el) {
    el = document.createElement('meta')
    el.setAttribute(attr, key)
    document.head.appendChild(el)
  }
  el.content = value
}

function setLinks(entries: { rel: string; href: string; hreflang?: string }[]) {
  document.head.querySelectorAll('link[rel="canonical"], link[rel="alternate"][hreflang]').forEach((el) => el.remove())
  for (const e of entries) {
    const l = document.createElement('link')
    l.rel = e.rel
    l.href = e.href
    if (e.hreflang) l.hreflang = e.hreflang
    document.head.appendChild(l)
  }
}

/** Title + description for a public path from the catalog (fallback when the map is missing). */
function fromCatalog(path: string): [string, string] | null {
  const r = matchPublicRoute(path)
  if (!r) return null
  switch (r.kind) {
    case 'home':
      return [`Free Online PDF Editor – All PDF Tools | ${BRAND}`, 'Merge, split, compress, convert, edit and sign PDFs in your browser or on the desktop. No watermark; files auto-delete after 24 hours.']
    case 'pricing':
      return [`Pricing | ${BRAND}`, `${BRAND} plans: a free plan for everyday PDF tools, and paid plans with a 7-day free trial.`]
    case 'tools':
      return [`All PDF Tools – Convert, Edit, Sign & More | ${BRAND}`, `Browse every ${BRAND} tool by category: organize, convert, edit, sign, optimize, secure, review, print and automate PDFs.`]
    case 'tool': {
      const t = TOOLS_BY_ID[r.id]
      return t ? [`${t.name} Online | ${BRAND}`, t.description] : null
    }
    case 'category': {
      const c = r.id as ToolCategory
      return CATEGORY_ORDER.includes(c) ? [`${CATEGORY_LABELS[c]} PDF Tools | ${BRAND}`, `${CATEGORY_LABELS[c]}: every ${BRAND} tool in this category.`] : null
    }
  }
}

let lastTitle = ''
let firstRun = true

function apply(path: string, lang: string) {
  const known = fromCatalog(path)
  if (!known) {
    // Private app route (viewer, library, account, share links, ...) or an unknown page.
    setMeta('name', 'robots', 'noindex')
    setLinks([])
    // Pages that name themselves (shared documents, signing) set document.title in their own
    // effects; only reset a title this module wrote.
    if (document.title === lastTitle) document.title = BRAND
    return
  }
  const write = ([title, description]: [string, string]) => {
    document.title = lastTitle = title
    setMeta('name', 'description', description)
    setMeta('property', 'og:title', title)
    setMeta('property', 'og:description', description)
  }
  setMeta('name', 'robots', 'index, follow')
  const url = ORIGIN + withLang(lang, path)
  setMeta('property', 'og:url', url)
  setLinks([
    { rel: 'canonical', href: url },
    ...LANGS.map((l) => ({ rel: 'alternate', hreflang: l, href: ORIGIN + withLang(l, path) })),
    { rel: 'alternate', hreflang: 'x-default', href: ORIGIN + path },
  ])
  const cached = maps.get(lang)?.[path]
  write(cached ?? known)
  if (!maps.has(lang)) {
    void loadMap(lang).then((m) => {
      const hit = m?.[path]
      if (hit && location.pathname === withLang(lang, path)) write(hit)
    })
  }
}

/** Keep the document head in step with the route. Mount once, inside the router (App). */
export function useSeo(): void {
  const { pathname } = useLocation()
  const urlLang = useLang((s) => s.urlLang)
  useEffect(() => {
    const path = pathname.length > 1 ? pathname.replace(/\/+$/, '') : pathname
    // The first render of a prerendered page already has the right head.
    if (firstRun) {
      firstRun = false
      // (The service worker's offline shell may be another page's HTML: then the paths differ.)
      const pre = document.querySelector<HTMLMetaElement>('meta[name="prerendered"]')?.content
      if (pre && pre === withLang(urlLang, path)) return
    }
    apply(path, urlLang ?? 'en')
  }, [pathname, urlLang])
}
