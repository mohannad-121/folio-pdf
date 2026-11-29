/** Page labels (/PageLabels, e.g. "iv" or "A-3") next to physical page numbers. */

/** "iv (4)" when the page has a label that differs from its number, else "4". */
export function pageLabelText(page: number, labels: string[] | null): string {
  const l = labels?.[page - 1]
  return l && l !== String(page) ? `${l} (${page})` : String(page)
}

/** Resolve what was typed in the page box: a position ("12") or a page label ("iv", "A-3"). */
export function resolvePageInput(input: string, order: number[], labels: string[] | null): number | null {
  const t = input.trim()
  if (!t) return null
  if (labels) {
    // Labels win when they match exactly and differ from plain numbering ("iv", "A-1").
    const i = labels.findIndex((l) => l.toLowerCase() === t.toLowerCase())
    if (i >= 0 && labels[i] !== String(i + 1) && !/^\d+$/.test(t)) {
      const pos = order.indexOf(i + 1)
      return pos >= 0 ? pos + 1 : null
    }
  }
  const n = Math.round(Number(t))
  return Number.isFinite(n) ? Math.min(order.length, Math.max(1, n)) : null
}
