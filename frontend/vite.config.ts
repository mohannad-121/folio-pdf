import { readdirSync, readFileSync, statSync } from 'node:fs'
import { join } from 'node:path'
import { defineConfig, type Plugin } from 'vite'
import react from '@vitejs/plugin-react'
import tailwindcss from '@tailwindcss/vite'

const SRC = join(import.meta.dirname, 'src')

// The public site origin (canonical URLs) is configured once, as SITE_URL; the app reads it as
// VITE_SITE_URL (lib/seo.ts) and falls back to its own origin when unset.
if (process.env.SITE_URL && !process.env.VITE_SITE_URL) process.env.VITE_SITE_URL = process.env.SITE_URL

function sourceFiles(dir: string): string[] {
  return readdirSync(dir).flatMap((name) => {
    const p = join(dir, name)
    if (statSync(p).isDirectory()) return sourceFiles(p)
    return /\.(ts|tsx)$/.test(name) && !name.endsWith('.d.ts') ? [p] : []
  })
}

/**
 * `virtual:tool-icons` - the lucide icons that catalogs and pages refer to *by name*
 * (`icon: 'Combine'`, rendered through components/ToolIcon). Importing `* as icons` from
 * lucide-react would pull all ~1,700 icons (~600 kB) into the entry chunk, so at build time this
 * scans src for capitalised string literals that are lucide export names and re-exports only those.
 * Dev serves the whole set so a newly named icon shows up without a restart.
 */
function toolIcons(): Plugin {
  const ID = 'virtual:tool-icons'
  const RESOLVED = '\0' + ID
  let serve = false
  return {
    name: 'folio-tool-icons',
    configResolved(c) {
      serve = c.command === 'serve'
    },
    resolveId(id) {
      return id === ID ? RESOLVED : undefined
    },
    async load(id) {
      if (id !== RESOLVED) return undefined
      if (serve) return "export * from 'lucide-react'"
      const lucide = new Set(Object.keys(await import('lucide-react')))
      const names = new Set<string>(['FileText'])
      for (const file of sourceFiles(SRC)) {
        for (const m of readFileSync(file, 'utf8').matchAll(/['"`]([A-Z][A-Za-z0-9]+)['"`]/g)) {
          if (lucide.has(m[1])) names.add(m[1])
        }
      }
      return `export { ${[...names].sort().join(', ')} } from 'lucide-react'`
    },
  }
}

/**
 * Long-lived vendor chunks: they change far less often than app code, so they stay cached across
 * deploys. Higher priority claims a module first; that keeps React out of the icon chunk (lucide
 * imports React, and a group otherwise pulls its dependencies in with it).
 */
const VENDOR_GROUPS = [
  { name: 'react', test: /[\\/]node_modules[\\/](react|react-dom|scheduler|react-router|react-router-dom|cookie|set-cookie-parser)[\\/]/, priority: 40 },
  { name: 'motion', test: /[\\/]node_modules[\\/](motion|motion-dom|motion-utils|framer-motion)[\\/]/, priority: 30 },
  { name: 'pdfjs', test: /[\\/]node_modules[\\/]pdfjs-dist[\\/]/, priority: 30 },
  { name: 'icons', test: /[\\/]node_modules[\\/]lucide-react[\\/]/, priority: 20 },
]

// https://vite.dev/config/
export default defineConfig({
  plugins: [react(), tailwindcss(), toolIcons()],
  server: {
    port: 5173,
    proxy: {
      // Dev: forward API calls to the FastAPI backend.
      '/api': { target: process.env.VITE_API_PROXY ?? 'http://localhost:8000', changeOrigin: true },
    },
  },
  build: {
    // The pdf.js worker (~1.3 MB, loaded only by the viewer) is the one asset expected above this.
    chunkSizeWarningLimit: 600,
    rolldownOptions: {
      output: {
        codeSplitting: { groups: VENDOR_GROUPS },
      },
    },
  },
})
