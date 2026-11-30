/**
 * SEO copy for every page and language, with fallbacks.
 *
 * Source: seo/content/<lang>/tools-*.json (merged) and seo/content/<lang>/pages.json (schema in
 * seo/SPEC.md). Resolution, field by field:
 *
 *   1. the entry in the page's language,
 *   2. else the English entry,
 *   3. else copy generated from the catalog (tool name/description, category label/blurb, tier),
 *
 * so every page always has a unique title, description and h1 even before the copy is written or
 * translated. `source` records which level the title came from (reported by the build).
 */
import { existsSync, readdirSync, readFileSync } from 'node:fs'
import { join } from 'node:path'
import { BRAND, LANGS } from './strings.mjs'

const FIELDS_TOOL = ['title', 'description', 'h1', 'intro', 'steps', 'features', 'faq', 'keywords', 'related']
const FIELDS_PAGE = ['title', 'description', 'h1', 'intro', 'sections', 'faq']

function readJson(path, problems) {
  try {
    return JSON.parse(readFileSync(path, 'utf8'))
  } catch (e) {
    problems.push(`${path}: ${e.message}`)
    return {}
  }
}

/** { [lang]: { tools: {id: entry}, pages: {...} } } plus the list of unreadable files. */
export function loadContent(contentDir) {
  const problems = []
  const out = {}
  for (const lang of LANGS) {
    const dir = join(contentDir, lang)
    const tools = {}
    let pages = {}
    if (existsSync(dir)) {
      for (const f of readdirSync(dir).sort()) {
        if (/^tools-.*\.json$/.test(f)) Object.assign(tools, readJson(join(dir, f), problems))
        else if (f === 'pages.json') pages = readJson(join(dir, f), problems)
      }
    }
    out[lang] = { tools, pages }
  }
  return { content: out, problems }
}

const isFilled = (v) => (Array.isArray(v) ? v.length > 0 : typeof v === 'string' ? v.trim() !== '' : v != null)

function merge(fields, ...layers) {
  const out = {}
  for (const f of fields) {
    for (const l of layers) {
      if (l && isFilled(l[f])) {
        out[f] = l[f]
        break
      }
    }
  }
  return out
}

function sourceOf(lang, own, en) {
  if (own && isFilled(own.title)) return lang
  if (en && isFilled(en.title)) return 'en'
  return 'generated'
}

const TIER_NAMES = { plus: 'Plus', pro: 'Pro', max: 'Max' }

/** Append sentences until the text reaches ~140 characters, then cut at a word boundary <= 160. */
function fitDescription(base, extras) {
  let s = base.trim()
  for (const e of extras) {
    if (s.length >= 140) break
    if ((s + ' ' + e).length <= 160) s = `${s} ${e}`
  }
  if (s.length > 160) {
    s = s.slice(0, 159)
    s = s.slice(0, s.lastIndexOf(' ')).replace(/[,;:–-]$/, '') + '…'
  }
  return s
}

function fitTitle(...candidates) {
  return candidates.find((c) => c.length <= 60) ?? candidates.find((c) => c.length <= 65) ?? candidates[candidates.length - 1].slice(0, 65)
}

export function generatedTool(tool, catalog) {
  const free = tool.tier === 'free'
  const name = tool.name
  const plural = tool.multiple ? 's' : ''
  const desc = tool.description.trim().replace(/([^.!?])$/, '$1.')
  const peers = (catalog.categories.find((c) => c.id === tool.category)?.tools ?? []).filter((id) => id !== tool.id)
  const steps = tool.opensViewer
    ? [`Open your PDF in ${BRAND}.`, `Use ${name} in the editor.`, 'Save or download the updated PDF.']
    : [`Upload or drop your file${plural}.`, `Adjust the ${name} options if you need to.`, 'Run the tool and download the result.']
  return {
    title: fitTitle(`${name} Online${free ? ' Free' : ''} | ${BRAND}`, `${name} | ${BRAND}`, name),
    description: fitDescription(desc, [free ? 'Free, no watermark.' : 'No watermark.', 'Works in your browser and on desktop.', 'Files auto-delete after 24 hours.']),
    h1: name,
    intro: `${desc} Use ${name} in your browser or in the ${BRAND} desktop app for Windows, macOS and Linux. Uploaded files are deleted automatically after 24 hours.`,
    steps,
    features: [
      'Works in any modern browser, nothing to install',
      'Also available as a desktop app for Windows, macOS and Linux that works offline',
      'No watermark added to your files',
      'Uploaded files are deleted automatically after 24 hours',
    ],
    faq: [
      free
        ? { q: `Is ${name} free?`, a: `Yes. ${name} is included in the ${BRAND} free plan.` }
        : { q: `Is ${name} free?`, a: `${name} is part of the ${TIER_NAMES[tool.tier] ?? 'paid'} plan${tool.tier in TIER_NAMES ? '' : 's'}. Paid plans start with a 7-day free trial.` },
      { q: 'What happens to my files?', a: 'Files uploaded to the hosted site are processed for your task and deleted automatically after 24 hours.' },
      { q: `Can I use ${name} offline?`, a: `Yes. The ${BRAND} desktop app for Windows, macOS and Linux works without an internet connection.` },
    ],
    keywords: [name.toLowerCase()],
    related: peers.slice(0, 4),
  }
}

function categoryLabel(catalog, lang, id) {
  const dict = catalog.dictionaries[lang] ?? {}
  return dict[`cat.${id}`] ?? catalog.dictionaries.en[`cat.${id}`] ?? catalog.categories.find((c) => c.id === id)?.label ?? id
}

function categoryBlurb(catalog, lang, id) {
  const key = catalog.categoryKeys[id]?.blurb
  if (!key) return ''
  return (catalog.dictionaries[lang]?.[key] ?? catalog.dictionaries.en[key] ?? '').trim()
}

export function generatedCategory(catId, catalog) {
  const cat = catalog.categories.find((c) => c.id === catId)
  const label = categoryLabel(catalog, 'en', catId)
  const blurb = categoryBlurb(catalog, 'en', catId).replace(/([^.!?])$/, '$1.')
  const names = cat.tools.slice(0, 3).map((id) => catalog.toolsById.get(id)?.name).filter(Boolean)
  return {
    title: fitTitle(`${label}: ${cat.tools.length} Online PDF Tools | ${BRAND}`, `${label} PDF Tools | ${BRAND}`),
    description: fitDescription(blurb || `${label} tools for your PDF files.`, [`Includes ${names.join(', ')} and more.`, 'No watermark.', 'Works in your browser and on desktop.']),
    h1: `${label} PDF tools`,
    intro: `${blurb} ${cat.tools.length} tools, including ${names.join(', ')}. They run in your browser or in the ${BRAND} desktop app.`,
    sections: [],
    faq: [],
  }
}

export function generatedPage(key) {
  if (key === 'home') {
    return {
      title: `Free Online PDF Editor – All PDF Tools | ${BRAND}`,
      description: 'Merge, split, compress and organize PDFs online for free, plus pro tools to edit, convert, sign and OCR. No watermark; files auto-delete after 24 hours.',
      h1: 'Every PDF tool in one place',
      intro: `${BRAND} brings together the tools you need for PDF files: merge, split, compress, convert, edit, sign, protect and more. Use it in your browser or as a desktop app for Windows, macOS and Linux.`,
      sections: [],
      faq: [],
    }
  }
  if (key === 'tools') {
    return {
      title: `All PDF Tools – Convert, Edit, Sign & More | ${BRAND}`,
      description: `Browse every ${BRAND} tool by category: organize, convert, edit, sign, optimize, secure, review, print and automate PDFs, in your browser or on the desktop.`,
      h1: 'All PDF tools',
      intro: `Every ${BRAND} tool, grouped by category: merge, split and compress PDFs, convert them to and from Office formats and images, edit, sign, protect and more.`,
      sections: [],
      faq: [],
    }
  }
  return {
    title: `Pricing – Free Plan and Paid Plans | ${BRAND}`,
    description: `See ${BRAND} plans: a free plan for everyday PDF tools, and Plus, Pro and Max plans for advanced editing, conversion and OCR, each with a 7-day free trial.`,
    h1: `${BRAND} pricing`,
    intro: 'Start free with the everyday PDF tools. Upgrade when you need advanced editing, conversion, OCR or larger files. Every paid plan starts with a 7-day free trial.',
    sections: [],
    faq: [],
  }
}

/** Resolved copy for a tool page. */
export function toolCopy(content, catalog, lang, tool) {
  const own = content[lang]?.tools?.[tool.id]
  const en = content.en?.tools?.[tool.id]
  const gen = generatedTool(tool, catalog)
  const copy = merge(FIELDS_TOOL, own, en, gen)
  copy.related = (copy.related ?? []).filter((id) => id !== tool.id && catalog.toolsById.has(id))
  if (!copy.related.length) copy.related = gen.related
  return { ...copy, source: sourceOf(lang, own, en) }
}

/** Resolved copy for `home`, `pricing` or `category.<id>`. */
export function pageCopy(content, catalog, lang, key) {
  const pick = (l) => {
    const p = content[l]?.pages
    if (!p) return undefined
    if (key.startsWith('category.')) {
      const id = key.slice(9)
      return p.category?.[id] ?? p[key]
    }
    return p[key]
  }
  const own = pick(lang)
  const en = pick('en')
  const gen = key.startsWith('category.') ? generatedCategory(key.slice(9), catalog) : generatedPage(key)
  return { ...merge(FIELDS_PAGE, own, en, gen), source: sourceOf(lang, own, en) }
}

export { categoryLabel, categoryBlurb }
