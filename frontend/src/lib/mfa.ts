/**
 * Global "enter your authenticator code" prompt. `requestMfa()` opens <MfaChallengeDialog />
 * (mounted in Layout) and resolves true once the session is aal2, false if the user cancels.
 * Used by api.ts when the server answers 403 `mfa_required`, and by the Security tab.
 */
import { create } from 'zustand'

interface MfaState {
  open: boolean
  /** Short explanation shown under the title. */
  reason: string | null
  resolve: ((ok: boolean) => void) | null
  finish: (ok: boolean) => void
  /** The server answered 403 `mfa_enrollment_required`: the org gate walks the user through TOTP setup. */
  enrollRequired: boolean
  setEnrollRequired: (v: boolean) => void
}

let pending: Promise<boolean> | null = null

export const useMfaChallenge = create<MfaState>()((set, get) => ({
  open: false,
  reason: null,
  resolve: null,
  enrollRequired: false,
  setEnrollRequired: (v) => set({ enrollRequired: v }),
  finish: (ok) => {
    const r = get().resolve
    set({ open: false, resolve: null })
    pending = null
    r?.(ok)
  },
}))

export function requestMfa(reason?: string): Promise<boolean> {
  if (pending) return pending
  pending = new Promise<boolean>((resolve) => {
    useMfaChallenge.setState({ open: true, reason: reason ?? null, resolve })
  })
  return pending
}

/** Show the organization gate's "set up an authenticator" step (403 `mfa_enrollment_required`). */
export function requestMfaEnrollment(): void {
  useMfaChallenge.getState().setEnrollRequired(true)
}
