/**
 * Printing for the viewer's Print dialog.
 *
 * With the printing module on the server (backend/app/tools/printing.py, POST
 * /api/printing/prepare) the settings are applied server side and the resulting print-ready PDF
 * is printed (or saved). Without it, the selected pages are rendered with pdf.js into a print-only
 * layer and printed with window.print(), sized by a CSS @page rule.
 */
import { apiFetch, downloadUrl, runTool, type ToolResult } from '../lib/api'
import { AnnotationMode, getPage, type PDFDocumentProxy } from './pdfjs'
import { loadPref, savePref } from './prefs'

export type PageRange = 'all' | 'current' | 'custom' | 'odd' | 'even' | 'bookmarked'
export type Paper = 'A4' | 'Letter' | 'Legal' | 'A3' | 'A5' | 'Tabloid'
export type Scaling = 'fit' | 'actual' | 'shrink-oversized'
export type Orientation = 'auto' | 'portrait' | 'landscape'
export type Duplex = 'none' | 'long-edge' | 'short-edge' | 'manual-front' | 'manual-back'
export type PrintComments = 'none' | 'document' | 'summary'

export interface PrintSettings {
  range: PageRange
  custom: string
  copies: number
  paper: Paper
  scaling: Scaling
  orientation: Orientation
  duplex: Duplex
  comments: PrintComments
  asImage: boolean
  grayscale: boolean
}

export const PAPER_MM: Record<Paper, [number, number]> = {
  A4: [210, 297],
  Letter: [215.9, 279.4],
  Legal: [215.9, 355.6],
  A3: [297, 420],
  A5: [148, 210],
  Tabloid: [279.4, 431.8],
}

const PREF_KEY = 'folio.viewer.print'

function defaultPaper(): Paper {
  const l = (typeof navigator !== 'undefined' ? navigator.language : '') || ''
  return /-(US|CA|MX|PH|CL|CO|VE)$/i.test(l) ? 'Letter' : 'A4'
}

export function loadPrintSettings(): PrintSettings {
  const saved = loadPref<Partial<PrintSettings>>(PREF_KEY, {})
  return {
    range: 'all',
    custom: '',
    copies: 1,
    paper: saved.paper && saved.paper in PAPER_MM ? saved.paper : defaultPaper(),
    scaling: saved.scaling ?? 'fit',
    orientation: saved.orientation ?? 'auto',
    duplex: saved.duplex === 'manual-back' ? 'manual-front' : (saved.duplex ?? 'none'),
    comments: saved.comments ?? 'document',
    asImage: !!saved.asImage,
    grayscale: !!saved.grayscale,
  }
}

/** Remember the layout choices (not the page range or copies, which are per job). */
export function savePrintSettings(s: PrintSettings): void {
  const { paper, scaling, orientation, duplex, comments, asImage, grayscale } = s
  savePref(PREF_KEY, { paper, scaling, orientation, duplex, comments, asImage, grayscale })
}

const RANGE_RX = /^\s*(\d+\s*(-\s*\d*)?|-\s*\d+|last)(\s*,\s*(\d+\s*(-\s*\d*)?|-\s*\d+|last))*\s*$/i

export function isValidRange(spec: string): boolean {
  return RANGE_RX.test(spec)
}

/** 1-based pages for a "1-3, 5, 8-" spec (clamped, in order, duplicates kept once). */
export function expandRange(spec: string, pageCount: number): number[] {
  const out: number[] = []
  const seen = new Set<number>()
  const add = (p: number) => {
    if (p >= 1 && p <= pageCount && !seen.has(p)) {
      seen.add(p)
      out.push(p)
    }
  }
  for (const part of spec.split(',')) {
    const s = part.trim().toLowerCase()
    if (!s) continue
    if (s === 'last') {
      add(pageCount)
      continue
    }
    const m = /^(\d*)\s*(-)?\s*(\d*)$/.exec(s)
    if (!m) continue
    const a = m[1] ? Number(m[1]) : 1
    const b = m[2] ? (m[3] ? Number(m[3]) : pageCount) : a
    for (let p = Math.min(a, b); p <= Math.max(a, b); p++) add(p)
  }
  return out
}

/** The server's page spec and the local page list for the chosen range. */
export function resolvePages(s: PrintSettings, ctx: { currentPage: number; pageCount: number; bookmarked: number[] }): { spec: string; pages: number[] } | null {
  const n = ctx.pageCount
  const all = Array.from({ length: n }, (_, i) => i + 1)
  switch (s.range) {
    case 'all':
      return { spec: 'all', pages: all }
    case 'current':
      return { spec: String(ctx.currentPage), pages: [ctx.currentPage] }
    case 'odd':
      return { spec: 'odd', pages: all.filter((p) => p % 2 === 1) }
    case 'even':
      return n < 2 ? null : { spec: 'even', pages: all.filter((p) => p % 2 === 0) }
    case 'bookmarked': {
      const pages = Array.from(new Set(ctx.bookmarked.filter((p) => p >= 1 && p <= n))).sort((a, b) => a - b)
      return pages.length ? { spec: pages.join(','), pages } : null
    }
    case 'custom': {
      if (!isValidRange(s.custom)) return null
      const pages = expandRange(s.custom, n)
      return pages.length ? { spec: s.custom.replace(/\s+/g, ''), pages } : null
    }
  }
}

// ---- server side ------------------------------------------------------------------------------

let probe: Promise<boolean> | null = null

/**
 * Is the printing module installed? An empty POST answers 422 (validation) when the route exists
 * and 404 when it does not; anything else (auth, plan gating) still means "present".
 */
export function printingAvailable(): Promise<boolean> {
  if (!probe) {
    probe = apiFetch('/api/printing/prepare', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: '{}' })
      .then((r) => r.status !== 404 && r.status !== 405)
      .catch(() => false)
    // A network error should be retried next time rather than remembered.
    void probe.then((ok) => {
      if (!ok) probe = null
    })
  }
  return probe
}

export function prepareOnServer(fileId: string, password: string | undefined, s: PrintSettings, spec: string, onProgress?: (f: number, m: string) => void): Promise<ToolResult> {
  return runTool(
    '/api/printing/prepare',
    {
      file_id: fileId,
      password: password ?? null,
      pages: spec,
      paper: s.paper,
      orientation: s.orientation,
      scaling: s.scaling,
      duplex: s.duplex,
      copies_collated: Math.max(1, Math.min(100, Math.round(s.copies) || 1)),
      print_comments: s.comments,
      grayscale: s.grayscale,
      print_as_image_dpi: s.asImage ? 200 : null,
    },
    onProgress,
  )
}

/** Print a PDF the server produced, through a hidden frame (the browser's own PDF printing). */
export function printPdfFile(fileId: string): Promise<void> {
  return new Promise((resolve, reject) => {
    const f = document.createElement('iframe')
    f.title = 'print'
    f.setAttribute('aria-hidden', 'true')
    f.tabIndex = -1
    Object.assign(f.style, { position: 'fixed', width: '1px', height: '1px', left: '-10px', bottom: '0', border: '0', opacity: '0', pointerEvents: 'none' })
    const cleanup = () => setTimeout(() => f.remove(), 60_000)
    f.onload = () => {
      try {
        f.contentWindow?.focus()
        f.contentWindow?.print()
        resolve()
      } catch {
        // Some browsers refuse print() on a PDF frame: open it in a tab instead.
        const w = window.open(downloadUrl(fileId, true), '_blank')
        if (w) resolve()
        else reject(new Error('popup-blocked'))
      }
      cleanup()
    }
    f.src = downloadUrl(fileId, true)
    document.body.appendChild(f)
  })
}

export function downloadFile(fileId: string): void {
  const a = document.createElement('a')
  a.href = downloadUrl(fileId)
  a.download = ''
  a.click()
}

// ---- browser fallback -----------------------------------------------------------------------------

/** Order of pages (null = blank side) for the whole job, like the server's _sequence. */
export function sheetSequence(pages: number[], s: PrintSettings): (number | null)[] {
  let seq: (number | null)[] = pages.slice()
  const twoSided = s.duplex !== 'none'
  if (twoSided && seq.length % 2) seq.push(null)
  const copies = Math.max(1, Math.min(100, Math.round(s.copies) || 1))
  let job: (number | null)[] = []
  for (let c = 0; c < copies; c++) job = job.concat(seq)
  if (s.duplex === 'manual-front') job = job.filter((_, i) => i % 2 === 0)
  else if (s.duplex === 'manual-back') job = job.filter((_, i) => i % 2 === 1).reverse()
  seq = job
  return seq
}

/**
 * Render `pages` into a print-only layer and open the browser's print dialog. Resolves when the
 * dialog closes (or right away where the browser does not block on print()).
 */
export async function printInBrowser(doc: PDFDocumentProxy, pages: number[], s: PrintSettings, onProgress?: (done: number, total: number) => void): Promise<void> {
  const [pw, ph] = PAPER_MM[s.paper]
  const first = await getPage(doc, pages[0] ?? 1)
  const vp0 = first.getViewport({ scale: 1, rotation: first.rotate })
  const landscape = s.orientation === 'landscape' || (s.orientation === 'auto' && vp0.width > vp0.height)
  const [sw, sh] = landscape ? [ph, pw] : [pw, ph]
  const annotationMode = s.comments === 'none' ? AnnotationMode.DISABLE : AnnotationMode.ENABLE

  const root = document.createElement('div')
  root.id = 'v-print-root'
  const style = document.createElement('style')
  style.textContent = `
@page { size: ${sw}mm ${sh}mm; margin: 0; }
#v-print-root { display: none; }
@media print {
  html, body { margin: 0 !important; padding: 0 !important; background: #fff !important; height: auto !important; overflow: visible !important; }
  body > *:not(#v-print-root) { display: none !important; }
  #v-print-root { display: block; }
  #v-print-root .v-sheet { width: ${sw}mm; height: ${sh}mm; display: flex; align-items: center; justify-content: center; overflow: hidden; break-after: page; page-break-after: always; }
  #v-print-root .v-sheet:last-child { break-after: auto; page-break-after: auto; }
  #v-print-root img { display: block; ${s.grayscale ? 'filter: grayscale(1);' : ''} }
}`
  const urls: string[] = []
  const rendered = new Map<number, { url: string; wIn: number; hIn: number }>()
  const unique = Array.from(new Set(pages))
  for (let i = 0; i < unique.length; i++) {
    onProgress?.(i, unique.length)
    const p = unique[i]
    const page = await getPage(doc, p)
    const vp1 = page.getViewport({ scale: 1, rotation: page.rotate })
    // ~150 dpi, capped for very large pages.
    const scale = Math.min(150 / 72, 4000 / Math.max(vp1.width, vp1.height))
    const vp = page.getViewport({ scale, rotation: page.rotate })
    const canvas = document.createElement('canvas')
    canvas.width = Math.floor(vp.width)
    canvas.height = Math.floor(vp.height)
    await page.render({ canvas, viewport: vp, annotationMode, intent: 'print', background: '#ffffff' }).promise
    const blob = await new Promise<Blob | null>((r) => canvas.toBlob(r, 'image/png'))
    canvas.width = canvas.height = 0
    if (!blob) continue
    const url = URL.createObjectURL(blob)
    urls.push(url)
    rendered.set(p, { url, wIn: vp1.width / 72, hIn: vp1.height / 72 })
  }
  onProgress?.(unique.length, unique.length)

  const loads: Promise<void>[] = []
  for (const p of sheetSequence(pages, s)) {
    const sheet = document.createElement('div')
    sheet.className = 'v-sheet'
    const r = p !== null ? rendered.get(p) : undefined
    if (r) {
      const img = document.createElement('img')
      img.alt = ''
      const fits = r.wIn * 25.4 <= sw + 0.5 && r.hIn * 25.4 <= sh + 0.5
      if (s.scaling === 'fit' || (s.scaling === 'shrink-oversized' && !fits)) {
        Object.assign(img.style, { maxWidth: '100%', maxHeight: '100%', width: 'auto', height: 'auto' })
        // Upscale small pages to fill the sheet too ("fit", not just "shrink").
        if (s.scaling === 'fit') {
          const k = Math.min((sw / 25.4) / r.wIn, (sh / 25.4) / r.hIn)
          Object.assign(img.style, { width: `${r.wIn * k}in`, height: `${r.hIn * k}in` })
        }
      } else {
        Object.assign(img.style, { width: `${r.wIn}in`, height: `${r.hIn}in`, maxWidth: 'none' })
      }
      loads.push(new Promise((res) => {
        img.onload = img.onerror = () => res()
      }))
      img.src = r.url
      sheet.appendChild(img)
    }
    root.appendChild(sheet)
  }
  document.head.appendChild(style)
  document.body.appendChild(root)
  await Promise.all(loads)

  await new Promise<void>((resolve) => {
    let done = false
    const finish = () => {
      if (done) return
      done = true
      window.removeEventListener('afterprint', finish)
      root.remove()
      style.remove()
      for (const u of urls) URL.revokeObjectURL(u)
      resolve()
    }
    window.addEventListener('afterprint', finish)
    window.print()
    // Browsers that return from print() immediately without firing afterprint.
    setTimeout(finish, 120_000)
  })
}
