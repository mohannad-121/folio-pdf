import { useCallback, useEffect, useState } from 'react'
import { toast } from '../../../components/ui'
import { desktopBridge } from '../../../viewer/desktop'
import {
  authorizeExternal,
  authorizeUrl,
  callbackErrorMessage,
  errorCode,
  errorMessage,
  flowStatus,
  listProviders,
  type CloudProvider,
  type FlowStatus,
  type ProviderId,
} from './connectorsClient'
import { translate } from '../../../lib/i18n'

export interface ProvidersState {
  providers: CloudProvider[] | null
  loginRequired: boolean
  error: string | null
  reload: () => Promise<void>
}

export function useProviders(): ProvidersState {
  const [providers, setProviders] = useState<CloudProvider[] | null>(null)
  const [loginRequired, setLoginRequired] = useState(false)
  const [error, setError] = useState<string | null>(null)

  const reload = useCallback(
    () =>
      listProviders().then(
        (res) => {
          setProviders(res.providers)
          setLoginRequired(res.login_required)
          setError(null)
        },
        (e: unknown) => {
          setError(errorMessage(e))
          setProviders([])
        },
      ),
    [],
  )

  useEffect(() => {
    void reload()
  }, [reload])

  return { providers, loginRequired, error, reload }
}

export type ConnectOutcome = 'redirected' | 'connected'

const FLOW_POLL_MS = 1500
const FLOW_TIMEOUT_MS = 11 * 60 * 1000 // the server-side state lives 10 minutes

/**
 * Connect a provider. In a browser this window goes to the provider's consent screen and the
 * callback returns to `returnPath` (resolves 'redirected'; the page unloads). The desktop app cannot
 * show the consent screen in its own window, so there the system browser opens it and this resolves
 * 'connected' once the server reports the external flow finished (rejects on an error, a timeout or
 * `signal` abort).
 */
export async function startConnect(
  provider: ProviderId,
  returnPath: string = window.location.pathname,
  signal?: AbortSignal,
): Promise<ConnectOutcome> {
  const bridge = desktopBridge()
  try {
    if (!bridge?.isDesktop) {
      const url = await authorizeUrl(provider, returnPath)
      window.location.assign(url)
      return 'redirected'
    }
    const { url, flowId } = await authorizeExternal(provider)
    await bridge.openExternal(url)
    toast.info(translate('connectors.useProviders.finishSigningInInYour'), translate('connectors.useProviders.folioContinuesHereOnceYou'))
    await waitForFlow(provider, flowId, signal)
    return 'connected'
  } catch (e) {
    if (!(e instanceof DOMException && e.name === 'AbortError')) toast.error(translate('connectors.useProviders.couldNotConnect'), errorMessage(e))
    throw e
  }
}

async function waitForFlow(provider: ProviderId, flowId: string, signal?: AbortSignal): Promise<void> {
  const deadline = Date.now() + FLOW_TIMEOUT_MS
  while (Date.now() < deadline) {
    await new Promise<void>((resolve, reject) => {
      const timer = window.setTimeout(resolve, FLOW_POLL_MS)
      signal?.addEventListener(
        'abort',
        () => {
          window.clearTimeout(timer)
          reject(new DOMException('Cancelled', 'AbortError'))
        },
        { once: true },
      )
    })
    if (signal?.aborted) throw new DOMException('Cancelled', 'AbortError')
    let st: FlowStatus
    try {
      st = await flowStatus(provider, flowId)
    } catch (e) {
      if (errorCode(e) === 'unknown_flow') throw new Error(translate('connectors.useProviders.theSignInExpiredConnect'))
      continue // transient: keep polling
    }
    if (st.status === 'connected') return
    if (st.status === 'error') throw new Error(callbackErrorMessage(st.error ?? 'error'))
  }
  throw new Error(translate('connectors.useProviders.signingInTookTooLong'))
}

const PREF_KEY = 'folio.connectors.provider'

export function rememberProvider(id: ProviderId): void {
  try {
    localStorage.setItem(PREF_KEY, id)
  } catch {
    /* storage unavailable */
  }
}

export function rememberedProvider(): ProviderId | null {
  try {
    const v = localStorage.getItem(PREF_KEY)
    return v === 'google' || v === 'dropbox' || v === 'onedrive' || v === 'box' ? v : null
  } catch {
    return null
  }
}
