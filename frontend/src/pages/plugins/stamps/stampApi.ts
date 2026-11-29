/** Types and fetch helpers for the stamp library pages (backend: app/tools/stamps.py). */
import { useEffect, useState } from 'react'
import { apiFetch, getJson, sendJson } from '../../../lib/api'

export interface StampStyle {
  shape: 'rounded-rect' | 'rect' | 'oval' | 'none'
  color: string
  border: number
  font: string
  rotation: number
  sub_text: string | null
  arrow: 'left' | 'right' | null
}

export interface StampItem {
  id: string
  category: string
  category_id?: string
  label: string
  custom: boolean
  dynamic: boolean
  style?: StampStyle
  preview_url: string
  width_px?: number
  height_px?: number
}

export interface StampCategory {
  id: string
  name: string
  builtin: boolean
  stamps: StampItem[]
}

export interface Identity {
  name: string
  title: string
  organization: string
  email: string
  saved: boolean
}

export interface Library {
  categories: StampCategory[]
  builtin_count: number
  custom_count: number
  identity: Identity
}

export const getLibrary = () => getJson<Library>('/api/stamps/library')
export const saveIdentity = (body: Omit<Identity, 'saved'>) => sendJson<Identity>('POST', '/api/stamps/identity', body)
export const updateCustom = (id: string, body: { name?: string; category?: string }) =>
  sendJson<{ stamp: StampItem }>('PUT', `/api/stamps/custom/${encodeURIComponent(id)}`, body)
export const deleteCustom = (id: string) => sendJson<{ deleted: string }>('DELETE', `/api/stamps/custom/${encodeURIComponent(id)}`)
export const manageCategory = (body: { action: 'create' | 'rename' | 'delete'; name: string; new_name?: string; stamps?: 'move' | 'delete'; move_to?: string }) =>
  sendJson<Record<string, unknown>>('POST', '/api/stamps/categories', body)

/** Preview path for a stamp; dynamic stamps show ``name``. */
export function previewPath(stamp: StampItem, width: number, name?: string): string {
  const q = new URLSearchParams({ w: String(width) })
  if (stamp.dynamic && name) q.set('name', name)
  return `${stamp.preview_url}?${q}`
}

export interface BlobImage {
  url: string | null
  /** height / width of the image, once loaded. */
  aspect: number | null
  /** Natural pixel size, once loaded. */
  size: [number, number] | null
}

const EMPTY: BlobImage = { url: null, aspect: null, size: null }

/**
 * Fetch an authenticated image as an object URL (custom stamp previews need the bearer token,
 * which a plain <img src> cannot send). Revoked on change/unmount.
 */
export function useBlobUrl(path: string | null): BlobImage {
  const [state, setState] = useState<{ path: string | null; img: BlobImage }>({ path: null, img: EMPTY })
  useEffect(() => {
    if (!path) return
    let alive = true
    let made: string | null = null
    apiFetch(path)
      .then((r) => (r.ok ? r.blob() : Promise.reject(new Error(`HTTP ${r.status}`))))
      .then((blob) => {
        if (!alive) return
        const url = URL.createObjectURL(blob)
        made = url
        const img = new Image()
        img.onload = () => {
          const w = img.naturalWidth
          const h = img.naturalHeight
          if (alive) setState({ path, img: { url, aspect: w ? h / w : null, size: [w, h] } })
        }
        img.src = url
      })
      .catch(() => alive && setState({ path, img: EMPTY }))
    return () => {
      alive = false
      if (made) URL.revokeObjectURL(made)
    }
  }, [path])
  return path && state.path === path ? state.img : EMPTY
}

export function errorText(e: unknown): string {
  return e instanceof Error ? e.message : String(e)
}
