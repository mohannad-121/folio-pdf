/**
 * Uploaded stamps kept in this browser, for plans without custom library stamps (free): at most
 * FREE_LOCAL_STAMPS of them. Like saved signatures, each keeps its cleaned picture (data URL) and
 * the id of its image on the server; placing one adds an image to the page (a `signature` op).
 * Paid plans upload to the synced stamp library instead (see uploadMarks.ts).
 */
import { useEffect, useState } from 'react'

export const FREE_LOCAL_STAMPS = 2
const KEY = 'folio.stamps.local.v1'

export interface LocalStamp {
  /** Always starts with "local:" so it never clashes with a library stamp id. */
  id: string
  file_id: string
  preview: string
  label: string
  aspect: number
  created: number
}

export const isLocalStampId = (id: string | null | undefined): boolean => !!id && id.startsWith('local:')

export function loadLocalStamps(): LocalStamp[] {
  try {
    const raw = localStorage.getItem(KEY)
    const v = raw ? (JSON.parse(raw) as unknown) : null
    return Array.isArray(v) ? (v as LocalStamp[]).filter((p) => p && isLocalStampId(p.id) && typeof p.file_id === 'string') : []
  } catch {
    return []
  }
}

const listeners = new Set<(list: LocalStamp[]) => void>()

function save(list: LocalStamp[]) {
  try {
    localStorage.setItem(KEY, JSON.stringify(list))
  } catch {
    // storage full or blocked: the list stays as it is in this tab
  }
  listeners.forEach((f) => f(list))
}

export function addLocalStamp(st: LocalStamp): void {
  save([st, ...loadLocalStamps().filter((p) => p.id !== st.id)])
}

export function replaceLocalStamp(id: string, next: LocalStamp): void {
  save(loadLocalStamps().map((p) => (p.id === id ? next : p)))
}

export function removeLocalStamp(id: string): void {
  save(loadLocalStamps().filter((p) => p.id !== id))
}

export function useLocalStamps(): LocalStamp[] {
  const [list, setList] = useState<LocalStamp[]>(() => loadLocalStamps())
  useEffect(() => {
    const onStorage = (e: StorageEvent) => {
      if (e.key === KEY) setList(loadLocalStamps())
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
