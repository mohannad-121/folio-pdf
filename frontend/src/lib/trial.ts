/**
 * The hosted website's anonymous free trial: edit and download ONE PDF per device, then sign up
 * (backend/app/trial.py). `useTrial` holds the server's view (`GET /api/trial/status`, also in
 * `/api/auth/me` as `trial`) and the blocking "you've used your free PDF" gate, which opens on any
 * 403 `trial_used` / `trial_other_document` / `trial_unavailable` (see lib/api.ts).
 */
import { create } from 'zustand'
import { ApiError, getJson, setTrialRefusalHandler } from './api'

export type TrialState = 'available' | 'active' | 'used'
export type TrialCode = 'trial_used' | 'trial_other_document' | 'trial_unavailable'

export interface TrialStatus {
  enabled: boolean
  state: TrialState | null
  reason?: 'device' | 'network' | null
  retry_after?: string | null
  session_ends_at?: string | null
  root_file_id?: string | null
  /** The trial document and everything produced from it. */
  file_ids?: string[]
  window_days?: number
  session_hours?: number
}

export interface TrialGate {
  code: TrialCode
  message?: string
  retryAfter?: string | null
}

interface TrialStore {
  status: TrialStatus | null
  gate: TrialGate | null
  setStatus: (s: TrialStatus | null) => void
  openGate: (g: TrialGate) => void
  closeGate: () => void
  refresh: () => Promise<TrialStatus | null>
}

const CODES: readonly string[] = ['trial_used', 'trial_other_document', 'trial_unavailable']

export function isTrialCode(code: unknown): code is TrialCode {
  return typeof code === 'string' && CODES.includes(code)
}

export function isTrialError(e: unknown): e is ApiError {
  return e instanceof ApiError && isTrialCode(e.code)
}

let inflight: Promise<TrialStatus | null> | null = null

export const useTrial = create<TrialStore>()((set) => ({
  status: null,
  gate: null,
  setStatus: (status) => set({ status }),
  openGate: (gate) => set({ gate }),
  closeGate: () => set({ gate: null }),
  refresh: () => {
    if (inflight) return inflight
    inflight = getJson<TrialStatus>('/api/trial/status')
      .then((s) => {
        set({ status: s })
        return s
      })
      .catch(() => null)
      .finally(() => {
        inflight = null
      })
    return inflight
  },
}))

/** Open the sign-up gate for a trial refusal (from an error body's `detail`). */
export function openTrialGate(detail: Record<string, unknown> | undefined, code: TrialCode): void {
  const retry = typeof detail?.retry_after === 'string' ? detail.retry_after : null
  useTrial.getState().openGate({ code, message: typeof detail?.message === 'string' ? detail.message : undefined, retryAfter: retry })
  void useTrial.getState().refresh()
}

/** If `e` is a trial refusal, open the gate and return true. */
export function handleTrialError(e: unknown): boolean {
  if (!isTrialError(e)) return false
  openTrialGate(e.data, e.code as TrialCode)
  return true
}

setTrialRefusalHandler((code, detail) => {
  if (isTrialCode(code)) openTrialGate(detail, code)
})

/** "December 14" (in `lang`) for an ISO date, or null. */
export function formatTrialDate(iso: string | null | undefined, lang?: string): string | null {
  if (!iso) return null
  const d = new Date(iso)
  if (!Number.isFinite(d.getTime())) return null
  return d.toLocaleDateString(lang, { month: 'long', day: 'numeric' })
}

/** True while an anonymous visitor may still edit (as Max): the trial is available or running. */
export function trialUnlocks(status: TrialStatus | null | undefined): boolean {
  return !!status?.enabled && (status.state === 'available' || status.state === 'active')
}
