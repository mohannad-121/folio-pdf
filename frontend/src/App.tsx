import { lazy, Suspense, type ReactNode } from 'react'
import { Route, Routes } from 'react-router-dom'
import Layout from './components/Layout'
import Home from './pages/Home'
import NotFound from './pages/NotFound'
import { loadAllTools } from './pages/allToolsLoader'
import { PLUGIN_ROUTES } from './lib/plugins'
import { useLang } from './lib/i18n'
import { useSeo } from './lib/seo'

// The full tool catalog (/tools, /category/:id) is its own chunk: the home page stays small.
const AllTools = lazy(loadAllTools)
// Account / billing pages are split out of the main bundle.
const Pricing = lazy(() => import('./pages/Pricing'))
const Account = lazy(() => import('./pages/Account'))
const AuthPage = lazy(() => import('./pages/AuthPage'))
const Developers = lazy(() => import('./pages/Developers'))
// The embeddable viewer (/embed/:fileId) is a bare page meant for <iframe>s.
const EmbedPage = lazy(() => import('./viewer/embed/EmbedPage'))

// The viewer/editor (pdf.js, dnd-kit, the edit engine) and the generic tool page are the two
// heaviest routes, so they load on demand instead of riding in the entry chunk.
const ViewerPage = lazy(() => import('./viewer/ViewerPage'))
const ToolPage = lazy(() => import('./tools/ToolPage'))

function Lazy({ children }: { children: ReactNode }) {
  return <Suspense fallback={<div className="min-h-[60vh]" aria-busy="true" />}>{children}</Suspense>
}

/**
 * Routes. Page transitions (fade + slide, keyed on pathname) live in Layout so the
 * header, nav underline and theme toggle persist across navigations.
 */
export default function App() {
  // Non-English dictionaries are separate chunks; hold the first paint until the active one is in.
  const ready = useLang((s) => s.ready)
  // Title, description, canonical and robots follow the route (lib/seo).
  useSeo()
  if (!ready) return null
  return (
    <Routes>
      <Route element={<Layout />}>
        <Route index element={<Home />} />
        {/* /tools is the full catalog; /category/:categoryId is the same page filtered to one category
            (crawlable per category). The static `tools` index route and `tools/:toolId` never overlap. */}
        <Route path="tools" element={<Lazy><AllTools /></Lazy>} />
        <Route path="category/:categoryId" element={<Lazy><AllTools /></Lazy>} />
        {/* /view/:fileId opens the full viewer/editor for an uploaded file */}
        <Route path="view/:fileId?" element={<Lazy><ViewerPage /></Lazy>} />
        {/* /tools/:toolId renders a tool page driven by the catalog in lib/tools.ts */}
        <Route path="tools/:toolId" element={<Lazy><ToolPage /></Lazy>} />
        <Route path="pricing" element={<Lazy><Pricing /></Lazy>} />
        <Route path="account" element={<Lazy><Account /></Lazy>} />
        <Route path="login" element={<Lazy><AuthPage mode="signin" /></Lazy>} />
        <Route path="signup" element={<Lazy><AuthPage mode="signup" /></Lazy>} />
        <Route path="forgot" element={<Lazy><AuthPage mode="forgot" /></Lazy>} />
        <Route path="developers" element={<Lazy><Developers /></Lazy>} />
        {/* Feature pages registered via pages/plugins/*.tsx (see lib/plugins.ts) */}
        {PLUGIN_ROUTES.filter((r) => !r.bare).map((r) => (
          <Route key={r.path} path={r.path} element={<Lazy><r.Component /></Lazy>} />
        ))}
        <Route path="*" element={<NotFound />} />
      </Route>
      <Route path="embed/:fileId" element={<Suspense fallback={null}><EmbedPage /></Suspense>} />
      {PLUGIN_ROUTES.filter((r) => r.bare).map((r) => (
        <Route key={r.path} path={r.path} element={<Lazy><r.Component /></Lazy>} />
      ))}
    </Routes>
  )
}
