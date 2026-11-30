import { useEffect, useState, type ReactNode } from 'react'
import { BrowserRouter } from 'react-router-dom'
import { splitLangPath } from '../lib/langPath'
import { useLang } from '../lib/i18n'

/**
 * The router runs under the URL's language prefix (`/ar`, `/es`, ...) as its basename, so routes
 * stay unprefixed and every <Link> keeps the language. Language switches and back/forward across
 * prefixes arrive as popstate (see lib/langPath.navigateToLang); the basename and the interface
 * language follow in the same render as the router's new location.
 */
export default function LangRouter({ children }: { children: ReactNode }) {
  const [prefix, setPrefix] = useState(() => splitLangPath(location.pathname).lang)
  useEffect(() => {
    const onPop = () => {
      const lang = splitLangPath(location.pathname).lang
      setPrefix(lang)
      useLang.getState().setUrlLang(lang)
    }
    window.addEventListener('popstate', onPop)
    return () => window.removeEventListener('popstate', onPop)
  }, [])
  return <BrowserRouter basename={prefix ? `/${prefix}` : undefined}>{children}</BrowserRouter>
}
