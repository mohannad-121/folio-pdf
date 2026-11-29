/** Types and fetch helpers for the stamp library pages (backend: app/tools/stamps.py). */
import { useEffect, useState } from 'react'
import { apiFetch, getJson, sendJson } from '../../../lib/api'
import { translate } from '../../../lib/i18n'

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
  /** Custom dynamic stamps: text drawn over the image when placed. */
  dynamic_template?: string | null
  text_rect?: [number, number, number, number] | null
  font?: DynamicFont
  size?: number
  colour?: string
  /** Shared by an organization (read-only; duplicate it to edit). */
  shared?: boolean
  read_only?: boolean
  org_name?: string | null
}

export type DynamicFont = 'helvetica' | 'helvetica-bold' | 'times' | 'times-bold' | 'courier' | 'courier-bold'

export interface StampCategory {
  id: string
  name: string
  builtin: boolean
  /** The "Organization" section: stamps shared with your teams. */
  shared?: boolean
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
  shared_count?: number
  identity: Identity
}

export interface DynamicSpec {
  dynamic_template: string
  text_rect: [number, number, number, number]
  font: DynamicFont
  size: number
  colour: string
}

export const DEFAULT_DYNAMIC: DynamicSpec = { dynamic_template: 'Approved by {name}\n{date} {time}', text_rect: [0.06, 0.55, 0.94, 0.95], font: 'helvetica-bold', size: 9, colour: '#1F4FA3' }

export const DYNAMIC_FONTS: { value: DynamicFont; label: string; css: string; bold: boolean }[] = [
  { value: 'helvetica-bold', get label() { return translate('stamps.stampApi.sansBold') }, css: 'Helvetica, Arial, sans-serif', bold: true },
  { value: 'helvetica', get label() { return translate('stamps.stampApi.sans') }, css: 'Helvetica, Arial, sans-serif', bold: false },
  { value: 'times-bold', get label() { return translate('stamps.stampApi.serifBold') }, css: '"Times New Roman", Times, serif', bold: true },
  { value: 'times', get label() { return translate('common.serif') }, css: '"Times New Roman", Times, serif', bold: false },
  { value: 'courier-bold', get label() { return translate('stamps.stampApi.monoBold') }, css: '"Courier New", Courier, monospace', bold: true },
  { value: 'courier', get label() { return translate('stamps.stampApi.mono') }, css: '"Courier New", Courier, monospace', bold: false },
]

export const PLACEHOLDERS = ['{name}', '{date}', '{time}', '{email}', '{title}', '{organization}'] as const

/** Client-side expansion of a dynamic template, for the live preview (the server expands it on placement). */
export function expandTemplate(template: string, identity: Pick<Identity, 'name' | 'title' | 'organization' | 'email'>, now = new Date()): string[] {
  const date = now.toLocaleDateString(undefined, { month: 'short', day: '2-digit', year: 'numeric' })
  const time = now.toLocaleTimeString(undefined, { hour: '2-digit', minute: '2-digit' })
  const values: Record<string, string> = { name: identity.name || 'Your Name', title: identity.title, organization: identity.organization, email: identity.email || 'you@example.com', date, time, datetime: `${date} ${time}`, tz: '' }
  return template
    .replace(/\{([a-z]+)\}/g, (m, k: string) => (k in values ? values[k] : m))
    .split('\n')
    .map((l) => l.trim())
    .filter(Boolean)
}

/** Placeholders the server does not know (shown as an error before saving). */
export function unknownPlaceholders(template: string): string[] {
  const known = new Set(['name', 'title', 'organization', 'email', 'date', 'time', 'datetime', 'tz'])
  return [...template.matchAll(/\{([^{}]*)\}/g)].map((m) => m[1]).filter((k) => !known.has(k))
}

export const getLibrary = () => getJson<Library>('/api/stamps/library')
export const saveIdentity = (body: Omit<Identity, 'saved'>) => sendJson<Identity>('POST', '/api/stamps/identity', body)
export const updateCustom = (id: string, body: { name?: string; category?: string } & Partial<DynamicSpec>) =>
  sendJson<{ stamp: StampItem }>('PUT', `/api/stamps/custom/${encodeURIComponent(id)}`, body)
export const duplicateCustom = (id: string, body: { name?: string; category?: string } = {}) =>
  sendJson<{ stamp: StampItem }>('POST', `/api/stamps/custom/${encodeURIComponent(id)}/duplicate`, body)
export const deleteCustom = (id: string) => sendJson<{ deleted: string }>('DELETE', `/api/stamps/custom/${encodeURIComponent(id)}`)
export const manageCategory = (body: { action: 'create' | 'rename' | 'delete'; name: string; new_name?: string; stamps?: 'move' | 'delete'; move_to?: string }) =>
  sendJson<Record<string, unknown>>('POST', '/api/stamps/categories', body)

/** Preview path for a stamp; dynamic stamps show ``name``. */
export function previewPath(stamp: StampItem, width: number, name?: string, raw = false): string {
  const q = new URLSearchParams({ w: String(width) })
  if (stamp.dynamic && name) q.set('name', name)
  if (raw) q.set('raw', 'true')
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
      .then((r) => (r.ok ? r.blob() : Promise.reject(new Error(translate('stamps.stampApi.httpStatus', { status: r.status })))))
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
