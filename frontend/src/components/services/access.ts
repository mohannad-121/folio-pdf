import { useAuth } from '../../lib/auth'

/**
 * Whether the library / notifications can be used: with accounts enabled they need a signed-in
 * user; with accounts disabled (self-host, desktop) everyone is the one local owner. Mirrors the
 * library plugin's own check, kept here so the app shell does not import plugin code eagerly.
 */
export function useLibraryAccess(): 'loading' | 'signin' | 'ok' {
  return useAuth((s) => {
    if (s.me?.user) return 'ok'
    const enabled = s.accountsEnabled ?? s.me?.accounts_enabled ?? null
    if (enabled === false) return 'ok'
    if (enabled === null) return s.loading ? 'loading' : 'ok'
    return s.loading ? 'loading' : 'signin'
  })
}
