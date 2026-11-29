/** pdf.js loader and small render helpers. */
import './jsPolyfills'
import * as pdfjsLib from 'pdfjs-dist'
import type { PDFDocumentProxy, PDFPageProxy, RenderTask } from 'pdfjs-dist'
import { useEffect, useState } from 'react'
// The worker runs through a wrapper that installs the polyfills pdf.js 6 needs (older browsers).
import workerUrl from './pdfWorker?worker&url'

pdfjsLib.GlobalWorkerOptions.workerSrc = workerUrl

export { pdfjsLib }
export type { PDFDocumentProxy, PDFPageProxy, RenderTask }

export const AnnotationMode = pdfjsLib.AnnotationMode

export class PasswordRequiredError extends Error {
  constructor() {
    super('Password required')
  }
}

export async function loadDocument(data: ArrayBuffer, password?: string): Promise<PDFDocumentProxy> {
  const task = pdfjsLib.getDocument({ data: new Uint8Array(data), password })
  try {
    return await task.promise
  } catch (e) {
    const name = (e as { name?: string })?.name
    if (name === 'PasswordException') throw new PasswordRequiredError()
    throw e
  }
}

const pageCache = new WeakMap<PDFDocumentProxy, Map<number, Promise<PDFPageProxy>>>()

export function getPage(doc: PDFDocumentProxy, pageNumber: number): Promise<PDFPageProxy> {
  let m = pageCache.get(doc)
  if (!m) {
    m = new Map()
    pageCache.set(doc, m)
  }
  let p = m.get(pageNumber)
  if (!p) {
    p = doc.getPage(pageNumber).then((pg) => {
      docOfPage.set(pg, doc)
      return pg
    })
    m.set(pageNumber, p)
  }
  return p
}

export interface TextItemBox {
  str: string
  rect: [number, number, number, number]
  hasEOL: boolean
}

/**
 * Get text items for a page with their boxes in displayed-page points
 * (top-left origin), suitable for client-side search.
 */
export async function getTextItems(page: PDFPageProxy): Promise<TextItemBox[]> {
  const content = await page.getTextContent()
  const vp = page.getViewport({ scale: 1, rotation: page.rotate })
  const out: TextItemBox[] = []
  for (const item of content.items) {
    if (!('str' in item)) continue
    const [, , , , e, f] = item.transform
    const a = vp.convertToViewportPoint(e, f) as [number, number]
    const b = vp.convertToViewportPoint(e + item.width, f + item.height) as [number, number]
    out.push({
      str: item.str,
      rect: [Math.min(a[0], b[0]), Math.min(a[1], b[1]), Math.max(a[0], b[0]), Math.max(a[1], b[1])],
      hasEOL: item.hasEOL,
    })
  }
  return out
}

/** Render a page to a canvas (HiDPI aware). Resolves false if cancelled. */
export function renderPage(
  page: PDFPageProxy,
  canvas: HTMLCanvasElement,
  scale: number,
  rotation: number,
  annotationMode: number,
  /** View-only layer visibility (pdf.js group id "12R" -> visible), applied on top of the PDF's default. */
  layerVisibility?: Record<string, boolean>,
): { task: RenderTask; done: Promise<boolean> } {
  let dpr = Math.min(window.devicePixelRatio || 1, 3)
  let vp = page.getViewport({ scale: scale * dpr, rotation })
  // Stay under typical browser canvas limits (~16k px per side, ~32M px area).
  const MAX_SIDE = 16000
  const MAX_AREA = 32_000_000
  const shrink = Math.min(1, MAX_SIDE / Math.max(vp.width, vp.height), Math.sqrt(MAX_AREA / (vp.width * vp.height)))
  if (shrink < 1) {
    dpr *= shrink
    vp = page.getViewport({ scale: scale * dpr, rotation })
  }
  canvas.width = Math.floor(vp.width)
  canvas.height = Math.floor(vp.height)
  const optionalContentConfigPromise = optionalContentConfigFor(page, layerVisibility)
  const task = page.render({ canvas, viewport: vp, annotationMode, ...(optionalContentConfigPromise ? { optionalContentConfigPromise } : {}) })
  const done = task.promise.then(
    () => true,
    () => false,
  )
  return { task, done }
}

export type OptionalContentConfig = Awaited<ReturnType<PDFDocumentProxy['getOptionalContentConfig']>>
export type ContentIntent = 'display' | 'print' | 'any'

/**
 * The render option for the viewer's session-only layer visibility (pdf.js group id "12R" -> on),
 * or undefined when there is nothing to override (pdf.js then uses the document's own config).
 * Every renderer (pages, thumbnails, presentation, organize, print) goes through this.
 */
export function optionalContentConfigFor(page: PDFPageProxy, layerVisibility?: Record<string, boolean> | null, intent: ContentIntent = 'display'): Promise<OptionalContentConfig> | undefined {
  const overrides = layerVisibility && Object.keys(layerVisibility).length ? layerVisibility : null
  if (!overrides) return undefined
  // Pages loaded through getPage() remember their document (PDFPageProxy has no public link back).
  const doc = docOfPage.get(page)
  if (!doc) return undefined
  return optionalContentConfig(doc, overrides, intent)
}

/**
 * The document's optional content configuration for `intent` with the given groups switched
 * on / off. 'print' starts from the print state (each layer's /Usage /Print), 'display' from the
 * default view.
 */
export async function optionalContentConfig(doc: PDFDocumentProxy, overrides: Record<string, boolean> | null | undefined, intent: ContentIntent = 'display'): Promise<OptionalContentConfig> {
  const cfg = await doc.getOptionalContentConfig({ intent })
  for (const [id, on] of Object.entries(overrides ?? {})) {
    try {
      cfg.setVisibility(id, on)
    } catch {
      // a group of another version of the document: ignore
    }
  }
  return cfg
}

const docOfPage = new WeakMap<PDFPageProxy, PDFDocumentProxy>()

/**
 * A client-side thumbnail (object URL) of `page` honouring the session-only layer visibility, or
 * null while there are no overrides: callers then keep using the server-rendered image, which shows
 * the document's own default visibility. Re-renders when the overrides change.
 */
export function useLayerThumbnail(doc: PDFDocumentProxy | null | undefined, page: number | null, scale: number, layerVisibility: Record<string, boolean> | null | undefined): string | null {
  const active = !!doc && page != null && !!layerVisibility && Object.keys(layerVisibility).length > 0
  const [url, setUrl] = useState<string | null>(null)
  useEffect(() => {
    if (!active || !doc || page == null) return
    let cancelled = false
    let made: string | null = null
    let task: RenderTask | null = null
    void (async () => {
      try {
        const p = await getPage(doc, page)
        if (cancelled) return
        const canvas = document.createElement('canvas')
        const r = renderPage(p, canvas, scale, p.rotate, AnnotationMode.ENABLE, layerVisibility)
        task = r.task
        if (!(await r.done) || cancelled) return
        const blob = await new Promise<Blob | null>((res) => canvas.toBlob(res, 'image/png'))
        canvas.width = canvas.height = 0
        if (!blob || cancelled) return
        made = URL.createObjectURL(blob)
        setUrl(made)
      } catch {
        // keep the server thumbnail
      }
    })()
    return () => {
      cancelled = true
      task?.cancel()
      if (made) URL.revokeObjectURL(made)
    }
  }, [active, doc, page, scale, layerVisibility])
  return active ? url : null
}

/** True while the element is within (or near) its scroll viewport. */
export function useInView(ref: React.RefObject<HTMLElement | null>, margin = '200px'): boolean {
  const [inView, setInView] = useState(false)
  useEffect(() => {
    const el = ref.current
    if (!el || typeof IntersectionObserver === 'undefined') {
      setInView(true)
      return
    }
    const io = new IntersectionObserver((entries) => setInView(entries.some((e) => e.isIntersecting)), { rootMargin: margin })
    io.observe(el)
    return () => io.disconnect()
  }, [ref, margin])
  return inView
}
