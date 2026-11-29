/**
 * Font library client: API calls, the shared "My fonts" store and lazy @font-face loading for
 * previews (only rows that are on screen load their font).
 */
import { create } from 'zustand'
import { API_BASE, getJson, sendJson } from './api'
import { previewFamily, type FontMeta, type FontPage, type FontStyleKey, type FontSuggestion, type LibraryFont, type PackProgress, type PopularPackResult } from './fonts'
import { translate } from './i18n'

export interface FontQuery {
  q?: string
  category?: string
  script?: string
  sort?: 'popular' | 'alpha'
  installed?: boolean
  offset?: number
  limit?: number
}

export function listFonts(query: FontQuery): Promise<FontPage> {
  const p = new URLSearchParams()
  if (query.q) p.set('q', query.q)
  if (query.category) p.set('category', query.category)
  if (query.script) p.set('script', query.script)
  if (query.sort) p.set('sort', query.sort)
  if (query.installed) p.set('installed', 'true')
  p.set('offset', String(query.offset ?? 0))
  p.set('limit', String(query.limit ?? 40))
  return getJson<FontPage>(`/api/fonts?${p.toString()}`)
}

let metaPromise: Promise<FontMeta> | null = null
export function getFontMeta(): Promise<FontMeta> {
  metaPromise ??= getJson<FontMeta>('/api/fonts/meta').catch((e: unknown) => {
    metaPromise = null
    throw e
  })
  return metaPromise
}

const suggestions = new Map<string, Promise<FontSuggestion | null>>()
/** Closest catalog family for a PDF font name (cached per name; null on error). */
export function suggestFont(name: string): Promise<FontSuggestion | null> {
  let p = suggestions.get(name)
  if (!p) {
    p = getJson<FontSuggestion>(`/api/fonts/suggest?name=${encodeURIComponent(name)}`).catch(() => null)
    suggestions.set(name, p)
  }
  return p
}

export function fontFileUrl(id: string, style: FontStyleKey = 'regular'): string {
  return `${API_BASE}/api/fonts/${encodeURIComponent(id)}/file/${style}.ttf`
}

/** Readable message for a failed font call. */
export function fontError(e: unknown): string {
  if (e instanceof TypeError) return translate('lib.fontsClient.couldNotReachTheServer')
  return e instanceof Error && e.message ? e.message : translate('lib.fontsClient.somethingWentWrong')
}

// ---- @font-face loading ------------------------------------------------------------------------

const faces = new Map<string, Promise<boolean>>()

function addFace(family: string, src: string, style: FontStyleKey): Promise<boolean> {
  const key = `${family}|${style}|${src}`
  let p = faces.get(key)
  if (p) return p
  if (typeof FontFace === 'undefined' || typeof document === 'undefined') return Promise.resolve(false)
  const bold = style === 'bold' || style === 'bolditalic'
  const italic = style === 'italic' || style === 'bolditalic'
  const face = new FontFace(family, `url("${src.replace(/"/g, '%22')}")`, {
    weight: bold ? '700' : '400',
    style: italic ? 'italic' : 'normal',
    display: 'swap',
  })
  p = face.load().then(
    (f) => {
      document.fonts.add(f)
      return true
    },
    () => {
      faces.delete(key)
      return false
    },
  )
  faces.set(key, p)
  return p
}

/** Load the preview face of a family (our cached copy when downloaded, else the CDN preview). */
export function loadPreviewFont(font: LibraryFont): Promise<boolean> {
  const src = font.cached.includes('regular') ? fontFileUrl(font.id) : font.preview_url
  return addFace(previewFamily(font.id), src, 'regular')
}

const libraryFaces = new Set<string>()
/** Register the cached styles of a downloaded family by id (previews of text that uses it). */
export function ensureLibraryFaces(id: string): void {
  if (libraryFaces.has(id)) return
  libraryFaces.add(id)
  for (const style of ['regular', 'bold', 'italic', 'bolditalic'] as FontStyleKey[]) void addFace(previewFamily(id), fontFileUrl(id, style), style)
}

const details = new Map<string, Promise<LibraryFont | null>>()
/** One catalog family by id (cached; null when unknown or on error). */
export function getFontDetail(id: string): Promise<LibraryFont | null> {
  let p = details.get(id)
  if (!p) {
    p = getJson<LibraryFont>(`/api/fonts/${encodeURIComponent(id)}`).catch(() => {
      details.delete(id)
      return null
    })
    details.set(id, p)
  }
  return p
}

/** Register every cached style of an installed family under its real name and the preview name,
 * so on-page previews of text using it look like the saved PDF. */
export function registerInstalledFaces(font: LibraryFont): void {
  for (const style of font.cached) {
    const url = fontFileUrl(font.id, style)
    void addFace(previewFamily(font.id), url, style)
    void addFace(font.family, url, style)
  }
}

// ---- "My fonts" store --------------------------------------------------------------------------

interface MyFontsState {
  items: LibraryFont[] | null
  error: string | null
  loading: boolean
  /** Family ids being downloaded right now. */
  busy: Record<string, boolean>
  /** The server is adding the starter set in the background (the list grows; it reloads itself). */
  seeding: boolean
  load: (force?: boolean) => Promise<void>
  install: (id: string) => Promise<LibraryFont>
  remove: (id: string) => Promise<void>
  /** Installs the popular pack in small parts (one short request each) so progress is real. */
  installPack: (onProgress?: (p: PackProgress) => void) => Promise<PopularPackResult>
}

export const useMyFonts = create<MyFontsState>()((set, get) => ({
  items: null,
  error: null,
  loading: false,
  busy: {},
  seeding: false,
  load: async (force = false) => {
    if (get().loading || (get().items && !force)) return
    set({ loading: true })
    try {
      const r = await getJson<{ items: LibraryFont[]; seeding?: boolean }>('/api/fonts/installed')
      r.items.forEach(registerInstalledFaces)
      set({ items: r.items, error: null, seeding: !!r.seeding })
      // starter fonts arrive in the background: refresh until the server is done
      if (r.seeding) window.setTimeout(() => void get().load(true), 4000)
    } catch (e) {
      set({ error: fontError(e), items: get().items ?? [] })
    } finally {
      set({ loading: false })
    }
  },
  install: async (id) => {
    set((s) => ({ busy: { ...s.busy, [id]: true } }))
    try {
      const font = await sendJson<LibraryFont>('POST', `/api/fonts/${encodeURIComponent(id)}/install`)
      registerInstalledFaces(font)
      set((s) => ({
        items: [font, ...(s.items ?? []).filter((f) => f.id !== id)],
      }))
      return font
    } finally {
      set((s) => {
        const busy = { ...s.busy }
        delete busy[id]
        return { busy }
      })
    }
  },
  remove: async (id) => {
    await sendJson('DELETE', `/api/fonts/${encodeURIComponent(id)}`)
    set((s) => ({ items: (s.items ?? []).filter((f) => f.id !== id) }))
  },
  installPack: async (onProgress) => {
    const all: PopularPackResult = { installed: [], failed: {}, items: [] }
    let part: number | null = 0
    try {
      while (part !== null) {
        let r: PopularPackResult
        try {
          r = await sendJson<PopularPackResult>('POST', `/api/fonts/popular-pack?part=${part}`)
        } catch (e) {
          // the hourly download limit: keep what is done and say why the rest is missing
          if (all.installed.length && e instanceof Error && /too many/i.test(e.message)) {
            all.limited = e.message
            break
          }
          throw e
        }
        r.items.forEach(registerInstalledFaces)
        all.installed.push(...r.installed)
        all.items.push(...r.items)
        Object.assign(all.failed, r.failed)
        all.total = r.total
        all.done = r.done
        if (r.total) onProgress?.({ done: r.done ?? r.total, total: r.total })
        part = r.next ?? null
      }
    } finally {
      await get().load(true)
    }
    return all
  },
}))
