/**
 * Printing for the viewer's Print dialog.
 *
 * With the printing module on the server (backend/app/tools/printing.py, POST
 * /api/printing/prepare) the settings are applied server side and the resulting print-ready PDF
 * is printed (or saved, or sent to a desktop printer). Without it, each output sheet is composed
 * with pdf.js (pages per sheet, scaling, layers) into a print-only layer and printed with
 * window.print(), sized by a CSS @page rule. The same composer draws the dialog's live preview.
 *
 * Layers: pdf.js is given an optional content config built for intent 'print', so each layer's
 * /Usage /Print state applies by default; "Print layers as shown" starts from what is on screen
 * instead (the view state plus the layers panel's session-only eye toggles).
 */
import { apiFetch, downloadUrl, runTool, type ToolResult } from '../lib/api'
import { desktopPrint, desktopPrinters, type DesktopPrinter, type DesktopPrintOptions } from './desktop'
import { AnnotationMode, getPage, loadDocument, optionalContentConfig, type OptionalContentConfig, type PDFDocumentProxy } from './pdfjs'
import { loadPref, savePref } from './prefs'
import { translate } from '../lib/i18n'

export type PageRange = 'all' | 'current' | 'custom' | 'odd' | 'even' | 'bookmarked'
export type Paper = 'A4' | 'Letter' | 'Legal' | 'A3' | 'A5' | 'Tabloid'
export type Scaling = 'fit' | 'actual' | 'shrink-oversized' | 'custom'
export type Orientation = 'auto' | 'portrait' | 'landscape'
export type Duplex = 'none' | 'long-edge' | 'short-edge' | 'manual-front' | 'manual-back'
export type PrintComments = 'none' | 'document' | 'document-and-stamps' | 'document-and-markups' | 'summary'
export type PagesPerSheet = 1 | 2 | 4 | 6 | 9 | 16
export type NupOrder = 'horizontal' | 'horizontal-reversed' | 'vertical' | 'vertical-reversed'

export interface PrintSettings {
  range: PageRange
  custom: string
  copies: number
  paper: Paper
  scaling: Scaling
  /** Custom scale in percent (scaling 'custom'). */
  percent: number
  orientation: Orientation
  duplex: Duplex
  comments: PrintComments
  asImage: boolean
  grayscale: boolean
  pagesPerSheet: PagesPerSheet
  nupOrder: NupOrder
  nupBorders: boolean
  /** Print the layers as they are shown (session eye toggles) instead of their print state. */
  layersAsShown: boolean
  /** Desktop: the printer chosen in the dialog (system default when empty). */
  printer: string
}

export const PAPER_MM: Record<Paper, [number, number]> = {
  A4: [210, 297],
  Letter: [215.9, 279.4],
  Legal: [215.9, 355.6],
  A3: [297, 420],
  A5: [148, 210],
  Tabloid: [279.4, 431.8],
}

export const PAGES_PER_SHEET: PagesPerSheet[] = [1, 2, 4, 6, 9, 16]
const NUP_GRID: Record<Exclude<PagesPerSheet, 1>, [number, number]> = { 2: [2, 1], 4: [2, 2], 6: [3, 2], 9: [3, 3], 16: [4, 4] }
const COMMENT_MODES: PrintComments[] = ['none', 'document', 'document-and-stamps', 'document-and-markups', 'summary']
const PT_MM = 25.4 / 72
const NUP_GAP_MM = 4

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
    percent: Math.max(1, Math.min(1000, Number(saved.percent) || 100)),
    orientation: saved.orientation ?? 'auto',
    duplex: saved.duplex === 'manual-back' ? 'manual-front' : (saved.duplex ?? 'none'),
    comments: saved.comments && COMMENT_MODES.includes(saved.comments) ? saved.comments : 'document',
    asImage: !!saved.asImage,
    grayscale: !!saved.grayscale,
    pagesPerSheet: saved.pagesPerSheet && PAGES_PER_SHEET.includes(saved.pagesPerSheet) ? saved.pagesPerSheet : 1,
    nupOrder: saved.nupOrder ?? 'horizontal',
    nupBorders: !!saved.nupBorders,
    layersAsShown: !!saved.layersAsShown,
    printer: typeof saved.printer === 'string' ? saved.printer : '',
  }
}

/** Remember the layout choices (not the page range or copies, which are per job). */
export function savePrintSettings(s: PrintSettings): void {
  const { paper, scaling, percent, orientation, duplex, comments, asImage, grayscale, pagesPerSheet, nupOrder, nupBorders, layersAsShown, printer } = s
  savePref(PREF_KEY, { paper, scaling, percent, orientation, duplex, comments, asImage, grayscale, pagesPerSheet, nupOrder, nupBorders, layersAsShown, printer })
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

/** pdf.js group ids ("12R") -> object numbers ("12"), the server's layer_states keys. */
export function layerStatesForServer(layerVisibility: Record<string, boolean>): Record<string, boolean> {
  const out: Record<string, boolean> = {}
  for (const [id, on] of Object.entries(layerVisibility)) {
    const m = /^(\d+)R/.exec(id)
    if (m) out[m[1]] = on
  }
  return out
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

export interface PrepareExtras {
  /** The layers panel's session overrides, used with "Print layers as shown". */
  layerVisibility?: Record<string, boolean>
  /** The printer does copies and duplex itself (desktop printing): do not bake them into the file. */
  deviceHandlesCopies?: boolean
}

export function prepareBody(fileId: string, password: string | undefined, s: PrintSettings, spec: string, extra: PrepareExtras = {}): Record<string, unknown> {
  const autoDuplex = s.duplex === 'long-edge' || s.duplex === 'short-edge'
  return {
    file_id: fileId,
    password: password ?? null,
    pages: spec,
    paper: s.paper,
    orientation: s.orientation,
    scaling: s.scaling,
    percent: Math.max(1, Math.min(1000, Math.round(s.percent) || 100)),
    duplex: extra.deviceHandlesCopies && autoDuplex ? 'none' : s.duplex,
    copies_collated: extra.deviceHandlesCopies ? 1 : Math.max(1, Math.min(100, Math.round(s.copies) || 1)),
    print_comments: s.comments,
    grayscale: s.grayscale,
    print_as_image_dpi: s.asImage ? 200 : null,
    pages_per_sheet: s.pagesPerSheet,
    nup_order: s.nupOrder,
    nup_borders: s.nupBorders,
    layers: s.layersAsShown ? 'current' : 'print-visibility',
    layer_states: s.layersAsShown && extra.layerVisibility ? layerStatesForServer(extra.layerVisibility) : null,
  }
}

export function prepareOnServer(fileId: string, password: string | undefined, s: PrintSettings, spec: string, onProgress?: (f: number, m: string) => void, extra: PrepareExtras = {}): Promise<ToolResult> {
  return runTool('/api/printing/prepare', prepareBody(fileId, password, s, spec, extra), onProgress)
}

/** One grayscale sheet per ink plate per page (POST /api/printing/separations). */
export function separationsOnServer(fileId: string, password: string | undefined, spec: string, onProgress?: (f: number, m: string) => void): Promise<ToolResult> {
  return runTool('/api/printing/separations', { file_id: fileId, password: password ?? null, pages: spec }, onProgress)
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

// ---- sheet composition (browser printing and the preview) ---------------------------------------------

/** Order of sheet faces (null = blank side) for the whole job, like the server's _sequence. */
export function sheetSequence<T>(items: T[], s: PrintSettings): (T | null)[] {
  const seq: (T | null)[] = items.slice()
  const twoSided = s.duplex !== 'none'
  if (twoSided && seq.length % 2) seq.push(null)
  const copies = Math.max(1, Math.min(100, Math.round(s.copies) || 1))
  let job: (T | null)[] = []
  for (let c = 0; c < copies; c++) job = job.concat(seq)
  if (s.duplex === 'manual-front') job = job.filter((_, i) => i % 2 === 0)
  else if (s.duplex === 'manual-back') job = job.filter((_, i) => i % 2 === 1).reverse()
  return job
}

/** The pages on each sheet face, in reading order. */
export function sheetGroups(pages: number[], perSheet: PagesPerSheet): number[][] {
  const out: number[][] = []
  for (let i = 0; i < pages.length; i += perSheet) out.push(pages.slice(i, i + perSheet))
  return out
}

interface Cell {
  x: number
  y: number
  w: number
  h: number
}

/** Sheet size (mm) and the cells pages go into, in reading order (mirrors printing.py). */
export function sheetLayout(firstW: number, firstH: number, s: PrintSettings): { sw: number; sh: number; cells: Cell[] } {
  const [pw, ph] = PAPER_MM[s.paper]
  const long = Math.max(pw, ph)
  const short = Math.min(pw, ph)
  if (s.pagesPerSheet === 1) {
    const land = s.orientation === 'landscape' || (s.orientation === 'auto' && firstW > firstH)
    const [sw, sh] = land ? [long, short] : [short, long]
    return { sw, sh, cells: [{ x: 0, y: 0, w: sw, h: sh }] }
  }
  let [cols, rows] = NUP_GRID[s.pagesPerSheet]
  if (firstW > firstH && cols !== rows) [cols, rows] = [rows, cols]
  const land = s.orientation === 'auto' ? (cols !== rows ? cols > rows : firstW > firstH) : s.orientation === 'landscape'
  const [sw, sh] = land ? [long, short] : [short, long]
  const cw = (sw - NUP_GAP_MM * (cols - 1)) / cols
  const ch = (sh - NUP_GAP_MM * (rows - 1)) / rows
  const grid: Cell[][] = []
  for (let r = 0; r < rows; r++) {
    grid.push([])
    for (let c = 0; c < cols; c++) grid[r].push({ x: c * (cw + NUP_GAP_MM), y: r * (ch + NUP_GAP_MM), w: cw, h: ch })
  }
  const cells: Cell[] = []
  if (s.nupOrder.startsWith('horizontal')) for (const line of grid) cells.push(...(s.nupOrder === 'horizontal' ? line : [...line].reverse()))
  else {
    const colIdx = Array.from({ length: cols }, (_, i) => (s.nupOrder === 'vertical' ? i : cols - 1 - i))
    for (const c of colIdx) for (let r = 0; r < rows; r++) cells.push(grid[r][c])
  }
  return { sw, sh, cells }
}

/** The optional content config the printout uses (see the module comment). */
export function printLayerConfig(doc: PDFDocumentProxy, s: PrintSettings, layerVisibility: Record<string, boolean> | undefined): Promise<OptionalContentConfig> {
  return s.layersAsShown ? optionalContentConfig(doc, layerVisibility, 'display') : optionalContentConfig(doc, null, 'print')
}

/**
 * Draw one sheet face (`group` pages, null = blank) onto a canvas `pxPerMm` pixels per millimetre.
 * Returns false when cancelled through `isCancelled`.
 */
export async function composeSheet(
  doc: PDFDocumentProxy,
  group: number[] | null,
  s: PrintSettings,
  canvas: HTMLCanvasElement,
  pxPerMm: number,
  opts: { layerConfig?: Promise<OptionalContentConfig>; layout?: ReturnType<typeof sheetLayout>; isCancelled?: () => boolean } = {},
): Promise<boolean> {
  let layout = opts.layout
  if (!layout) {
    const first = await getPage(doc, group?.[0] ?? 1)
    const vp = first.getViewport({ scale: 1, rotation: first.rotate })
    layout = sheetLayout(vp.width, vp.height, s)
  }
  canvas.width = Math.max(1, Math.round(layout.sw * pxPerMm))
  canvas.height = Math.max(1, Math.round(layout.sh * pxPerMm))
  const ctx = canvas.getContext('2d')
  if (!ctx) return false
  ctx.fillStyle = '#ffffff'
  ctx.fillRect(0, 0, canvas.width, canvas.height)
  if (!group) return true
  const annotationMode = s.comments === 'none' ? AnnotationMode.DISABLE : AnnotationMode.ENABLE
  for (let i = 0; i < group.length && i < layout.cells.length; i++) {
    if (opts.isCancelled?.()) return false
    const cell = layout.cells[i]
    const page = await getPage(doc, group[i])
    const vp1 = page.getViewport({ scale: 1, rotation: page.rotate })
    const wMm = vp1.width * PT_MM
    const hMm = vp1.height * PT_MM
    // Auto-rotate into a cell (or a forced sheet orientation) of the other orientation, as the server does.
    const rotate = wMm > hMm !== cell.w > cell.h && Math.abs(wMm - hMm) > 0.5
    const [cw, ch] = rotate ? [hMm, wMm] : [wMm, hMm]
    const fit = Math.min(cell.w / cw, cell.h / ch)
    const k = s.scaling === 'fit' ? fit : s.scaling === 'actual' ? 1 : s.scaling === 'shrink-oversized' ? Math.min(1, fit) : s.percent / 100
    const tw = cw * k
    const th = ch * k
    const x = cell.x + (cell.w - tw) / 2
    const y = cell.y + (cell.h - th) / 2
    const scale = (tw * pxPerMm) / (rotate ? vp1.height : vp1.width)
    const vp = page.getViewport({ scale, rotation: (page.rotate + (rotate ? 90 : 0)) % 360 })
    const off = document.createElement('canvas')
    off.width = Math.max(1, Math.floor(vp.width))
    off.height = Math.max(1, Math.floor(vp.height))
    await page.render({ canvas: off, viewport: vp, annotationMode, intent: 'print', background: '#ffffff', ...(opts.layerConfig ? { optionalContentConfigPromise: opts.layerConfig } : {}) }).promise
    ctx.save()
    ctx.beginPath()
    ctx.rect(cell.x * pxPerMm, cell.y * pxPerMm, cell.w * pxPerMm, cell.h * pxPerMm)
    ctx.clip()
    if (s.grayscale) ctx.filter = 'grayscale(1)'
    ctx.drawImage(off, x * pxPerMm, y * pxPerMm, tw * pxPerMm, th * pxPerMm)
    ctx.restore()
    off.width = off.height = 0
    if (s.nupBorders && s.pagesPerSheet > 1) {
      ctx.strokeStyle = '#000'
      ctx.lineWidth = Math.max(1, pxPerMm * 0.18)
      ctx.strokeRect(x * pxPerMm, y * pxPerMm, tw * pxPerMm, th * pxPerMm)
    }
  }
  return true
}

/** A print job's outcome. `cancelled` is the user closing the system print dialog. */
export interface PrintOutcome {
  ok: boolean
  cancelled?: boolean
  reason?: string | null
}

/** Native print options for the desktop bridge (see desktop.ts DesktopPrintOptions). */
export interface DesktopJob {
  /** Printer name; empty or undefined is the system default. */
  printer?: string
  copies: number
  duplex: Duplex
  grayscale: boolean
}

/**
 * Show `sheets` (image URLs, null = a blank face) in a print-only layer sized `sw` x `sh` mm, run
 * `trigger` (which prints the current window), then remove the layer.
 */
async function withPrintLayer<T>(sheets: (string | null)[], sw: number, sh: number, trigger: () => Promise<T>): Promise<T> {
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
  #v-print-root .v-sheet { width: ${sw}mm; height: ${sh}mm; overflow: hidden; break-after: page; page-break-after: always; }
  #v-print-root .v-sheet:last-child { break-after: auto; page-break-after: auto; }
  #v-print-root img { display: block; width: 100%; height: 100%; }
}`
  const loads: Promise<void>[] = []
  for (const url of sheets) {
    const sheet = document.createElement('div')
    sheet.className = 'v-sheet'
    if (url) {
      const img = document.createElement('img')
      img.alt = ''
      loads.push(
        new Promise((res) => {
          img.onload = img.onerror = () => res()
        }),
      )
      img.src = url
      sheet.appendChild(img)
    }
    root.appendChild(sheet)
  }
  document.head.appendChild(style)
  document.body.appendChild(root)
  try {
    await Promise.all(loads)
    return await trigger()
  } finally {
    root.remove()
    style.remove()
  }
}

/** window.print(), resolved when the dialog closes (or after a while where print() does not block). */
function browserPrint(): Promise<PrintOutcome> {
  return new Promise((resolve) => {
    let done = false
    const finish = () => {
      if (done) return
      done = true
      window.removeEventListener('afterprint', finish)
      resolve({ ok: true })
    }
    window.addEventListener('afterprint', finish)
    window.print()
    // Browsers that return from print() immediately without firing afterprint.
    setTimeout(finish, 120_000)
  })
}

function canvasUrl(canvas: HTMLCanvasElement): Promise<string | null> {
  return new Promise((r) =>
    canvas.toBlob((b) => {
      canvas.width = canvas.height = 0
      r(b ? URL.createObjectURL(b) : null)
    }, 'image/png'),
  )
}

/**
 * Compose every sheet face into a print-only layer and print it: with the browser's print dialog,
 * or, given `desktop`, on a desktop printer through the Electron bridge (the printer then does the
 * copies and automatic duplex). Resolves when the job has been handed over (or the dialog closed).
 */
export async function printInBrowser(
  doc: PDFDocumentProxy,
  pages: number[],
  s: PrintSettings,
  onProgress?: (done: number, total: number) => void,
  layerVisibility?: Record<string, boolean>,
  desktop?: DesktopJob,
): Promise<PrintOutcome> {
  const first = await getPage(doc, pages[0] ?? 1)
  const vp0 = first.getViewport({ scale: 1, rotation: first.rotate })
  const layout = sheetLayout(vp0.width, vp0.height, s)
  const layerConfig = printLayerConfig(doc, s, layerVisibility)
  const groups = sheetGroups(pages, s.pagesPerSheet)
  // ~150 dpi, capped for very large paper.
  const pxPerMm = Math.min(150 / 25.4, 4000 / Math.max(layout.sw, layout.sh))
  const urls: string[] = []
  const rendered = new Map<number, string>()
  try {
    for (let i = 0; i < groups.length; i++) {
      onProgress?.(i, groups.length)
      const canvas = document.createElement('canvas')
      if (!(await composeSheet(doc, groups[i], s, canvas, pxPerMm, { layerConfig, layout }))) continue
      const url = await canvasUrl(canvas)
      if (!url) continue
      urls.push(url)
      rendered.set(i, url)
    }
    onProgress?.(groups.length, groups.length)
    const faces = sheetSequence(
      groups.map((_, i) => i),
      desktop ? deviceSequenceSettings(s) : s,
    ).map((g) => (g !== null ? (rendered.get(g) ?? null) : null))
    return await withPrintLayer(faces, layout.sw, layout.sh, () => (desktop ? sendToDesktop(desktop, layout.sw > layout.sh) : browserPrint()))
  } finally {
    for (const u of urls) URL.revokeObjectURL(u)
  }
}

/** A desktop printer does the copies and automatic duplex itself; manual duplex stays ours. */
export function deviceSequenceSettings(s: PrintSettings): PrintSettings {
  return { ...s, copies: 1, duplex: s.duplex === 'long-edge' || s.duplex === 'short-edge' ? 'none' : s.duplex }
}

// ---- desktop printers (Electron bridge, when the desktop build provides it) ------------------------------

export type { DesktopPrinter }

/** The system's printers on the desktop app; null in the browser (or an older desktop build). */
export async function listDesktopPrinters(): Promise<DesktopPrinter[] | null> {
  const list = await desktopPrinters()
  return Array.isArray(list) ? list : null
}

/** The dialog's duplex choice as the bridge's duplexMode (manual duplex prints one-sided). */
export function desktopDuplexMode(d: Duplex): 'simplex' | 'longEdge' | 'shortEdge' {
  return d === 'long-edge' ? 'longEdge' : d === 'short-edge' ? 'shortEdge' : 'simplex'
}

/** The options sent to desktopPrint(), in the shape desktop.ts and the Electron main process read. */
export function desktopPrintOptions(job: DesktopJob, landscape: boolean): DesktopPrintOptions {
  return {
    ...(job.printer ? { deviceName: job.printer } : {}),
    duplexMode: desktopDuplexMode(job.duplex),
    copies: Math.max(1, Math.min(100, Math.round(job.copies) || 1)),
    landscape,
    color: !job.grayscale,
  }
}

/** Interpret the bridge's {ok, reason}: Electron reports a closed dialog as 'cancelled'. */
export function desktopOutcome(r: { ok: boolean; reason: string | null } | null): PrintOutcome {
  if (!r) return { ok: false, reason: 'unavailable' }
  if (r.ok) return { ok: true }
  const reason = r.reason ?? 'failed'
  return { ok: false, cancelled: /cancel/i.test(reason), reason }
}

/** Print what the print-only layer shows on the chosen desktop printer. */
async function sendToDesktop(job: DesktopJob, landscape: boolean): Promise<PrintOutcome> {
  try {
    return desktopOutcome(await desktopPrint(desktopPrintOptions(job, landscape)))
  } catch (e) {
    return { ok: false, reason: (e as Error)?.message || 'failed' }
  }
}

/**
 * Print a server-prepared PDF (its pages are the final sheets) on a desktop printer. The bridge
 * prints the viewer window, so the PDF's pages are first rendered into the print-only layer, which
 * is all the window shows when printed.
 */
export async function printOnDesktop(fileId: string, job: DesktopJob, onProgress?: (done: number, total: number) => void): Promise<PrintOutcome> {
  const res = await apiFetch(`/api/files/${encodeURIComponent(fileId)}/download`)
  if (!res.ok) throw new Error(translate('viewer.print.downloadFailedStatus', { status: res.status }))
  const out = await loadDocument(await res.arrayBuffer())
  const urls: string[] = []
  try {
    const first = await out.getPage(1)
    const vp0 = first.getViewport({ scale: 1, rotation: first.rotate })
    const sw = vp0.width * PT_MM
    const sh = vp0.height * PT_MM
    for (let n = 1; n <= out.numPages; n++) {
      onProgress?.(n - 1, out.numPages)
      const page = n === 1 ? first : await out.getPage(n)
      const vp1 = page.getViewport({ scale: 1, rotation: page.rotate })
      const scale = Math.min(150 / 72, 4000 / Math.max(vp1.width, vp1.height))
      const vp = page.getViewport({ scale, rotation: page.rotate })
      const canvas = document.createElement('canvas')
      canvas.width = Math.max(1, Math.floor(vp.width))
      canvas.height = Math.max(1, Math.floor(vp.height))
      await page.render({ canvas, viewport: vp, intent: 'print', background: '#ffffff' }).promise
      const url = await canvasUrl(canvas)
      if (!url) throw new Error(translate('viewer.print.renderFailed'))
      urls.push(url)
    }
    onProgress?.(out.numPages, out.numPages)
    return await withPrintLayer(urls, sw, sh, () => sendToDesktop(job, sw > sh))
  } finally {
    for (const u of urls) URL.revokeObjectURL(u)
    void out.loadingTask.destroy().catch(() => undefined)
  }
}
