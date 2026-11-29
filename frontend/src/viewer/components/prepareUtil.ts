/** "all", "odd", "even", "2-4, 7" -> sorted 1-based page numbers within 1..count (empty when invalid). */
export function parsePageSpec(spec: string, count: number): number[] {
  const t = spec.trim().toLowerCase()
  if (!t || t === 'all') return Array.from({ length: count }, (_, i) => i + 1)
  if (t === 'odd' || t === 'even') return Array.from({ length: count }, (_, i) => i + 1).filter((p) => (p % 2 === 1) === (t === 'odd'))
  const out = new Set<number>()
  for (const part of t.split(/[,\s]+/).filter(Boolean)) {
    const m = /^(\d+|last)(?:-(\d+|last))?$/.exec(part)
    if (!m) return []
    const a = m[1] === 'last' ? count : Number(m[1])
    const b = m[2] ? (m[2] === 'last' ? count : Number(m[2])) : a
    if (a < 1 || b < 1 || a > count || b > count) return []
    for (let p = Math.min(a, b); p <= Math.max(a, b); p++) out.add(p)
  }
  return [...out].sort((x, y) => x - y)
}
