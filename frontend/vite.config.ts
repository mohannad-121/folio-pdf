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
/**
 * Umami analytics (https://umami.is), injected into index.html - and therefore into every
 * prerendered page - only for builds where UMAMI_WEBSITE_ID is set (the hosted site), never in dev.
 * Privacy: before anything is sent, path segments that look like ids or tokens (document ids, share
 * and signing links) are replaced with ":id" and the query string is dropped; the desktop app
 * (Electron) is never tracked, and `data-domains` limits tracking to the public site's host.
 */
function umami(): Plugin {
  const id = (process.env.UMAMI_WEBSITE_ID ?? '').trim()
  const src = (process.env.UMAMI_SCRIPT_URL ?? 'https://cloud.umami.is/script.js').trim()
  let host = ''
  try {
    host = process.env.SITE_URL ? new URL(process.env.SITE_URL).hostname : ''
  } catch {
    host = ''
  }
  return {
    name: 'am-umami',
    apply: 'build',
    transformIndexHtml(html) {
      if (!/^[0-9a-f-]{36}$/i.test(id)) return html
      const scrub = `<script>window.amUmamiBeforeSend=function(t,p){if(/Electron/i.test(navigator.userAgent))return false;var f=function(u){return typeof u==='string'?u.split(/[?#]/)[0].replace(/\\/[A-Za-z0-9_-]{16,}(?=\\/|$)/g,'/:id'):u};if(p){p.url=f(p.url);p.referrer=p.referrer&&p.referrer.indexOf(location.origin)===0?f(p.referrer):p.referrer}return p}</script>`
      const tag = `<script defer src="${src}" data-website-id="${id}" data-before-send="amUmamiBeforeSend"${host ? ` data-domains="${host}"` : ''}></script>`
      return html.replace('</head>', `    ${scrub}\n    ${tag}\n  </head>`)
    },
  }
}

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
  plugins: [react(), tailwindcss(), toolIcons(), umami()],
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
