/**
 * Embeddable viewer: URL options, the postMessage protocol and snippet builders.
 *
 * The bare route /embed/:fileId renders a read-only viewer meant for an <iframe>. Options come
 * from the query string (every one optional):
 *
 *   toolbar=0      hide the toolbar          download=0   hide the download button
 *   print=0        hide the print button     search=0     hide the search box
 *   open=0         hide "Open in Folio"      page=3       start on page 3
 *   zoom=width|page|125                      theme=auto|light|dark
 *   q=invoice      run a search on load      origin=https://host.example  (postMessage target)
 *
 * Messages (window.postMessage, JSON objects):
 *   host -> viewer   {type:'goto', page} · {type:'search', q} · {type:'zoom', zoom}
 *   viewer -> host   {source:'folio-embed', type:'ready', pageCount, page}
 *                    {source:'folio-embed', type:'page', page, pageCount}
 *                    {source:'folio-embed', type:'selection', text, page}
 *                    {source:'folio-embed', type:'searchresults', q, count}
 *                    {source:'folio-embed', type:'error', message}
 *
 * public/embed.js wraps all of this as window.FolioEmbed.create(el, {fileId, ...}).
 */

export type EmbedTheme = 'auto' | 'light' | 'dark'
/** 'width' / 'page' fit modes, or a percentage (100 = actual size). */
export type EmbedZoom = 'width' | 'page' | number

export interface EmbedOptions {
  toolbar: boolean
  download: boolean
  print: boolean
  search: boolean
  open: boolean
  page: number
  zoom: EmbedZoom
  theme: EmbedTheme
  q: string
  /** Origin of the host page; when set, events are only posted to (and accepted from) it. */
  origin: string | null
}

export const EMBED_DEFAULTS: EmbedOptions = {
  toolbar: true,
  download: true,
  print: true,
  search: true,
  open: true,
  page: 1,
  zoom: 'width',
  theme: 'auto',
  q: '',
  origin: null,
}

export const ZOOM_MIN = 10
export const ZOOM_MAX = 500

const FALSE = new Set(['0', 'false', 'no', 'off'])

function flag(sp: URLSearchParams, key: string, fallback: boolean): boolean {
  const v = sp.get(key)
  if (v === null) return fallback
  return !FALSE.has(v.trim().toLowerCase())
}

export function parseZoom(raw: unknown): EmbedZoom | null {
  if (raw === 'width' || raw === 'page') return raw
  const n = typeof raw === 'number' ? raw : typeof raw === 'string' ? Number.parseFloat(raw) : Number.NaN
  if (!Number.isFinite(n)) return null
  return Math.min(ZOOM_MAX, Math.max(ZOOM_MIN, Math.round(n)))
}

function parseOrigin(raw: string | null): string | null {
  if (!raw) return null
  try {
    const u = new URL(raw)
    return u.protocol === 'http:' || u.protocol === 'https:' ? u.origin : null
  } catch {
    return null
  }
}

export function parseEmbedOptions(sp: URLSearchParams): EmbedOptions {
  const page = Number.parseInt(sp.get('page') ?? '', 10)
  const theme = sp.get('theme')
  return {
    toolbar: flag(sp, 'toolbar', true),
    download: flag(sp, 'download', true),
    print: flag(sp, 'print', true),
    search: flag(sp, 'search', true),
    open: flag(sp, 'open', true),
    page: Number.isFinite(page) && page > 0 ? page : 1,
    zoom: parseZoom(sp.get('zoom')) ?? EMBED_DEFAULTS.zoom,
    theme: theme === 'light' || theme === 'dark' ? theme : 'auto',
    q: (sp.get('q') ?? '').slice(0, 200),
    origin: parseOrigin(sp.get('origin')),
  }
}

/** Query string with only the options that differ from the defaults ('' when none). */
export function embedQuery(o: Partial<EmbedOptions>): string {
  const sp = new URLSearchParams()
  for (const k of ['toolbar', 'download', 'print', 'search', 'open'] as const) {
    if (o[k] === false) sp.set(k, '0')
  }
  if (o.page && o.page > 1) sp.set('page', String(Math.floor(o.page)))
  if (o.zoom !== undefined && o.zoom !== EMBED_DEFAULTS.zoom) sp.set('zoom', String(o.zoom))
  if (o.theme && o.theme !== 'auto') sp.set('theme', o.theme)
  if (o.q) sp.set('q', o.q)
  if (o.origin) sp.set('origin', o.origin)
  const s = sp.toString()
  return s ? `?${s}` : ''
}

export function embedUrl(base: string, fileId: string, o: Partial<EmbedOptions> = {}): string {
  return `${base.replace(/\/+$/, '')}/embed/${encodeURIComponent(fileId)}${embedQuery(o)}`
}

const escAttr = (s: string) => s.replace(/&/g, '&amp;').replace(/"/g, '&quot;').replace(/</g, '&lt;')

export interface SnippetSize {
  width: string
  height: string
  title: string
}

export function iframeSnippet(url: string, size: SnippetSize): string {
  return [
    `<iframe`,
    `  src="${escAttr(url)}"`,
    `  title="${escAttr(size.title)}"`,
    `  width="${escAttr(size.width)}" height="${escAttr(size.height)}"`,
    `  style="border:0;max-width:100%"`,
    `  allow="fullscreen; clipboard-write"`,
    `  loading="lazy"></iframe>`,
  ].join('\n')
}

/** <script src=".../embed.js"> + a container + FolioEmbed.create(...) with event handlers. */
export function scriptSnippet(base: string, fileId: string, o: Partial<EmbedOptions>, size: SnippetSize): string {
  const b = base.replace(/\/+$/, '')
  const opts: string[] = [`fileId: ${JSON.stringify(fileId)}`]
  if (o.page && o.page > 1) opts.push(`page: ${Math.floor(o.page)}`)
  for (const k of ['toolbar', 'download', 'print', 'search', 'open'] as const) if (o[k] === false) opts.push(`${k}: false`)
  if (o.zoom !== undefined && o.zoom !== EMBED_DEFAULTS.zoom) opts.push(`zoom: ${JSON.stringify(o.zoom)}`)
  if (o.theme && o.theme !== 'auto') opts.push(`theme: ${JSON.stringify(o.theme)}`)
  opts.push(`width: ${JSON.stringify(size.width)}`, `height: ${JSON.stringify(size.height)}`, `title: ${JSON.stringify(size.title)}`)
  return [
    `<div id="folio-viewer"></div>`,
    `<script src="${escAttr(b)}/embed.js"></script>`,
    `<script>`,
    `  const viewer = FolioEmbed.create(document.getElementById('folio-viewer'), {`,
    ...opts.map((l) => `    ${l},`),
    `  })`,
    `  viewer.on('ready', (e) => console.log('Loaded', e.pageCount, 'pages'))`,
    `  viewer.on('page', (e) => console.log('Now on page', e.page))`,
    `  viewer.on('selection', (e) => console.log('Selected:', e.text))`,
    `  // viewer.goto(3) · viewer.search('total') · viewer.setZoom('page')`,
    `</script>`,
  ].join('\n')
}

// ---- messages ---------------------------------------------------------------------------------

export type HostMessage = { type: 'goto'; page: number } | { type: 'search'; q: string } | { type: 'zoom'; zoom: EmbedZoom }

export type EmbedEvent =
  | { type: 'ready'; pageCount: number; page: number }
  | { type: 'page'; page: number; pageCount: number }
  | { type: 'selection'; text: string; page: number | null }
  | { type: 'searchresults'; q: string; count: number }
  | { type: 'error'; message: string }

export function parseHostMessage(data: unknown): HostMessage | null {
  if (!data || typeof data !== 'object') return null
  const d = data as Record<string, unknown>
  if (d.type === 'goto') {
    const page = typeof d.page === 'number' ? d.page : Number.parseInt(String(d.page), 10)
    return Number.isFinite(page) ? { type: 'goto', page: Math.floor(page) } : null
  }
  if (d.type === 'search') return { type: 'search', q: typeof d.q === 'string' ? d.q.slice(0, 200) : '' }
  if (d.type === 'zoom') {
    const zoom = parseZoom(d.zoom)
    return zoom === null ? null : { type: 'zoom', zoom }
  }
  return null
}
