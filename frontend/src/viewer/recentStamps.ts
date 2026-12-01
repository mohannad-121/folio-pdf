/**
 * Library stamps the user picked or placed most recently (newest first), for the Recent panel of
 * the stamp tool. Kept in localStorage like the saved signatures; every access is guarded.
 */
import { useEffect, useState } from 'react'
import type { StampPick } from './designTypes'

const KEY = 'folio.stamps.recent.v1'
const MAX = 12

function load(): StampPick[] {
  try {
    const raw = localStorage.getItem(KEY)
    const v = raw ? (JSON.parse(raw) as unknown) : null
    return Array.isArray(v) ? (v as StampPick[]).filter((p) => p && typeof p.id === 'string') : []
  } catch {
    return []
  }
}

const listeners = new Set<(list: StampPick[]) => void>()

function save(list: StampPick[]) {
  try {
    localStorage.setItem(KEY, JSON.stringify(list))
  } catch {
    // storage full or blocked: the list just stays as it is in this tab
  }
  listeners.forEach((f) => f(list))
}

/** Move `pick` to the front of the recent stamps. */
export function rememberStamp(pick: StampPick): void {
  // Stamps kept in this browser have their own list (localStamps.ts), always shown.
  if (pick.local) return
  save([pick, ...load().filter((p) => p.id !== pick.id)].slice(0, MAX))
}

export function forgetStamp(id: string): void {
  save(load().filter((p) => p.id !== id))
}

export function useRecentStamps(): StampPick[] {
  const [list, setList] = useState<StampPick[]>(() => load())
  useEffect(() => {
    const onStorage = (e: StorageEvent) => {
      if (e.key === KEY) setList(load())
    }
    window.addEventListener('storage', onStorage)
    listeners.add(setList)
    return () => {
      window.removeEventListener('storage', onStorage)
      listeners.delete(setList)
    }
  }, [])
  return list
}
