/**
 * Desktop app: automatic library sync with the signed-in AM PDF Editor account.
 *
 * The local engine does the work (backend/app/tools/library_sync.py); this module hands it the
 * current session and triggers a run on sign-in, at start-up, on window focus and every 5 minutes
 * (each call carries a fresh access token), and keeps the status for the Library page. The engine
 * also syncs on its own after local library changes. On the website and on self-hosted servers
 * (no `desktop` block in /api/auth/me) nothing here runs.
 */
import { useEffect } from 'react'
import { create } from 'zustand'
import { getJson, sendJson } from './api'
import { useAuth, type Me } from './auth'

export type LibrarySyncState = 'signed_out' | 'idle' | 'syncing' | 'synced' | 'offline' | 'waiting' | 'error'

export interface LibrarySyncStatus {
  enabled?: boolean
  state: LibrarySyncState
  account?: { id: string; email: string }
  last_sync?: string | null
  message?: string | null
  next_run_in?: number | null
  uploaded?: number
  downloaded?: number
  versions_pushed?: number
  versions_pulled?: number
  conflicts?: number
  metadata_pulled?: number
  trashed?: number
  not_synced?: { id: string; name: string; reason: string }[]
  errors?: { id: string; name: string; message: string }[]
  needs_confirmation?: { count: number; email: string } | null
}

interface SyncStore {
  status: LibrarySyncStatus | null
  /** Bumped whenever a run changed the local library (the Library page reloads). */
  changes: number
  busy: boolean
}

export const useLibrarySync = create<SyncStore>()(() => ({ status: null, changes: 0, busy: false }))

const INTERVAL_MS = 5 * 60_000
const FOCUS_MIN_GAP_MS = 30_000
const POLL_MS = 2_000

/** Sync is available: desktop app with plans, user signed in. */
export function syncActive(me: Me | null | undefined): boolean {
  return !!me?.desktop && !!me.user
}

/** The desktop app with plans (signed in or not): the Library page shows the sync box. */
export function useSyncAvailable(): boolean {
  return useAuth((s) => !!s.me?.desktop)
}

let lastRun = 0
let polling = false

function apply(status: LibrarySyncStatus) {
  const prev = useLibrarySync.getState().status
  const changed =
    !!status.last_sync &&
    status.last_sync !== prev?.last_sync &&
    !!((status.downloaded ?? 0) + (status.versions_pulled ?? 0) + (status.metadata_pulled ?? 0) + (status.trashed ?? 0) + (status.conflicts ?? 0))
  useLibrarySync.setState((s) => ({ status, changes: changed ? s.changes + 1 : s.changes }))
}

async function poll() {
  if (polling) return
  polling = true
  try {
    for (let i = 0; i < 600; i++) {
      await new Promise((r) => window.setTimeout(r, POLL_MS))
      if (!syncActive(useAuth.getState().me)) return
      const st = await getJson<LibrarySyncStatus>('/api/library/sync/status').catch(() => null)
      if (!st) return
      apply(st)
      // Keep following while a run is going on or about to start.
      if (st.state !== 'syncing' && st.next_run_in !== 0) return
    }
  } finally {
    polling = false
  }
}

/** Hand the engine the current session and sync now. Quiet: errors only end up in the status. */
export async function runLibrarySync(reason: 'start' | 'signin' | 'focus' | 'interval' | 'manual' = 'manual'): Promise<void> {
  if (!syncActive(useAuth.getState().me)) return
  lastRun = Date.now()
  useLibrarySync.setState({ busy: reason === 'manual' })
  try {
    const st = await sendJson<LibrarySyncStatus>('POST', '/api/library/sync/run', { reason })
    // The engine starts a run right away: show it as syncing until the first poll.
    apply(st.state !== 'signed_out' && st.state !== 'waiting' && st.next_run_in === 0 ? { ...st, state: 'syncing' } : st)
    void poll()
  } catch {
    /* the engine is busy or restarting; the next trigger retries */
  } finally {
    useLibrarySync.setState({ busy: false })
  }
}

/** Answer "Upload these N local documents to <email>?". */
export async function confirmLibraryUpload(upload: boolean): Promise<void> {
  const st = await sendJson<LibrarySyncStatus>('POST', '/api/library/sync/confirm', { upload })
  apply({ ...st, needs_confirmation: null })
  void poll()
}

/** Mount once (Layout): runs the triggers while the desktop user is signed in. */
export function useLibrarySyncBootstrap(): void {
  useEffect(() => {
    let wasActive = syncActive(useAuth.getState().me)
    let userId = useAuth.getState().me?.user?.id ?? null
    if (wasActive) void runLibrarySync('start')
    const unsub = useAuth.subscribe((s) => {
      const active = syncActive(s.me)
      const uid = s.me?.user?.id ?? null
      if (active && (!wasActive || uid !== userId)) void runLibrarySync('signin')
      if (!active && wasActive) useLibrarySync.setState({ status: s.me?.desktop ? { state: 'signed_out' } : null })
      wasActive = active
      userId = uid
    })
    const timer = window.setInterval(() => void runLibrarySync('interval'), INTERVAL_MS)
    const onFocus = () => {
      if (Date.now() - lastRun >= FOCUS_MIN_GAP_MS) void runLibrarySync('focus')
    }
    window.addEventListener('focus', onFocus)
    return () => {
      unsub()
      window.clearInterval(timer)
      window.removeEventListener('focus', onFocus)
    }
  }, [])
}
