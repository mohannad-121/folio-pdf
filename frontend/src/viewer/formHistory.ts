/**
 * Form autocomplete: values the user typed into text fields, remembered per browser (Acrobat's
 * "Auto-Complete"). Stored in localStorage under `folio.formHistory.v1`, keyed by a normalised
 * field name, so "First Name", "first_name" and "firstName[0]" share suggestions across forms.
 *
 * Nothing leaves the browser. Fields that look like secrets (passwords, card numbers, PINs...)
 * are never recorded. Every storage access is wrapped in try/catch: a private window or blocked
 * storage simply means there is no history.
 */

const KEY = 'folio.formHistory.v1'
const MAX_KEYS = 500
const MAX_VALUES = 20
const MAX_LEN = 200

interface Entry {
  v: string
  /** How often it was entered. */
  n: number
  /** Last use (epoch ms). */
  t: number
}

interface History {
  v: 1
  fields: Record<string, Entry[]>
}

const SECRET = /pass(word|code)?|pwd|\bpin\b|pin[_\s-]?code|cvv|cvc|card|ccnum|iban|account[_\s-]?(no|number)|routing|ssn|social[_\s-]?security|secret|token|otp/i

/** "Billing.First_Name[0]" -> "billingfirstname" style key; empty for unusable names. */
export function normaliseFieldName(name: string): string {
  return name
    .replace(/\[\d+\]/g, '')
    .replace(/#\d+$/g, '')
    .replace(/([a-z])([A-Z])/g, '$1 $2')
    .normalize('NFKC')
    .toLowerCase()
    // Letters and digits of any script (Arabic, CJK, Cyrillic...) are kept; punctuation and
    // spacing are dropped so "First Name", "first_name" and "firstName" share one history.
    .replace(/[^\p{L}\p{N}\p{M}]+/gu, '')
    .replace(/\p{N}+$/u, '')
    .slice(0, 80)
}

/** Whether a field may be remembered at all. */
export function isRememberable(name: string, tooltip = ''): boolean {
  return !!normaliseFieldName(name) && !SECRET.test(name) && !SECRET.test(tooltip)
}

function read(): History {
  try {
    const raw = localStorage.getItem(KEY)
    if (!raw) return { v: 1, fields: {} }
    const parsed = JSON.parse(raw) as Partial<History>
    if (parsed && parsed.v === 1 && parsed.fields && typeof parsed.fields === 'object') return { v: 1, fields: parsed.fields }
  } catch {
    // unreadable or blocked storage: start empty
  }
  return { v: 1, fields: {} }
}

function write(h: History): void {
  try {
    localStorage.setItem(KEY, JSON.stringify(h))
  } catch {
    // quota exceeded or storage blocked: the history just isn't saved
  }
}

/** Remember the committed values of text fields. */
export function recordValues(entries: { name: string; tooltip?: string; value: string }[]): void {
  const usable = entries.filter((e) => e.value.trim() && e.value.length <= MAX_LEN && isRememberable(e.name, e.tooltip))
  if (!usable.length) return
  const h = read()
  const now = Date.now()
  for (const e of usable) {
    const k = normaliseFieldName(e.name)
    const v = e.value.trim()
    const list = h.fields[k] ?? []
    const hit = list.find((x) => x.v === v)
    if (hit) {
      hit.n += 1
      hit.t = now
    } else list.push({ v, n: 1, t: now })
    list.sort((a, b) => b.t - a.t)
    h.fields[k] = list.slice(0, MAX_VALUES)
  }
  const keys = Object.keys(h.fields)
  if (keys.length > MAX_KEYS) {
    const newest = (k: string) => Math.max(...h.fields[k].map((x) => x.t))
    keys.sort((a, b) => newest(b) - newest(a))
    for (const k of keys.slice(MAX_KEYS)) delete h.fields[k]
  }
  write(h)
}

/** Suggestions for a field, most used and most recent first. */
export function suggestionsFor(name: string, limit = 8): string[] {
  const k = normaliseFieldName(name)
  if (!k) return []
  const list = read().fields[k] ?? []
  return list
    .slice()
    .sort((a, b) => b.n - a.n || b.t - a.t)
    .slice(0, limit)
    .map((x) => x.v)
}

/** How many values are remembered (for the "Clear form data history" button). */
export function historySize(): number {
  return Object.values(read().fields).reduce((n, l) => n + l.length, 0)
}

export function clearFormHistory(): void {
  try {
    localStorage.removeItem(KEY)
  } catch {
    // nothing to clear
  }
}
