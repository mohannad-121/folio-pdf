import { Component, Suspense, type ErrorInfo, type ReactNode } from 'react'
import { translate } from '../../lib/i18n'

interface Props {
  children: ReactNode
  /** Rendered while the chunk loads (default: nothing). */
  fallback?: ReactNode
  /** Rendered when the service failed to load; `null` hides it silently (header widgets). */
  failed?: ReactNode | null
  /** Called once when the service failed (e.g. to close the dialog that tried to open it). */
  onError?: (error: Error) => void
}

interface State {
  error: Error | null
}

/**
 * Suspense + error boundary for a lazily mounted service component (share dialog, cloud picker,
 * AI panel...). A missing plugin chunk or a render error never takes the page down with it.
 */
export default class ServiceBoundary extends Component<Props, State> {
  state: State = { error: null }

  static getDerivedStateFromError(error: Error): State {
    return { error }
  }

  componentDidCatch(error: Error, info: ErrorInfo) {
    console.error('Service component failed', error, info.componentStack)
    this.props.onError?.(error)
  }

  render() {
    if (this.state.error) {
      if (this.props.failed !== undefined) return this.props.failed
      return (
        <p role="alert" className="m-3 rounded-lg border border-amber-300 bg-amber-50 px-3 py-2 text-sm text-amber-900 dark:border-amber-500/40 dark:bg-amber-500/10 dark:text-amber-200">
          {translate('svc.unavailable')}
        </p>
      )
    }
    return <Suspense fallback={this.props.fallback ?? null}>{this.props.children}</Suspense>
  }
}
