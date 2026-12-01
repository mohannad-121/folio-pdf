/**
 * Last-resort catch for render errors anywhere in the app, so a crash shows a "Reload" screen
 * instead of an empty page. A failed lazy chunk (the site was redeployed while the tab was open)
 * reloads the page once by itself; see also the `vite:preloadError` listener in main.tsx.
 */
import { Component, useEffect, type ErrorInfo, type ReactNode } from 'react'
import { useLocation } from 'react-router-dom'
import { translate } from '../lib/i18n'

const RELOAD_KEY = 'folio.chunkReloadAt'

export function isChunkError(err: unknown): boolean {
  const msg = err instanceof Error ? `${err.name} ${err.message}` : String(err)
  return /dynamically imported module|Importing a module script failed|error loading dynamically|ChunkLoadError|Unable to preload CSS/i.test(msg)
}

/** Reload once to pick up the new build; false if we already did so in the last 30 seconds. */
export function reloadForNewBuild(): boolean {
  try {
    const last = Number(sessionStorage.getItem(RELOAD_KEY) || 0)
    if (Date.now() - last < 30_000) return false
    sessionStorage.setItem(RELOAD_KEY, String(Date.now()))
  } catch {
    /* storage blocked: still reload once */
  }
  location.reload()
  return true
}

class Boundary extends Component<{ children: ReactNode; resetKey: string }, { error: unknown; key: string }> {
  state = { error: null as unknown, key: this.props.resetKey }

  static getDerivedStateFromError(error: unknown) {
    return { error }
  }

  static getDerivedStateFromProps(props: { resetKey: string }, state: { error: unknown; key: string }) {
    // Navigating elsewhere clears the error screen.
    if (props.resetKey !== state.key) return { error: null, key: props.resetKey }
    return null
  }

  componentDidCatch(error: unknown, info: ErrorInfo) {
    console.error('App crashed:', error, info.componentStack)
    if (isChunkError(error)) reloadForNewBuild()
  }

  render() {
    const { error } = this.state
    if (error == null) return this.props.children
    if (isChunkError(error)) return <Crash updating />
    return <Crash detail={error instanceof Error ? error.message : String(error)} />
  }
}

function Crash({ updating = false, detail }: { updating?: boolean; detail?: string }) {
  return (
    <div role="alert" className="grid min-h-[60vh] place-items-center px-4 py-16 text-center">
      <div className="max-w-md space-y-4">
        <h1 className="text-xl font-semibold">{updating ? translate('crash.updatedTitle') : translate('crash.title')}</h1>
        <p className="text-sm text-muted">{updating ? translate('crash.updatedBody') : translate('crash.body')}</p>
        <div className="flex justify-center gap-2">
          <button type="button" onClick={() => location.reload()} className="rounded-lg bg-brand-600 px-4 py-2 text-sm font-semibold text-white hover:bg-brand-500">
            {translate('crash.reload')}
          </button>
          <a href="/" className="rounded-lg border border-border px-4 py-2 text-sm font-medium hover:bg-surface-2">
            {translate('crash.home')}
          </a>
        </div>
        {detail && <p className="break-words font-mono text-xs text-muted">{detail}</p>}
      </div>
    </div>
  )
}

export default function AppErrorBoundary({ children }: { children: ReactNode }) {
  const { pathname } = useLocation()
  useEffect(() => {
    // A successful page after a chunk reload: allow the next one.
    const t = setTimeout(() => {
      try {
        sessionStorage.removeItem(RELOAD_KEY)
      } catch {
        /* ignore */
      }
    }, 60_000)
    return () => clearTimeout(t)
  }, [])
  return <Boundary resetKey={pathname}>{children}</Boundary>
}
