/** Client-side text search over pdf.js text content (Find panel, deep-link highlights). */
import { getPage, getTextItems, type PDFDocumentProxy } from './pdfjs'
import { matchRanges } from './textedit'
import type { RectT, SearchHit } from './types'

/** Find `re` in the pdf.js text of every page (or only `pages`); one hit per matched text item. */
export async function searchDocument(doc: PDFDocumentProxy, re: RegExp, signal: { cancelled: boolean }, onPage?: (hits: SearchHit[]) => void, pages?: number[]): Promise<SearchHit[]> {
  const all: SearchHit[] = []
  for (const p of pages ?? Array.from({ length: doc.numPages }, (_, i) => i + 1)) {
    if (signal.cancelled) break
    const page = await getPage(doc, p)
    const items = await getTextItems(page)
    // Build a flat string with per-char item index.
    let text = ''
    const owner: number[] = []
    const offset: number[] = []
    items.forEach((it, idx) => {
      for (let c = 0; c < it.str.length; c++) {
        owner.push(idx)
        offset.push(c)
      }
      text += it.str
      if (it.hasEOL) {
        text += ' '
        owner.push(idx)
        offset.push(it.str.length)
      }
    })
    for (const [i, end] of matchRanges(text, re)) {
      // group matched chars by item → rects
      const rects: RectT[] = []
      let cur: { idx: number; a: number; b: number } | null = null
      for (let c = i; c < end; c++) {
        const idx = owner[c]
        const off = offset[c]
        if (cur && cur.idx === idx) cur.b = off + 1
        else {
          if (cur) rects.push(itemRect(items[cur.idx], cur.a, cur.b))
          cur = { idx, a: off, b: off + 1 }
        }
      }
      if (cur) rects.push(itemRect(items[cur.idx], cur.a, cur.b))
      const snippet = text.slice(Math.max(0, i - 30), Math.min(text.length, end + 30)).replace(/\s+/g, ' ')
      for (const r of rects) all.push({ page: p, rect: r, text: snippet })
    }
    onPage?.(all.slice())
  }
  return all
}

function itemRect(it: { str: string; rect: RectT }, a: number, b: number): RectT {
  const len = Math.max(1, it.str.length)
  const w = it.rect[2] - it.rect[0]
  return [it.rect[0] + (w * a) / len, it.rect[1], it.rect[0] + (w * b) / len, it.rect[3]]
}
