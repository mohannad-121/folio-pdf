/**
 * Loads the app's tool catalog for the prerender.
 *
 * The catalog is TypeScript that merges feature modules with `import.meta.glob`, so it is loaded
 * through Vite's module runner (`runnerImport`) from scripts/seo/catalog-entry.ts: the same code the
 * app ships, with no separate JSON to keep in sync.
 *
 * Plan tiers (free / plus / pro / max) are read from the backend's TOOL_TIERS tables when the
 * backend source is next to the frontend (monorepo checkout); otherwise every tool counts as paid,
 * so generated fallback copy never calls a tool "free" that might not be.
 */
import { existsSync, readdirSync, readFileSync } from 'node:fs'
import { join } from 'node:path'
import { runnerImport } from 'vite'

export async function loadCatalog(frontendDir) {
  const { module } = await runnerImport(join(frontendDir, 'scripts/seo/catalog-entry.ts'), {
    configFile: false,
    logLevel: 'error',
  })
  const tiers = readBackendTiers(join(frontendDir, '..', 'backend', 'app'))
  const tools = module.tools.map((t) => ({ ...t, tier: tiers.map.get(t.id) ?? (tiers.found ? 'plus' : 'unknown') }))
  return {
    tools,
    toolsById: new Map(tools.map((t) => [t.id, t])),
    categories: module.categories,
    categoryKeys: module.categoryKeys,
    dictionaries: module.dictionaries,
    tiersFound: tiers.found,
  }
}

/** `"tool-id": "tier"` pairs from every `TOOL_TIERS = {...}` table in backend/app (best effort). */
function readBackendTiers(appDir) {
  const map = new Map()
  if (!existsSync(appDir)) return { map, found: false }
  const files = [join(appDir, 'plans.py')]
  for (const sub of ['tools', 'esign']) {
    const d = join(appDir, sub)
    if (existsSync(d)) for (const f of readdirSync(d)) if (f.endsWith('.py')) files.push(join(d, f))
  }
  for (const f of files) {
    if (!existsSync(f)) continue
    const src = readFileSync(f, 'utf8')
    for (const block of src.matchAll(/TOOL_TIERS[^=\n]*=\s*\{([\s\S]*?)\n\}/g)) {
      for (const m of block[1].matchAll(/"([\w.-]+)"\s*:\s*"(free|plus|pro|max)"/g)) map.set(m[1], m[2])
    }
  }
  return { map, found: map.size > 0 }
}
