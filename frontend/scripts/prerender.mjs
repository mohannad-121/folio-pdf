#!/usr/bin/env node
/**
 * SEO prerender: runs after `vite build` (npm run build) and turns the single-page app into one real
 * HTML file per public page and language, as specified in seo/SPEC.md.
 *
 *   dist/index.html                    /                   (en)
 *   dist/ar/index.html                 /ar                 (ar, es, fr, de, pt likewise)
 *   dist/tools/index.html              /tools              the full catalog (every category and tool)
 *   dist/tools/<id>/index.html         /tools/<id>         every catalog tool
 *   dist/category/<id>/index.html      /category/<id>      every non-empty category
 *   dist/pricing/index.html            /pricing
 *   dist/<lang>/...                    same, per language
 *   dist/app-shell.html                SPA fallback for app routes (noindex, empty #root)
 *   dist/sitemap.xml, dist/robots.txt
 *   dist/seo/meta.<lang>.json          path -> [title, description] for client-side navigation
 *
 * Env: SITE_URL (default https://pdf.nextauraos.tech), GOOGLE_SITE_VERIFICATION,
 * BING_SITE_VERIFICATION, VITE_API_BASE (preconnect; also read from .env files), SEO_SKIP_CHECK=1.
 */
import { execFileSync } from 'node:child_process'
import { existsSync, mkdirSync, readFileSync, writeFileSync } from 'node:fs'
import { dirname, join } from 'node:path'
import { fileURLToPath } from 'node:url'
import { loadEnv } from 'vite'
import { loadCatalog } from './seo/catalog.mjs'
import { categoryLabel, loadContent, pageCopy, toolCopy } from './seo/content.mjs'
import { esc, headBlock, langPath, siteMeta, staticBody } from './seo/html.mjs'
import { BRAND, DEFAULT_SITE_URL, LANGS, RTL, ui } from './seo/strings.mjs'
import { runChecks } from './seo-check.mjs'

const FRONTEND = join(dirname(fileURLToPath(import.meta.url)), '..')
const DIST = join(FRONTEND, 'dist')
const t0 = Date.now()

const env = { ...loadEnv('production', FRONTEND, ''), ...process.env }
const ORIGIN = (env.SITE_URL || DEFAULT_SITE_URL).replace(/\/+$/, '')
let apiOrigin = ''
try {
  if (env.VITE_API_BASE) apiOrigin = new URL(env.VITE_API_BASE).origin
} catch {
  /* relative API base (same origin): nothing to preconnect */
}
const SITE = { apiOrigin, google: env.GOOGLE_SITE_VERIFICATION || '', bing: env.BING_SITE_VERIFICATION || '' }

// ---- inputs -------------------------------------------------------------------------------------

const templatePath = join(DIST, 'index.html')
if (!existsSync(templatePath)) throw new Error('dist/index.html not found: run `vite build` first')
let template = readFileSync(templatePath, 'utf8')
// Re-running on an already prerendered dist: start from the pristine shell.
if (existsSync(join(DIST, 'app-shell.html')) && template.includes('name="prerendered"')) template = readFileSync(join(DIST, 'app-shell.html'), 'utf8')
const SEO_BLOCK = /[ \t]*<!-- seo:start[\s\S]*?<!-- seo:end -->/
if (!SEO_BLOCK.test(template)) throw new Error('index.html has no <!-- seo:start --> ... <!-- seo:end --> block')
if (!/<div id="root"><\/div>/.test(template)) throw new Error('index.html has no empty <div id="root"></div>')

const catalog = await loadCatalog(FRONTEND)
const { content, problems } = loadContent(join(FRONTEND, 'seo', 'content'))
for (const p of problems) console.warn(`[prerender] content file skipped: ${p}`)
for (const lang of LANGS) {
  const orphans = Object.keys(content[lang].tools).filter((id) => !catalog.toolsById.has(id))
  if (orphans.length) console.warn(`[prerender] ${lang}: content for unknown tool ids (ignored): ${orphans.join(', ')}`)
}

const lastmod = lastModified()

// ---- pages --------------------------------------------------------------------------------------

/** Every public page, per language: { lang, path, kind, id, title, description, html } */
const pages = []
const catLabel = (lang, id) => categoryLabel(catalog, lang, id)
const catList = (lang) => catalog.categories.map((c) => ({ id: c.id, label: catLabel(lang, c.id) }))
const abs = (lang, path) => ORIGIN + langPath(lang, path)
const ogImage = (name) => `${ORIGIN}/og/${existsSync(join(DIST, 'og', `${name}.png`)) ? name : 'default'}.png`

/** The tools the home page features (keep in step with POPULAR in src/pages/Home.tsx). */
const POPULAR = ['merge', 'compress', 'pdf-to-word', 'edit', 'sign', 'split', 'protect', 'ocr']

const ORG = { '@type': 'Organization', '@id': `${ORIGIN}/#org`, name: BRAND, url: `${ORIGIN}/`, logo: `${ORIGIN}/logo.png` }
const freeOffer = { '@type': 'Offer', price: '0', priceCurrency: 'USD' }
const faqLd = (faq) =>
  faq?.length ? { '@context': 'https://schema.org', '@type': 'FAQPage', mainEntity: faq.map((f) => ({ '@type': 'Question', name: f.q, acceptedAnswer: { '@type': 'Answer', text: f.a } })) } : null
const crumbsLd = (crumbs) => ({
  '@context': 'https://schema.org',
  '@type': 'BreadcrumbList',
  itemListElement: crumbs.map((c, i) => ({ '@type': 'ListItem', position: i + 1, name: c.name, item: ORIGIN + c.href })),
})

/** Name of a tool in `lang` for links: its localised h1 when written, else the catalog name. */
function toolLinkName(lang, id) {
  const own = content[lang]?.tools?.[id]?.h1
  return own || (lang === 'en' ? content.en?.tools?.[id]?.h1 : null) || catalog.toolsById.get(id)?.name || id
}

for (const lang of LANGS) {
  const L = (path) => langPath(lang, path)
  const home = { name: ui(lang, 'home'), href: L('/') }

  const seeAll = `<p><a href="${esc(L('/tools'))}">${esc(ui(lang, 'seeAll', { count: catalog.tools.length }))}</a></p>`

  // Home: mirrors the app's short landing page (src/pages/Home.tsx): h1, intro, the popular tools and
  // a link to /tools, the benefit sections, how it works, FAQ. The full catalog is on /tools.
  {
    const copy = pageCopy(content, catalog, lang, 'home')
    const popular = POPULAR.filter((id) => catalog.toolsById.has(id))
    const how = ['step1', 'step2', 'step3'].map((k) => `<li>${esc(ui(lang, k))}</li>`).join('')
    pages.push({
      lang, path: '/', kind: 'home', copy, ogType: 'website', image: ogImage('default'),
      crumbs: [home],
      before: `<section><h2>${esc(ui(lang, 'popular'))}</h2><ul class="ssr-grid">${popular.map((id) => `<li><a href="${esc(L(`/tools/${id}`))}">${esc(toolLinkName(lang, id))}</a></li>`).join('')}</ul>${seeAll}</section>`,
      mainExtra: `<section><h2>${esc(ui(lang, 'howItWorks'))}</h2><ol>${how}</ol>${seeAll}</section>`,
      ld: [
        { '@context': 'https://schema.org', ...ORG },
        { '@context': 'https://schema.org', '@type': 'WebSite', '@id': `${ORIGIN}/#website`, name: BRAND, url: abs(lang, '/'), inLanguage: lang, publisher: { '@id': `${ORIGIN}/#org` } },
        { '@context': 'https://schema.org', '@type': 'WebApplication', name: BRAND, url: abs(lang, '/'), description: copy.description, applicationCategory: 'BusinessApplication', operatingSystem: 'Web, Windows, macOS, Linux', browserRequirements: 'Requires JavaScript', inLanguage: lang, offers: freeOffer, publisher: { '@id': `${ORIGIN}/#org` } },
        faqLd(copy.faq),
      ],
    })
  }

  // All tools: every category with every tool (the app's /tools page, src/pages/AllTools.tsx).
  {
    const copy = pageCopy(content, catalog, lang, 'tools')
    const crumbs = [home, { name: ui(lang, 'allTools'), href: L('/tools') }]
    const cats = catalog.categories
      .map((c) => `<section><h3><a href="${esc(L(`/category/${c.id}`))}">${esc(catLabel(lang, c.id))}</a></h3><ul class="ssr-grid">${c.tools.map((id) => `<li><a href="${esc(L(`/tools/${id}`))}">${esc(toolLinkName(lang, id))}</a></li>`).join('')}</ul></section>`)
      .join('')
    pages.push({
      lang, path: '/tools', kind: 'tools', copy, ogType: 'website', image: ogImage('default'), crumbs,
      mainExtra: `<section><h2>${esc(ui(lang, 'allIn'))}</h2>${cats}</section>`,
      ld: [
        crumbsLd(crumbs),
        { '@context': 'https://schema.org', '@type': 'CollectionPage', name: copy.h1, url: abs(lang, '/tools'), inLanguage: lang, mainEntity: { '@type': 'ItemList', numberOfItems: catalog.tools.length, itemListElement: catalog.tools.map((t, i) => ({ '@type': 'ListItem', position: i + 1, url: abs(lang, `/tools/${t.id}`), name: toolLinkName(lang, t.id) })) } },
        { '@context': 'https://schema.org', '@type': 'WebApplication', name: BRAND, url: abs(lang, '/'), applicationCategory: 'BusinessApplication', operatingSystem: 'Web, Windows, macOS, Linux', inLanguage: lang, offers: freeOffer },
        faqLd(copy.faq),
      ],
    })
  }

  // Pricing
  {
    const copy = pageCopy(content, catalog, lang, 'pricing')
    const crumbs = [home, { name: ui(lang, 'pricing'), href: L('/pricing') }]
    pages.push({
      lang, path: '/pricing', kind: 'pricing', copy, ogType: 'website', image: ogImage('default'), crumbs,
      ld: [
        { '@context': 'https://schema.org', '@type': 'WebApplication', name: BRAND, url: abs(lang, '/'), applicationCategory: 'BusinessApplication', operatingSystem: 'Web, Windows, macOS, Linux', inLanguage: lang, offers: { ...freeOffer, name: 'Free plan', url: abs(lang, '/pricing') } },
        faqLd(copy.faq),
        crumbsLd(crumbs),
      ],
    })
  }

  // Categories
  for (const c of catalog.categories) {
    const path = `/category/${c.id}`
    const copy = pageCopy(content, catalog, lang, `category.${c.id}`)
    const crumbs = [home, { name: ui(lang, 'allTools'), href: L('/tools') }, { name: catLabel(lang, c.id), href: L(path) }]
    const items = c.tools.map((id) => {
      const t = catalog.toolsById.get(id)
      const desc = content[lang]?.tools?.[id]?.description ?? (lang === 'en' ? '' : content.en?.tools?.[id]?.description) ?? ''
      return `<li><a href="${esc(L(`/tools/${id}`))}">${esc(toolLinkName(lang, id))}</a><small>${esc(desc || t.description)}</small></li>`
    })
    pages.push({
      lang, path, kind: 'category', id: c.id, copy, ogType: 'website', image: ogImage(c.id), crumbs,
      mainExtra: `<section><h2>${esc(ui(lang, 'toolsIn', { name: catLabel(lang, c.id) }))}</h2><ul class="ssr-grid">${items.join('')}</ul></section>`,
      ld: [
        crumbsLd(crumbs),
        { '@context': 'https://schema.org', '@type': 'CollectionPage', name: copy.h1, url: abs(lang, path), inLanguage: lang, mainEntity: { '@type': 'ItemList', itemListElement: c.tools.map((id, i) => ({ '@type': 'ListItem', position: i + 1, url: abs(lang, `/tools/${id}`), name: toolLinkName(lang, id) })) } },
        faqLd(copy.faq),
      ],
    })
  }

  // Tools
  for (const tool of catalog.tools) {
    const path = `/tools/${tool.id}`
    const copy = toolCopy(content, catalog, lang, tool)
    const crumbs = [home, { name: catLabel(lang, tool.category), href: L(`/category/${tool.category}`) }, { name: copy.h1, href: L(path) }]
    const related = copy.related.map((id) => `<li><a href="${esc(L(`/tools/${id}`))}">${esc(toolLinkName(lang, id))}</a></li>`).join('')
    const steps = copy.steps?.length ? `<section><h2>${esc(ui(lang, 'howTo', { name: copy.h1 }))}</h2><ol>${copy.steps.map((s) => `<li>${esc(s)}</li>`).join('')}</ol></section>` : ''
    const features = copy.features?.length ? `<section><h2>${esc(ui(lang, 'features'))}</h2><ul>${copy.features.map((s) => `<li>${esc(s)}</li>`).join('')}</ul></section>` : ''
    pages.push({
      lang, path, kind: 'tool', id: tool.id, copy, ogType: 'website', image: ogImage(tool.category), crumbs,
      before: `<noscript><p><strong>${esc(ui(lang, 'noscript'))}</strong></p></noscript>`,
      mainExtra: steps + features + (related ? `<section><h2>${esc(ui(lang, 'related'))}</h2><ul class="ssr-grid">${related}</ul></section>` : ''),
      ld: [
        {
          '@context': 'https://schema.org',
          '@type': 'WebApplication',
          name: copy.h1,
          url: abs(lang, path),
          description: copy.description,
          applicationCategory: 'UtilitiesApplication',
          operatingSystem: 'Web, Windows, macOS, Linux',
          browserRequirements: 'Requires JavaScript',
          inLanguage: lang,
          isPartOf: { '@type': 'WebSite', name: BRAND, url: abs(lang, '/') },
          // Only free-tier tools carry a zero-price offer; paid tools are not advertised as free.
          ...(tool.tier === 'free' ? { offers: freeOffer } : {}),
        },
        copy.steps?.length >= 2
          ? { '@context': 'https://schema.org', '@type': 'HowTo', name: ui(lang, 'howTo', { name: copy.h1 }), inLanguage: lang, step: copy.steps.map((s, i) => ({ '@type': 'HowToStep', position: i + 1, name: s.length > 80 ? `${s.slice(0, 77)}…` : s, text: s })) }
          : null,
        faqLd(copy.faq),
        crumbsLd(crumbs),
      ],
    })
  }
}

// Generated titles can collide (two catalog tools with the same name): disambiguate with the category.
for (const lang of LANGS) {
  const seen = new Map()
  for (const p of pages.filter((x) => x.lang === lang)) seen.set(p.copy.title, (seen.get(p.copy.title) ?? 0) + 1)
  for (const p of pages.filter((x) => x.lang === lang && x.kind === 'tool' && x.copy.source === 'generated' && seen.get(x.copy.title) > 1)) {
    const tool = catalog.toolsById.get(p.id)
    p.copy.title = `${tool.name} – ${catalog.categories.find((c) => c.id === tool.category)?.label} | ${BRAND}`
  }
}

// ---- write ----------------------------------------------------------------------------------------

function render(page) {
  const head = headBlock({
    lang: page.lang,
    path: page.path,
    origin: ORIGIN,
    title: page.copy.title,
    description: page.copy.description,
    image: page.image,
    ogType: page.ogType,
    ld: page.ld.filter(Boolean),
    site: SITE,
  })
  const body = staticBody({ lang: page.lang, path: page.path, crumbs: page.crumbs, copy: page.copy, before: page.before, mainExtra: page.mainExtra, categories: catList(page.lang) })
  return template
    .replace(/<html lang="[^"]*"[^>]*>/, `<html lang="${page.lang}" dir="${RTL.has(page.lang) ? 'rtl' : 'ltr'}">`)
    .replace(SEO_BLOCK, () => head)
    .replace('<div id="root"></div>', () => `<div id="root">${body}</div>`)
}

// The SPA shell first (dist/index.html becomes the English home page below). It keeps the seo
// markers so a re-run of this script can use it as the template.
const shell = template.replace(
  SEO_BLOCK,
  () =>
    [
      '<!-- seo:start - SPA fallback for app routes (vercel.json rewrites); public pages are prerendered -->',
      `<title>${BRAND}</title>`,
      `<meta name="description" content="${esc(pageCopy(content, catalog, 'en', 'home').description)}" />`,
      `<meta name="robots" content="noindex" />`,
      ...siteMeta(SITE),
      '<!-- seo:end -->',
    ]
      .map((l) => `    ${l}`)
      .join('\n'),
)
writeFileSync(join(DIST, 'app-shell.html'), shell)

const maps = Object.fromEntries(LANGS.map((l) => [l, {}]))
for (const page of pages) {
  const urlPath = langPath(page.lang, page.path)
  const file = urlPath === '/' ? join(DIST, 'index.html') : join(DIST, ...urlPath.slice(1).split('/'), 'index.html')
  mkdirSync(dirname(file), { recursive: true })
  writeFileSync(file, render(page))
  maps[page.lang][page.path] = [page.copy.title, page.copy.description]
  page.file = file
}
mkdirSync(join(DIST, 'seo'), { recursive: true })
for (const l of LANGS) writeFileSync(join(DIST, 'seo', `meta.${l}.json`), JSON.stringify(maps[l]))

// Sitemap: one <url> per page and language, each listing all alternates.
const paths = [...new Set(pages.map((p) => p.path))]
const sm = ['<?xml version="1.0" encoding="UTF-8"?>', '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9" xmlns:xhtml="http://www.w3.org/1999/xhtml">']
for (const path of paths) {
  const alts = LANGS.map((l) => `    <xhtml:link rel="alternate" hreflang="${l}" href="${esc(abs(l, path))}"/>`).join('\n') + `\n    <xhtml:link rel="alternate" hreflang="x-default" href="${esc(abs('en', path))}"/>`
  for (const l of LANGS) {
    sm.push(`  <url>\n    <loc>${esc(abs(l, path))}</loc>\n    <lastmod>${lastmod[l]}</lastmod>\n${alts}\n  </url>`)
  }
}
sm.push('</urlset>', '')
writeFileSync(join(DIST, 'sitemap.xml'), sm.join('\n'))

const PRIVATE = ['/api/', '/view', '/s/', '/sign/', '/embed/', '/account', '/library']
const robots = [
  'User-agent: *',
  'Allow: /',
  ...PRIVATE.map((p) => `Disallow: ${p}`),
  ...LANGS.filter((l) => l !== 'en').flatMap((l) => PRIVATE.filter((p) => p !== '/api/').map((p) => `Disallow: /${l}${p}`)),
  '',
  `Sitemap: ${ORIGIN}/sitemap.xml`,
  '',
]
writeFileSync(join(DIST, 'robots.txt'), robots.join('\n'))

// ---- report ---------------------------------------------------------------------------------------

const bySource = {}
for (const p of pages) {
  const k = `${p.lang}:${p.copy.source === p.lang ? 'own' : p.copy.source}`
  bySource[k] = (bySource[k] ?? 0) + 1
}
console.log(`[prerender] ${pages.length} pages (${paths.length} routes x ${LANGS.length} languages) -> dist/, origin ${ORIGIN}, ${((Date.now() - t0) / 1000).toFixed(1)} s`)
console.log(`[prerender] copy source per language (own / en fallback / generated): ${LANGS.map((l) => `${l} ${bySource[`${l}:own`] ?? 0}/${bySource[`${l}:en`] ?? 0}/${bySource[`${l}:generated`] ?? 0}`).join(', ')}`)
if (!catalog.tiersFound) console.log('[prerender] backend TOOL_TIERS not found: generated copy treats every tool as paid')

if (env.SEO_SKIP_CHECK !== '1') {
  const ok = runChecks({ dist: DIST, origin: ORIGIN, routes: paths, quiet: false })
  if (!ok) process.exit(1)
}

// ---- helpers --------------------------------------------------------------------------------------

/** lastmod per language: newest commit touching that language's copy or the catalog; else today. */
function lastModified() {
  const today = new Date().toISOString().slice(0, 10)
  const gitDate = (...rel) => {
    try {
      const out = execFileSync('git', ['log', '-1', '--format=%cs', '--', ...rel], { cwd: FRONTEND, stdio: ['ignore', 'pipe', 'ignore'] }).toString().trim()
      return /^\d{4}-\d{2}-\d{2}$/.test(out) ? out : null
    } catch {
      return null
    }
  }
  const catalogDate = gitDate('src/lib/tools.ts', 'src/lib/tools')
  const out = {}
  for (const l of LANGS) {
    const d = [gitDate(`seo/content/${l}`), catalogDate].filter(Boolean).sort().pop()
    out[l] = d ?? today
  }
  return out
}
