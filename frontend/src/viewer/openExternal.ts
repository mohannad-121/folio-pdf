/**
 * Trust Manager for links that leave the viewer: every web address a document (or a comment, a
 * bookmark, a destination) wants to open goes through openExternal().
 *
 * - Script and local schemes (javascript:, vbscript:, data:, file:, blob:...) are always refused.
 * - Sites the reader blocked are refused; sites they allowed open straight away.
 * - Any other site asks first, showing the full address and offering "Remember for this site".
 *
 * The question is shown by <ExternalLinkPromptHost/> (TrustManagerDialog.tsx) when one is
 * mounted, else by the browser's own confirm(). On the desktop the system browser opens the link.
 */
import { create } from 'zustand'
import { desktopBridge } from './desktop'
import type { HostTrust } from './prefs'
import { useShell } from './shell'
import { useViewer } from './store'
import { translate } from '../lib/i18n'

export type LinkSource = 'link' | 'destination' | 'comment' | 'bookmark' | 'annotation' | 'attachment' | 'other'

export interface OpenExternalOptions {
  source?: LinkSource
  /** Skip the question (the reader already confirmed this exact address elsewhere). */
  confirmed?: boolean
}

/** Schemes a document may never open. Anything not in ALLOWED_SCHEMES is refused too. */
export const BLOCKED_SCHEMES = new Set(['javascript:', 'vbscript:', 'data:', 'file:', 'blob:', 'about:', 'filesystem:', 'jar:', 'ms-msdt:', 'search-ms:'])
const ALLOWED_SCHEMES = new Set(['http:', 'https:', 'mailto:', 'tel:'])

export type LinkCheck =
  | { ok: true; url: URL; key: string; display: string }
  | { ok: false; reason: 'invalid' | 'scheme' | 'blocked'; scheme?: string; key?: string }

/** Key under which a decision is remembered: the host for web links, the scheme for mailto/tel. */
export function trustKeyOf(u: URL): string {
  if (u.protocol === 'mailto:' || u.protocol === 'tel:') return u.protocol
  return u.hostname.toLowerCase().replace(/\.$/, '')
}

/** Classify a link without opening it (pure apart from reading the stored preferences). */
export function checkLink(raw: string, trusted: Record<string, HostTrust> = useShell.getState().security.trustedHosts): LinkCheck {
  // The URL parser drops tabs/newlines inside a scheme ("java\tscript:"), so the scheme is
  // checked on the parsed result, never on the raw text.
  const cleaned = (raw ?? '').trim()
  let u: URL
  try {
    u = new URL(cleaned)
  } catch {
    return { ok: false, reason: 'invalid' }
  }
  const scheme = u.protocol.toLowerCase()
  if (BLOCKED_SCHEMES.has(scheme) || !ALLOWED_SCHEMES.has(scheme)) return { ok: false, reason: 'scheme', scheme }
  if ((scheme === 'http:' || scheme === 'https:') && !u.hostname) return { ok: false, reason: 'invalid' }
  const key = trustKeyOf(u)
  if (trusted[key] === 'block') return { ok: false, reason: 'blocked', key }
  return { ok: true, url: u, key, display: u.href }
}

// ---- prompt state (rendered by ExternalLinkPromptHost) -------------------------------------------

export interface LinkPrompt {
  url: string
  key: string
  source: LinkSource
  /** Signs a link may be disguised: punycode host, embedded credentials, plain http. */
  warnings: string[]
  resolve: (r: { open: boolean; remember: boolean; block?: boolean }) => void
}

interface PromptState {
  prompt: LinkPrompt | null
  hosts: number
}

export const useLinkPrompt = create<PromptState>()(() => ({ prompt: null, hosts: 0 }))

/** Called by the prompt host on mount/unmount so openExternal knows whether to fall back. */
export function registerPromptHost(): () => void {
  useLinkPrompt.setState((s) => ({ hosts: s.hosts + 1 }))
  return () => useLinkPrompt.setState((s) => ({ hosts: Math.max(0, s.hosts - 1) }))
}

export function linkWarnings(u: URL): string[] {
  const w: string[] = []
  if (u.hostname.split('.').some((label) => label.startsWith('xn--'))) w.push(translate('viewer.openExternal.theAddressUsesInternationalCharacters'))
  if (u.username || u.password) w.push(translate('viewer.openExternal.theAddressHidesAUser'))
  if (u.protocol === 'http:') w.push(translate('viewer.openExternal.theConnectionToThisSite'))
  if (/^\d{1,3}(\.\d{1,3}){3}$/.test(u.hostname) || u.hostname.startsWith('[')) w.push(translate('viewer.openExternal.theLinkPointsToA'))
  return w
}

function ask(u: URL, key: string, source: LinkSource): Promise<{ open: boolean; remember: boolean; block?: boolean }> {
  const state = useLinkPrompt.getState()
  if (state.hosts === 0) {
    const ok = typeof window !== 'undefined' && window.confirm(translate('viewer.openExternal.thisDocumentWantsToOpen', { href: u.href }))
    return Promise.resolve({ open: ok, remember: false })
  }
  // A newer request replaces one still on screen (the older one counts as cancelled).
  state.prompt?.resolve({ open: false, remember: false })
  return new Promise((resolve) => {
    useLinkPrompt.setState({
      prompt: {
        url: u.href,
        key,
        source,
        warnings: linkWarnings(u),
        resolve: (r) => {
          useLinkPrompt.setState({ prompt: null })
          resolve(r)
        },
      },
    })
  })
}

function remember(key: string, decision: HostTrust) {
  const shell = useShell.getState()
  shell.setSecurity({ trustedHosts: { ...shell.security.trustedHosts, [key]: decision } })
}

function notify(kind: 'info' | 'warning' | 'error', text: string) {
  try {
    useViewer.getState().notify(kind, text)
  } catch {
    // outside the viewer: nothing to show the message in
  }
}

function launch(href: string) {
  const bridge = desktopBridge()
  if (bridge) {
    void bridge.openExternal(href).catch(() => notify('error', 'The link could not be opened'))
    return
  }
  const w = window.open(href, '_blank', 'noopener,noreferrer')
  if (w) w.opener = null
}

/**
 * Open a link from a document after the trust checks. Resolves true when it was opened.
 */
export async function openExternal(raw: string, opts: OpenExternalOptions = {}): Promise<boolean> {
  const check = checkLink(raw)
  if (!check.ok) {
    if (check.reason === 'scheme') notify('warning', `Blocked a ${check.scheme ?? 'script'} link. AM PDF Editor never opens script, local file or data links from documents.`)
    else if (check.reason === 'blocked') notify('info', `Links to ${check.key} are blocked in Trust Manager.`)
    else notify('warning', 'That link is not a valid web address.')
    return false
  }
  const trusted = useShell.getState().security.trustedHosts[check.key] === 'allow'
  if (!trusted && !opts.confirmed) {
    const r = await ask(check.url, check.key, opts.source ?? 'link')
    if (r.block) {
      remember(check.key, 'block')
      return false
    }
    if (!r.open) return false
    if (r.remember) remember(check.key, 'allow')
  }
  launch(check.url.href)
  return true
}
