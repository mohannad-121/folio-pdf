// Runs drafts.selftest.ts through Vite's SSR loader (TypeScript + import.meta.glob), no browser
// or backend needed:  node src/lib/drafts/run-selftest.mjs   (from frontend/)
import { fileURLToPath } from 'node:url'
import path from 'node:path'
import { createServer } from 'vite'

const here = path.dirname(fileURLToPath(import.meta.url))
const root = path.resolve(here, '../../..')
globalThis.sessionStorage ??= { getItem: () => null, setItem: () => undefined, removeItem: () => undefined }

// localStorage is read by stores at import time (prefs.ts guards it, but give it something).
globalThis.localStorage ??= { getItem: () => null, setItem: () => undefined, removeItem: () => undefined }

const server = await createServer({ root, configFile: path.join(root, 'vite.config.ts'), logLevel: 'error', server: { middlewareMode: true, hmr: false, watch: null }, appType: 'custom', optimizeDeps: { noDiscovery: true, include: [] } })
let code = 1
try {
  const mod = await server.ssrLoadModule('/src/lib/drafts/drafts.selftest.ts')
  code = mod.failures ? 1 : 0
} catch (e) {
  console.error(e)
} finally {
  await server.close()
}
process.exit(code)
