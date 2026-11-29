/** Client-side text search for the embedded viewer (no server round trip, works on any host). */
import { getPage, getTextItems, type PDFDocumentProxy, type TextItemBox } from '../pdfjs'

export interface Hit {
  page: number // 1-based
  /** Boxes in displayed-page points (top-left origin). */
  rects: [number, number, number, number][]
}

interface PageText {
  text: string
  spans: { start: number; end: number; item: TextItemBox }[]
}

const cache = new WeakMap<PDFDocumentProxy, Map<number, Promise<PageText>>>()

function pageText(doc: PDFDocumentProxy, page: number): Promise<PageText> {
  let m = cache.get(doc)
  if (!m) {
    m = new Map()
    cache.set(doc, m)
  }
  let p = m.get(page)
  if (!p) {
    p = getPage(doc, page)
      .then(getTextItems)
      .then((items) => {
        let text = ''
        const spans: PageText['spans'] = []
        for (const item of items) {
          const start = text.length
          text += item.str
          spans.push({ start, end: text.length, item })
          text += item.hasEOL ? '\n' : ''
        }
        return { text: text.toLocaleLowerCase(), spans }
      })
    m.set(page, p)
  }
  return p
}

/** Boxes covering characters [s, e) of a page, sliced proportionally inside each text item. */
function rectsFor(pt: PageText, s: number, e: number): Hit['rects'] {
  const out: Hit['rects'] = []
  for (const { start, end, item } of pt.spans) {
    if (end <= s || start >= e || end === start) continue
    const len = end - start
    const [x0, y0, x1, y1] = item.rect
    const f0 = (Math.max(s, start) - start) / len
    const f1 = (Math.min(e, end) - start) / len
    out.push([x0 + (x1 - x0) * f0, y0, x0 + (x1 - x0) * f1, y1])
  }
  return out
}

/**
 * All case-insensitive matches of `q`, page by page. `onProgress` receives the hits found so far;
 * `isCancelled` lets a newer search stop this one.
 */
export async function searchDocument(doc: PDFDocumentProxy, q: string, isCancelled: () => boolean, onProgress?: (hits: Hit[]) => void): Promise<Hit[]> {
  const needle = q.trim().toLocaleLowerCase()
  const hits: Hit[] = []
  if (!needle) return hits
  for (let p = 1; p <= doc.numPages; p++) {
    const pt = await pageText(doc, p)
    if (isCancelled()) return hits
    let i = pt.text.indexOf(needle)
    while (i !== -1) {
      const rects = rectsFor(pt, i, i + needle.length)
      if (rects.length) hits.push({ page: p, rects })
      i = pt.text.indexOf(needle, i + needle.length)
    }
    if (p % 10 === 0) onProgress?.(hits.slice())
  }
  return hits
}
