/**
 * HTML for one prerendered page: the <head> SEO block (replaces `<!-- seo:start -->...<!-- seo:end -->`
 * in the built index.html) and the static, crawlable markup placed inside <div id="root"> (React's
 * createRoot replaces it when the app starts).
 */
import { BRAND, LANG_NAMES, LANGS, OG_LOCALE, RTL, ui } from './strings.mjs'

export const esc = (s) =>
  String(s ?? '')
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')

/** URL path of app path `path` in `lang` (English unprefixed, no trailing slash). */
export function langPath(lang, path) {
  if (lang === 'en') return path
  return path === '/' ? `/${lang}` : `/${lang}${path}`
}

const jsonLd = (obj) => `<script type="application/ld+json">${JSON.stringify(obj).replace(/</g, '\\u003c')}</script>`

/**
 * @param {object} p
 * @param {string} p.lang
 * @param {string} p.path       unprefixed app path, e.g. /tools/merge
 * @param {string} p.origin     site origin without trailing slash
 * @param {string} p.title
 * @param {string} p.description
 * @param {string} p.image      absolute og:image URL
 * @param {string} p.ogType
 * @param {object[]} p.ld       JSON-LD objects
 * @param {object} p.site       { apiOrigin, google, bing }
 */
export function headBlock(p) {
  const url = p.origin + langPath(p.lang, p.path)
  const lines = [
    `<title>${esc(p.title)}</title>`,
    `<meta name="description" content="${esc(p.description)}" />`,
    `<meta name="robots" content="index, follow, max-image-preview:large" />`,
    `<meta name="prerendered" content="${esc(langPath(p.lang, p.path))}" />`,
    `<link rel="canonical" href="${esc(url)}" />`,
    ...LANGS.map((l) => `<link rel="alternate" hreflang="${l}" href="${esc(p.origin + langPath(l, p.path))}" />`),
    `<link rel="alternate" hreflang="x-default" href="${esc(p.origin + p.path)}" />`,
    `<meta property="og:site_name" content="${BRAND}" />`,
    `<meta property="og:type" content="${p.ogType}" />`,
    `<meta property="og:title" content="${esc(p.title)}" />`,
    `<meta property="og:description" content="${esc(p.description)}" />`,
    `<meta property="og:url" content="${esc(url)}" />`,
    `<meta property="og:image" content="${esc(p.image)}" />`,
    `<meta property="og:image:width" content="1200" />`,
    `<meta property="og:image:height" content="630" />`,
    `<meta property="og:image:alt" content="${esc(p.title)}" />`,
    `<meta property="og:locale" content="${OG_LOCALE[p.lang]}" />`,
    ...LANGS.filter((l) => l !== p.lang).map((l) => `<meta property="og:locale:alternate" content="${OG_LOCALE[l]}" />`),
    `<meta name="twitter:card" content="summary_large_image" />`,
    `<meta name="twitter:title" content="${esc(p.title)}" />`,
    `<meta name="twitter:description" content="${esc(p.description)}" />`,
    `<meta name="twitter:image" content="${esc(p.image)}" />`,
    ...siteMeta(p.site),
    `<style>${STATIC_CSS}</style>`,
    ...p.ld.map(jsonLd),
  ]
  return lines.map((l) => `    ${l}`).join('\n')
}

/** Verification + API preconnect, shared by prerendered pages and the SPA shell. */
export function siteMeta(site) {
  const out = []
  if (site.google) out.push(`<meta name="google-site-verification" content="${esc(site.google)}" />`)
  if (site.bing) out.push(`<meta name="msvalidate.01" content="${esc(site.bing)}" />`)
  if (site.apiOrigin) {
    out.push(`<link rel="preconnect" href="${esc(site.apiOrigin)}" crossorigin />`)
    out.push(`<link rel="dns-prefetch" href="${esc(site.apiOrigin)}" />`)
  }
  return out
}

/** Minimal styles for the static markup; scoped to .ssr so they never touch the React app. */
const STATIC_CSS = [
  '.ssr{font:16px/1.6 Inter,system-ui,-apple-system,"Segoe UI",sans-serif;color:#1f2937;background:#fafafa;min-height:100vh}',
  '[data-theme=dark] .ssr{color:#e5e7eb;background:#0a0a0f}',
  '.ssr a{color:#dc2626;text-decoration:none}.ssr a:hover{text-decoration:underline}',
  '.ssr-h,.ssr-f{border-bottom:1px solid #e5e7eb33;padding:12px 16px}',
  '.ssr-h>div,.ssr-m,.ssr-f>div{max-width:72rem;margin:0 auto}',
  '.ssr-h>div{display:flex;flex-wrap:wrap;gap:8px 20px;align-items:center}',
  '.ssr-brand{display:inline-flex;gap:8px;align-items:center;font-weight:700;color:inherit!important}',
  '.ssr-h nav,.ssr-f nav{display:flex;flex-wrap:wrap;gap:6px 16px;font-size:14px}',
  '.ssr-m{padding:24px 16px 48px}',
  '.ssr h1{font-size:clamp(1.8rem,4vw,2.6rem);line-height:1.15;margin:.4em 0}',
  '.ssr h2{font-size:1.35rem;margin:1.8em 0 .5em}.ssr h3{font-size:1.05rem;margin:1.2em 0 .3em}',
  '.ssr ol,.ssr ul{list-style:revert;padding-inline-start:1.4em}.ssr li{margin:.2em 0}',
  '.ssr-lead{font-size:1.1rem;max-width:46rem;opacity:.85}',
  '.ssr-bc ol{list-style:none;display:flex;flex-wrap:wrap;gap:6px;padding:0;margin:0;font-size:13px;opacity:.8}',
  '.ssr-bc li+li:before{content:"/";margin-inline-end:6px;opacity:.6}',
  '.ssr .ssr-grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(15rem,1fr));gap:4px 24px;padding:0;list-style:none}',
  '.ssr-grid li{padding:4px 0}.ssr-grid small{display:block;opacity:.7;font-size:13px;line-height:1.4}',
  '.ssr-f{border-top:1px solid #e5e7eb33;border-bottom:0;font-size:14px}.ssr-f nav{margin:8px 0}',
].join('')

const list = (items, ordered = false) => (items?.length ? `<${ordered ? 'ol' : 'ul'}>${items.map((i) => `<li>${esc(i)}</li>`).join('')}</${ordered ? 'ol' : 'ul'}>` : '')

const faqHtml = (lang, faq) =>
  faq?.length ? `<section><h2>${esc(ui(lang, 'faq'))}</h2>${faq.map((f) => `<h3>${esc(f.q)}</h3><p>${esc(f.a)}</p>`).join('')}</section>` : ''

const sectionsHtml = (sections) => (sections ?? []).map((s) => `<section><h2>${esc(s.heading)}</h2><p>${esc(s.body)}</p></section>`).join('')

/**
 * @param {object} p
 * @param {string} p.lang
 * @param {string} p.path
 * @param {{name: string, href: string}[]} p.crumbs   breadcrumb trail (last = current page)
 * @param {object} p.copy                              resolved content
 * @param {string} p.mainExtra                         page-specific HTML appended to <main>
 * @param {{id: string, label: string}[]} p.categories
 * @param {string} p.before                            HTML between intro and the rest
 */
export function staticBody(p) {
  const L = (path) => esc(langPath(p.lang, path))
  const dir = RTL.has(p.lang) ? 'rtl' : 'ltr'
  const crumbs =
    p.crumbs.length > 1
      ? `<nav class="ssr-bc" aria-label="${esc(ui(p.lang, 'breadcrumb'))}"><ol>${p.crumbs
          .map((c, i) => (i === p.crumbs.length - 1 ? `<li aria-current="page">${esc(c.name)}</li>` : `<li><a href="${esc(c.href)}">${esc(c.name)}</a></li>`))
          .join('')}</ol></nav>`
      : ''
  const langLinks = LANGS.map((l) => `<a href="${esc(langPath(l, p.path))}" hreflang="${l}" lang="${l}"${l === p.lang ? ' aria-current="true"' : ''}>${esc(LANG_NAMES[l])}</a>`).join('')
  return [
    `<div class="ssr" dir="${dir}">`,
    `<header class="ssr-h"><div><a class="ssr-brand" href="${L('/')}"><img src="/logo.png" width="28" height="28" alt="" />${BRAND}</a>`,
    `<nav aria-label="${esc(ui(p.lang, 'primary'))}"><a href="${L('/tools')}">${esc(ui(p.lang, 'allTools'))}</a><a href="${L('/pricing')}">${esc(ui(p.lang, 'pricing'))}</a></nav></div></header>`,
    `<main class="ssr-m">`,
    crumbs,
    `<h1>${esc(p.copy.h1)}</h1>`,
    p.copy.intro ? `<p class="ssr-lead">${esc(p.copy.intro)}</p>` : '',
    p.before ?? '',
    sectionsHtml(p.copy.sections),
    p.mainExtra ?? '',
    faqHtml(p.lang, p.copy.faq),
    `</main>`,
    `<footer class="ssr-f"><div>`,
    `<nav aria-label="${esc(ui(p.lang, 'categories'))}">${p.categories.map((c) => `<a href="${L(`/category/${c.id}`)}">${esc(c.label)}</a>`).join('')}<a href="${L('/tools')}">${esc(ui(p.lang, 'allTools'))}</a><a href="${L('/pricing')}">${esc(ui(p.lang, 'pricing'))}</a></nav>`,
    `<nav aria-label="${esc(ui(p.lang, 'languages'))}">${langLinks}</nav>`,
    `<p>${BRAND} – ${esc(ui(p.lang, 'footer'))}</p>`,
    `</div></footer></div>`,
  ].join('')
}

export { list, faqHtml }
