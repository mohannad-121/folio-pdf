#!/usr/bin/env node
/**
 * Validates the prerendered output in dist/ (run by scripts/prerender.mjs, or on its own:
 * `node scripts/seo-check.mjs`).
 *
 * Fails (exit 1) on structural problems: a missing page, wrong <html lang/dir>, missing or malformed
 * title/description/h1/canonical, incomplete or non-reciprocal hreflang, JSON-LD that does not
 * parse, an invalid or incomplete sitemap, missing robots.txt, share images or SPA shell.
 *
 * Only reports (never fails) on copy quality, which content writers own: title/description length
 * and duplicates within a language.
 */
import { existsSync, readFileSync, readdirSync, statSync } from 'node:fs'
import { dirname, join, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'

const LANGS = ['en', 'ar', 'es', 'fr', 'de', 'pt']
const langPath = (lang, path) => (lang === 'en' ? path : path === '/' ? `/${lang}` : `/${lang}${path}`)

const decode = (s) => s.replace(/&quot;/g, '"').replace(/&lt;/g, '<').replace(/&gt;/g, '>').replace(/&#39;/g, "'").replace(/&amp;/g, '&')

function parsePage(html) {
  const attr = (re) => {
    const m = re.exec(html)
    return m ? decode(m[1]) : null
  }
  return {
    lang: attr(/<html[^>]*\slang="([^"]*)"/),
    dir: attr(/<html[^>]*\sdir="([^"]*)"/),
    title: attr(/<title>([^<]*)<\/title>/),
    description: attr(/<meta name="description" content="([^"]*)"/),
    robots: attr(/<meta name="robots" content="([^"]*)"/),
    canonical: attr(/<link rel="canonical" href="([^"]*)"/),
    h1: attr(/<h1>([^<]*)<\/h1>/),
    alternates: Object.fromEntries([...html.matchAll(/<link rel="alternate" hreflang="([^"]+)" href="([^"]+)"/g)].map((m) => [m[1], decode(m[2])])),
    ld: [...html.matchAll(/<script type="application\/ld\+json">([\s\S]*?)<\/script>/g)].map((m) => m[1]),
    ogImage: attr(/<meta property="og:image" content="([^"]*)"/),
    titleCount: (html.match(/<title>/g) ?? []).length,
  }
}

/** Minimal XML well-formedness check: balanced tags, one root, escaped ampersands. */
function xmlProblems(xml) {
  const out = []
  if (!xml.startsWith('<?xml')) out.push('missing XML declaration')
  if (/&(?!amp;|lt;|gt;|quot;|apos;|#\d+;)/.test(xml)) out.push('unescaped &')
  const stack = []
  let roots = 0
  for (const m of xml.replace(/<\?[\s\S]*?\?>/g, '').matchAll(/<(\/?)([A-Za-z][\w:.-]*)[^>]*?(\/?)>/g)) {
    const [, close, name, self] = m
    if (self) {
      if (!stack.length) roots++
      continue
    }
    if (close) {
      const open = stack.pop()
      if (open !== name) {
        out.push(`mismatched </${name}> (open: ${open})`)
        break
      }
    } else {
      if (!stack.length) roots++
      stack.push(name)
    }
  }
  if (stack.length) out.push(`unclosed <${stack.pop()}>`)
  if (roots !== 1) out.push(`${roots} root elements`)
  return out
}

function pngSize(file) {
  const b = readFileSync(file)
  if (b.toString('ascii', 1, 4) !== 'PNG') return null
  return [b.readUInt32BE(16), b.readUInt32BE(20)]
}

/** Every routed public path, discovered from dist/ when the caller does not pass the list. */
function discoverRoutes(dist) {
  const routes = ['/']
  if (existsSync(join(dist, 'pricing', 'index.html'))) routes.push('/pricing')
  if (existsSync(join(dist, 'tools', 'index.html'))) routes.push('/tools')
  for (const kind of ['tools', 'category']) {
    const d = join(dist, kind)
    if (!existsSync(d)) continue
    for (const id of readdirSync(d)) if (existsSync(join(d, id, 'index.html'))) routes.push(`/${kind}/${id}`)
  }
  return routes
}

export function runChecks({ dist, origin, routes, quiet = false }) {
  const errors = []
  const err = (m) => errors.push(m)
  routes ??= discoverRoutes(dist)
  origin ??= (() => {
    const m = /<link rel="canonical" href="([^"]+)"/.exec(readFileSync(join(dist, 'index.html'), 'utf8'))
    return m ? new URL(m[1]).origin : ''
  })()

  const pages = new Map() // url -> parsed
  const titles = Object.fromEntries(LANGS.map((l) => [l, new Map()]))
  const descs = Object.fromEntries(LANGS.map((l) => [l, new Map()]))
  const soft = { titleOver60: 0, titleOver65: 0, descShort: 0, descLong: 0, dupTitle: 0, dupDescription: 0, h1EqualsTitle: 0 }
  const examples = {}
  const note = (k, ex) => {
    soft[k]++
    if (!examples[k]) examples[k] = ex
  }
  let bytes = 0

  for (const lang of LANGS) {
    for (const path of routes) {
      const urlPath = langPath(lang, path)
      const file = urlPath === '/' ? join(dist, 'index.html') : join(dist, ...urlPath.slice(1).split('/'), 'index.html')
      if (!existsSync(file)) {
        err(`missing page ${urlPath}`)
        continue
      }
      const html = readFileSync(file, 'utf8')
      bytes += html.length
      const p = parsePage(html)
      const url = origin + urlPath
      pages.set(url, p)
      if (p.lang !== lang) err(`${urlPath}: <html lang="${p.lang}">`)
      if (p.dir !== (lang === 'ar' ? 'rtl' : 'ltr')) err(`${urlPath}: dir="${p.dir}"`)
      if (p.titleCount !== 1 || !p.title) err(`${urlPath}: ${p.titleCount} <title> elements`)
      if (!p.description) err(`${urlPath}: no meta description`)
      if (!p.h1) err(`${urlPath}: no <h1>`)
      if (p.robots && /noindex/.test(p.robots)) err(`${urlPath}: noindex on a public page`)
      if (p.canonical !== url) err(`${urlPath}: canonical ${p.canonical} != ${url}`)
      for (const l of [...LANGS, 'x-default']) {
        const want = origin + langPath(l === 'x-default' ? 'en' : l, path)
        if (p.alternates[l] !== want) err(`${urlPath}: hreflang ${l} = ${p.alternates[l]} (want ${want})`)
      }
      if (!p.ogImage || !/^https?:\/\//.test(p.ogImage)) err(`${urlPath}: og:image not absolute`)
      else {
        const img = join(dist, new URL(p.ogImage).pathname)
        if (!existsSync(img)) err(`${urlPath}: og:image ${p.ogImage} missing in dist`)
      }
      if (!p.ld.length) err(`${urlPath}: no JSON-LD`)
      for (const j of p.ld) {
        try {
          const o = JSON.parse(j)
          if (!o['@context'] || !o['@type']) err(`${urlPath}: JSON-LD without @context/@type`)
        } catch (e) {
          err(`${urlPath}: JSON-LD does not parse (${e.message})`)
        }
      }
      // Copy quality (reported only).
      if (p.title) {
        if (p.title.length > 65) note('titleOver65', `${urlPath} (${p.title.length})`)
        else if (p.title.length > 60) note('titleOver60', `${urlPath} (${p.title.length})`)
        const prev = titles[lang].get(p.title)
        if (prev) note('dupTitle', `${urlPath} = ${prev}`)
        else titles[lang].set(p.title, urlPath)
        if (p.h1 && p.h1.trim() === p.title.trim()) note('h1EqualsTitle', urlPath)
      }
      if (p.description) {
        const n = [...p.description].length
        if (n < 140) note('descShort', `${urlPath} (${n})`)
        if (n > 160) note('descLong', `${urlPath} (${n})`)
        const prev = descs[lang].get(p.description)
        if (prev) note('dupDescription', `${urlPath} = ${prev}`)
        else descs[lang].set(p.description, urlPath)
      }
    }
  }

  // Reciprocity: every alternate of a page points at a page whose alternates point back.
  for (const [url, p] of pages) {
    for (const [l, alt] of Object.entries(p.alternates)) {
      if (l === 'x-default') continue
      const other = pages.get(alt)
      if (!other) err(`${url}: hreflang ${l} target ${alt} is not a prerendered page`)
      else if (!Object.values(other.alternates).includes(url)) err(`${url}: hreflang ${l} not reciprocated by ${alt}`)
    }
  }

  // Sitemap.
  const smFile = join(dist, 'sitemap.xml')
  let smUrls = 0
  if (!existsSync(smFile)) err('sitemap.xml missing')
  else {
    const xml = readFileSync(smFile, 'utf8')
    for (const p of xmlProblems(xml)) err(`sitemap.xml: ${p}`)
    const locs = new Set([...xml.matchAll(/<loc>([^<]+)<\/loc>/g)].map((m) => decode(m[1])))
    smUrls = locs.size
    for (const url of pages.keys()) if (!locs.has(url)) err(`sitemap.xml: missing ${url}`)
    for (const loc of locs) if (!pages.has(loc)) err(`sitemap.xml: lists ${loc}, which is not a page`)
    if ((xml.match(/<lastmod>\d{4}-\d{2}-\d{2}<\/lastmod>/g) ?? []).length !== locs.size) err('sitemap.xml: every <url> needs a <lastmod>')
    if (statSync(smFile).size > 50 * 1024 * 1024 || locs.size > 50000) err('sitemap.xml: over the 50 MB / 50,000 URL limit')
  }

  // robots.txt, shell, images, client meta maps.
  const robotsFile = join(dist, 'robots.txt')
  if (!existsSync(robotsFile)) err('robots.txt missing')
  else {
    const r = readFileSync(robotsFile, 'utf8')
    if (!r.includes(`Sitemap: ${origin}/sitemap.xml`)) err('robots.txt: no Sitemap line for this origin')
    for (const d of ['/api/', '/view', '/s/', '/sign/', '/embed/', '/account', '/library']) if (!r.includes(`Disallow: ${d}\n`)) err(`robots.txt: no Disallow: ${d}`)
  }
  const shell = join(dist, 'app-shell.html')
  if (!existsSync(shell)) err('app-shell.html missing')
  else if (!/<meta name="robots" content="noindex"/.test(readFileSync(shell, 'utf8'))) err('app-shell.html: not noindex')
  const og = join(dist, 'og', 'default.png')
  if (!existsSync(og)) err('og/default.png missing')
  else {
    const s = pngSize(og)
    if (!s || s[0] !== 1200 || s[1] !== 630) err(`og/default.png is ${s?.join('x')}, want 1200x630`)
  }
  for (const l of LANGS) {
    const f = join(dist, 'seo', `meta.${l}.json`)
    try {
      const m = JSON.parse(readFileSync(f, 'utf8'))
      if (Object.keys(m).length !== routes.length) err(`seo/meta.${l}.json: ${Object.keys(m).length} entries, want ${routes.length}`)
    } catch (e) {
      err(`seo/meta.${l}.json: ${e.message}`)
    }
  }

  if (!quiet) {
    console.log(`[seo-check] ${pages.size} pages checked (${routes.length} routes x ${LANGS.length} languages), avg HTML ${(bytes / Math.max(1, pages.size) / 1024).toFixed(1)} KB, sitemap ${smUrls} URLs`)
    console.log(`[seo-check] copy (report only): ${Object.entries(soft).map(([k, v]) => `${k} ${v}`).join(', ')}`)
    for (const [k, ex] of Object.entries(examples)) console.log(`[seo-check]   e.g. ${k}: ${ex}`)
    if (errors.length) {
      console.error(`[seo-check] ${errors.length} structural problem(s):`)
      for (const e of errors.slice(0, 40)) console.error(`  - ${e}`)
      if (errors.length > 40) console.error(`  ... and ${errors.length - 40} more`)
    } else console.log('[seo-check] structure OK')
  }
  return errors.length === 0
}

if (process.argv[1] && fileURLToPath(import.meta.url).toLowerCase() === resolve(process.argv[1]).toLowerCase()) {
  const dist = join(dirname(fileURLToPath(import.meta.url)), '..', 'dist')
  process.exit(runChecks({ dist }) ? 0 : 1)
}
