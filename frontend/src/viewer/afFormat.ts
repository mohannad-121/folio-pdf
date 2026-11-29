/**
 * Client-side versions of Acrobat's common AF* field formats (AFNumber, AFPercent, AFDate,
 * AFTime, AFSpecial), so typing into a formatted field in the viewer behaves like Acrobat:
 * keystrokes that cannot belong to the format are refused, the committed value is normalised
 * (numbers are stored plainly, dates in the field's own format) and the field shows the
 * formatted text while it does not have focus.
 */
import type { FieldFormat } from './designTypes'

const MONTHS = ['January', 'February', 'March', 'April', 'May', 'June', 'July', 'August', 'September', 'October', 'November', 'December']

/** Separator styles of AFNumber_Format: [thousands, decimal]. */
const SEPARATORS: [string, string][] = [
  [',', '.'],
  ['', '.'],
  ['.', ','],
  ['', ','],
]

export function isFormatted(f: FieldFormat | null | undefined): f is FieldFormat {
  return !!f && f.kind !== 'none' && f.kind !== 'custom'
}

/** Parse what the user typed into a number, honouring the field's decimal separator. */
export function parseNumber(text: string, sepStyle = 0): number | null {
  const dec = SEPARATORS[sepStyle]?.[1] ?? '.'
  let t = text.trim()
  if (!t) return null
  const negative = /^\(.*\)$/.test(t) || /^-|-$/.test(t.replace(/[^\d-]/g, '').trim())
  t = t.replace(/[^\d.,]/g, '')
  if (dec === ',') t = t.replace(/\./g, '').replace(',', '.')
  else t = t.replace(/,/g, '')
  if (!t || t === '.') return null
  const n = Number(t)
  if (!Number.isFinite(n)) return null
  return negative ? -n : n
}

function groupDigits(int: string, sep: string): string {
  if (!sep) return int
  return int.replace(/\B(?=(\d{3})+(?!\d))/g, sep)
}

export function formatNumber(n: number, f: FieldFormat): string {
  const decimals = f.decimals ?? 2
  const [thou, dec] = SEPARATORS[f.separator_style ?? 0] ?? SEPARATORS[0]
  const abs = Math.abs(n).toFixed(decimals)
  const [i, d] = abs.split('.')
  let body = groupDigits(i, thou) + (d ? dec + d : '')
  const cur = f.currency_symbol ?? ''
  if (cur) body = f.currency_prepend === false ? body + cur : cur + body
  if (n < 0) {
    const neg = f.negative_style ?? 0
    return neg === 2 || neg === 3 ? `(${body})` : `-${body}`
  }
  return body
}

/** Negative numbers show in red for negative styles 1 and 3. */
export function isRedNegative(raw: string, f: FieldFormat | null | undefined): boolean {
  if (!f || f.kind !== 'number') return false
  const n = parseNumber(raw, 1)
  return n != null && n < 0 && (f.negative_style === 1 || f.negative_style === 3)
}

// ---- dates and times ------------------------------------------------------------------------

interface DateParts {
  y?: number
  m?: number
  d?: number
  H?: number
  M?: number
  s?: number
}

const TOKEN = /(yyyy|yy|mmmm|mmm|mm|m|dddd|ddd|dd|d|HH|H|hh|h|MM|M|ss|s|tt|t)/g

function pad(n: number, w = 2): string {
  return String(n).padStart(w, '0')
}

/** Render `p` with an Acrobat date/time pattern (mm/dd/yyyy, d-mmm-yy, h:MM tt...). */
export function formatDateParts(p: DateParts, pattern: string): string {
  return pattern.replace(TOKEN, (tok) => {
    const H = p.H ?? 0
    switch (tok) {
      case 'yyyy':
        return pad(p.y ?? 0, 4)
      case 'yy':
        return pad((p.y ?? 0) % 100)
      case 'mmmm':
        return MONTHS[(p.m ?? 1) - 1] ?? ''
      case 'mmm':
        return (MONTHS[(p.m ?? 1) - 1] ?? '').slice(0, 3)
      case 'mm':
        return pad(p.m ?? 1)
      case 'm':
        return String(p.m ?? 1)
      case 'dddd':
      case 'ddd': {
        const wd = new Date(p.y ?? 2000, (p.m ?? 1) - 1, p.d ?? 1).toLocaleDateString('en', { weekday: tok === 'dddd' ? 'long' : 'short' })
        return wd
      }
      case 'dd':
        return pad(p.d ?? 1)
      case 'd':
        return String(p.d ?? 1)
      case 'HH':
        return pad(H)
      case 'H':
        return String(H)
      case 'hh':
        return pad(H % 12 || 12)
      case 'h':
        return String(H % 12 || 12)
      case 'MM':
        return pad(p.M ?? 0)
      case 'M':
        return String(p.M ?? 0)
      case 'ss':
        return pad(p.s ?? 0)
      case 's':
        return String(p.s ?? 0)
      case 'tt':
        return H < 12 ? 'am' : 'pm'
      case 't':
        return H < 12 ? 'a' : 'p'
      default:
        return tok
    }
  })
}

function monthFromName(word: string): number | undefined {
  const w = word.toLowerCase()
  if (w.length < 3) return undefined
  const i = MONTHS.findIndex((m) => m.toLowerCase().startsWith(w.slice(0, 3)))
  return i >= 0 ? i + 1 : undefined
}

/** Read a typed date in the order the pattern uses (like AFDate_KeystrokeEx's lenient parser). */
export function parseDate(text: string, pattern: string): DateParts | null {
  const t = text.trim()
  if (!t) return null
  const order = (pattern.match(TOKEN) ?? []).map((tok) => (tok.startsWith('y') ? 'y' : tok.startsWith('m') ? 'm' : tok.startsWith('d') && tok.length <= 2 ? 'd' : tok[0] === 'H' || tok[0] === 'h' ? 'H' : tok[0] === 'M' ? 'M' : tok[0] === 's' ? 's' : null)).filter((x): x is 'y' | 'm' | 'd' | 'H' | 'M' | 's' => !!x)
  const words = t.match(/[A-Za-z]{3,}/g) ?? []
  let month = words.map(monthFromName).find((m) => m != null)
  const nums = (t.match(/\d+/g) ?? []).map(Number)
  const p: DateParts = {}
  let ni = 0
  for (const k of order) {
    if (k === 'm' && month != null) {
      p.m = month
      month = undefined
      continue
    }
    if (ni >= nums.length) break
    p[k] = nums[ni++]
  }
  if (/pm\b|p\.m\./i.test(t) && p.H != null && p.H < 12) p.H += 12
  if (/am\b|a\.m\./i.test(t) && p.H === 12) p.H = 0
  const hasDate = order.some((k) => k === 'y' || k === 'm' || k === 'd')
  if (hasDate) {
    const now = new Date()
    if (p.y == null) p.y = now.getFullYear()
    if (p.y < 100) p.y += p.y < 50 ? 2000 : 1900
    if (p.m == null || (p.d == null && order.includes('d'))) return null
    p.d ??= 1
    if (p.m < 1 || p.m > 12 || p.d < 1 || p.d > 31) return null
    const check = new Date(p.y, p.m - 1, p.d)
    if (check.getMonth() !== p.m - 1) return null
  }
  if (p.H != null && (p.H > 23 || (p.M ?? 0) > 59 || (p.s ?? 0) > 59)) return null
  return p
}

// ---- special formats --------------------------------------------------------------------------

const SPECIAL_DIGITS: Record<string, number> = { zip: 5, zip4: 9, phone: 10, ssn: 9 }

function formatSpecial(kind: string, digits: string): string {
  switch (kind) {
    case 'zip4':
      return digits.length > 5 ? `${digits.slice(0, 5)}-${digits.slice(5)}` : digits
    case 'phone':
      return digits.length === 10 ? `(${digits.slice(0, 3)}) ${digits.slice(3, 6)}-${digits.slice(6)}` : digits.length === 7 ? `${digits.slice(0, 3)}-${digits.slice(3)}` : digits
    case 'ssn':
      return digits.length === 9 ? `${digits.slice(0, 3)}-${digits.slice(3, 5)}-${digits.slice(5)}` : digits
    default:
      return digits
  }
}

function applyMask(mask: string, text: string): string | null {
  // AFSpecial_KeystrokeEx: 9 digit, A letter, O letter or digit, X any; other characters are literal.
  let out = ''
  let i = 0
  const chars = text.replace(/\s/g, '')
  for (const m of mask) {
    if (i >= chars.length) break
    const c = chars[i]
    const ok = m === '9' ? /\d/.test(c) : m === 'A' ? /[A-Za-z]/.test(c) : m === 'O' ? /[A-Za-z0-9]/.test(c) : m === 'X' ? true : null
    if (ok === null) {
      out += m
      if (c === m) i++
      continue
    }
    if (!ok) return null
    out += c
    i++
  }
  return i < chars.length ? null : out
}

// ---- public API -------------------------------------------------------------------------------

/** Whether `next` (the field text after a keystroke) can still become a valid value. */
export function acceptsKeystroke(f: FieldFormat | null | undefined, next: string): boolean {
  if (!isFormatted(f) || next === '') return true
  switch (f.kind) {
    case 'number':
    case 'percent': {
      const cur = f.currency_symbol ? f.currency_symbol.replace(/[.*+?^${}()|[\]\\]/g, '\\$&') : ''
      return new RegExp(`^[\\s(+-]*${cur ? `(${cur})?` : ''}[\\d.,\\s]*%?${cur ? `(${cur})?` : ''}[\\s)-]*$`).test(next)
    }
    case 'zip':
    case 'zip4':
    case 'phone':
    case 'ssn':
      return /^[\d\s().+-]*$/.test(next) && next.replace(/\D/g, '').length <= SPECIAL_DIGITS[f.kind]
    case 'mask':
      return !f.mask || next.length <= f.mask.length + 2
    default:
      return true
  }
}

/**
 * The value to store for what the user typed (`ok: false` = not valid for the format; the
 * caller keeps the text and flags the field). Numbers and percents are stored plainly
 * ("1234.5", "0.125"), dates and times in the field's own pattern.
 */
export function commitValue(f: FieldFormat | null | undefined, typed: string): { value: string; ok: boolean } {
  const t = typed.trim()
  if (!isFormatted(f) || !t) return { value: typed, ok: true }
  switch (f.kind) {
    case 'number': {
      const n = parseNumber(t, f.separator_style)
      return n == null ? { value: typed, ok: false } : { value: String(Number(n.toFixed(Math.max(f.decimals ?? 2, 6)))), ok: true }
    }
    case 'percent': {
      const n = parseNumber(t, f.separator_style)
      if (n == null) return { value: typed, ok: false }
      const v = t.includes('%') ? n / 100 : n
      return { value: String(Number(v.toFixed(8))), ok: true }
    }
    case 'date': {
      const pattern = f.date_format || 'mm/dd/yyyy'
      const p = parseDate(t, pattern)
      return p ? { value: formatDateParts(p, pattern), ok: true } : { value: typed, ok: false }
    }
    case 'time': {
      const pattern = f.time_format || 'HH:MM'
      const p = parseDate(t, pattern)
      return p && p.H != null ? { value: formatDateParts(p, pattern), ok: true } : { value: typed, ok: false }
    }
    case 'zip':
    case 'zip4':
    case 'phone':
    case 'ssn': {
      const digits = t.replace(/\D/g, '')
      const want = SPECIAL_DIGITS[f.kind]
      const ok = digits.length === want || (f.kind === 'phone' && digits.length === 7) || (f.kind === 'zip4' && digits.length === 5)
      return ok ? { value: formatSpecial(f.kind, digits), ok: true } : { value: typed, ok: false }
    }
    case 'mask': {
      const out = f.mask ? applyMask(f.mask, t) : t
      return out != null && (!f.mask || out.length === f.mask.length) ? { value: out, ok: true } : { value: typed, ok: false }
    }
    default:
      return { value: typed, ok: true }
  }
}

/**
 * The text put in the field while it is being edited: the stored value written with the
 * field's own decimal separator (no grouping), so committing it unchanged gives back the
 * same stored value.
 */
export function editValue(f: FieldFormat | null | undefined, raw: string): string {
  if (!isFormatted(f) || raw === '' || (f.kind !== 'number' && f.kind !== 'percent')) return raw
  const n = Number(raw)
  if (!Number.isFinite(n)) return raw
  const dec = SEPARATORS[f.separator_style ?? 0]?.[1] ?? '.'
  return dec === ',' ? raw.trim().replace('.', ',') : raw
}

/** What the field shows while it does not have focus. */
export function displayValue(f: FieldFormat | null | undefined, raw: string): string {
  if (!isFormatted(f) || raw === '') return raw
  if (f.kind === 'number') {
    const n = Number(raw)
    return Number.isFinite(n) ? formatNumber(n, f) : raw
  }
  if (f.kind === 'percent') {
    const n = Number(raw)
    return Number.isFinite(n) ? `${formatNumber(n * 100, { ...f, currency_symbol: '' })}%` : raw
  }
  return raw
}

/** Placeholder hint for a formatted field (the pattern, or an example). */
export function formatHint(f: FieldFormat | null | undefined): string | undefined {
  if (!isFormatted(f)) return undefined
  switch (f.kind) {
    case 'date':
      return f.date_format || 'mm/dd/yyyy'
    case 'time':
      return f.time_format || 'HH:MM'
    case 'zip':
      return '12345'
    case 'zip4':
      return '12345-6789'
    case 'phone':
      return '(555) 123-4567'
    case 'ssn':
      return '123-45-6789'
    case 'mask':
      return f.mask
    case 'percent':
      return '0%'
    case 'number':
      return formatNumber(0, f)
    default:
      return undefined
  }
}

/** AFSimple_Calculate: the value of a calculated field from the values it adds up. */
export function simpleCalculate(op: string, values: (string | boolean | undefined)[]): string {
  const nums = values.map((v) => (typeof v === 'string' ? Number(v.replace(/,/g, '')) : v === true ? 1 : 0)).map((n) => (Number.isFinite(n) ? n : 0))
  if (!nums.length) return '0'
  let r: number
  switch (op) {
    case 'product':
      r = nums.reduce((a, b) => a * b, 1)
      break
    case 'average':
      r = nums.reduce((a, b) => a + b, 0) / nums.length
      break
    case 'min':
      r = Math.min(...nums)
      break
    case 'max':
      r = Math.max(...nums)
      break
    default:
      r = nums.reduce((a, b) => a + b, 0)
  }
  return String(Number(r.toFixed(8)))
}
