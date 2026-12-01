import { useCallback, useEffect, useState } from 'react'
import type { SavedSignature } from '../types'

const KEY = 'folio.signatures.v1'
const MAX = 12

function load(): SavedSignature[] {
  try {
    const raw = localStorage.getItem(KEY)
    if (!raw) return []
    const parsed = JSON.parse(raw) as unknown
    return Array.isArray(parsed) ? (parsed as SavedSignature[]) : []
  } catch {
    return []
  }
}

/** Every mounted hook in this tab (the dialog and the Recent panel stay in step). */
const listeners = new Set<(list: SavedSignature[]) => void>()

function save(list: SavedSignature[]) {
  try {
    localStorage.setItem(KEY, JSON.stringify(list))
  } catch {
    /* storage full or unavailable */
  }
  listeners.forEach((f) => f(list))
}

/** Save a signature at the front of the list (outside React: uploads from the Recent panel). */
export function addSignature(sig: SavedSignature): void {
  save([sig, ...load().filter((s) => s.id !== sig.id)].slice(0, MAX))
}

/** Replace a saved signature in place (its image was uploaded again under a new file id). */
export function replaceSignature(id: string, next: SavedSignature): void {
  save(load().map((s) => (s.id === id ? next : s)))
}

/** Signatures saved in the browser (file ids live on the server). */
export function useLocalSignatures() {
  const [signatures, setSignatures] = useState<SavedSignature[]>(() => load())

  useEffect(() => {
    const onStorage = (e: StorageEvent) => {
      if (e.key === KEY) setSignatures(load())
    }
    window.addEventListener('storage', onStorage)
    listeners.add(setSignatures)
    return () => {
      window.removeEventListener('storage', onStorage)
      listeners.delete(setSignatures)
    }
  }, [])

  const add = useCallback((sig: SavedSignature) => {
    save([sig, ...load().filter((s) => s.id !== sig.id)].slice(0, MAX))
  }, [])

  const remove = useCallback((id: string) => {
    save(load().filter((s) => s.id !== id))
  }, [])

  return { signatures, add, remove }
}
