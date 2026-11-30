/**
 * Build-time view of the app's catalog for the SEO prerender (scripts/prerender.mjs loads this
 * through Vite's module runner, so `import.meta.glob` feature modules resolve exactly as in the app).
 * Keep it free of browser-only imports.
 */
import { CATEGORY_LABELS, CATEGORY_ORDER, TOOLS, toolsInCategory } from '../../src/lib/tools'
import { en } from '../../src/lib/locales/en'
import { ar } from '../../src/lib/locales/ar'
import { es } from '../../src/lib/locales/es'
import { fr } from '../../src/lib/locales/fr'
import { de } from '../../src/lib/locales/de'
import { pt } from '../../src/lib/locales/pt'
import themeSource from '../../src/lib/theme.ts?raw'

export const categories = CATEGORY_ORDER.map((id) => ({
  id,
  label: CATEGORY_LABELS[id],
  tools: toolsInCategory(id).map((t) => t.id),
}))

export const tools = TOOLS.map((t) => ({
  id: t.id,
  name: t.name,
  description: t.description,
  category: t.category,
  icon: t.icon,
  input: t.input.kind,
  multiple: 'multiple' in t.input && !!t.input.multiple,
  featured: !!t.featured,
  opensViewer: !!t.opensViewer,
}))

/** Dictionary keys of each category's eyebrow/blurb, read from CATEGORY_META in lib/theme.ts. */
export const categoryKeys: Record<string, { eyebrow: string; blurb: string }> = Object.fromEntries(
  [...themeSource.matchAll(/'?([a-z-]+)'?: \{ get eyebrow\(\) \{ return translate\('([^']+)'\) \}, get blurb\(\) \{ return translate\('([^']+)'\) \}/g)].map((m) => [m[1], { eyebrow: m[2], blurb: m[3] }]),
)

export const dictionaries: Record<string, Record<string, string>> = { en, ar, es, fr, de, pt }
